#!/bin/bash
# One launchd job on the Mac. Installed by install.sh; every step is an ordinary `autograph` command.
#   apple     pull, Apple Notes, Apple Reminders, then commit and push (the git sync runs the vault filter first)
set -u
AG="$(cd "$(dirname "$0")/../.." && pwd)/bin/autograph"
case "${1:-}" in
  apple)
    "$AG" sync git                       # pull what the server wrote before touching Notes or Reminders
    "$AG" run apple-notes || echo "$(date) apple-notes failed"
    "$AG" run apple-reminders || echo "$(date) apple-reminders failed"
    "$AG" sync git ;;
  *) echo "usage: agent.sh apple"; exit 2 ;;
esac
