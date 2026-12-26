"""Settings for this machine. Never stored in the shared folder."""

import os
import re
import string
import sys
from pathlib import Path

from platformdirs import user_data_path
from pydantic import BaseModel, Field, ValidationError, field_validator

from . import files
from .llm import DEFAULT_HOST, ModelInfo


class Settings(BaseModel):
    folder: Path | None = None
    drive_link: str | None = None
    draft_models: list[str] = Field(default_factory=list, max_length=3)
    primary_model: str | None = None
    embedding_model: str | None = None  # without one, search uses words only
    run_together: bool = False
    ollama_host: str = DEFAULT_HOST
    notes: list[str] = Field(default_factory=lambda: ["CyberNews"])  # names of notes to look for links in, on a Mac

    @field_validator("draft_models")
    @classmethod
    def _different(cls, names: list[str]) -> list[str]:
        if len(set(names)) != len(names):
            raise ValueError("Choose a different model for each draft.")
        return names


def app_dir() -> Path:
    override = os.environ.get("CYBERNEWS_HOME")
    path = Path(override) if override else user_data_path("cybernews", appauthor=False)
    path.mkdir(parents=True, exist_ok=True)
    return path


def load_settings() -> Settings:
    file = app_dir() / "settings.json"
    try:
        return Settings.model_validate_json(files.read(file))
    except FileNotFoundError:
        return Settings()
    except ValidationError:
        files.replace(file, file.with_name("settings.damaged.json"))
        return Settings()


def save_settings(settings: Settings) -> None:
    file = app_dir() / "settings.json"
    files.write(file, settings.model_dump_json(indent=2).encode("utf-8"))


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
    return [p for p in found if p.is_dir()]
