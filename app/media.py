"""Zpracování videa a audia pomocí ffmpeg/ffprobe s omezením zátěže CPU."""

from __future__ import annotations

import array
import json
import math
import re
import shutil
import statistics
import subprocess
import threading
from pathlib import Path
from typing import Callable, Optional

from app.config import ALLOWED_VIDEO_EXTENSIONS, FFMPEG_THREADS
from app.models import (
    EditingStats,
    ExtractionSettings,
    ShotItem,
    SilenceInterval,
    VideoMetadata,
)


class MediaError(RuntimeError):
    """Chyba při práci s ffmpeg/ffprobe."""


class MediaCancelled(RuntimeError):
    """Zpracování bylo zrušeno uživatelem."""


def _parse_out_time_sec(line: str) -> Optional[float]:
    if line.startswith("out_time_us="):
        val = line.split("=", 1)[1].strip()
        if val.isdigit():
            return int(val) / 1_000_000.0
    elif line.startswith("out_time_ms="):
        val = line.split("=", 1)[1].strip()
        if val.isdigit():
            return int(val) / 1_000_000.0
    return None


def _run_ffmpeg_with_progress(
    cmd: list[str],
    duration_sec: float,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    on_proc: Optional[Callable[[Optional[subprocess.Popen[str]]], None]] = None,
    label: str = "Zpracovávám",
) -> str:
    """Spustí ffmpeg s -progress pipe:1 na stdout, sbírá stderr a hlásí průběh 0..100 %."""
    full_cmd = _with_low_priority([*cmd[:1], "-progress", "pipe:1", "-nostats", *cmd[1:]])
    proc = subprocess.Popen(
        full_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    if on_proc:
        on_proc(proc)

    stderr_chunks: list[str] = []

    def _drain_stderr() -> None:
        if proc.stderr is not None:
            for sline in proc.stderr:
                stderr_chunks.append(sline)

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()

    last_reported = -1.0
    try:
        if proc.stdout is not None:
            for line in proc.stdout:
                if cancel_event and cancel_event.is_set():
                    proc.terminate()
                    raise MediaCancelled("Zpracování bylo zrušeno.")
                t = _parse_out_time_sec(line.strip())
                if t is not None and duration_sec > 0 and progress_cb:
                    pct = min(99.0, max(0.0, (t / duration_sec) * 100.0))
                    if pct - last_reported >= 1.0:
                        last_reported = pct
                        progress_cb(pct, f"{label} ({int(t)} s / {int(duration_sec)} s)")
        proc.wait()
        stderr_thread.join(timeout=2.0)
    finally:
        if on_proc:
            on_proc(None)

    if cancel_event and cancel_event.is_set():
        raise MediaCancelled("Zpracování bylo zrušeno.")

    stderr_text = "".join(stderr_chunks)
    if proc.returncode != 0:
        tail = "\n".join(stderr_text.strip().splitlines()[-8:])
        raise MediaError(f"Příkaz selhal ({cmd[0]}): {tail}")
    if progress_cb:
        progress_cb(100.0, f"{label} (hotovo)")
    return stderr_text


def _with_low_priority(cmd: list[str]) -> list[str]:
    if shutil.which("nice"):
        return ["nice", "-n", "19", *cmd]
    return cmd


def _run_cmd(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        _with_low_priority(cmd),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        tail = "\n".join(err.splitlines()[-8:])
        raise MediaError(f"Příkaz selhal ({cmd[0]}): {tail}")
    return proc


def _format_aspect_ratio(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        return "neznámý"
    ratio = width / height
    known = [
        (1.333, "4:3 (1.33:1)"),
        (1.37, "Academy (1.37:1)"),
        (1.66, "1.66:1"),
        (1.778, "16:9 (1.78:1)"),
        (1.85, "1.85:1"),
        (2.0, "2.00:1"),
        (2.35, "2.35:1"),
        (2.39, "2.39:1"),
    ]
    for target, label in known:
        if abs(ratio - target) <= 0.03:
            return label
    return f"{ratio:.2f}:1"


def _parse_fps(rate_str: Optional[str]) -> float:
    if not rate_str or rate_str in ("0/0", "N/A"):
        return 0.0
    if "/" in rate_str:
        num, den = rate_str.split("/", 1)
        try:
            d = float(den)
            return round(float(num) / d, 3) if d != 0 else 0.0
        except ValueError:
            return 0.0
    try:
        return round(float(rate_str), 3)
    except ValueError:
        return 0.0


def probe_video(video_path: Path) -> VideoMetadata:
    resolved = video_path.expanduser().resolve()
    if not resolved.exists() or not resolved.is_file():
        raise MediaError(f"Video soubor neexistuje: {resolved}")
    if resolved.suffix.lower() not in ALLOWED_VIDEO_EXTENSIONS:
        raise MediaError(f"Nepodporovaná přípona souboru: {resolved.suffix}")

    proc = _run_cmd(
        [
            "ffprobe",
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(resolved),
        ]
    )
    data = json.loads(proc.stdout)
    streams = data.get("streams", [])
    fmt = data.get("format", {})

    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not v_stream:
        raise MediaError("Soubor neobsahuje žádnou obrazovou stopu.")

    duration = float(fmt.get("duration") or v_stream.get("duration") or 0.0)
    width = int(v_stream.get("width") or 0)
    height = int(v_stream.get("height") or 0)
    fps = _parse_fps(v_stream.get("avg_frame_rate") or v_stream.get("r_frame_rate"))
    size_mb = round(resolved.stat().st_size / (1024 * 1024), 2)

    return VideoMetadata(
        path=str(resolved),
        filename=resolved.name,
        duration_sec=round(duration, 3),
        width=width,
        height=height,
        aspect_ratio=_format_aspect_ratio(width, height),
        fps=fps,
        video_codec=str(v_stream.get("codec_name") or "unknown"),
        audio_codec=str(a_stream.get("codec_name")) if a_stream else None,
        has_audio=a_stream is not None,
        file_size_mb=size_mb,
    )


def extract_audio(
    video_path: Path,
    project_dir: Path,
    duration_sec: float = 0.0,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    on_proc: Optional[Callable[[Optional[subprocess.Popen[str]]], None]] = None,
) -> str:
    audio_dir = project_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    out_file = audio_dir / "audio_16k_mono.mp3"
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-threads",
        str(FFMPEG_THREADS),
        "-i",
        str(video_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-b:a",
        "48k",
        "-y",
        str(out_file),
    ]
    if progress_cb or cancel_event or on_proc:
        _run_ffmpeg_with_progress(
            cmd=cmd,
            duration_sec=duration_sec,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
            on_proc=on_proc,
            label="Extrakce audia",
        )
    else:
        _run_cmd(cmd)
    return "audio/audio_16k_mono.mp3"


def detect_silences(
    video_path: Path,
    noise_db: str = "-35dB",
    min_duration: float = 1.8,
    duration_sec: float = 0.0,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    on_proc: Optional[Callable[[Optional[subprocess.Popen[str]]], None]] = None,
) -> list[SilenceInterval]:
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-threads",
        str(FFMPEG_THREADS),
        "-i",
        str(video_path),
        "-vn",
        "-af",
        f"silencedetect=noise={noise_db}:d={min_duration}",
        "-f",
        "null",
        "-",
    ]
    if progress_cb or cancel_event or on_proc:
        stderr = _run_ffmpeg_with_progress(
            cmd=cmd,
            duration_sec=duration_sec,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
            on_proc=on_proc,
            label="Detekce ticha",
        )
    else:
        proc = subprocess.run(
            _with_low_priority(cmd),
            capture_output=True,
            text=True,
            check=False,
        )
        stderr = proc.stderr or ""
    silences: list[SilenceInterval] = []
    current_start: Optional[float] = None

    for line in stderr.splitlines():
        m_start = re.search(r"silence_start:\s*([\d\.]+)", line)
        if m_start:
            current_start = float(m_start.group(1))
            continue
        m_end = re.search(r"silence_end:\s*([\d\.]+)\s*\|\s*silence_duration:\s*([\d\.]+)", line)
        if m_end:
            end_val = float(m_end.group(1))
            dur_val = float(m_end.group(2))
            start_val = current_start if current_start is not None else max(0.0, end_val - dur_val)
            silences.append(
                SilenceInterval(
                    start=round(start_val, 2),
                    end=round(end_val, 2),
                    duration=round(dur_val, 2),
                )
            )
            current_start = None
    return silences


def detect_scene_cuts(
    video_path: Path,
    threshold: float,
    duration_sec: float,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    on_proc: Optional[Callable[[Optional[subprocess.Popen[str]]], None]] = None,
) -> list[float]:
    # Zmenšení na šířku 320 px před detekcí změn výrazně urychlí analýzu na slabším stroji
    vf = f"scale=320:-2,select='gt(scene,{threshold:.3f})',showinfo"
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-threads",
        str(FFMPEG_THREADS),
        "-i",
        str(video_path),
        "-an",
        "-vf",
        vf,
        "-vsync",
        "vfr",
        "-f",
        "null",
        "-",
    ]
    if progress_cb or cancel_event or on_proc:
        stderr = _run_ffmpeg_with_progress(
            cmd=cmd,
            duration_sec=duration_sec,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
            on_proc=on_proc,
            label="Detekce střihů",
        )
    else:
        proc = subprocess.run(
            _with_low_priority(cmd),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            tail = "\n".join((proc.stderr or "").splitlines()[-6:])
            raise MediaError(f"Detekce střihů selhala: {tail}")
        stderr = proc.stderr or ""

    raw_cuts: list[float] = []
    for line in stderr.splitlines():
        if "pts_time:" in line:
            match = re.search(r"pts_time:\s*([\d\.]+)", line)
            if match:
                t = float(match.group(1))
                if 0.35 < t < max(0.4, duration_sec - 0.35):
                    raw_cuts.append(t)

    # Odfiltrování těsných duplicit (< 0.45 s)
    cuts: list[float] = []
    for t in sorted(raw_cuts):
        if not cuts or (t - cuts[-1]) >= 0.45:
            cuts.append(round(t, 3))
    return cuts


def build_shot_plan(
    duration_sec: float,
    cuts: list[float],
    settings: ExtractionSettings,
) -> list[dict]:
    plan: list[dict] = []
    if duration_sec <= 0:
        return plan

    if settings.mode == "interval":
        step = max(1.0, settings.interval_sec)
        t = 0.0
        while t < duration_sec:
            end = min(duration_sec, t + step)
            ts = min(duration_sec - 0.05, t + (end - t) * 0.5) if duration_sec > 0.1 else 0.0
            plan.append(
                {
                    "start": round(t, 3),
                    "end": round(end, 3),
                    "duration": round(end - t, 3),
                    "timestamp": round(max(0.0, ts), 3),
                    "kind": "interval",
                }
            )
            t += step
        return plan

    boundaries = [0.0, *cuts, duration_sec]
    for i in range(len(boundaries) - 1):
        start = boundaries[i]
        end = boundaries[i + 1]
        dur = end - start
        if dur <= 0.05:
            continue

        if dur >= settings.long_take_threshold_sec:
            # Dlouhý záběr (long take): rozdělíme na první reprezentativní snímek + pravidelné mezisnímky
            step = max(1.0, settings.long_take_step_sec)
            first_ts = min(end - 0.1, start + min(step * 0.5, 2.0))
            plan.append(
                {
                    "start": round(start, 3),
                    "end": round(end, 3),
                    "duration": round(dur, 3),
                    "timestamp": round(max(start, first_ts), 3),
                    "kind": "shot",
                }
            )
            sub_t = start + step
            while sub_t < end - 0.5:
                plan.append(
                    {
                        "start": round(start, 3),
                        "end": round(end, 3),
                        "duration": round(dur, 3),
                        "timestamp": round(sub_t, 3),
                        "kind": "long_take_sub",
                    }
                )
                sub_t += step
        else:
            mid = start + dur * 0.5
            kind = "transition_check" if dur < settings.min_shot_sec else "shot"
            plan.append(
                {
                    "start": round(start, 3),
                    "end": round(end, 3),
                    "duration": round(dur, 3),
                    "timestamp": round(mid, 3),
                    "kind": kind,
                }
            )
    return plan


def _jpeg_quality_to_qscale(quality: int) -> int:
    # Mapuje 50..95 na ffmpeg -q:v 10..2 (nižší = lepší kvalita)
    clamped = max(50, min(95, quality))
    return max(2, min(12, round(12 - ((clamped - 50) / 45) * 10)))


def extract_frame_at(
    video_path: Path,
    timestamp: float,
    output_path: Path,
    width: int = 840,
    jpeg_quality: int = 82,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    qscale = _jpeg_quality_to_qscale(jpeg_quality)
    ts = max(0.0, timestamp)
    _run_cmd(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-threads",
            str(FFMPEG_THREADS),
            "-ss",
            f"{ts:.3f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-vf",
            f"scale='min({width},iw)':-2",
            "-q:v",
            str(qscale),
            "-y",
            str(output_path),
        ]
    )


def extract_shots(
    video_path: Path,
    duration_sec: float,
    project_dir: Path,
    settings: ExtractionSettings,
    detect_progress_cb: Optional[Callable[[float, str], None]] = None,
    frame_progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    on_proc: Optional[Callable[[Optional[subprocess.Popen[str]]], None]] = None,
) -> list[ShotItem]:
    frames_dir = project_dir / "frames"
    if frames_dir.exists():
        shutil.rmtree(frames_dir)
    frames_dir.mkdir(parents=True, exist_ok=True)

    cuts: list[float] = []
    if settings.mode == "scenes":
        cuts = detect_scene_cuts(
            video_path,
            settings.scene_threshold,
            duration_sec,
            progress_cb=detect_progress_cb,
            cancel_event=cancel_event,
            on_proc=on_proc,
        )

    plan = build_shot_plan(duration_sec, cuts, settings)
    total = len(plan)
    shots: list[ShotItem] = []

    for idx, entry in enumerate(plan, start=1):
        if cancel_event and cancel_event.is_set():
            raise MediaCancelled("Zpracování bylo zrušeno.")
        shot_id = f"shot_{idx:04d}"
        rel_path = f"frames/{shot_id}.jpg"
        out_path = project_dir / rel_path
        extract_frame_at(
            video_path=video_path,
            timestamp=entry["timestamp"],
            output_path=out_path,
            width=settings.frame_width,
            jpeg_quality=settings.jpeg_quality,
        )
        shots.append(
            ShotItem(
                id=shot_id,
                index=idx,
                start=entry["start"],
                end=entry["end"],
                duration=entry["duration"],
                timestamp=entry["timestamp"],
                frame_file=rel_path,
                kind=entry["kind"],
            )
        )
        if frame_progress_cb:
            frame_progress_cb(idx, total)

    return shots


def dense_sample_range(
    video_path: Path,
    duration_sec: float,
    project_dir: Path,
    existing_shots: list[ShotItem],
    start_sec: float,
    end_sec: float,
    step_sec: float,
    settings: ExtractionSettings,
) -> list[ShotItem]:
    clamped_start = max(0.0, min(start_sec, duration_sec))
    clamped_end = max(clamped_start + 0.1, min(end_sec, duration_sec))
    if clamped_end - clamped_start > 180.0:
        raise MediaError("Dohuštění podporuje maximálně 3minutový úsek najednou.")

    existing_ids = {s.id for s in existing_shots}
    new_shots: list[ShotItem] = []
    t = clamped_start
    counter = 1

    while t <= clamped_end + 1e-6:
        while f"dense_{counter:04d}" in existing_ids:
            counter += 1
        shot_id = f"dense_{counter:04d}"
        existing_ids.add(shot_id)
        rel_path = f"frames/{shot_id}.jpg"
        out_path = project_dir / rel_path

        extract_frame_at(
            video_path=video_path,
            timestamp=min(t, max(0.0, duration_sec - 0.05)),
            output_path=out_path,
            width=settings.frame_width,
            jpeg_quality=settings.jpeg_quality,
        )
        seg_end = min(clamped_end, t + step_sec)
        new_shots.append(
            ShotItem(
                id=shot_id,
                index=0,
                start=round(t, 3),
                end=round(seg_end, 3),
                duration=round(max(0.1, seg_end - t), 3),
                timestamp=round(t, 3),
                frame_file=rel_path,
                kind="dense",
            )
        )
        t += step_sec
        counter += 1

    combined = [*existing_shots, *new_shots]
    combined.sort(key=lambda s: (s.timestamp, 0 if s.kind == "shot" else 1))
    for i, item in enumerate(combined, start=1):
        item.index = i
    return combined


def _decode_audio_pcm16(audio_path: Path, sample_rate: int = 16000) -> array.array:
    cmd = _with_low_priority(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-threads",
            str(FFMPEG_THREADS),
            "-i",
            str(audio_path),
            "-f",
            "s16le",
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "-",
        ]
    )
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0 or not proc.stdout:
        return array.array("h")
    raw_len = len(proc.stdout) - (len(proc.stdout) % 2)
    if raw_len <= 0:
        return array.array("h")
    samples = array.array("h")
    samples.frombytes(proc.stdout[:raw_len])
    return samples


def measure_audio_profile(audio_path: Path) -> tuple[Optional[float], Optional[float]]:
    """Změří medián a 90. percentil hlasitosti (0,5s okna, dBFS) pro adaptivní práh ticha."""
    if not audio_path.exists():
        return None, None
    samples = _decode_audio_pcm16(audio_path)
    win = 8000  # 0.5 s při 16 kHz
    if len(samples) < win:
        return None, None
    dbs: list[float] = []
    for i in range(0, len(samples) - win + 1, win):
        step = 4  # lehké podvzorkování pro rychlost
        sq_sum = 0.0
        cnt = 0
        for j in range(i, i + win, step):
            v = samples[j] / 32768.0
            sq_sum += v * v
            cnt += 1
        rms = math.sqrt(sq_sum / cnt) if cnt else 0.0
        dbs.append(-90.0 if rms <= 1e-5 else 20.0 * math.log10(rms))
    if not dbs:
        return None, None
    dbs.sort()
    median_db = round(dbs[len(dbs) // 2], 1)
    p90_db = round(dbs[min(len(dbs) - 1, int(len(dbs) * 0.9))], 1)
    return median_db, p90_db


def compute_adaptive_silence_db(p90_dbfs: float) -> str:
    """Relativní práh ticha (p90 - 20 dB) omezený na rozumné rozmezí -55 až -35 dB."""
    threshold = max(-55.0, min(-35.0, p90_dbfs - 20.0))
    return f"{round(threshold)}dB"


def compute_shots_audio_levels(audio_path: Path, shots: list[ShotItem]) -> None:
    """Jedním průchodem spočítá průměrnou hlasitost (RMS dBFS) pro každý záběr z 16 kHz mono MP3."""
    if not shots or not audio_path.exists():
        return
    sample_rate = 16000
    samples = _decode_audio_pcm16(audio_path, sample_rate=sample_rate)
    total_samples = len(samples)
    if total_samples == 0:
        return

    for shot in shots:
        start_idx = max(0, min(total_samples - 1, int(shot.start * sample_rate)))
        end_idx = max(start_idx + 1, min(total_samples, int(shot.end * sample_rate)))
        # Při velmi dlouhých záběrech vzorkujeme rovnoměrně, ať výpočet zůstane okamžitý
        span = end_idx - start_idx
        step = max(1, span // 8000)
        sq_sum = 0.0
        count = 0
        for i in range(start_idx, end_idx, step):
            v = samples[i] / 32768.0
            sq_sum += v * v
            count += 1
        if count == 0:
            shot.audio_dbfs = None
            continue
        rms = math.sqrt(sq_sum / count)
        if rms <= 1e-5:
            shot.audio_dbfs = -90.0
        else:
            shot.audio_dbfs = round(max(-90.0, 20.0 * math.log10(rms)), 1)


def compute_editing_stats(
    shots: list[ShotItem],
    duration_sec: float,
    silences: list[SilenceInterval],
    audio_median_dbfs: Optional[float] = None,
    audio_p90_dbfs: Optional[float] = None,
) -> EditingStats:
    primary = [s for s in shots if s.kind in ("shot", "interval")]
    transition_checks = sum(1 for s in shots if s.kind == "transition_check")
    durations = [s.duration for s in primary if s.duration > 0]

    total_silence = round(sum(s.duration for s in silences), 2)
    silence_ratio = round((total_silence / duration_sec) * 100.0, 1) if duration_sec > 0 else 0.0

    if not durations:
        return EditingStats(
            total_shots=0,
            asl=0.0,
            msl=0.0,
            min_shot=0.0,
            max_shot=0.0,
            cuts_per_minute=0.0,
            silence_count=len(silences),
            total_silence_sec=total_silence,
            silence_ratio_pct=silence_ratio,
            transition_check_count=transition_checks,
            audio_median_dbfs=audio_median_dbfs,
            audio_p90_dbfs=audio_p90_dbfs,
        )

    asl = round(sum(durations) / len(durations), 2)
    msl = round(statistics.median(durations), 2)
    cuts_per_min = round((len(durations) / (duration_sec / 60.0)), 2) if duration_sec > 0 else 0.0

    return EditingStats(
        total_shots=len(durations),
        asl=asl,
        msl=msl,
        min_shot=round(min(durations), 2),
        max_shot=round(max(durations), 2),
        cuts_per_minute=cuts_per_min,
        silence_count=len(silences),
        total_silence_sec=total_silence,
        silence_ratio_pct=silence_ratio,
        transition_check_count=transition_checks,
        audio_median_dbfs=audio_median_dbfs,
        audio_p90_dbfs=audio_p90_dbfs,
    )
