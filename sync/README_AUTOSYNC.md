# Nezávislá automatická synchronizace (`AI_video_rozbor`)

Skript `ai_video_rozbor_autosync.sh` synchronizuje pouze repozitář `AI_video_rozbor` s GitHubem každých **15 minut** a po přihlášení. Není provázaný s `Analyza_videa` ani s `vyzkum`.

## Bezpečnostní pojistky
- Vyžaduje aktivní `.githooks/pre-commit` (zákaz médií, `data/`, `.env` a souborů > 2 MB).
- Automaticky ukládá jen úpravy již sledovaných souborů (`git add -u`).
- Nové neznámé soubory nikdy neposílá naslepo – jen na ně upozorní notifikací.
- Při konfliktu mezi počítači zruší `git rebase --abort`, nic nepřepíše a zobrazí upozornění.
- Vlastní log: `~/.local/state/ai-video-rozbor-autosync.log`.

## 1. Napojení na GitHub (jednorázově)
Vytvoř na GitHubu **soukromý** repozitář `piitrpan-coder/AI_video_rozbor` (prázdný, bez README a .gitignore), pak spusť:

```bash
git -C ~/Developer/AI_video_rozbor remote add origin https://github.com/piitrpan-coder/AI_video_rozbor.git
git -C ~/Developer/AI_video_rozbor push -u origin main
```

## 2. Zapnutí na Linuxu (`systemd --user`)
```bash
mkdir -p ~/.config/systemd/user
cp ~/Developer/AI_video_rozbor/sync/ai-video-rozbor-autosync.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now ai-video-rozbor-autosync.timer
```

Vypnutí:
```bash
systemctl --user disable --now ai-video-rozbor-autosync.timer
```

## 3. Zapnutí na macOS (`launchd`)
```bash
git clone https://github.com/piitrpan-coder/AI_video_rozbor.git ~/Developer/AI_video_rozbor
git -C ~/Developer/AI_video_rozbor config core.hooksPath .githooks
cp ~/Developer/AI_video_rozbor/sync/cz.aivideorozbor.autosync.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/cz.aivideorozbor.autosync.plist
```

Vypnutí:
```bash
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/cz.aivideorozbor.autosync.plist
```
