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
   unload the old launchd agents and run `deploy/mac/install.sh`.
5. When everything runs from the venv, remove the code folders from the data repo. Its history keeps them.
