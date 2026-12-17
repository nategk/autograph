# Mac setup (Apple Notes, Reminders, Messages, Keychain)

Apple data can only be read on a Mac, so the Apple connectors run there under launchd and hand their results to the
server. They run straight from a checkout with the system Python 3.9 and `osascript`: nothing to install.

1. **Get the code.** `git clone https://github.com/nategk/autograph ~/autograph-code`. Every command below is
   `~/autograph-code/bin/autograph`, the same command the server has.
2. **Clone your data repo** somewhere on the Mac, and set `AUTOGRAPH_DIR` to it in `~/.config/autograph/env`. For the
   Messages copy and the Keychain bridge also set `AUTOGRAPH_PI_HOST` (and `AUTOGRAPH_PI_CMD` if `autograph` is not on
   the server's PATH for ssh sessions). Make sure `ssh $AUTOGRAPH_PI_HOST true` works without a prompt.
3. **First run by hand.** `bin/autograph run apple-notes --dry-run`, then `bin/autograph run apple-reminders --dry-run`.
   macOS asks for permission to control Notes, and later Reminders: allow it. The first full run reads every note in
   batches; run it in Terminal and watch the time.
4. **Check, then install.** Run without `--dry-run`, spot-check `notes-apple/` and `tasks/` against the apps, then
   `deploy/mac/install.sh apple`: every 30 minutes and at login it pulls, runs both connectors, and commits and pushes
   through `autograph sync git`, which runs the vault filter first and commits nothing if it fails.
5. **Messages.** Give the Python that `install.sh` prints Full Disk Access, run `bin/autograph run apple-messages` once by
   hand, then `deploy/mac/install.sh messages`. Messages go to the server only; the index lives there and never enters
   git or iCloud.
6. **Keychain bridge.** `bin/autograph sync keychain --dry-run`, then without `--dry-run`. It unlocks your login
   keychain, saves values the vault filter queued (on the server and on this Mac) that are not already there, and
   reports back.

Logs are in `~/Library/Logs/autograph-*.log`. Rules: never write to Apple Notes; Reminders writes only come from
`tasks/to-apple.md`; never print secret values.
