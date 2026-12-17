# Autograph

A self-hosted personal memory server. Autograph pulls your life's data (notes, reminders, messages, calendar, contacts,
music, films, places, AI chats) into one folder of plain Markdown notes, keeps secrets out of it, keeps it backed up, and
lets AI apps like Claude and ChatGPT read and write it through one passkey-protected MCP connector.

It was built for a Raspberry Pi and a Mac, and runs on any Linux box.

> Not to be confused with the Obsidian skill of the same name: this is a server with live ingestion, a scheduler and
> sync, not a vault plugin.

## How it fits together

```
 Mac (launchd)                          Server, e.g. a Raspberry Pi (one cron line)
 ─────────────                          ────────────────────────────────────────────
 apple-notes ─────┐                     autograph jobs tick ── runs every connector on its schedule
 apple-reminders ─┼─ autograph sync git ─┐   │
 apple-messages ──── ssh ───────────────┼─►  data folder (private git repo of Markdown)
 vault → Keychain ◄─ ssh ───────────────┘    │   ├─ vault filter: secrets out, pointers in (before every commit)
                                             │   ├─ autograph sync git ⇄ your private GitHub repo
                                             │   └─ iCloud Drive mirror ⇄ Files app
                                             ▼
                                  Basic Memory (note tools, loopback)
                                             ▲
                                  Autograph hub (one MCP endpoint: notes + connector tools, read/write checks)
                                             ▲
                                  Autograph gateway (passkey OAuth 2.1, token checks)
                                             ▲
                                  Caddy + Tailscale Funnel ◄── Claude, ChatGPT, Claude Code
```

**Files are the source of truth.** Git is the durable copy, the MCP server is a window onto the files, and any layer can
be replaced without losing a note. Code and data live apart: this repository holds only code, and your notes live in
your own private repository.

## What's inside

Imports only point down (`cli` → `services` / `scheduler` / `sync` / `connectors` → `core`), and a test enforces it.
See [docs/architecture.md](docs/architecture.md).

| Folder | What it does |
|---|---|
| `autograph/core` | settings, note writer, vault filter, `_index.md` builder, manifests, the MCP tool contract |
| `autograph/connectors` | one package per data source, `<vendor>/<product>/`, each with a `connector.toml` |
| `autograph/services` | `gateway`: passkey OAuth 2.1 and token checks; `hub`: the MCP endpoint for notes and connector tools |
| `autograph/scheduler` | one cron line reads `_meta/jobs.toml` from your data folder |
| `autograph/sync` | git sync (with the vault gate), the two-way iCloud Drive mirror, the Mac's Keychain bridge |
| `bin/autograph` | run the command straight from a checkout (the Mac needs nothing installed) |
| `deploy/` | systemd units, the crontab line, the Caddy snippet, the Mac installer |
| `docs/` | architecture, configuration, security model, setup guides, how to add a connector |
| `examples/` | a sample `jobs.toml` and a tiny made-up data folder |

## Connectors

Connectors are named `<vendor>-<product>`, each with a `type` for the kind of data it brings in. Every one declares
where it runs and one access label: `read` copies from the source and never changes it; `read-write` can also add,
update, move or send, always through checked writes. No connector permanently deletes anything. Run
`autograph connectors` for the live list.

| Type | Connector | Runs on | Access | Brings in |
|---|---|---|---|---|
| calendar | `google-calendar` | server | read | Next 60 days and recurring events |
| chats | `claude-code` | server | read-write | Memory and transcripts; files new memory notes into topic folders |
| chats | `claude-exports`, `claude-duet-exports`, `chatgpt-exports` | server | read | Chat export files |
| contacts | `google-contacts` | server | read-write | Contacts mirror; checked adds and updates; contact tools |
| files | `apple-icloud-drive` | server | read | Document text index and folder finding aids; file tools |
| films | `letterboxd` | server | read | Films, ratings, watchlist, reviews |
| finance | `quicken` | server | read | Quicken for Mac accounts, transactions, categories and payees from its automatic backups, kept outside the data folder; finance tools |
| messages | `apple-messages` | Mac copies, server indexes | read | iMessage and SMS, index kept on the server only; message tools |
| music | `spotify` | server | read | Plays, playlists, liked songs, history |
| notes | `apple-notes` | Mac | read | Notes, one-way mirror |
| places | `google-maps` | server | read | Saved place lists |
| tasks | `apple-reminders` | Mac | read-write | Reminders lists; new reminders written back |

## Quick start

```bash
git clone https://github.com/nategk/autograph && cd autograph
python3.11 -m venv ~/.venvs/autograph && ~/.venvs/autograph/bin/pip install ".[server]"   # or a tagged release
export PATH="$HOME/.venvs/autograph/bin:$PATH"
mkdir -p ~/.config/autograph && cp examples/env.example ~/.config/autograph/env      # then edit it
git init ~/autograph && mkdir -p ~/autograph/_meta && cp examples/jobs.toml ~/autograph/_meta/
autograph jobs check && autograph connectors
(crontab -l; cat deploy/pi/crontab.txt | grep -v '^#') | crontab -
```

Then follow [docs/server-setup.md](docs/server-setup.md) for the hub and gateway and [docs/mac-setup.md](docs/mac-setup.md)
for the Apple connectors.

## Commands

```
autograph connectors [--check]           list connectors by type: where they run, their access label (--check validates)
autograph run CONNECTOR [SCRIPT] [ARGS]  run a connector now
autograph jobs tick|list|run|check       the scheduler
autograph vault scrub|status|triage      the vault filter
autograph index                          rebuild every folder's _index.md
autograph sync git|icloud|keychain       syncs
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
