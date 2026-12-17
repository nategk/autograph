# Server setup (Raspberry Pi or any Linux box)

1. **Install.** Python 3.11 or newer. `python3 -m venv ~/.venvs/autograph`, then from a clone
   `~/.venvs/autograph/bin/pip install ".[server]"`. Add `calendar`, `icloud` or `maps` extras for those connectors.
2. **Settings.** Copy `examples/env.example` to `~/.config/autograph/env`, set at least `AUTOGRAPH_DIR`, `AUTOGRAPH_OWNER`
   and `AUTOGRAPH_TZ`, and `chmod 600` it.
3. **Data folder.** Clone your private data repo to `AUTOGRAPH_DIR` (or `git init` a new one and add a private remote).
   Copy `examples/jobs.toml` to `<data folder>/_meta/jobs.toml` and enable the jobs you want.
4. **Scheduler.** Add the line in `deploy/pi/crontab.txt` with `crontab -e`. Check with `autograph jobs list`.
5. **Basic Memory.** Install Basic Memory, add your data folder as a project named like `AUTOGRAPH_PROJECT`, and run its
   MCP server over HTTP on `127.0.0.1:8765` as a systemd user service (see Basic Memory's documentation for the
   current command).
6. **Hub.** Install `deploy/pi/autograph-hub.service` and start it. It listens on `127.0.0.1:9101`, passes note tools
   to Basic Memory and adds the tools of every connector that has them. `curl 127.0.0.1:9101/health` lists them.
7. **Gateway.** Write `~/.config/autograph/gateway.env` as described in `deploy/pi/autograph-gateway.service`, install
   that unit, start it, then run `autograph gateway enroll` and open the printed link to create your passkey.
8. **HTTPS.** Add `deploy/pi/caddy-snippet.txt` to your Caddy site and expose it, for example with Tailscale Funnel.
9. **Connect an app.** In Claude or ChatGPT, add a custom connector with `<AUTOGRAPH_ISSUER>/mcp` and approve it with
   your passkey.
10. **Optional.** `rclone config` a remote named `iCloud` and enable the `icloud-sync` job; install
   `deploy/pi/autograph-icloud-index.service` for the iCloud Drive document index.
