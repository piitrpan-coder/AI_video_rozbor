# AI Video Rozbor — Lokální filmová střižna pro AI

Lokální webový nástroj pro první zpracování krátkých a artových filmů před jejich předáním umělé inteligenci k obsahové a stylistické analýze.

## Hlavní vlastnosti
- **100% lokální běh (`127.0.0.1`):** zdrojový film se nekopíruje a nic se nikam neposílá bez tvého kroku.
- **Filmová extrakce záběrů:** detekce střihů (`ffmpeg`), automatické mezisnímky u dlouhých záběrů (*long takes*), výpočet střihového tempa (**ASL / MSL**, střihy za minutu) a mapa delších pasáží ticha.
- **Dohuštění klíčových úseků:** možnost jedním klikem vygenerovat hustší sled snímků (např. po 1–2 s) jen v vybrané krátké pasáži.
- **Zvuk a text:** extrakce lehké mono audio stopy (16 kHz), okamžitý import titulků `.srt` / `.vtt`, volitelný přepis přes externí Whisper API (např. e-INFRA.CZ) nebo offline přes volitelný `faster-whisper`.
- **Kurátorský výběr před předáním AI:** vyřazení citlivých snímků, označení klíčových snímků (`★`), vlastní poznámky, štítky a ruční úprava/pseudonymizace přepisu.
- **AI-ready export:** vygeneruje složku s `podklady_pro_ai.md` (včetně šablony promptu), storyboard mřížkami s vypálenými časovými kódy, HD klíčovými snímky a `timeline.json`.

## Spuštění

```bash
./run.sh
```

Poté otevři v prohlížeči `http://127.0.0.1:8765`.

## Volitelný lokální přepis (`faster-whisper`)
Základní instalace drží projekt lehký. Pokud chceš offline přepis na svém CPU (omezený na 2 vlákna):

```bash
uv sync --extra local-whisper
```

## Omezení CPU a vlastní složka dat
Výchozí limity lze upravit proměnnými prostředí:
- `FILM_PREP_FFMPEG_THREADS` (výchozí `2`)
- `FILM_PREP_WHISPER_THREADS` (výchozí `2`)
- `FILM_PREP_DATA_DIR` (výchozí `./data`)
- `FILM_PREP_PORT` (výchozí `8765`)
