# Server setup (any Linux box)

The server is the machine that runs the services and most jobs. Any always-on Linux machine works, from a small
single-board computer to a VPS. Its name in `jobs.toml` is `server` unless you set `AUTOGRAPH_HOST`.

1. **Install.** Python 3.11 or newer. `python3 -m venv ~/.venvs/autograph`, then from a clone
   `~/.venvs/autograph/bin/pip install ".[server]"`. Add `calendar`, `icloud` or `maps` extras for those connectors.
2. **Settings.** Copy `examples/env.example` to `~/.config/autograph/env`, set at least `AUTOGRAPH_DIR`, `AUTOGRAPH_OWNER`
   and `AUTOGRAPH_TZ`, and `chmod 600` it.
3. **Data folder.** Clone your private data repo to `AUTOGRAPH_DIR` (or `git init` a new one and add a private remote).
   Copy `examples/jobs.toml` and `examples/locations.toml` to `<data folder>/_meta/`, enable the jobs you want, and name
   the places they use (see [configuration.md](configuration.md#locations)).
4. **Scheduler.** Add the line in `deploy/linux/crontab.txt` with `crontab -e`. Check with `autograph jobs check` and
   `autograph jobs list`.
5. **Basic Memory.** Install Basic Memory, add your data folder as a project named like `AUTOGRAPH_PROJECT`, and run its
   MCP server over HTTP on `127.0.0.1:8765` as a systemd user service (see Basic Memory's documentation for the
   current command).
6. **Hub.** Install `deploy/linux/autograph-hub.service` and start it. It listens on `127.0.0.1:9101`, passes note tools
   to Basic Memory and adds the tools of every connector that has them. `curl 127.0.0.1:9101/health` lists them.
7. **Gateway.** Write `~/.config/autograph/gateway.env` as described in `deploy/linux/autograph-gateway.service`, install
   that unit, start it, then run `autograph gateway enroll` and open the printed link to create your passkey.
8. **HTTPS.** Add `deploy/linux/caddy-snippet.txt` to your Caddy site and expose it, for example with Tailscale Funnel.
9. **Connect an app.** In Claude or ChatGPT, add a custom connector with `<AUTOGRAPH_ISSUER>/mcp` and approve it with
   your passkey.
10. **Optional.** Name `mirror` in `locations.toml` (a folder, or an rclone remote you set up with `rclone config`) and
   enable the `mirror` job. For the iCloud Drive document index, name `icloud-documents` and install
   `deploy/linux/autograph-icloud-index.service`; for pictures, video and design files too, add
   `deploy/linux/autograph-icloud-images.service`.

On a server with several users or machines, give each machine its own `AUTOGRAPH_HOST` and add the same cron line; jobs
then go wherever their `host` says.
