import os
import threading
import time
from pathlib import Path

import pytest

from cybernews import files


def test_file_open_in_another_program_is_tried_again(tmp_path, monkeypatch):
    source, target = tmp_path / "new", tmp_path / "old"
    source.write_text("new"), target.write_text("old")
    real, tries = os.replace, []

    def busy_twice(a, b):
        tries.append(1)
        if len(tries) < 3:
            raise PermissionError("in use")
        real(a, b)

    monkeypatch.setattr(files.os, "replace", busy_twice)
    files.replace(source, target)
    assert target.read_text() == "new" and len(tries) == 3


def test_file_that_stays_open_is_reported(tmp_path, monkeypatch):
    def busy(a, b):
        raise PermissionError("in use")

    monkeypatch.setattr(files.os, "replace", busy)
    monkeypatch.setattr(files, "PATIENCE", 0.1)
    with pytest.raises(PermissionError):
        files.replace(tmp_path / "a", tmp_path / "b")


def test_lock_lets_one_in_at_a_time(tmp_path):
    inside, most = [], []

    def work():
        for _ in range(20):
            with files.lock(tmp_path / "x.lock", wait=10) as mine:
                assert mine
                inside.append(1)
                time.sleep(0.001)
                most.append(len(inside))
                inside.pop()

    threads = [threading.Thread(target=work) for _ in range(4)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert len(most) == 80 and max(most) == 1


def test_lock_gives_up_after_waiting(tmp_path):
    with files.lock(tmp_path / "x.lock") as first, files.lock(tmp_path / "x.lock", wait=0.05) as second:
        assert first and not second


def test_file_that_is_busy_is_read_again(tmp_path, monkeypatch):
    path, tries = tmp_path / "a", []
    path.write_bytes(b"text")
    real = Path.read_bytes

    def busy_once(self):
        tries.append(1)
        if len(tries) == 1:
            raise PermissionError("in use")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", busy_once)
    assert files.read(path) == b"text"
