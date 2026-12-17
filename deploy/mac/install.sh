#!/bin/bash
# Install the Mac's launchd agents. Run once from your checkout of the public repo:
#   AUTOGRAPH_DIR=~/autograph AUTOGRAPH_PI_HOST=you@server deploy/mac/install.sh [apple] [messages]
# With no arguments it installs both.
#   apple      Apple Notes + Reminders, with git sync before and after (every 30 minutes and at login)
#   messages   copies Messages to the server for indexing (every 15 minutes). Launchd starts the Python itself,
#              so Full Disk Access granted to that Python is enough. PYTHON picks it (default: Command Line Tools python3).
set -euo pipefail
CODE="$(cd "$(dirname "$0")/../.." && pwd)"
DATA="${AUTOGRAPH_DIR:?set AUTOGRAPH_DIR to your data repo checkout}"
PY="${PYTHON:-$(xcrun -f python3 2>/dev/null || command -v python3)}"
PREFIX="${AUTOGRAPH_LAUNCHD_PREFIX:-com.autograph}"
BOOT='import sys; sys.path.insert(0, sys.argv.pop(1)); from autograph.cli import main; sys.exit(main(sys.argv[1:]))'
xml(){ printf '%s' "$1" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g'; }
args(){ local out=""; for a in "$@"; do out="$out<string>$(xml "$a")</string>"; done; printf '%s' "$out"; }
install_one(){   # name interval args...
  local name="$1" interval="$2"; shift 2
  local label="$PREFIX.$name" plist="$HOME/Library/LaunchAgents/$PREFIX.$name.plist" a
  a="$(args "$@")"
  AG_ARGS="$a" AG_LABEL="$label" AG_NAME="autograph-$name" AG_INTERVAL="$interval" AG_HOME="$HOME" AG_DATA="$DATA" AG_PY="$PY" \
  AG_HOST="${AUTOGRAPH_PI_HOST:-}" AG_PIDIR="${AUTOGRAPH_PI_DIR:-autograph}" AG_PICMD="${AUTOGRAPH_PI_CMD:-autograph}" \
  "$PY" -I -c 'import os,sys; t=open(sys.argv[1]).read()
for k in "ARGS LABEL NAME INTERVAL HOME DATA PY HOST PIDIR PICMD".split(): t=t.replace("__%s__"%k, os.environ["AG_"+k])
sys.stdout.write(t)' "$CODE/deploy/mac/launchd.plist.template" > "$plist"
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$plist"; launchctl enable "gui/$(id -u)/$label"
  echo "installed $plist (log: ~/Library/Logs/autograph-$name.log)"
}
JOBS=("$@"); [ ${#JOBS[@]} -eq 0 ] && JOBS=(apple messages)
for j in "${JOBS[@]}"; do
  case "$j" in
    apple)    install_one apple 1800 /bin/bash "$CODE/deploy/mac/agent.sh" apple ;;
    messages) : "${AUTOGRAPH_PI_HOST:?set AUTOGRAPH_PI_HOST to the server ssh destination}"
              install_one messages 900 "$PY" -I -c "$BOOT" "$CODE" run apple-messages
              echo "grant Full Disk Access to: $PY" ;;
    *) echo "unknown job: $j (apple, messages)"; exit 2 ;;
  esac
done
