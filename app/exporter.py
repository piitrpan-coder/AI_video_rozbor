"""Export vybraných fragmentů pro AI: storyboard mřížky, HD klíčové snímky, Markdown a JSON."""

from __future__ import annotations

import csv
import json
import math
import shutil
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from app.media import compute_shots_audio_levels, extract_frame_at, measure_audio_profile
from app.models import ExportRequest, ProjectData, ShotItem, SilenceInterval


def format_tc(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def create_storyboard_grids(
    project: ProjectData,
    selected_shots: list[ShotItem],
    out_dir: Path,
    cols: int = 3,
    rows: int = 3,
    high_quality: bool = True,
) -> tuple[list[str], dict[str, str]]:
    if not selected_shots:
        return [], {}

    project_dir = Path(project.storage_dir)
    per_sheet = cols * rows
    sheet_count = math.ceil(len(selected_shots) / per_sheet)

    if high_quality:
        cell_w, cell_h, header_h, font_size, jpeg_q = 720, 405, 34, 18, 89
    else:
        cell_w, cell_h, header_h, font_size, jpeg_q = 540, 304, 28, 15, 86
    pad = 12
    bg_color = (18, 18, 20)
    cell_bg = (28, 28, 32)
    text_color = (232, 232, 236)
    accent_color = (234, 179, 8)
    font = _load_font(font_size)

    created_files: list[str] = []
    position_map: dict[str, str] = {}

    for sheet_idx in range(sheet_count):
        chunk = selected_shots[sheet_idx * per_sheet : (sheet_idx + 1) * per_sheet]
        actual_rows = math.ceil(len(chunk) / cols)
        sheet_w = pad + cols * (cell_w + pad)
        sheet_h = pad + actual_rows * (cell_h + header_h + pad)

        canvas = Image.new("RGB", (sheet_w, sheet_h), color=bg_color)
        draw = ImageDraw.Draw(canvas)
        rel_name = f"storyboard_{sheet_idx + 1:02d}.jpg"

        for local_i, shot in enumerate(chunk):
            r = local_i // cols
            c = local_i % cols
            x0 = pad + c * (cell_w + pad)
            y0 = pad + r * (cell_h + header_h + pad)
            position_map[shot.id] = f"{rel_name} [{r + 1},{c + 1}]"

            # Hlavička buňky s časovým kódem a délkou záběru
            draw.rectangle([x0, y0, x0 + cell_w, y0 + header_h], fill=cell_bg)
            star = "★ " if shot.keyframe else ""
            kind_badge = (
                " [D]"
                if shot.kind == "dense"
                else (
                    " [L]"
                    if shot.kind == "long_take_sub"
                    else (" [T?]" if shot.kind == "transition_check" else "")
                )
            )
            label = f"{star}#{shot.index:03d} | {format_tc(shot.timestamp)} | {shot.duration:.1f}s{kind_badge}"
            draw.text(
                (x0 + 8, y0 + 6),
                label,
                fill=accent_color if shot.keyframe else text_color,
                font=font,
            )

            frame_path = project_dir / shot.frame_file
            img_y0 = y0 + header_h
            draw.rectangle([x0, img_y0, x0 + cell_w, img_y0 + cell_h], fill=(10, 10, 12))
            if frame_path.exists():
                with Image.open(frame_path) as im:
                    im_rgb = im.convert("RGB")
                    im_rgb.thumbnail((cell_w, cell_h), Image.Resampling.LANCZOS)
                    offset_x = x0 + (cell_w - im_rgb.width) // 2
                    offset_y = img_y0 + (cell_h - im_rgb.height) // 2
                    canvas.paste(im_rgb, (offset_x, offset_y))

        canvas.save(out_dir / rel_name, format="JPEG", quality=jpeg_q, optimize=False)
        created_files.append(rel_name)

    return created_files, position_map


def _parse_noise_db(value: str) -> float:
    cleaned = value.strip().lower().replace("dbfs", "").replace("db", "").strip()
    try:
        return float(cleaned)
    except ValueError:
        return -35.0


def _shot_sound_state(
    shot: ShotItem,
    silences: list[SilenceInterval],
    noise_threshold_db: float,
) -> str:
    if shot.transcript_text.strip():
        return "řeč"
    for sil in silences:
        overlap = min(shot.end, sil.end) - max(shot.start, sil.start)
        if overlap >= min(0.5, shot.duration * 0.5):
            return "ticho"
    if shot.audio_dbfs is not None:
        return "ticho" if shot.audio_dbfs <= noise_threshold_db else "zvuk"
    return ""


def _prompt_template(focus: str) -> str:
    common = (
        "Na začátku odpovědi uveď, které strany/storyboardy a jaká časová rozmezí jsi skutečně "
        "vizuálně přečetl a které části chybí nebo jsi je přeskočil.\n\n"
        "Pracuj výhradně s přiloženými fragmenty (storyboardy, klíčové snímky, časová osa, "
        "střihové statistiky, přepis/titulky a poznámky). Nevymýšlej děj ani vizuální prvky, "
        "které z podkladů nevyplývají; kde něco chybí (např. pohyb kamery nebo zvuk mimo přepis), "
        "označ to jako hypotézu k ověření ve filmu.\n\n"
    )
    if focus == "stylistic":
        return (
            common
            + "Připrav podklady pro **stylistickou analýzu**:\n"
            "1. Střihový rytmus a kompozice celku (využij ASL/MSL a změny tempa mezi pasážemi).\n"
            "2. Vizuální styl a mizanscéna (světlo, barevná paleta, rámování, opakující se vizuální motivy).\n"
            "3. Doporučení, které konkrétní časové úseky si zaslouží detailní zhlédnutí ve filmu."
        )
    if focus == "narrative":
        return (
            common
            + "Připrav podklady pro **obsahovou a narativní analýzu**:\n"
            "1. Struktura a členění na sekvence / obrazy s časovými kódy.\n"
            "2. Hlavní témata, motivy, postavy a napětí mezi obrazem a slovem.\n"
            "3. Otevřená místa a nejasnosti, které je potřeba dohledat přímo ve filmu."
        )
    if focus == "sound":
        return (
            common
            + "Připrav podklady pro **analýzu zvuku a slova**:\n"
            "1. Rozložení řeči vs. pasáží ticha (využij mapu ticha a přepis).\n"
            "2. Funkce dialogů / voice-overu ve vztahu k vybraným obrazům.\n"
            "3. Místa, kde bude potřeba doposlouchat hudbu a ruchy přímo v originální stopě."
        )
    return (
        common
        + "Připrav strukturované podklady pro **obsahovou a stylistickou analýzu krátkého filmu**:\n"
        "1. **Stručná synopse a členění na sekvence** (s časovými kódy).\n"
        "2. **Obsahová rovina:** témata, motivy, proměna situace, vztah slova a obrazu.\n"
        "3. **Stylistická rovina:** střihové tempo (využij ASL/MSL), rámování, práce se světlem a prostorem, práce s tichem.\n"
        "4. **Klíčové pasáže k dalšímu rozboru:** navrhni 3–5 konkrétních časových úseků pro podrobnější analýzu."
    )


def export_project_bundle(project: ProjectData, req: ExportRequest) -> dict:
    project_dir = Path(project.storage_dir)
    selected = [s for s in project.shots if s.included]
    if not selected:
        raise ValueError("Není vybrán žádný záběr k exportu.")

    timestamp_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    if req.custom_export_dir:
        out_dir = Path(req.custom_export_dir).expanduser().resolve() / f"{project.id}_export_{timestamp_tag}"
    else:
        out_dir = project_dir / "exports" / f"export_{timestamp_tag}"
    out_dir.mkdir(parents=True, exist_ok=True)

    # Pokud ještě starší projekt nemá spočítanou hlasitost záběrů nebo profil stopy, dopočítáme jedním průchodem
    audio_median_dbfs = project.stats.audio_median_dbfs if project.stats else None
    audio_p90_dbfs = project.stats.audio_p90_dbfs if project.stats else None
    exported_audio_path: str | None = None
    if project.audio_file:
        audio_path = project_dir / project.audio_file
        if audio_path.exists():
            if any(sh.audio_dbfs is None for sh in selected):
                compute_shots_audio_levels(audio_path, selected)
            if audio_median_dbfs is None or audio_p90_dbfs is None:
                audio_median_dbfs, audio_p90_dbfs = measure_audio_profile(audio_path)
            if req.export_audio:
                audio_dest = out_dir / audio_path.name
                shutil.copy2(audio_path, audio_dest)
                exported_audio_path = str(audio_dest)

    storyboard_files: list[str] = []
    position_map: dict[str, str] = {}
    storyboard_pdf_path: str | None = None
    if req.include_storyboards:
        storyboard_files, position_map = create_storyboard_grids(
            project=project,
            selected_shots=selected,
            out_dir=out_dir,
            cols=req.storyboard_cols,
            rows=req.storyboard_rows,
            high_quality=req.storyboard_hq,
        )
        if req.export_storyboard_pdf and storyboard_files:
            pdf_file = out_dir / "storyboard.pdf"
            pil_pages: list[Image.Image] = []
            try:
                for sf in storyboard_files:
                    with Image.open(out_dir / sf) as im:
                        pil_pages.append(im.convert("RGB"))
                if pil_pages:
                    pil_pages[0].save(
                        pdf_file,
                        format="PDF",
                        save_all=True,
                        append_images=pil_pages[1:],
                        resolution=150.0,
                    )
                    storyboard_pdf_path = str(pdf_file)
            finally:
                for page in pil_pages:
                    page.close()

    keyframe_files: dict[str, str] = {}
    keyframes = [s for s in selected if s.keyframe]
    if req.export_keyframes_hd and keyframes:
        kf_dir = out_dir / "klicove_snimky"
        kf_dir.mkdir(exist_ok=True)
        video_path = Path(project.video.path)
        for shot in keyframes:
            fname = f"klic_{shot.index:03d}_{format_tc(shot.timestamp).replace(':', '-')}.jpg"
            dest = kf_dir / fname
            if video_path.exists():
                extract_frame_at(
                    video_path=video_path,
                    timestamp=shot.timestamp,
                    output_path=dest,
                    width=req.keyframe_width,
                    jpeg_quality=90,
                )
            else:
                src = project_dir / shot.frame_file
                if src.exists():
                    shutil.copy2(src, dest)
            keyframe_files[shot.id] = f"klicove_snimky/{fname}"

    md_lines: list[str] = [
        f"# Podklady pro AI analýzu filmu: {project.name}",
        "",
        "## Technická a střihová metadata",
        f"- **Zdrojový soubor:** `{project.video.filename}`",
        f"- **Délka:** {format_tc(project.video.duration_sec)} ({project.video.duration_sec:.1f} s)",
        f"- **Obraz:** {project.video.width}×{project.video.height}, poměr stran {project.video.aspect_ratio}, {project.video.fps} fps",
        f"- **Vybrané fragmenty k analýze:** {len(selected)} z {len(project.shots)} extrahovaných snímků ({len(keyframes)} klíčových)",
    ]

    s = project.settings
    noise_threshold_db = _parse_noise_db(s.silence_noise_db)
    loudness_note = ""
    if audio_median_dbfs is not None and audio_p90_dbfs is not None:
        loudness_note = f"; celková hladina stopy: medián {audio_median_dbfs:.1f} dBFS, p90 {audio_p90_dbfs:.1f} dBFS"

    if project.stats:
        st = project.stats
        tc_note = (
            f" (navíc {st.transition_check_count} krátkých předělů `transition_check` < {s.min_shot_sec:.1f} s vyloučených z ASL/MSL)"
            if st.transition_check_count > 0
            else ""
        )
        md_lines.extend(
            [
                f"- **Detekované záběry:** {st.total_shots}{tc_note} | **ASL (průměrná délka záběru):** {st.asl:.2f} s | **MSL (medián):** {st.msl:.2f} s",
                f"- **Nejkratší / nejdelší záběr:** {st.min_shot:.2f} s / {st.max_shot:.2f} s | **Tempo:** {st.cuts_per_minute:.1f} střihů/min",
                f"- **Delší pasáže ticha:** {st.silence_count} úseků (celkem {st.total_silence_sec:.1f} s, tj. {st.silence_ratio_pct:.1f} % stopáže; práh {s.silence_noise_db}, min. {s.silence_min_duration_sec:.1f} s{loudness_note})",
            ]
        )

    silence_warning = False
    if project.stats and project.stats.silence_ratio_pct > 30.0:
        silence_warning = True
    if audio_median_dbfs is not None and audio_median_dbfs <= -38.0:
        silence_warning = True

    if project.general_notes.strip():
        md_lines.extend(["", "## Obecné poznámky k filmu", project.general_notes.strip()])

    # Explicitní mapa ticha (užitečné pro rozbor zvukové dramaturgie)
    if project.silence_intervals:
        md_lines.extend(
            [
                "",
                f"## Mapa delších pasáží ticha (práh {s.silence_noise_db}, min. {s.silence_min_duration_sec:.1f} s)",
            ]
        )
        if silence_warning:
            md_lines.append(
                f"> **Pozor:** Zvuková stopa je celkově tiše smíchaná nebo podíl ticha přesahuje 30 % ({loudness_note.lstrip('; ')}). Údaje o tichu jsou pouze orientační a nelze je bez poslechu vykládat jako dramaturgické ticho."
            )
        for sil in project.silence_intervals:
            md_lines.append(f"- `{format_tc(sil.start)}–{format_tc(sil.end)}` ({sil.duration:.1f} s)")

    # Explicitní metodické limity podkladů pro AI (např. NotebookLM)
    if s.mode == "scenes":
        sampling_desc = (
            f"detekce střihů (práh {s.scene_threshold:.2f}, min. délka záběru {s.min_shot_sec:.1f} s; "
            f"kratší úseky jsou označené jako `transition_check`) + u záběrů nad "
            f"{s.long_take_threshold_sec:.0f} s mezisnímky každých {s.long_take_step_sec:.0f} s"
        )
    else:
        sampling_desc = f"pevný interval po {s.interval_sec:.0f} s"
    md_lines.extend(
        [
            "",
            "## Metodické limity podkladů",
            f"- **Vzorkování obrazu:** {sampling_desc}. Ze statických snímků nelze s jistotou určit plynulost pohybu kamery, rychlost přechodů ani animaci mezi snímky — tyto prvky je nutné uvádět jako hypotézy k ověření ve filmu.",
            f"- **Zvuková složka:** pasáže ticha jsou měřeny prahem {s.silence_noise_db} a minimální délkou {s.silence_min_duration_sec:.1f} s (tišší ambient nebo hudba pod prahem se mohou chovat jako ticho). Bez poslechu audio stopy nejsou k dispozici údaje o hudbě, ruchové stopě ani intonaci hlasů.",
            "- **Jazyk a titulky projekční kopie:** jazyk mluveného slova a titulky v tomto náhledovém souboru nemusí odpovídat finální projekční kopii — u plánování projekce je nutné je ověřit u distribuce.",
        ]
    )
    if exported_audio_path:
        md_lines.append(
            f"- **Přiložená zvuková stopa:** `{Path(exported_audio_path).name}` (16 kHz mono MP3 — lze nahrát přímo do NotebookLM jako audio zdroj)."
        )

    if req.include_full_transcript:
        if project.transcript:
            md_lines.extend(["", "## Kompletní časovaný přepis / titulky (chronologicky)"])
            for seg in project.transcript:
                speaker = f" [{seg.speaker}]" if seg.speaker else ""
                md_lines.append(
                    f"- `{format_tc(seg.start)}–{format_tc(seg.end)}`{speaker}: {seg.text}"
                )
        else:
            md_lines.extend(
                [
                    "",
                    "## Kompletní časovaný přepis / titulky",
                    "- *Přepis ani titulky nebyly k tomuto exportu přiloženy.*",
                ]
            )

    sheet_coverage: list[dict] = []
    if storyboard_files:
        per_sheet = req.storyboard_cols * req.storyboard_rows
        md_lines.extend(["", "## Přiložené storyboardy a pokrytí časové osy"])
        if storyboard_pdf_path:
            md_lines.append(
                f"- **`storyboard.pdf`** ({len(storyboard_files)} stran v jednom PDF — doporučený zdroj pro NotebookLM)"
            )
        for idx, sf in enumerate(storyboard_files, start=1):
            chunk = selected[(idx - 1) * per_sheet : idx * per_sheet]
            if not chunk:
                continue
            range_tc = f"{format_tc(chunk[0].start)}–{format_tc(chunk[-1].end)}"
            shots_range = f"#{chunk[0].index:03d}–#{chunk[-1].index:03d}"
            sheet_coverage.append(
                {
                    "page": idx,
                    "file": sf,
                    "time_range": range_tc,
                    "shots_range": shots_range,
                }
            )
            md_lines.append(f"- Str. {idx} (`{sf}`): `{range_tc}` | záběry `{shots_range}`")

    if keyframe_files:
        md_lines.extend(["", "## Klíčové snímky ve vyšším rozlišení"])
        for shot in keyframes:
            kf_rel = keyframe_files.get(shot.id)
            if kf_rel:
                md_lines.append(f"- `#{shot.index:03d}` ({format_tc(shot.timestamp)}) → `{kf_rel}`")

    md_lines.extend(["", "## Časová osa vybraných záběrů", ""])
    for shot in selected:
        star = " ★" if shot.keyframe else ""
        kind_cz = {
            "shot": "záběr",
            "transition_check": "nejistý přechod / krátký střih",
            "long_take_sub": "mezisnímek dlouhého záběru",
            "interval": "interval",
            "dense": "dohuštěný detail",
        }.get(shot.kind, shot.kind)
        md_lines.append(
            f"### #{shot.index:03d}{star} — `{format_tc(shot.timestamp)}` (úsek {format_tc(shot.start)}–{format_tc(shot.end)}, {shot.duration:.1f} s, {kind_cz})"
        )
        if shot.id in position_map:
            md_lines.append(f"- **Storyboard:** `{position_map[shot.id]}`")
        if shot.id in keyframe_files:
            md_lines.append(f"- **Klíčový snímek:** `{keyframe_files[shot.id]}`")
        if shot.tags:
            md_lines.append(f"- **Štítky:** {', '.join(shot.tags)}")
        if shot.transcript_text.strip():
            md_lines.append(f"- **Řeč / titulky:** „{shot.transcript_text.strip()}“")
        if shot.note.strip():
            md_lines.append(f"- **Poznámka:** {shot.note.strip()}")
        md_lines.append("")

    if req.include_prompt_template:
        md_lines.extend(
            [
                "---",
                "",
                "## Návrh zadání pro AI",
                "",
                _prompt_template(req.analysis_focus),
                "",
            ]
        )

    md_path = out_dir / "podklady_pro_ai.md"
    md_path.write_text("\n".join(md_lines), encoding="utf-8")

    timeline_payload = {
        "project_name": project.name,
        "video": project.video.model_dump(),
        "stats": project.stats.model_dump() if project.stats else None,
        "silence_settings": {
            "noise_db": s.silence_noise_db,
            "min_duration_sec": s.silence_min_duration_sec,
        },
        "silence_intervals": [sil.model_dump() for sil in project.silence_intervals],
        "general_notes": project.general_notes,
        "storyboards": storyboard_files,
        "sheet_coverage": sheet_coverage,
        "storyboard_positions": position_map,
        "audio_file": Path(exported_audio_path).name if exported_audio_path else None,
        "keyframe_files": keyframe_files,
        "shots": [sh.model_dump() for sh in selected],
    }
    json_path = out_dir / "timeline.json"
    json_path.write_text(json.dumps(timeline_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    csv_path_str: str | None = None
    if req.export_timeline_csv:
        csv_path = out_dir / "timeline.csv"
        with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(
                [
                    "poradi",
                    "cas_tc",
                    "start_tc",
                    "end_tc",
                    "delka_s",
                    "typ",
                    "klicovy_snimek",
                    "storyboard_pozice",
                    "hlasitost_dbfs",
                    "zvuk_stav",
                    "stitky",
                    "rec_titulky",
                    "poznamka",
                ]
            )
            for shot in selected:
                sound_state = _shot_sound_state(shot, project.silence_intervals, noise_threshold_db)
                dbfs_str = f"{shot.audio_dbfs:.1f}" if shot.audio_dbfs is not None else ""
                writer.writerow(
                    [
                        shot.index,
                        format_tc(shot.timestamp),
                        format_tc(shot.start),
                        format_tc(shot.end),
                        f"{shot.duration:.2f}",
                        shot.kind,
                        "ano" if shot.keyframe else "ne",
                        position_map.get(shot.id, ""),
                        dbfs_str,
                        sound_state,
                        ", ".join(shot.tags),
                        shot.transcript_text.strip(),
                        shot.note.strip(),
                    ]
                )
        csv_path_str = str(csv_path)

    return {
        "export_dir": str(out_dir),
        "markdown_file": str(md_path),
        "csv_file": csv_path_str,
        "json_file": str(json_path),
        "storyboards": storyboard_files,
        "storyboard_pdf": storyboard_pdf_path,
        "audio_file": exported_audio_path,
        "keyframes_count": len(keyframe_files),
        "selected_shots_count": len(selected),
    }
