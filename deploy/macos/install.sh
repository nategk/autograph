#!/bin/bash
# Install the Autograph scheduler on a Mac: one launchd agent that runs `autograph jobs tick` every minute, the same
# scheduler every machine runs. It starts the jobs in _meta/jobs.toml whose host is this Mac's name. Run once from your
# checkout of the public repo:
#   AUTOGRAPH_DIR=~/autograph deploy/macos/install.sh            # this Mac's name in jobs.toml: mac
#   AUTOGRAPH_DIR=~/autograph AUTOGRAPH_HOST=laptop deploy/macos/install.sh
# PYTHON picks the interpreter (default: the Command Line Tools python3). Jobs that read Messages need Full Disk Access
# for that python3; jobs that use Notes or Reminders ask for permission on first run.
set -euo pipefail
CODE="$(cd "$(dirname "$0")/../.." && pwd)"
DATA="${AUTOGRAPH_DIR:?set AUTOGRAPH_DIR to your data repo checkout}"
HOST="${AUTOGRAPH_HOST:-mac}"
PY="${PYTHON:-$(xcrun -f python3 2>/dev/null || command -v python3)}"
PREFIX="${AUTOGRAPH_LAUNCHD_PREFIX:-com.autograph}"
LABEL="$PREFIX.scheduler"; PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
BOOT='import sys; sys.path.insert(0, sys.argv.pop(1)); from autograph.cli import main; sys.exit(main(sys.argv[1:]))'
xml(){ printf '%s' "$1" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g'; }
ARGS=""; for a in "$PY" -I -c "$BOOT" "$CODE" jobs tick; do ARGS="$ARGS<string>$(xml "$a")</string>"; done
AG_ARGS="$ARGS" AG_LABEL="$(xml "$LABEL")" AG_HOME="$(xml "$HOME")" AG_DATA="$(xml "$DATA")" AG_PY="$(xml "$PY")" \
AG_HOST="$(xml "$HOST")" AG_BIN="$(xml "$CODE/bin")" \
  "$PY" -I -c 'import os,sys; t=open(sys.argv[1]).read()
for k in "ARGS LABEL HOME DATA PY HOST BIN".split(): t=t.replace("__%s__"%k, os.environ["AG_"+k])
sys.stdout.write(t)' "$CODE/deploy/macos/launchd.plist.template" > "$PLIST"
for old in apple messages; do                                     # agents from earlier versions, replaced by the scheduler
  launchctl bootout "gui/$(id -u)/$PREFIX.$old" 2>/dev/null && rm -f "$HOME/Library/LaunchAgents/$PREFIX.$old.plist" && echo "removed $PREFIX.$old" || true
done
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"; launchctl enable "gui/$(id -u)/$LABEL"
echo "installed $PLIST: runs the jobs whose host is \"$HOST\" (log: ~/Library/Logs/autograph-scheduler.log)"
echo "check with: AUTOGRAPH_HOST=$HOST $CODE/bin/autograph jobs list"
echo "for Messages, grant Full Disk Access to: $PY"
