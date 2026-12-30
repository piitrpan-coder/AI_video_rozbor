"""Ukládání a načítání projektů (včetně podpory vlastní složky / šifrovaného trezoru)."""

from __future__ import annotations

import json
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app.config import INDEX_FILE, PROJECTS_DIR, ensure_data_dirs
from app.models import ProjectData, ProjectSummary


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return cleaned[:48] or "film"


def _load_index() -> dict[str, str]:
    ensure_data_dirs()
    if not INDEX_FILE.exists():
        return {}
    try:
        data = json.loads(INDEX_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    except Exception:
        pass
    return {}


def _save_index(index: dict[str, str]) -> None:
    ensure_data_dirs()
    tmp = INDEX_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(INDEX_FILE)


def create_project_storage_dir(name: str, custom_storage_dir: Optional[str] = None) -> tuple[str, Path]:
    ensure_data_dirs()
    project_id = f"{slugify(name)}_{uuid.uuid4().hex[:8]}"
    base = Path(custom_storage_dir).expanduser().resolve() if custom_storage_dir else PROJECTS_DIR
    project_dir = base / project_id
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "frames").mkdir(exist_ok=True)
    (project_dir / "audio").mkdir(exist_ok=True)
    (project_dir / "exports").mkdir(exist_ok=True)
    return project_id, project_dir


def save_project(project: ProjectData) -> None:
    project.updated_at = now_iso()
    storage_path = Path(project.storage_dir)
    storage_path.mkdir(parents=True, exist_ok=True)
    project_file = storage_path / "project.json"
    tmp_file = storage_path / "project.json.tmp"
    tmp_file.write_text(project.model_dump_json(indent=2), encoding="utf-8")
    tmp_file.replace(project_file)

    index = _load_index()
    index[project.id] = str(storage_path)
    _save_index(index)


def _resolve_project_dir(project_id: str, storage_str: Optional[str]) -> Optional[Path]:
    """Najde složku projektu – při přenosu mezi počítači (např. Linux/macOS) využije lokální PROJECTS_DIR."""
    if storage_str:
        candidate = Path(storage_str)
        if (candidate / "project.json").exists():
            return candidate
    fallback = PROJECTS_DIR / project_id
    if (fallback / "project.json").exists():
        return fallback
    return None


def load_project(project_id: str) -> ProjectData:
    index = _load_index()
    storage_str = index.get(project_id)
    resolved_dir = _resolve_project_dir(project_id, storage_str)
    if resolved_dir is None:
        if storage_str:
            project_file = Path(storage_str) / "project.json"
            raise FileNotFoundError(
                f"Soubor projektu chybí ({project_file}). Pokud je uložen v šifrovaném trezoru, ujisti se, že je připojen."
            )
        raise FileNotFoundError(f"Projekt '{project_id}' nebyl nalezen.")

    project_file = resolved_dir / "project.json"
    proj = ProjectData.model_validate_json(project_file.read_text(encoding="utf-8"))
    proj.storage_dir = str(resolved_dir)
    return proj


def list_projects() -> list[ProjectSummary]:
    index = _load_index()
    summaries: list[ProjectSummary] = []
    seen_ids: set[str] = set()

    for project_id, storage_str in index.items():
        seen_ids.add(project_id)
        resolved_dir = _resolve_project_dir(project_id, storage_str)
        if resolved_dir is None:
            summaries.append(
                ProjectSummary(
                    id=project_id,
                    name=f"{project_id} (nedostupná složka)",
                    created_at="",
                    updated_at="",
                    storage_dir=storage_str,
                    video_filename="—",
                    duration_sec=0.0,
                    shot_count=0,
                    included_count=0,
                    has_transcript=False,
                    available=False,
                )
            )
            continue

        project_file = resolved_dir / "project.json"
        try:
            proj = ProjectData.model_validate_json(project_file.read_text(encoding="utf-8"))
            summaries.append(
                ProjectSummary(
                    id=proj.id,
                    name=proj.name,
                    created_at=proj.created_at,
                    updated_at=proj.updated_at,
                    storage_dir=str(resolved_dir),
                    video_filename=proj.video.filename,
                    duration_sec=proj.video.duration_sec,
                    shot_count=len(proj.shots),
                    included_count=sum(1 for s in proj.shots if s.included),
                    has_transcript=bool(proj.transcript),
                    available=True,
                )
            )
        except Exception:
            continue

    # Pokud v lokálním PROJECTS_DIR leží projekt, který chybí v indexu, také ho zobrazíme
    if PROJECTS_DIR.exists():
        for child in PROJECTS_DIR.iterdir():
            if not child.is_dir() or child.name in seen_ids:
                continue
            project_file = child / "project.json"
            if not project_file.exists():
                continue
            try:
                proj = ProjectData.model_validate_json(project_file.read_text(encoding="utf-8"))
                summaries.append(
                    ProjectSummary(
                        id=proj.id,
                        name=proj.name,
                        created_at=proj.created_at,
                        updated_at=proj.updated_at,
                        storage_dir=str(child),
                        video_filename=proj.video.filename,
                        duration_sec=proj.video.duration_sec,
                        shot_count=len(proj.shots),
                        included_count=sum(1 for s in proj.shots if s.included),
                        has_transcript=bool(proj.transcript),
                        available=True,
                    )
                )
            except Exception:
                continue

    summaries.sort(key=lambda item: item.updated_at, reverse=True)
    return summaries


def delete_project(project_id: str, delete_files: bool = True) -> None:
    index = _load_index()
    storage_str = index.pop(project_id, None)
    _save_index(index)

    if delete_files and storage_str:
        target = Path(storage_str)
        # Bezpečnostní pojistka: smažeme jen složku, která skutečně obsahuje project.json
        if target.exists() and (target / "project.json").exists():
            shutil.rmtree(target, ignore_errors=True)
