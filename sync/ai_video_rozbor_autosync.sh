#!/usr/bin/env bash
# Nezávislá bezpečná automatická synchronizace repozitáře `AI_video_rozbor`.
#
# Zásady bezpečnosti:
# - Není provázaná s žádným jiným projektem (vlastní lock, log i timer).
# - Nikdy nepoužívá slepé `git add -A` ani `--no-verify`.
# - Vyžaduje aktivní `.githooks/pre-commit` (zákaz médií, data/, .env a souborů > 2 MB).
# - Automaticky ukládá jen úpravy již sledovaných souborů (`git add -u`).
# - Na nové nesledované soubory jen upozorní notifikací.
# - Při konfliktu při `git pull --rebase` změnu bezpečně vrátí (`--abort`) a upozorní.

set -uo pipefail

export GIT_TERMINAL_PROMPT=0
export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:$HOME/.local/bin:$PATH"

REPO="${AI_VIDEO_ROZBOR_ROOT:-$HOME/Developer/AI_video_rozbor}"
LOG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/ai-video-rozbor-autosync.log"
LOCK_DIR="/tmp/ai-video-rozbor-autosync-${USER:-petr}.lock"

log() {
  printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG_FILE"
}

notify() {
  local title="$1"
  local body="$2"
  local urgency="${3:-normal}"
  log "NOTIF [$urgency] $title: $body"
  if command -v notify-send >/dev/null 2>&1; then
    notify-send -u "$urgency" "$title" "$body" 2>/dev/null || true
  elif [ "$(uname -s)" = "Darwin" ] && command -v osascript >/dev/null 2>&1; then
    osascript -e "display notification \"${body//\"/\\\"}\" with title \"${title//\"/\\\"}\"" 2>/dev/null || true
  fi
}

notify_once() {
  local key="$1"
  local fingerprint="$2"
  local title="$3"
  local body="$4"
  local urgency="${5:-normal}"
  local stamp="/tmp/ai-video-rozbor-autosync-warn-${key}.stamp"
  if [ -f "$stamp" ] && [ "$(cat "$stamp" 2>/dev/null)" = "$fingerprint" ]; then
    return 0
  fi
  printf '%s' "$fingerprint" > "$stamp"
  notify "$title" "$body" "$urgency"
}

clear_notify() {
  rm -f "/tmp/ai-video-rozbor-autosync-warn-${1}.stamp"
}

if ! mkdir "$LOCK_DIR" 2>/dev/null; then
  exit 0
fi
trap 'rmdir "$LOCK_DIR" 2>/dev/null || true' EXIT

if [ ! -d "$REPO/.git" ]; then
  log "Repozitář $REPO neexistuje nebo není Git repo."
  exit 0
fi

# Přeskočit, pokud právě probíhá ruční rebase nebo merge
if [ -d "$REPO/.git/rebase-merge" ] || [ -d "$REPO/.git/rebase-apply" ] || [ -f "$REPO/.git/MERGE_HEAD" ]; then
  notify_once "inprogress" "inprogress" \
    "Sync AI_video_rozbor pozastaven" \
    "V repozitáři probíhá nedokončený merge/rebase. Dokonči ho ručně." "critical"
  exit 0
fi

branch="$(git -C "$REPO" symbolic-ref --short HEAD 2>/dev/null || echo "")"
if [ "$branch" != "main" ]; then
  log "Větev '$branch' není main, přeskakuji."
  exit 0
fi

# Povinná kontrola bezpečnostního pre-commit hooku
hooks_path="$(git -C "$REPO" config --get core.hooksPath 2>/dev/null || echo "")"
if [ "$hooks_path" != ".githooks" ] || [ ! -x "$REPO/.githooks/pre-commit" ]; then
  notify_once "hooks" "missing-hooks" \
    "Sync AI_video_rozbor zablokován" \
    "Chybí aktivní .githooks/pre-commit. Odesílání je vypnuto." "critical"
  exit 1
fi
clear_notify "hooks"

# Zkontrolovat, jestli je nastavený vzdálený repozitář origin
if ! git -C "$REPO" remote get-url origin >/dev/null 2>&1; then
  log "Remote 'origin' ještě není nastavený, přeskakuji sync s GitHubem."
  exit 0
fi

# 1) Stažení stavu ze serveru (když není síť, tiše skončíme)
if ! git -C "$REPO" fetch --quiet origin main 2>>"$LOG_FILE"; then
  log "Offline nebo nelze kontaktovat origin, zkusím příště."
  exit 0
fi

# 2) Bezpečné přidání změn: jen upravené sledované soubory
git -C "$REPO" add -u

# Upozornit na nové nesledované soubory (nikdy se neodesílají samy)
untracked="$(git -C "$REPO" ls-files --others --exclude-standard)"
if [ -n "$untracked" ]; then
  count="$(printf '%s\n' "$untracked" | wc -l | tr -d ' ')"
  first="$(printf '%s\n' "$untracked" | head -n 1)"
  notify_once "untracked" "$untracked" \
    "Sync AI_video_rozbor: nové soubory neodeslány ($count)" \
    "Např. $first — pro synchronizaci je přidej ručně přes git add." "low"
else
  clear_notify "untracked"
fi

# 3) Commit (vždy přes .githooks/pre-commit, nikdy --no-verify)
if ! git -C "$REPO" diff --cached --quiet; then
  host_short="$(hostname -s 2>/dev/null || hostname)"
  if ! git -C "$REPO" commit -m "auto-sync (${host_short}, $(date '+%Y-%m-%d %H:%M'))" >>"$LOG_FILE" 2>&1; then
    git -C "$REPO" reset --quiet
    notify_once "hook-reject" "$(date '+%Y-%m-%d-%H')" \
      "Sync AI_video_rozbor: commit odmítnut pojistkou" \
      "Pre-commit hook zablokoval některý soubor. Zkontroluj $LOG_FILE." "critical"
    exit 1
  fi
  log "Lokální změny uloženy do commitu."
fi

# 4) Stažení vzdálených změn (při konfliktu bezpečně zrušit rebase)
behind="$(git -C "$REPO" rev-list --count HEAD..origin/main 2>/dev/null || echo 0)"
if [ "$behind" -gt 0 ]; then
  if ! git -C "$REPO" pull --rebase --autostash --quiet origin main >>"$LOG_FILE" 2>&1; then
    git -C "$REPO" rebase --abort >/dev/null 2>&1 || true
    notify_once "conflict" "$(git -C "$REPO" rev-parse HEAD):$(git -C "$REPO" rev-parse origin/main)" \
      "Sync AI_video_rozbor: konflikt mezi počítači" \
      "Rebase byl bezpečně zrušen, nic nebylo ztraceno. Vyřeš ručně." "critical"
    exit 1
  fi
  clear_notify "conflict"
  log "Staženo $behind vzdálených commitů."
fi

# 5) Odeslání na GitHub, pokud jsme napřed
ahead="$(git -C "$REPO" rev-list --count origin/main..HEAD 2>/dev/null || echo 0)"
if [ "$ahead" -gt 0 ]; then
  if ! git -C "$REPO" push --quiet origin main >>"$LOG_FILE" 2>&1; then
    notify_once "push" "$(git -C "$REPO" rev-parse HEAD)" \
      "Sync AI_video_rozbor: odeslání selhalo" \
      "Nepodařilo se odeslat změny na GitHub. Zkontroluj $LOG_FILE." "normal"
    exit 1
  fi
  clear_notify "push"
  log "Odesláno $ahead commitů na GitHub."
fi

clear_notify "inprogress"
exit 0
