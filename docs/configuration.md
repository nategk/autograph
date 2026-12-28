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

## Machines and places

| Variable | Default | Meaning |
|---|---|---|
| `AUTOGRAPH_HOST` | `server` | this machine's name; `jobs tick` runs only jobs whose `host` matches it |
| `AUTOGRAPH_LOCATIONS` | `<data folder>/_meta/locations.toml` | the named places that jobs and commands refer to as `@name` |
| `AUTOGRAPH_REMOTE_COMMAND` | `autograph` | the autograph command on other machines, for commands run over ssh |
| `AUTOGRAPH_LAUNCHD_PREFIX` | `com.autograph` | launchd label prefix (macOS) |
| `AUTOGRAPH_PYTHON` | `python3` | interpreter `bin/autograph` uses (on a Mac, the one with Full Disk Access) |
| `AUTOGRAPH_MIRROR` | `@mirror` | where `autograph sync mirror` mirrors to: a location name, folder or rclone path |
| `AUTOGRAPH_ICLOUD_FOLDER` | `Autograph` | the mirror's folder name, which the iCloud Drive index skips |
| `AUTOGRAPH_NO_VAULT` | unset | set to 1 to skip the vault gate in the mirror (testing only) |
| `AUTOGRAPH_KEYCHAIN_PREFIX` | `Autograph` | Keychain items are named `<prefix>: <label>` |
| `AUTOGRAPH_KEYCHAIN_REMOTES` | none | comma-separated places whose vault queues `autograph sync keychain` reads, besides this machine's |

## Locations

`_meta/locations.toml` names every place outside the current machine's folders, so no job or connector has to know
how a place is reached. Copy `examples/locations.toml` to start.

```toml
[location]
server       = "ssh:you@server.example"
server-inbox = "@server:.local/share/autograph/inbox"
mirror       = "rclone:iCloud:Documents/Autograph"

[location.server]                    # on the machine whose AUTOGRAPH_HOST is "server"
server-inbox = "~/.local/share/autograph/inbox"

[location.mac]
mirror = "~/Library/Mobile Documents/com~apple~CloudDocs/Autograph"
```

A value is a local path, `rclone:REMOTE:PATH`, `ssh:[USER@]HOST[:PATH]`, or another name (`@name/sub`). Commands take
`@name` or `@name/sub`; `autograph transfer locations` shows what each name resolves to on this machine, and
`autograph jobs check` fails if an enabled job for this machine names one that is missing. rclone remotes and ssh keys
are set up with rclone and ssh as usual; Autograph only names them.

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
| `AUTOGRAPH_ICLOUD_SOURCE` | apple-icloud-drive index: the folder to read (or pass `--source`; `autograph transfer serve` supplies one for a remote) |
| `AUTOGRAPH_ICLOUD_INDEX_MEMORY` | apple-icloud-drive index: optional memory limit in MB, for small machines |
| `AUTOGRAPH_QUICKEN_BACKUPS` | quicken: a local folder of Quicken backups to copy in (or fill `<share>/quicken/backups` with `autograph transfer`) |
| `AUTOGRAPH_MESSAGES_SRC` | apple-messages index: the ingested messages folder (default `data/messages`) |
| `AUTOGRAPH_MESSAGES_DB` | the messages tools |
| `AUTOGRAPH_LETTERBOXD_DIR` | letterboxd: folder holding the official export |
| `AUTOGRAPH_CHROMIUM` | google-maps: Chromium binary for Playwright |
| `AUTOGRAPH_CC_FOLDERS` | claude-code: optional JSON map of memory names to folders (default `_meta/claude-memory-folders.json`) |
| `AUTOGRAPH_CAL_OUT` | google-calendar: output folder |
| `AUTOGRAPH_GCAL_ID` | google-calendar: the ONE calendar the calendar tools read and write, and the mirror copies (its id, usually the account email; default `primary` for the tools, every selected calendar for the mirror) |
| `AUTOGRAPH_CAL_STATE` | google-calendar: write log folder (default `<state>/calendar`) |
| `GOOGLE_CONF` | Google connectors: OAuth client and token folder (default `<config>/google`) |
| `SPOTIFY_CONFIG_DIR` | spotify: client and token folder (default `<config>/spotify`) |
| `GCAL_ICS_URLS` | google-calendar: file of private iCal URLs (default `<config>/gcal-ics-urls`) |
