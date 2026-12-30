"""Konfigurace a systémové limity aplikace."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = Path(os.environ.get("FILM_PREP_DATA_DIR", str(BASE_DIR / "data"))).resolve()
PROJECTS_DIR = DEFAULT_DATA_DIR / "projects"
INDEX_FILE = DEFAULT_DATA_DIR / "projects_index.json"

# Omezení výpočetních vláken (ochrana proti přetížení CPU)
FFMPEG_THREADS = max(1, int(os.environ.get("FILM_PREP_FFMPEG_THREADS", "2")))
WHISPER_THREADS = max(1, int(os.environ.get("FILM_PREP_WHISPER_THREADS", "2")))

ALLOWED_VIDEO_EXTENSIONS = {
    ".mp4",
    ".mkv",
    ".mov",
    ".webm",
    ".avi",
    ".m4v",
    ".ts",
    ".mts",
    ".mpg",
    ".mpeg",
}

ALLOWED_SUBTITLE_EXTENSIONS = {".srt", ".vtt"}


def ensure_data_dirs() -> None:
    DEFAULT_DATA_DIR.mkdir(parents=True, exist_ok=True)
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
