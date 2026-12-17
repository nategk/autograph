# Moving an existing single-repo setup onto the framework

If your notes and scripts live in one repository today:

1. Install the framework in a venv on the server (see [server-setup.md](server-setup.md)). Nothing changes yet.
2. Set environment variables that keep your current paths and names, so nothing moves: for example
   `AUTOGRAPH_ICLOUD_FOLDER`, `AUTOGRAPH_KEYCHAIN_PREFIX`, `AUTOGRAPH_SCOPE_PREFIX` (keeps existing app tokens valid),
   `AUTOGRAPH_INDEX_FOLDERS`, and the database paths under "Connectors" in [configuration.md](configuration.md).
3. Change each job's `command` in `_meta/jobs.toml` to `autograph run <connector> ...`, one at a time, and watch
   `autograph jobs list`.
4. Point the cron line and systemd units at the installed command. Put the hub between the gateway and Basic Memory:
   start `autograph-hub`, then set the gateway's `AUTOGRAPH_HUB_URL` (it replaces the old upstream setting). On the Mac,
   run `deploy/macos/install.sh`, which replaces the old agents with the one scheduler.
5. Move machine and transfer details out of commands. A job that copied over ssh or rclone becomes
   `autograph transfer copy @place <folder>`, with the place named in `_meta/locations.toml`; a job that ran on another
   machine gets `host = "<name>"`, and that machine sets `AUTOGRAPH_HOST`. `autograph jobs check` lists fields from
   earlier versions that need to go (`external`, `schedule_text`, `status_file`, `log`, `note`). The old
   `AUTOGRAPH_PI_*` variables are no longer read: name the server in `locations.toml` instead.
6. When everything runs from the venv, remove the code folders from the data repo. Its history keeps them.
