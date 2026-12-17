# Mac setup (Apple Notes, Reminders, Messages, Keychain)

Apple data can only be read on a Mac, so the Apple connectors have `platform = "macos"` and their jobs name the Mac as
their `host`. The Mac runs the same scheduler as every other machine, straight from a checkout with the system Python
3.9 and `osascript`: nothing to install.

1. **Get the code.** `git clone https://github.com/nategk/autograph ~/autograph-code`. Every command below is
   `~/autograph-code/bin/autograph`, the same command the server has.
2. **Clone your data repo** somewhere on the Mac, and set `AUTOGRAPH_DIR` to it in `~/.config/autograph/env`. Set
   `AUTOGRAPH_HOST` if this Mac should be called something other than `mac` in `jobs.toml`.
3. **First run by hand.** `bin/autograph run apple-notes --dry-run`, then `bin/autograph run apple-reminders --dry-run`.
   macOS asks for permission to control Notes, and later Reminders: allow it. The first full run reads every note in
   batches; run it in Terminal and watch the time.
4. **Install the scheduler.** `deploy/macos/install.sh` adds one launchd agent that runs `autograph jobs tick` every
   minute. It prints the Python it uses.
5. **Enable the Apple jobs.** In `_meta/jobs.toml`, enable `apple` (pulls, runs both connectors, and commits and pushes
   through `autograph sync git`, which runs the vault filter first and commits nothing if it fails). Check with
   `bin/autograph jobs list` on the Mac: Apple jobs show as due here, server jobs as "runs on server".
6. **Messages.** Give the Python that `install.sh` printed Full Disk Access and run
   `bin/autograph run apple-messages export --stage-only` once by hand. Then name `server-inbox` in `locations.toml`
   (for example `ssh:you@server.example:.local/share/autograph/inbox`, with a key so `ssh` works without a prompt) and
   enable `apple-messages-export` here and `apple-messages-ingest` on the server. Messages never enter git or the
   mirror: the ingest job refuses to run unless `data/messages/` is git-ignored, and the index stays on the machine
   that ingests them.
7. **Keychain bridge.** `bin/autograph sync keychain --remote @server --dry-run`, then without `--dry-run`. It unlocks
   your login keychain, saves values the vault filter queued (on this Mac and on each `--remote`) that are not already
   there, and reports back.

Logs are in `~/Library/Logs/autograph-scheduler.log` and `~/.local/state/autograph/jobs/logs/`. Rules: never write to
Apple Notes; Reminders writes only come from `tasks/to-apple.md`; never print secret values.
