"""Import titulků (.srt / .vtt), párování na záběry a volitelný přepis řeči."""

from __future__ import annotations

import importlib.util
import os
import re
from pathlib import Path

import httpx

from app.config import WHISPER_THREADS
from app.models import (
    ApiTranscribeRequest,
    LocalTranscribeRequest,
    ShotItem,
    TranscriptSegment,
)


class SubtitleError(RuntimeError):
    """Chyba při načítání titulků nebo přepisu."""


_TIME_RE = re.compile(
    r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[,.](\d{3})"
)
_TAG_RE = re.compile(r"<[^>]+>|\{[^}]+\}")


def _to_seconds(h: str | None, m: str, s: str, ms: str) -> float:
    hours = int(h) if h else 0
    return round(hours * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0, 3)


def parse_srt_or_vtt(content: str) -> list[TranscriptSegment]:
    text = content.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    blocks = re.split(r"\n{2,}", text.strip())
    segments: list[TranscriptSegment] = []

    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        if lines[0].startswith("WEBVTT") or lines[0].startswith("NOTE"):
            continue

        time_line_idx = -1
        match = None
        for i, line in enumerate(lines[:3]):
            m = _TIME_RE.search(line)
            if m:
                time_line_idx = i
                match = m
                break
        if match is None:
            continue

        start = _to_seconds(match.group(1), match.group(2), match.group(3), match.group(4))
        end = _to_seconds(match.group(5), match.group(6), match.group(7), match.group(8))
        raw_text = " ".join(lines[time_line_idx + 1 :])
        clean_text = _TAG_RE.sub("", raw_text)
        clean_text = re.sub(r"\s+", " ", clean_text).strip()
        if not clean_text:
            continue

        segments.append(
            TranscriptSegment(
                id=f"seg_{len(segments) + 1:04d}",
                start=start,
                end=max(start, end),
                text=clean_text,
            )
        )
    return segments


def align_transcript_to_shots(shots: list[ShotItem], transcript: list[TranscriptSegment]) -> None:
    """Přiřadí segmenty přepisu k nejvhodnějšímu záběru na časové ose."""
    for shot in shots:
        shot.transcript_text = ""

    if not shots or not transcript:
        return

    # Párujeme primárně podle překryvu s časovým úsekem záběru (u long_take_sub a dense podle nejbližšího snímku)
    ordered = sorted(shots, key=lambda s: s.timestamp)
    buckets: dict[str, list[str]] = {s.id: [] for s in ordered}

    for seg in transcript:
        seg_mid = (seg.start + seg.end) * 0.5
        # Najdeme snímek, jehož časové okno segment pokrývá, případně nejbližší časovou značku
        best_shot = min(ordered, key=lambda s: abs(s.timestamp - seg_mid))
        buckets[best_shot.id].append(seg.text)

    for shot in shots:
        texts = buckets.get(shot.id, [])
        if texts:
            shot.transcript_text = " ".join(texts)


def is_local_whisper_available() -> bool:
    return importlib.util.find_spec("faster_whisper") is not None


def transcribe_via_api(audio_path: Path, req: ApiTranscribeRequest) -> list[TranscriptSegment]:
    if not audio_path.exists():
        raise SubtitleError("Audio soubor nebyl nalezen. Nejdřív extrahuj audio.")

    endpoint = f"{req.api_base_url.rstrip('/')}/audio/transcriptions"
    headers = {"Authorization": f"Bearer {req.api_key}"}
    data: dict[str, str] = {
        "model": req.model,
        "response_format": "verbose_json",
    }
    if req.language:
        data["language"] = req.language.strip()

    try:
        with audio_path.open("rb") as f:
            files = {"file": (audio_path.name, f, "audio/mpeg")}
            with httpx.Client(timeout=300.0) as client:
                resp = client.post(endpoint, headers=headers, data=data, files=files)
    except httpx.HTTPError as exc:
        raise SubtitleError(f"Chyba komunikace s Whisper API: {exc}") from exc

    if resp.status_code >= 400:
        raise SubtitleError(f"Whisper API vrátilo chybu {resp.status_code}: {resp.text[:300]}")

    payload = resp.json()
    raw_segments = payload.get("segments")
    segments: list[TranscriptSegment] = []

    if isinstance(raw_segments, list) and raw_segments:
        for idx, item in enumerate(raw_segments, start=1):
            txt = str(item.get("text") or "").strip()
            if not txt:
                continue
            segments.append(
                TranscriptSegment(
                    id=f"seg_{idx:04d}",
                    start=round(float(item.get("start", 0.0)), 3),
                    end=round(float(item.get("end", 0.0)), 3),
                    text=txt,
                )
            )
    elif payload.get("text"):
        segments.append(
            TranscriptSegment(
                id="seg_0001",
                start=0.0,
                end=0.0,
                text=str(payload["text"]).strip(),
            )
        )
    return segments


def transcribe_locally(audio_path: Path, req: LocalTranscribeRequest) -> list[TranscriptSegment]:
    if not req.confirm_cpu_load:
        raise SubtitleError("Lokální přepis vyžaduje výslovné potvrzení zátěže CPU.")
    if not is_local_whisper_available():
        raise SubtitleError(
            "Balíček 'faster-whisper' není nainstalován. Nainstaluj ho příkazem: uv sync --extra local-whisper"
        )
    if not audio_path.exists():
        raise SubtitleError("Audio soubor nebyl nalezen.")

    os.environ["OMP_NUM_THREADS"] = str(WHISPER_THREADS)
    os.environ["OPENBLAS_NUM_THREADS"] = str(WHISPER_THREADS)

    from faster_whisper import WhisperModel  # type: ignore[import-not-found]

    model = WhisperModel(
        req.model_size,
        device="cpu",
        compute_type="int8",
        cpu_threads=WHISPER_THREADS,
    )
    kwargs = {"beam_size": 3, "vad_filter": True}
    if req.language:
        kwargs["language"] = req.language.strip()

    raw_segments, _info = model.transcribe(str(audio_path), **kwargs)
    segments: list[TranscriptSegment] = []
    for idx, seg in enumerate(raw_segments, start=1):
        txt = (seg.text or "").strip()
        if not txt:
            continue
        segments.append(
            TranscriptSegment(
                id=f"seg_{idx:04d}",
                start=round(float(seg.start), 3),
                end=round(float(seg.end), 3),
                text=txt,
            )
        )
    return segments
