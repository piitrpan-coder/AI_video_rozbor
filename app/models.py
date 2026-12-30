"""Datové modely pro projekty, záběry, přepis a export."""

from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field


class VideoMetadata(BaseModel):
    path: str
    filename: str
    duration_sec: float
    width: int
    height: int
    aspect_ratio: str
    fps: float
    video_codec: str
    audio_codec: Optional[str] = None
    has_audio: bool = False
    file_size_mb: float = 0.0


class SilenceInterval(BaseModel):
    start: float
    end: float
    duration: float


class TranscriptSegment(BaseModel):
    id: str
    start: float
    end: float
    text: str
    speaker: Optional[str] = None


class ShotItem(BaseModel):
    id: str
    index: int
    start: float
    end: float
    duration: float
    timestamp: float
    frame_file: str
    kind: Literal["shot", "transition_check", "long_take_sub", "interval", "dense"] = "shot"
    included: bool = True
    keyframe: bool = False
    note: str = ""
    tags: list[str] = Field(default_factory=list)
    transcript_text: str = ""
    audio_dbfs: Optional[float] = None


class EditingStats(BaseModel):
    total_shots: int
    asl: float
    msl: float
    min_shot: float
    max_shot: float
    cuts_per_minute: float
    silence_count: int = 0
    total_silence_sec: float = 0.0
    silence_ratio_pct: float = 0.0
    transition_check_count: int = 0
    audio_median_dbfs: Optional[float] = None
    audio_p90_dbfs: Optional[float] = None


class ExtractionSettings(BaseModel):
    mode: Literal["scenes", "interval"] = "scenes"
    scene_threshold: float = Field(default=0.28, ge=0.05, le=0.95)
    min_shot_sec: float = Field(default=0.8, ge=0.2, le=5.0)
    long_take_threshold_sec: float = Field(default=12.0, ge=3.0, le=120.0)
    long_take_step_sec: float = Field(default=6.0, ge=1.0, le=60.0)
    interval_sec: float = Field(default=10.0, ge=1.0, le=120.0)
    silence_adaptive: bool = True
    silence_noise_db: str = Field(default="-35dB")
    silence_min_duration_sec: float = Field(default=1.8, ge=0.3, le=30.0)
    frame_width: int = Field(default=840, ge=320, le=1920)
    jpeg_quality: int = Field(default=82, ge=50, le=95)


class ProjectData(BaseModel):
    id: str
    name: str
    created_at: str
    updated_at: str
    storage_dir: str
    video: VideoMetadata
    settings: ExtractionSettings = Field(default_factory=ExtractionSettings)
    audio_file: Optional[str] = None
    silence_intervals: list[SilenceInterval] = Field(default_factory=list)
    transcript_source: Optional[str] = None
    transcript: list[TranscriptSegment] = Field(default_factory=list)
    shots: list[ShotItem] = Field(default_factory=list)
    stats: Optional[EditingStats] = None
    general_notes: str = ""
    last_export_dir: Optional[str] = None


class ProjectSummary(BaseModel):
    id: str
    name: str
    created_at: str
    updated_at: str
    storage_dir: str
    video_filename: str
    duration_sec: float
    shot_count: int
    included_count: int
    has_transcript: bool
    available: bool = True


class CreateProjectRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    video_path: str = Field(min_length=1)
    custom_storage_dir: Optional[str] = None
    settings: ExtractionSettings = Field(default_factory=ExtractionSettings)
    extract_audio: bool = True


class ReextractRequest(BaseModel):
    settings: ExtractionSettings


class DenseSampleRequest(BaseModel):
    start_sec: float = Field(ge=0.0)
    end_sec: float = Field(gt=0.0)
    step_sec: float = Field(default=1.5, ge=0.25, le=10.0)


class ShotUpdateRequest(BaseModel):
    included: Optional[bool] = None
    keyframe: Optional[bool] = None
    note: Optional[str] = None
    tags: Optional[list[str]] = None
    transcript_text: Optional[str] = None


class BulkSelectRequest(BaseModel):
    action: Literal["all", "none", "only_keyframes", "invert", "auto_keyframes_shots"]


class ProjectNotesRequest(BaseModel):
    general_notes: str


class ApiTranscribeRequest(BaseModel):
    api_base_url: str = Field(default="https://llm.ai.e-infra.cz/v1")
    api_key: str = Field(min_length=1)
    model: str = Field(default="whisper-large-v3")
    language: Optional[str] = None


class LocalTranscribeRequest(BaseModel):
    model_size: Literal["tiny", "base", "small", "medium"] = "small"
    language: Optional[str] = None
    confirm_cpu_load: bool = False


class ExportRequest(BaseModel):
    include_storyboards: bool = True
    storyboard_cols: int = Field(default=3, ge=2, le=5)
    storyboard_rows: int = Field(default=3, ge=2, le=5)
    storyboard_hq: bool = True
    export_storyboard_pdf: bool = True
    export_audio: bool = True
    export_keyframes_hd: bool = True
    keyframe_width: int = Field(default=1440, ge=640, le=2560)
    include_prompt_template: bool = True
    include_full_transcript: bool = True
    export_timeline_csv: bool = True
    analysis_focus: Literal["full", "stylistic", "narrative", "sound"] = "full"
    custom_export_dir: Optional[str] = None
