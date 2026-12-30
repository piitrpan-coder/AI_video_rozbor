"""Lokální FastAPI server pro AI Video Rozbor."""

from __future__ import annotations

import os
import shutil
import signal
import threading
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import (
    ALLOWED_SUBTITLE_EXTENSIONS,
    ALLOWED_VIDEO_EXTENSIONS,
    DEFAULT_DATA_DIR,
    FFMPEG_THREADS,
    WHISPER_THREADS,
    ensure_data_dirs,
)
from app.exporter import export_project_bundle
from app.jobs import JobRecord, job_manager
from app.media import (
    MediaCancelled,
    MediaError,
    compute_adaptive_silence_db,
    compute_editing_stats,
    compute_shots_audio_levels,
    dense_sample_range,
    detect_silences,
    extract_audio,
    extract_shots,
    measure_audio_profile,
    probe_video,
)
from app.models import (
    ApiTranscribeRequest,
    BulkSelectRequest,
    CreateProjectRequest,
    DenseSampleRequest,
    ExportRequest,
    LocalTranscribeRequest,
    ProjectData,
    ProjectNotesRequest,
    ProjectSummary,
    ReextractRequest,
    ShotUpdateRequest,
)
from app.storage import (
    create_project_storage_dir,
    delete_project,
    list_projects,
    load_project,
    now_iso,
    save_project,
)
from app.subtitles import (
    SubtitleError,
    align_transcript_to_shots,
    is_local_whisper_available,
    parse_srt_or_vtt,
    transcribe_locally,
    transcribe_via_api,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(
    title="AI Video Rozbor",
    description="Lokální střižna pro přípravu filmových podkladů pro AI analýzu.",
    version="0.1.0",
)

ensure_data_dirs()
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_index() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=500, detail="Chybí soubor static/index.html")
    return FileResponse(index_path)


@app.get("/api/system/status")
def system_status() -> dict:
    return {
        "app": "ai-video-rozbor",
        "ffmpeg_available": bool(shutil.which("ffmpeg") and shutil.which("ffprobe")),
        "local_whisper_available": is_local_whisper_available(),
        "ffmpeg_threads": FFMPEG_THREADS,
        "whisper_threads": WHISPER_THREADS,
        "default_data_dir": str(DEFAULT_DATA_DIR),
        "home_dir": str(Path.home()),
    }


@app.post("/api/system/shutdown")
def system_shutdown() -> dict:
    """Čistě ukončí lokální uvicorn server (po odeslání odpovědi prohlížeči)."""
    pid = os.getpid()

    def _stop() -> None:
        os.kill(pid, signal.SIGTERM)

    threading.Timer(0.3, _stop).start()
    return {"status": "shutting_down"}


@app.get("/api/fs/browse")
def browse_filesystem(
    path: Optional[str] = Query(default=None),
    mode: str = Query(default="video", pattern="^(video|dir)$"),
) -> dict:
    target = Path(path).expanduser().resolve() if path else Path.home().resolve()
    if not target.exists() or not target.is_dir():
        target = Path.home().resolve()

    entries = []
    try:
        for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if child.name.startswith("."):
                continue
            if child.is_dir():
                entries.append(
                    {
                        "name": child.name,
                        "path": str(child),
                        "is_dir": True,
                        "size_mb": None,
                    }
                )
            elif mode == "video" and child.suffix.lower() in ALLOWED_VIDEO_EXTENSIONS:
                try:
                    size_mb = round(child.stat().st_size / (1024 * 1024), 1)
                except OSError:
                    size_mb = None
                entries.append(
                    {
                        "name": child.name,
                        "path": str(child),
                        "is_dir": False,
                        "size_mb": size_mb,
                    }
                )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=f"Nemám oprávnění číst složku {target}") from exc

    parent = str(target.parent) if target.parent != target else None
    return {
        "current_path": str(target),
        "parent_path": parent,
        "entries": entries,
    }


@app.get("/api/projects", response_model=list[ProjectSummary])
def api_list_projects() -> list[ProjectSummary]:
    return list_projects()


def _set_job_proc(job: JobRecord):
    def _setter(proc):
        job.active_proc = proc

    return _setter


