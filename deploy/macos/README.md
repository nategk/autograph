# macOS

One launchd agent runs the same scheduler as every other machine: `autograph jobs tick` every minute, straight from
your checkout (`bin/autograph`), so there is nothing to pip install on the Mac. It starts the jobs in
`_meta/jobs.toml` whose `host` is this Mac's name (default `mac`); per-job logs are in
`~/.local/state/autograph/jobs/logs/`.

```
AUTOGRAPH_DIR=~/autograph deploy/macos/install.sh                     # this Mac is "mac" in jobs.toml
AUTOGRAPH_DIR=~/autograph AUTOGRAPH_HOST=laptop deploy/macos/install.sh
```

The example jobs for a Mac (`examples/jobs.toml`): `apple` (git sync, Apple Notes, Apple Reminders, git sync, every
30 minutes) and `apple-messages-export` (exports Messages to an outbox, then `autograph transfer` moves the outbox to
the `@server-inbox` location). Enable them in jobs.toml; how the server is reached lives in `_meta/locations.toml`.

`sync git` runs the vault filter before every commit and stops if it fails, the same as everywhere else.
The label defaults to `com.autograph.scheduler`; set `AUTOGRAPH_LAUNCHD_PREFIX` to change it. Installing removes the
`com.autograph.apple` and `com.autograph.messages` agents from earlier versions. See `docs/mac-setup.md`.
