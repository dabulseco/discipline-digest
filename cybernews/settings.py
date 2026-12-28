"""Settings for this machine. Never stored in the shared folder."""

import json
import os
import re
import string
import sys
from contextlib import suppress
from pathlib import Path

from platformdirs import user_data_path
from pydantic import BaseModel, Field, field_validator

from . import files
from .llm import DEFAULT_HOST, ModelInfo
from .models import new_id


FIRST = "main"


class Shared(BaseModel):
    """What all disciplines have in common."""

    draft_models: list[str] = Field(default_factory=list, max_length=3)
    primary_model: str | None = None
    embedding_model: str | None = None  # without one, search uses words only
    run_together: bool = False
    ollama_host: str = DEFAULT_HOST

    @field_validator("draft_models")
    @classmethod
    def _different(cls, names: list[str]) -> list[str]:
        if len(set(names)) != len(names):
            raise ValueError("Choose a different model for each draft.")
        return names


class Discipline(BaseModel):
    """A collection as this computer knows it."""

    key: str = Field(FIRST, pattern=r"^[\w-]+$")  # also the name of a folder
    name: str = "Cybersecurity"
    folder: Path | None = None
    drive_link: str | None = None
    notes: list[str] = Field(default_factory=lambda: ["CyberNews"])  # names of notes to look for links in, on a Mac


class Settings(Discipline, Shared):
    """Everything that work on one discipline needs to know."""


class _Saved(Shared):
    disciplines: list[Discipline] = Field(default_factory=lambda: [Discipline()], min_length=1)
    last: str | None = None


def app_dir() -> Path:
    override = os.environ.get("CYBERNEWS_HOME")
    path = Path(override) if override else user_data_path("cybernews", appauthor=False)
    path.mkdir(parents=True, exist_ok=True)
    return path


def data_dir(key: str) -> Path:
    """Where the queue and search index of a discipline are. The first one keeps the place it had when it was the only one."""
    path = app_dir() if key == FIRST else app_dir() / "disciplines" / key
    path.mkdir(parents=True, exist_ok=True)
    return path


def disciplines() -> list[Discipline]:
    return _load().disciplines


def load_settings(key: str | None = None) -> Settings:
    """The settings of one discipline, by default the one used last. KeyError if it was removed."""
    saved = _load()
    found = {d.key: d for d in saved.disciplines}
    chosen = found[key] if key is not None else found.get(saved.last) or saved.disciplines[0]
    return Settings.model_validate(saved.model_dump(exclude={"disciplines", "last"}) | chosen.model_dump())


def save_settings(settings: Settings) -> None:
    """Models are saved for all disciplines, and the rest for the one that these settings are for."""
    saved, values = _load(), settings.model_dump()
    own = Discipline.model_validate({k: values[k] for k in Discipline.model_fields})
    shared = {k: values[k] for k in Shared.model_fields}
    _save(saved.model_copy(update=shared | {"disciplines": [own if d.key == own.key else d for d in saved.disciplines]}))


def add_discipline(name: str, folder: Path, drive_link: str | None = None, notes: list[str] | None = None) -> str:
    """Returns the key of the new discipline."""
    saved = _load()
    new = Discipline(key=new_id(), name=name, folder=folder, drive_link=drive_link, notes=notes or [])
    _save(saved.model_copy(update={"disciplines": [*saved.disciplines, new]}))
    return new.key


def remove_discipline(key: str) -> None:
    """Only from the list on this computer. The shared folder stays as it is."""
    saved = _load()
    if left := [d for d in saved.disciplines if d.key != key]:
        _save(saved.model_copy(update={"disciplines": left}))


def remember(key: str) -> None:
    """Open the app with this discipline next time."""
    saved = _load()
    if saved.last != key:
        _save(saved.model_copy(update={"last": key}))


def _load() -> _Saved:
    file = app_dir() / "settings.json"
    try:
        values = json.loads(files.read(file))
        if "disciplines" not in values:  # from when there was only one
            values["disciplines"] = [{k: v for k, v in values.items() if k in Discipline.model_fields}]
        return _Saved.model_validate(values)
    except FileNotFoundError:
        return _Saved()
    except (ValueError, TypeError):  # also a ValidationError
        files.replace(file, file.with_name("settings.damaged.json"))
        return _Saved()


def _save(saved: _Saved) -> None:
    file = app_dir() / "settings.json"
    with suppress(FileNotFoundError, ValueError):
        before = files.read(file)
        if "disciplines" not in json.loads(before):
            files.write(file.with_name("settings.before-disciplines.json"), before)
    files.write(file, saved.model_dump_json(indent=2).encode("utf-8"))


def model_problems(settings: Settings, installed: list[ModelInfo]) -> list[str]:
    names = {m.name for m in installed}
    problems = [
        f"{name} is not installed in Ollama. Choose a replacement in Settings."
        for name in dict.fromkeys([*settings.draft_models, settings.primary_model])
        if name and name not in names
    ]
    if not settings.draft_models:
        problems.append("Choose at least one model to write drafts.")
    if not settings.primary_model:
        problems.append("Choose a primary model.")
    return problems


def is_drive_folder_link(url: str) -> bool:
    return bool(re.match(r"https://drive\.google\.com/drive/(u/\d+/)?folders/[\w-]+", url.strip()))


def suggest_folders(home: Path | None = None) -> list[Path]:
    home = home or Path.home()
    found = list((home / "Library" / "CloudStorage").glob("GoogleDrive-*/My Drive"))
    found.append(home / "GoogleDrive")
    if sys.platform == "win32":
        found += [Path(f"{letter}:/My Drive") for letter in string.ascii_uppercase[3:]]
    if sys.platform.startswith("linux"):  # Google has no Drive app here, so these are the usual places of other tools
        found += [home / name for name in ("Google Drive", "google-drive", "gdrive", "mnt/gdrive", "media/gdrive")]
        found += (home / "Insync").glob("*/Google Drive")
    return [p for p in found if p.is_dir()]