def _run_create_project_job(job: JobRecord, req: CreateProjectRequest) -> dict:
    job.total_phases = 4
    job.phase_index = 1
    job.phase = "1/4 Načítám metadata filmu"
    job.progress_pct = 2.0
    video_path = Path(req.video_path).expanduser().resolve()
    meta = probe_video(video_path)

    project_id, project_dir = create_project_storage_dir(req.name, req.custom_storage_dir)
    audio_rel: Optional[str] = None
    silences = []
    audio_median_dbfs: Optional[float] = None
    audio_p90_dbfs: Optional[float] = None
    on_proc = _set_job_proc(job)

    try:
        if req.extract_audio and meta.has_audio:
            job.phase_index = 2
            job.phase = "2/4 Extrakce audia a detekce ticha"
            job.progress_pct = 5.0
            audio_rel = extract_audio(
                video_path,
                project_dir,
                duration_sec=meta.duration_sec,
                progress_cb=lambda pct, msg: (
                    setattr(job, "progress_pct", 5.0 + pct * 0.12),
                    setattr(job, "detail", msg),
                ),
                cancel_event=job.cancel_event,
                on_proc=on_proc,
            )
            audio_median_dbfs, audio_p90_dbfs = measure_audio_profile(project_dir / audio_rel)
            if req.settings.silence_adaptive and audio_p90_dbfs is not None:
                req.settings.silence_noise_db = compute_adaptive_silence_db(audio_p90_dbfs)
            silences = detect_silences(
                video_path,
                noise_db=req.settings.silence_noise_db,
                min_duration=req.settings.silence_min_duration_sec,
                duration_sec=meta.duration_sec,
                progress_cb=lambda pct, msg: (
                    setattr(job, "progress_pct", 17.0 + pct * 0.13),
                    setattr(job, "detail", msg),
                ),
                cancel_event=job.cancel_event,
                on_proc=on_proc,
            )
        else:
            job.progress_pct = 30.0

        job.phase_index = 3
        job.phase = "3/4 Detekce střihů"
        job.detail = ""

        def _on_detect(pct: float, msg: str) -> None:
            job.phase_index = 3
            job.phase = "3/4 Detekce střihů"
            job.progress_pct = 30.0 + pct * 0.45
            job.detail = msg

        def _on_frame(done: int, total: int) -> None:
            job.phase_index = 4
            job.phase = "4/4 Ukládání snímků"
            ratio = (done / total) if total > 0 else 1.0
            job.progress_pct = 75.0 + ratio * 24.0
            job.detail = f"Snímek {done} / {total}"

        shots = extract_shots(
            video_path,
            meta.duration_sec,
            project_dir,
            req.settings,
            detect_progress_cb=_on_detect,
            frame_progress_cb=_on_frame,
            cancel_event=job.cancel_event,
            on_proc=on_proc,
        )
    except (MediaError, MediaCancelled):
        shutil.rmtree(project_dir, ignore_errors=True)
        raise

    if audio_rel:
        compute_shots_audio_levels(project_dir / audio_rel, shots)
    stats = compute_editing_stats(
        shots,
        meta.duration_sec,
        silences,
        audio_median_dbfs=audio_median_dbfs,
        audio_p90_dbfs=audio_p90_dbfs,
    )
    created = now_iso()
    project = ProjectData(
        id=project_id,
        name=req.name.strip(),
        created_at=created,
        updated_at=created,
        storage_dir=str(project_dir),
        video=meta,
        settings=req.settings,
        audio_file=audio_rel,
        silence_intervals=silences,
        shots=shots,
        stats=stats,
    )
    save_project(project)
    return project.model_dump()


@app.post("/api/jobs/projects")
def api_start_create_project_job(req: CreateProjectRequest) -> dict:
    job = job_manager.start("create_project", lambda j: _run_create_project_job(j, req))
    return {"job_id": job.id}


