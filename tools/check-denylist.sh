#!/usr/bin/env bash
# Refuse to push if any tracked file, or any commit message, holds a word from your private denylist:
# your name, handles, hostnames, email addresses, home paths. The list lives outside the repo, one term per line:
#   ~/.config/autograph/denylist        (# starts a comment; matching ignores case)
# Use as a git pre-push hook:   ln -s ../../tools/check-denylist.sh .git/hooks/pre-push
# Or run it by hand before publishing:   tools/check-denylist.sh
set -euo pipefail
LIST="${AUTOGRAPH_DENYLIST:-${AUTOGRAPH_CONFIG:-$HOME/.config/autograph}/denylist}"
[ -f "$LIST" ] || { echo "denylist: no list at $LIST, nothing checked" >&2; exit 0; }
cd "$(git rev-parse --show-toplevel)"
PAT="$(mktemp)"; trap 'rm -f "$PAT"' EXIT
grep -v '^[[:space:]]*#' "$LIST" | sed '/^[[:space:]]*$/d' > "$PAT"
[ -s "$PAT" ] || exit 0
hits=0
if git ls-files -z | xargs -0 grep -I -n -i -F -f "$PAT" -- 2>/dev/null; then hits=1; fi
if git log --format='%an %ae %s %b' | grep -i -F -f "$PAT" >/dev/null; then echo "denylist: a commit message or author matches"; hits=1; fi
if [ "$hits" = 1 ]; then echo "denylist: matches found above; push refused" >&2; exit 1; fi
echo "denylist: clean"
