# Configuration

Everything is configured with environment variables. Put them in `~/.config/autograph/env` (KEY=VALUE lines, mode 600)
so cron, systemd and ssh sessions all see them; the real environment wins over the file. `autograph config` shows the
values in effect. No secret belongs in this file.

## Core

| Variable | Default | Meaning |
|---|---|---|
| `AUTOGRAPH_DIR` | `~/autograph` | the data folder |
| `AUTOGRAPH_OWNER` | `The owner` | the person the notes are about, used in generated text |
| `AUTOGRAPH_PROJECT` | `autograph` | Basic Memory project name, used in permalinks |
| `AUTOGRAPH_TZ` | `UTC` | IANA time zone |
| `AUTOGRAPH_STATE` | `~/.local/state/autograph` | job state, locks, logs |
| `AUTOGRAPH_SHARE` | `~/.local/share/autograph` | local databases and queues |
| `AUTOGRAPH_CONFIG` | `~/.config/autograph` | credentials and per-connector config |
| `AUTOGRAPH_INBOX` | `~/autograph-inbox` | drop folder for manual exports |
| `AUTOGRAPH_INDEX_FOLDERS` | every top-level folder except `archive`, `data`, `inbox` | folders that get `_index.md` |

## Server and Mac

| Variable | Default | Meaning |
|---|---|---|
| `AUTOGRAPH_PI_HOST` | none | ssh destination of the server, used by Mac jobs |
| `AUTOGRAPH_PI_DIR` | `autograph` | data folder on the server, relative to its home |
| `AUTOGRAPH_PI_CMD` | `autograph` | the autograph command on the server |
| `AUTOGRAPH_LAUNCHD_PREFIX` | `com.autograph` | launchd label prefix |
| `AUTOGRAPH_PYTHON` | `python3` | interpreter `bin/autograph` uses (the Mac agents set it to the one with Full Disk Access) |
| `AUTOGRAPH_KEYCHAIN_PREFIX` | `Autograph` | Keychain items are named `<prefix>: <label>` |
| `AUTOGRAPH_ICLOUD_FOLDER` | `Autograph` | iCloud Drive mirror folder under Documents |
| `AUTOGRAPH_ICLOUD_REMOTE` | `iCloud:Documents/<folder>` | rclone path for the mirror |
| `AUTOGRAPH_NO_VAULT` | unset | set to 1 to skip the vault gate in the iCloud mirror (testing only) |

## Gateway

| Variable | Default | Meaning |
|---|---|---|
| `AUTOGRAPH_ISSUER` | required | public base URL, e.g. `https://host.example/autograph` |
| `AUTOGRAPH_RP_ID` | required | passkey relying party, your public host name |
| `AUTOGRAPH_ORIGINS` | required | comma-separated allowed origins |
| `AUTOGRAPH_HUB_URL` | `http://127.0.0.1:9101` | the hub behind the gateway (loopback) |
| `AUTOGRAPH_SCOPE_PREFIX` | `autograph` | scopes are `<prefix>:read` and `<prefix>:write` |
| `AUTOGRAPH_REDIRECT_HOSTS` | none | extra https hosts apps may redirect to (Claude and ChatGPT are built in) |
| `AUTOGRAPH_APP_NAME` | `Autograph` | name shown on the sign-in pages |
| `AUTOGRAPH_PASSKEY_USER` | `owner` | user name stored in the passkey |
| `AUTOGRAPH_AUTH_DB` | `<share>/gateway/auth.db` | clients, codes and tokens |
| `AUTOGRAPH_GATEWAY_HOST`, `AUTOGRAPH_GATEWAY_PORT` | `127.0.0.1`, `9100` | where `autograph gateway serve` listens |

## Hub

| Variable | Default | Meaning |
|---|---|---|
| `AUTOGRAPH_NOTES_URL` | `http://127.0.0.1:8765` | Basic Memory's MCP server (loopback) |
| `AUTOGRAPH_NOTES_READ_TOOLS` | none | extra Basic Memory tool names that only read (comma separated); every other unknown tool needs write |
| `AUTOGRAPH_HUB_HOST`, `AUTOGRAPH_HUB_PORT` | `127.0.0.1`, `9101` | where `autograph hub serve` listens |

## Connectors

| Variable | Used by |
|---|---|
| `AUTOGRAPH_ICLOUD_DB` | apple-icloud-drive and its files tools: the iCloud catalog database |
| `AUTOGRAPH_MESSAGES_DB` | the messages tools |
| `AUTOGRAPH_LETTERBOXD_DIR` | letterboxd: folder holding the official export |
| `AUTOGRAPH_CHROMIUM` | google-maps: Chromium binary for Playwright |
| `AUTOGRAPH_CC_FOLDERS` | claude-code: optional JSON map of memory names to folders (default `_meta/claude-memory-folders.json`) |
| `AUTOGRAPH_CAL_OUT` | google-calendar: output folder |
| `GOOGLE_CONF` | Google connectors: OAuth client and token folder (default `<config>/google`) |
| `SPOTIFY_CONFIG_DIR` | spotify: client and token folder (default `<config>/spotify`) |
| `GCAL_ICS_URLS` | google-calendar: file of private iCal URLs (default `<config>/gcal-ics-urls`) |
