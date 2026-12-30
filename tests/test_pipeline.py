"""Unit testy a end-to-end smoke test kompletní pipeline na syntetickém videu."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, main, storage
from app.media import build_shot_plan, compute_editing_stats
from app.models import ExtractionSettings, ShotItem, SilenceInterval
from app.subtitles import align_transcript_to_shots, parse_srt_or_vtt


def test_parse_srt_and_vtt_and_align() -> None:
    srt = """1
00:00:01,000 --> 00:00:03,500
<i>První věta v tichu.</i>

2
00:00:05,200 --> 00:00:07,000
Druhá replika.
"""
    segs = parse_srt_or_vtt(srt)
    assert len(segs) == 2
    assert segs[0].start == 1.0
    assert segs[0].text == "První věta v tichu."
    assert segs[1].text == "Druhá replika."

    vtt = """WEBVTT

00:02.500 --> 00:04.000
{\\an8}Krátká poznámka
"""
    vtt_segs = parse_srt_or_vtt(vtt)
    assert len(vtt_segs) == 1
    assert vtt_segs[0].start == 2.5
    assert vtt_segs[0].text == "Krátká poznámka"

    shots = [
        ShotItem(id="s1", index=1, start=0.0, end=4.0, duration=4.0, timestamp=2.0, frame_file="f1.jpg"),
        ShotItem(id="s2", index=2, start=4.0, end=8.0, duration=4.0, timestamp=6.0, frame_file="f2.jpg"),
    ]
    align_transcript_to_shots(shots, segs)
    assert "První věta" in shots[0].transcript_text
    assert "Druhá replika" in shots[1].transcript_text


def test_build_shot_plan_with_long_take_and_stats() -> None:
    settings = ExtractionSettings(
        mode="scenes",
        min_shot_sec=0.8,
        long_take_threshold_sec=10.0,
        long_take_step_sec=5.0,
    )
    # 2 skutečné záběry: [0, 4] (krátký), [4.5, 20] (dlouhý) + 1 krátký předěl [4.0, 4.5] (0.5 s)
    plan = build_shot_plan(duration_sec=20.0, cuts=[4.0, 4.5], settings=settings)
    primary = [p for p in plan if p["kind"] == "shot"]
    transitions = [p for p in plan if p["kind"] == "transition_check"]
    subs = [p for p in plan if p["kind"] == "long_take_sub"]
    assert len(primary) == 2
    assert len(transitions) == 1
    assert len(subs) >= 2

    shots = [
        ShotItem(
            id=f"s{i}",
            index=i + 1,
            start=p["start"],
            end=p["end"],
            duration=p["duration"],
            timestamp=p["timestamp"],
            frame_file=f"f{i}.jpg",
            kind=p["kind"],
        )
        for i, p in enumerate(plan)
    ]
    stats = compute_editing_stats(
        shots=shots,
        duration_sec=20.0,
        silences=[SilenceInterval(start=2.0, end=6.0, duration=4.0)],
    )
    assert stats.total_shots == 2
    assert stats.transition_check_count == 1
    assert stats.asl == 9.75
    assert stats.msl == 9.75
    assert stats.silence_ratio_pct == 20.0


def _create_synthetic_video(path: Path) -> None:
    """Vygeneruje 6sekundové testovací video se 3 zřetelnými barevnými střihy a zvukem s tichem."""
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=red:s=640x360:d=2:r=24",
        "-f",
        "lavfi",
        "-i",
        "color=c=blue:s=640x360:d=2:r=24",
        "-f",
        "lavfi",
        "-i",
        "color=c=green:s=640x360:d=2:r=24",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=2",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=44100:cl=mono:d=2.2",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=660:duration=1.8",
        "-filter_complex",
        "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v];[3:a][4:a][5:a]concat=n=3:v=0:a=1[a]",
        "-map",
        "[v]",
        "-map",
        "[a]",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-shortest",
        "-y",
        str(path),
    ]
    subprocess.run(cmd, check=True)


def test_end_to_end_api_workflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Izolujeme datovou složku aplikace do tmp_path
    data_dir = tmp_path / "app_data"
    projects_dir = data_dir / "projects"
    index_file = data_dir / "projects_index.json"
    monkeypatch.setattr(config, "DEFAULT_DATA_DIR", data_dir)
    monkeypatch.setattr(config, "PROJECTS_DIR", projects_dir)
    monkeypatch.setattr(config, "INDEX_FILE", index_file)
    monkeypatch.setattr(storage, "PROJECTS_DIR", projects_dir)
    monkeypatch.setattr(storage, "INDEX_FILE", index_file)
    monkeypatch.setattr(main, "DEFAULT_DATA_DIR", data_dir)

    video_path = tmp_path / "kratky_film.mp4"
    _create_synthetic_video(video_path)

    client = TestClient(main.app)

    # 1. Stav systému a index
    assert client.get("/").status_code == 200
    status = client.get("/api/system/status").json()
    assert status["ffmpeg_available"] is True

    # 2. Vytvoření projektu (detekce střihů + audio + ticho)
    create_resp = client.post(
        "/api/projects",
        json={
            "name": "Testovací artový film",
            "video_path": str(video_path),
            "extract_audio": True,
            "settings": {"mode": "scenes", "scene_threshold": 0.25},
        },
    )
    assert create_resp.status_code == 200, create_resp.text
    proj = create_resp.json()
    project_id = proj["id"]
    assert proj["video"]["width"] == 640
    assert proj["audio_file"] == "audio/audio_16k_mono.mp3"
    assert len(proj["shots"]) >= 3
    assert proj["stats"]["total_shots"] >= 3
    assert proj["stats"]["silence_count"] >= 1

    # 3. Úprava záběrů (hvězdička, poznámka, štítky, vyřazení)
    first_shot_id = proj["shots"][0]["id"]
    last_shot_id = proj["shots"][-1]["id"]
    patch_resp = client.patch(
        f"/api/projects/{project_id}/shots/{first_shot_id}",
        json={"keyframe": True, "note": "Silný červený úvod", "tags": ["barva", "úvod"]},
    )
    assert patch_resp.status_code == 200
    client.patch(f"/api/projects/{project_id}/shots/{last_shot_id}", json={"included": False})

    # 4. Dohuštění krátkého úseku
    dense_resp = client.post(
        f"/api/projects/{project_id}/dense",
        json={"start_sec": 1.5, "end_sec": 3.5, "step_sec": 1.0},
    )
    assert dense_resp.status_code == 200
    assert any(s["kind"] == "dense" for s in dense_resp.json()["shots"])

    # 5. Nahrání titulků .srt
    srt_bytes = b"1\n00:00:00,500 --> 00:00:02,000\nTicho pred strihem.\n"
    sub_resp = client.post(
        f"/api/projects/{project_id}/subtitles/upload",
        files={"file": ("film.srt", srt_bytes, "text/plain")},
    )
    assert sub_resp.status_code == 200
    assert sub_resp.json()["transcript_source"] == "srt"

    # 6. Export balíčku pro AI
    exp_resp = client.post(
        f"/api/projects/{project_id}/export",
        json={
            "include_storyboards": True,
            "storyboard_cols": 3,
            "storyboard_rows": 3,
            "export_keyframes_hd": True,
            "include_prompt_template": True,
            "analysis_focus": "full",
        },
    )
    assert exp_resp.status_code == 200, exp_resp.text
    exp = exp_resp.json()
    export_dir = Path(exp["export_dir"])
    assert (export_dir / "podklady_pro_ai.md").exists()
    assert (export_dir / "timeline.csv").exists()
    assert (export_dir / "timeline.json").exists()
    assert (export_dir / "storyboard_01.jpg").exists()
    assert (export_dir / "storyboard.pdf").exists()
    assert (export_dir / "audio_16k_mono.mp3").exists()
    assert exp["storyboard_pdf"] is not None
    assert exp["audio_file"] is not None
    assert exp["keyframes_count"] == 1
    md_text = (export_dir / "podklady_pro_ai.md").read_text(encoding="utf-8")
    assert "storyboard.pdf" in md_text
    assert "pokrytí časové osy" in md_text
    assert "Jazyk a titulky projekční kopie" in md_text
    assert "skutečně vizuálně přečetl" in md_text
    assert "Silný červený úvod" in md_text
    assert "Ticho pred strihem." in md_text
    assert "ASL" in md_text
    assert "Mapa delších pasáží ticha" in md_text
    assert "Metodické limity podkladů" in md_text
    assert "min. délka záběru" in md_text
    assert "Kompletní časovaný přepis" in md_text
    csv_text = (export_dir / "timeline.csv").read_text(encoding="utf-8-sig")
    assert "poradi,cas_tc,start_tc,end_tc,delka_s,typ,klicovy_snimek,storyboard_pozice,hlasitost_dbfs,zvuk_stav" in csv_text
    assert "storyboard_01.jpg [1,1]" in csv_text
    assert "Silný červený úvod" in csv_text

    # 7. Smazání projektu (zdrojové video zůstává zachováno)
    del_resp = client.delete(f"/api/projects/{project_id}?delete_files=true")
    assert del_resp.status_code == 200
    assert video_path.exists()


def test_background_job_progress_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    data_dir = tmp_path / "job_data"
    projects_dir = data_dir / "projects"
    index_file = data_dir / "projects_index.json"
    monkeypatch.setattr(config, "DEFAULT_DATA_DIR", data_dir)
    monkeypatch.setattr(config, "PROJECTS_DIR", projects_dir)
    monkeypatch.setattr(config, "INDEX_FILE", index_file)
    monkeypatch.setattr(storage, "PROJECTS_DIR", projects_dir)
    monkeypatch.setattr(storage, "INDEX_FILE", index_file)
    monkeypatch.setattr(main, "DEFAULT_DATA_DIR", data_dir)

    video_path = tmp_path / "job_film.mp4"
    _create_synthetic_video(video_path)

    client = TestClient(main.app)
    start_resp = client.post(
        "/api/jobs/projects",
        json={
            "name": "Film přes job API",
            "video_path": str(video_path),
            "extract_audio": True,
            "settings": {"mode": "scenes", "scene_threshold": 0.25},
        },
    )
    assert start_resp.status_code == 200
    job_id = start_resp.json()["job_id"]

    job_state = None
    for _ in range(60):
        poll = client.get(f"/api/jobs/{job_id}")
        assert poll.status_code == 200
        job_state = poll.json()
        if job_state["status"] in ("completed", "failed", "cancelled"):
            break
        time.sleep(0.1)

    assert job_state is not None
    assert job_state["status"] == "completed", job_state
    assert job_state["progress_pct"] == 100.0
    assert len(job_state["result"]["shots"]) >= 3