@app.post("/api/jobs/projects/{project_id}/reextract")
def api_start_reextract_job(project_id: str, req: ReextractRequest) -> dict:
    try:
        load_project(project_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    def _task(job: JobRecord) -> dict:
        project = load_project(project_id)
        video_path = Path(project.video.path)
        if not video_path.exists():
            raise MediaError(f"Zdrojové video nebylo nalezeno: {video_path}")
        job.total_phases = 2
        job.phase_index = 1
        job.phase = "1/2 Detekce střihů"
        on_proc = _set_job_proc(job)

        def _on_detect(pct: float, msg: str) -> None:
            job.phase_index = 1
            job.phase = "1/2 Detekce střihů"
            job.progress_pct = pct * 0.65
            job.detail = msg

        def _on_frame(done: int, total: int) -> None:
            job.phase_index = 2
            job.phase = "2/2 Ukládání snímků"
            ratio = (done / total) if total > 0 else 1.0
            job.progress_pct = 65.0 + ratio * 34.0
            job.detail = f"Snímek {done} / {total}"

        shots = extract_shots(
            video_path,
            project.video.duration_sec,
            Path(project.storage_dir),
            req.settings,
            detect_progress_cb=_on_detect,
            frame_progress_cb=_on_frame,
            cancel_event=job.cancel_event,
            on_proc=on_proc,
        )
        project.settings = req.settings
        project.shots = shots
        if project.audio_file:
            compute_shots_audio_levels(Path(project.storage_dir) / project.audio_file, project.shots)
        if project.transcript:
            align_transcript_to_shots(project.shots, project.transcript)
        project.stats = compute_editing_stats(project.shots, project.video.duration_sec, project.silence_intervals)
        save_project(project)
        return project.model_dump()

    job = job_manager.start("reextract", _task)
    return {"job_id": job.id}


@app.get("/api/jobs/{job_id}")
def api_get_job(job_id: str) -> dict:
    job = job_manager.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Úloha nenalezena.")
    return job.to_dict()


@app.post("/api/jobs/{job_id}/cancel")
def api_cancel_job(job_id: str) -> dict:
    job = job_manager.cancel(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Úloha nenalezena.")
    return job.to_dict()


@app.post("/api/projects", response_model=ProjectData)
def api_create_project(req: CreateProjectRequest) -> ProjectData:
    video_path = Path(req.video_path).expanduser().resolve()
    try:
        meta = probe_video(video_path)
    except MediaError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    project_id, project_dir = create_project_storage_dir(req.name, req.custom_storage_dir)
    audio_rel: Optional[str] = None
    silences = []
    audio_median_dbfs: Optional[float] = None
    audio_p90_dbfs: Optional[float] = None

    try:
        if req.extract_audio and meta.has_audio:
            audio_rel = extract_audio(video_path, project_dir)
            audio_median_dbfs, audio_p90_dbfs = measure_audio_profile(project_dir / audio_rel)
            if req.settings.silence_adaptive and audio_p90_dbfs is not None:
                req.settings.silence_noise_db = compute_adaptive_silence_db(audio_p90_dbfs)
            silences = detect_silences(
                video_path,
                noise_db=req.settings.silence_noise_db,
                min_duration=req.settings.silence_min_duration_sec,
            )
        shots = extract_shots(video_path, meta.duration_sec, project_dir, req.settings)
    except MediaError as exc:
        shutil.rmtree(project_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    if audio_rel:
        compute_shots_audio_levels(project_dir / audio_rel, shots)
    stats = compute_editing_stats(
        shots,
        meta.duration_sec,
        silences,
        audio_median_dbfs=audio_median_dbfs,
        audio_p90_dbfs=audio_p90_dbfs,
    )
    created = now_iso()
    project = ProjectData(
        id=project_id,
        name=req.name.strip(),
        created_at=created,
        updated_at=created,
        storage_dir=str(project_dir),
        video=meta,
        settings=req.settings,
        audio_file=audio_rel,
        silence_intervals=silences,
        shots=shots,
        stats=stats,
    )
    save_project(project)
    return project


@app.get("/api/projects/{project_id}", response_model=ProjectData)
def api_get_project(project_id: str) -> ProjectData:
    try:
        return load_project(project_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.delete("/api/projects/{project_id}")
def api_delete_project(project_id: str, delete_files: bool = Query(default=True)) -> dict:
    delete_project(project_id, delete_files=delete_files)
    return {"deleted": project_id, "files_removed": delete_files}


@app.get("/api/projects/{project_id}/files/{file_path:path}")
def api_get_project_file(project_id: str, file_path: str) -> FileResponse:
    try:
        project = load_project(project_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    base = Path(project.storage_dir).resolve()
    target = (base / file_path).resolve()
    if not target.is_relative_to(base) or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Soubor nenalezen.")
    return FileResponse(target)


@app.post("/api/projects/{project_id}/reextract", response_model=ProjectData)
def api_reextract(project_id: str, req: ReextractRequest) -> ProjectData:
    try:
        project = load_project(project_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    video_path = Path(project.video.path)
    if not video_path.exists():
        raise HTTPException(status_code=400, detail=f"Zdrojové video nebylo nalezeno: {video_path}")

    try:
        shots = extract_shots(video_path, project.video.duration_sec, Path(project.storage_dir), req.settings)
    except MediaError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    project.settings = req.settings
    project.shots = shots
    if project.audio_file:
        compute_shots_audio_levels(Path(project.storage_dir) / project.audio_file, project.shots)
    if project.transcript:
        align_transcript_to_shots(project.shots, project.transcript)
    project.stats = compute_editing_stats(project.shots, project.video.duration_sec, project.silence_intervals)
    save_project(project)
    return project


@app.post("/api/projects/{project_id}/dense", response_model=ProjectData)
def api_dense_sample(project_id: str, req: DenseSampleRequest) -> ProjectData:
    try:
        project = load_project(project_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if req.end_sec <= req.start_sec:
        raise HTTPException(status_code=400, detail="Konec úseku musí být větší než začátek.")

    video_path = Path(project.video.path)
    if not video_path.exists():
        raise HTTPException(status_code=400, detail=f"Zdrojové video nebylo nalezeno: {video_path}")

    try:
        project.shots = dense_sample_range(
            video_path=video_path,
            duration_sec=project.video.duration_sec,
            project_dir=Path(project.storage_dir),
            existing_shots=project.shots,
            start_sec=req.start_sec,
            end_sec=req.end_sec,
            step_sec=req.step_sec,
            settings=project.settings,
        )
    except MediaError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if project.audio_file:
        compute_shots_audio_levels(Path(project.storage_dir) / project.audio_file, project.shots)
    if project.transcript:
        align_transcript_to_shots(project.shots, project.transcript)
    project.stats = compute_editing_stats(project.shots, project.video.duration_sec, project.silence_intervals)
    save_project(project)
    return project


@app.patch("/api/projects/{project_id}/shots/{shot_id}", response_model=ProjectData)
def api_update_shot(project_id: str, shot_id: str, req: ShotUpdateRequest) -> ProjectData:
    try:
        project = load_project(project_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    shot = next((s for s in project.shots if s.id == shot_id), None)
    if not shot:
        raise HTTPException(status_code=404, detail="Záběr nebyl nalezen.")

    if req.included is not None:
        shot.included = req.included
    if req.keyframe is not None:
        shot.keyframe = req.keyframe
    if req.note is not None:
        shot.note = req.note
    if req.tags is not None:
        shot.tags = [t.strip() for t in req.tags if t.strip()]
    if req.transcript_text is not None:
        shot.transcript_text = req.transcript_text

    save_project(project)
    return project


@app.post("/api/projects/{project_id}/shots/bulk", response_model=ProjectData)
def api_bulk_select(project_id: str, req: BulkSelectRequest) -> ProjectData:
    try:
        project = load_project(project_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    for shot in project.shots:
        if req.action == "all":
            shot.included = True
        elif req.action == "none":
            shot.included = False
        elif req.action == "only_keyframes":
            shot.included = shot.keyframe
        elif req.action == "invert":
            shot.included = not shot.included
        elif req.action == "auto_keyframes_shots" and shot.kind == "shot":
            shot.keyframe = True

    save_project(project)
    return project


@app.patch("/api/projects/{project_id}/notes", response_model=ProjectData)
def api_update_notes(project_id: str, req: ProjectNotesRequest) -> ProjectData:
    try:
        project = load_project(project_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    project.general_notes = req.general_notes
    save_project(project)
    return project


@app.post("/api/projects/{project_id}/subtitles/upload", response_model=ProjectData)
async def api_upload_subtitles(project_id: str, file: UploadFile = File(...)) -> ProjectData:
    try:
        project = load_project(project_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in ALLOWED_SUBTITLE_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Podporované jsou pouze titulky .srt nebo .vtt.")

    raw_bytes = await file.read()
    try:
        content = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        content = raw_bytes.decode("cp1250", errors="replace")

    segments = parse_srt_or_vtt(content)
    if not segments:
        raise HTTPException(status_code=400, detail="V souboru se nepodařilo najít žádné časované titulky.")

    project.transcript = segments
    project.transcript_source = suffix.lstrip(".")
    align_transcript_to_shots(project.shots, project.transcript)
    save_project(project)
    return project


@app.post("/api/projects/{project_id}/transcribe/api", response_model=ProjectData)
def api_transcribe_remote(project_id: str, req: ApiTranscribeRequest) -> ProjectData:
    try:
        project = load_project(project_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if not project.audio_file:
        raise HTTPException(status_code=400, detail="Projekt nemá extrahovanou zvukovou stopu.")

    audio_path = Path(project.storage_dir) / project.audio_file
    try:
        segments = transcribe_via_api(audio_path, req)
    except SubtitleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    project.transcript = segments
    project.transcript_source = "api"
    align_transcript_to_shots(project.shots, project.transcript)
    save_project(project)
    return project


@app.post("/api/projects/{project_id}/transcribe/local", response_model=ProjectData)
def api_transcribe_local(project_id: str, req: LocalTranscribeRequest) -> ProjectData:
    try:
        project = load_project(project_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if not project.audio_file:
        raise HTTPException(status_code=400, detail="Projekt nemá extrahovanou zvukovou stopu.")

    audio_path = Path(project.storage_dir) / project.audio_file
    try:
        segments = transcribe_locally(audio_path, req)
    except SubtitleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    project.transcript = segments
    project.transcript_source = f"local_whisper:{req.model_size}"
    align_transcript_to_shots(project.shots, project.transcript)
    save_project(project)
    return project


@app.post("/api/projects/{project_id}/export")
def api_export_project(project_id: str, req: ExportRequest) -> dict:
    try:
        project = load_project(project_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    try:
        result = export_project_bundle(project, req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    project.last_export_dir = result["export_dir"]
    save_project(project)
    return result
