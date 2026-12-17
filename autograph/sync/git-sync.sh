#!/usr/bin/env bash
# Two-way git sync for the data folder (AUTOGRAPH_DIR), the same on the server and the Mac. Run it as `autograph sync git`.
# Order: vault filter (fail-closed: nothing is committed if it fails) -> commit -> pull --rebase -> push. Never force-pushes;
# on a conflict it aborts the rebase and leaves the folder for you to resolve.
set -u
[ -z "${AUTOGRAPH_DIR:-}" ] && [ -f "$HOME/.config/autograph/env" ] && AUTOGRAPH_DIR="$(sed -n 's/^AUTOGRAPH_DIR=//p' "$HOME/.config/autograph/env" | tr -d '"'"'" | head -1)"
DATA="${AUTOGRAPH_DIR:-$HOME/autograph}"; DATA="${DATA/#\~/$HOME}"
cd "$DATA" || exit 1
STATE="${AUTOGRAPH_STATE:-$HOME/.local/state/autograph}"; mkdir -p "$STATE"
LOCK="$STATE/git-sync.lock"
if command -v flock >/dev/null 2>&1; then exec 9>"$LOCK"; flock -n 9 || exit 0
else mkdir "$LOCK.d" 2>/dev/null || exit 0; trap 'rmdir "$LOCK.d"' EXIT; fi       # macOS has no flock
log(){ echo "$(date '+%Y-%m-%dT%H:%M:%S') $*"; }
autograph(){
  if [ -n "${AUTOGRAPH_PYTHON:-}" ]; then "$AUTOGRAPH_PYTHON" -I -c "$AUTOGRAPH_BOOT" "$AUTOGRAPH_CODE" "$@"; else command autograph "$@"; fi
}
if ! autograph vault scrub --apply --changed >"$STATE/git-sync-vault.out" 2>&1; then log "VAULT FILTER ERROR - not committing"; cat "$STATE/git-sync-vault.out"; exit 5; fi
git add -A
git diff --cached --quiet || git commit -qm "autograph: sync $(hostname -s) $(date '+%Y-%m-%dT%H:%M:%S')"
if ! git pull -q --rebase --autostash origin main; then
  git rebase --abort 2>/dev/null; log "CONFLICT - left for manual resolve"; exit 3
fi
git push -q origin main || { log "push failed"; exit 4; }
