# Autograph

A self-hosted personal memory server. Autograph pulls your life's data (notes, reminders, messages, calendar, contacts,
music, films, places, AI chats) into one folder of plain Markdown notes, keeps secrets out of it, keeps it backed up, and
lets AI apps like Claude and ChatGPT read and write it through one passkey-protected MCP connector.

It runs on any Linux box or Mac, on one machine or several. Which machine runs which job, and how files move between
machines, is your setup's config, not the code's.

> Not to be confused with the Obsidian skill of the same name: this is a server with live ingestion, a scheduler and
> sync, not a vault plugin.

## How it fits together

```
 Each machine: autograph jobs tick (cron or launchd, once a minute) runs the jobs whose host is this machine
 ─────────────────────────────────────────────────────────────────────────────────────────────────────────
 connectors ── read and write local folders only ──► data folder (private git repo of Markdown)
 autograph transfer ── moves files between places named in _meta/locations.toml (folder, rclone, ssh)
                                             │   ├─ vault filter: secrets out, pointers in (before every commit)
                                             │   ├─ autograph sync git ⇄ your private GitHub repo
                                             │   └─ autograph sync mirror ⇄ any folder or rclone remote
                                             ▼
                                  Basic Memory (note tools, loopback)
                                             ▲
                                  Autograph hub (one MCP endpoint: notes + connector tools, read/write checks)
                                             ▲
                                  Autograph gateway (passkey OAuth 2.1, token checks)
                                             ▲
                                  Caddy + Tailscale Funnel ◄── Claude, ChatGPT, Claude Code
```

A typical setup is a small Linux server that runs the services and most jobs, plus a Mac that runs the Apple
connectors and sends their output to the server's inbox. Both run the same scheduler; `host = "mac"` in `jobs.toml` and
a line in `locations.toml` are all that differ.

**Files are the source of truth.** Git is the durable copy, the MCP server is a window onto the files, and any layer can
be replaced without losing a note. Code and data live apart: this repository holds only code, and your notes live in
your own private repository.

## What's inside

Imports only point down (`cli` → `services` / `scheduler` / `sync` → `transport` → `core`, and `cli` → `connectors` → `core`),
and a test enforces it. Connectors never name a machine or a transfer method.
See [docs/architecture.md](docs/architecture.md).

| Folder | What it does |
|---|---|
| `autograph/core` | settings, note writer, vault filter, `_index.md` builder, manifests, the MCP tool contract |
| `autograph/connectors` | one package per data source, `<vendor>/<product>/`, each with a `connector.toml` |
| `autograph/services` | `gateway`: passkey OAuth 2.1 and token checks; `hub`: the MCP endpoint for notes and connector tools |
| `autograph/scheduler` | `jobs tick` on each machine runs the jobs in `_meta/jobs.toml` whose `host` is that machine |
| `autograph/transport` | named places from `_meta/locations.toml`, and copying or serving files between them (local, rclone, ssh) |
| `autograph/sync` | git sync (with the vault gate), the two-way mirror to a folder or rclone remote, the Keychain bridge |
| `bin/autograph` | run the command straight from a checkout (the Mac needs nothing installed) |
| `deploy/` | `linux/`: systemd units, the crontab line, the Caddy snippet; `macos/`: the launchd scheduler installer |
| `docs/` | architecture, configuration, security model, setup guides, how to add a connector |
| `examples/` | sample `jobs.toml`, `locations.toml` and env file, and a tiny made-up data folder |

## Connectors

Connectors are named `<vendor>-<product>`, each with a `type` for the kind of data it brings in. Every one declares
its platform (`any` or `macos`) and one access label: `read` copies from the source and never changes it; `read-write`
can also add, update, move or send, always through checked writes. No connector permanently deletes anything. Run
`autograph connectors` for the live list.

| Type | Connector | Platform | Access | Brings in |
|---|---|---|---|---|
| calendar | `google-calendar` | any | read-write | Next 60 days and recurring events; live reads, checked adds and updates on one calendar; calendar tools |
| chats | `claude-code` | any | read-write | Memory and transcripts; files new memory notes into topic folders |
| chats | `claude-exports`, `claude-duet-exports`, `chatgpt-exports` | any | read | Chat export files |
| contacts | `google-contacts` | any | read-write | Contacts mirror; checked adds and updates; contact tools |
| files | `apple-icloud-drive` | any | read-write | Index of every file by what it says or shows; file tools to find, read, move, rename, copy, create and trash, with previews and undo |
| films | `letterboxd` | any | read | Films, ratings, watchlist, reviews |
| finance | `cards` | any | read | Card credits used and left, points balances, a Medallion MQD estimate and a monthly statement check, from Quicken, local mail indexes and the document index; card tools |
| finance | `quicken` | any | read | Quicken for Mac accounts, transactions, categories and payees from its automatic backups, kept outside the data folder; finance tools |
| messages | `apple-messages` | macos | read | iMessage and SMS: exported on the Mac, ingested and indexed wherever you send them; message tools |
| music | `spotify` | any | read | Plays, playlists, liked songs, history |
| notes | `apple-notes` | macos | read | Notes, one-way mirror |
| places | `google-maps` | any | read | Saved place lists |
| system | `autograph-status` | any | read | Nothing: reports running services, jobs and indexing progress |
| tasks | `apple-reminders` | macos | read-write | Reminders lists; new reminders written back |

## Quick start

```bash
git clone https://github.com/nategk/autograph && cd autograph
python3.11 -m venv ~/.venvs/autograph && ~/.venvs/autograph/bin/pip install ".[server]"   # or a tagged release
export PATH="$HOME/.venvs/autograph/bin:$PATH"
mkdir -p ~/.config/autograph && cp examples/env.example ~/.config/autograph/env      # then edit it
git init ~/autograph && mkdir -p ~/autograph/_meta && cp examples/jobs.toml examples/locations.toml ~/autograph/_meta/
autograph jobs check && autograph connectors
(crontab -l; grep -v '^#' deploy/linux/crontab.txt) | crontab -
```

Then follow [docs/server-setup.md](docs/server-setup.md) for the hub and gateway and [docs/mac-setup.md](docs/mac-setup.md)
for the Apple connectors.

## Commands

```
autograph connectors [--check]           list connectors by type: platform and access label (--check validates)
autograph run CONNECTOR [SCRIPT] [ARGS]  run a connector now
autograph jobs tick|list|run|check       the scheduler
autograph files ...                      find and organise iCloud Drive files (changes can be undone)
autograph status [--watch]               services, jobs and indexing progress
autograph vault scrub|status|triage      the vault filter
autograph index                          rebuild every folder's _index.md
autograph sync git|mirror|keychain       syncs
autograph transfer copy|serve|locations  move or serve files between places in locations.toml
autograph hub serve                      the MCP endpoint (loopback)
autograph gateway serve|enroll|status    the passkey gateway
autograph config                         show the settings in effect
```

## Status

Early and personal: this is one person's working system, cleaned up for others. The core, scheduler, vault filter,
syncs, hub and gateway run daily. Some connectors lean on helpers that are not here yet; their `connector.toml` says so
(`status = "needs-external"`). Pull requests and issues are welcome.

## Licence

MIT. See [LICENSE](LICENSE).
