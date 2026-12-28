import pytest
from pydantic import ValidationError

from cybernews.llm import ModelInfo
from cybernews.settings import (
    Settings,
    is_drive_folder_link,
    load_settings,
    model_problems,
    save_settings,
    suggest_folders,
)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CYBERNEWS_HOME", str(tmp_path / "app"))


def installed(*names):
    return [ModelInfo(name=n, is_cloud=False, capabilities=["completion"], size=1) for n in names]


def test_first_run_has_empty_settings():
    assert load_settings() == Settings()


def test_settings_are_remembered(tmp_path):
    s = Settings(folder=tmp_path, draft_models=["a", "b", "c"], primary_model="a")
    save_settings(s)
    assert load_settings() == s


def test_damaged_settings_file_starts_fresh_and_is_kept(tmp_path):
    save_settings(Settings())
    file = tmp_path / "app" / "settings.json"
    file.write_text("{bad")
    assert load_settings() == Settings()
    assert (tmp_path / "app" / "settings.damaged.json").read_text() == "{bad"


def test_uninstalled_model_is_named():
    s = Settings(draft_models=["gone:1b"], primary_model="gone:1b")
    assert "gone:1b" in model_problems(s, installed=[])[0]


def test_models_not_chosen_yet():
    assert model_problems(Settings(), installed("a"))


def test_installed_models_have_no_problems():
    assert model_problems(Settings(draft_models=["a", "b"], primary_model="a"), installed("a", "b")) == []


def test_duplicate_draft_models_are_rejected():
    with pytest.raises(ValidationError):
        Settings(draft_models=["a", "a"])


@pytest.mark.parametrize(
    "link,ok",
    [
        ("https://drive.google.com/drive/folders/1AbC_d-9?usp=sharing", True),
        ("https://drive.google.com/drive/u/0/folders/1AbC", True),
        ("https://drive.google.com/file/d/1AbC/view", False),
        ("https://example.com/drive/folders/1AbC", False),
        ("https://drive.google.com.example.com/drive/folders/1AbC", False),
        ("not a link", False),
    ],
)
def test_drive_folder_links(link, ok):
    assert is_drive_folder_link(link) is ok


def test_suggests_mac_drive_folder(tmp_path):
    drive = tmp_path / "Library/CloudStorage/GoogleDrive-someone/My Drive"
    drive.mkdir(parents=True)
    assert drive in suggest_folders(home=tmp_path)


@pytest.mark.parametrize(
    "folder",
    ["GoogleDrive", "Google Drive", "google-drive", "gdrive", "mnt/gdrive", "media/gdrive", "Insync/a@example.com/Google Drive"],
)
def test_suggests_folders_of_linux_sync_tools(tmp_path, monkeypatch, folder):
    monkeypatch.setattr("cybernews.settings.sys.platform", "linux")
    assert suggest_folders(home=tmp_path) == []
    (tmp_path / folder).mkdir(parents=True)
    assert suggest_folders(home=tmp_path) == [tmp_path / folder]
