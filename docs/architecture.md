# Architecture

## Principles

- **Files are the source of truth.** Every note is plain Markdown with a short frontmatter block. Git is the durable copy;
  the MCP server is a window onto the files, and its index can be rebuilt at any time.
- **Code and data live apart.** This repository is code only. Your data folder is its own private git repository, so its
  auto-sync only ever commits notes.
- **Server first, language model last.** Parsing, converting, deduplicating, indexing and secret scanning are plain
  scripts. A model is only needed where judgement is, and then in small cached batches.
- **One security layer.** One passkey sign-in, per-app tokens you can revoke, and nothing else exposed to the internet.

## Code layers

Each layer has one job, and imports only point down. `tests/test_architecture.py` fails the build if one points up or
sideways.

```
cli ─────────► services ───────────────┐
     ├───────► scheduler ─┐            │
     ├───────► sync ──────┴► transport ┼──► core
     └───────► connectors ─────────────┘
```

| Layer | Folder | Job | May import |
|---|---|---|---|
| core | `autograph/core` | settings, note writer, vault filter, indexes, manifests, the MCP tool contract, the generic chat-export importer | the standard library |
| connectors | `autograph/connectors/<vendor>/<product>` | bring one source into the data folder; optionally serve its tools | core, its own package, its vendor's shared code (`google/auth.py`, `apple/_mac.py`) |
| services | `autograph/services/{gateway,hub}` | long-running HTTP services | core; never connectors or each other |
| scheduler | `autograph/scheduler` | run the jobs in `_meta/jobs.toml` whose `host` is this machine | core, transport |
| sync | `autograph/sync` | git, the two-way mirror, the Keychain bridge | core, transport |
| transport | `autograph/transport` | named places (`_meta/locations.toml`) and the only code that copies, serves or runs anything over rclone, rsync or ssh | core |
| cli | `autograph/cli.py` | one `autograph` command that runs everything above | anything |

A connector never imports another vendor's code, and nothing calls a connector except through its `connector.toml`. Jobs
call connectors as commands (`autograph run google-contacts`), and the hub loads connector tools from the module the
manifest names. So a connector can be added, removed or rewritten without touching anything else.

## Machines and transfer methods

Code never names a machine or a way of moving files. Two files in your data folder's `_meta/` hold those choices:

- **`jobs.toml`** gives each job a `host` (default `default_host`, which is `server` unless you set it). Every machine
  runs the same `autograph jobs tick` once a minute and starts only the jobs whose `host` matches its own
  `AUTOGRAPH_HOST`. Jobs for other machines show as "runs on <host>".
- **`locations.toml`** names places: a local folder, `rclone:REMOTE:PATH`, or `ssh:[USER@]HOST[:PATH]`. A
  `[location.<host>]` table overrides a name on one machine, so `@quicken-backups` can be a local folder on one machine
  and an rclone remote on another. Jobs refer to places only as `@name`.

Connectors read and write local folders and nothing else; a test fails the build if one runs rclone, rsync or ssh.
When a source lives somewhere else, a job moves it first with `autograph transfer copy @place <folder>`, or wraps the
connector with `autograph transfer serve @place -- autograph run CONNECTOR --source {}` so it reads a folder or a local
socket. Moving a whole setup to other machines, or from rclone to ssh, means editing those two files and nothing else.

## Services

| Service | Listens on | Job | Knows nothing about |
|---|---|---|---|
| Caddy (+ Tailscale Funnel) | the public name | HTTPS; routes only the gateway's paths | tokens, tools |
| Autograph gateway | `127.0.0.1:9100` | OAuth 2.1 with passkey sign-in; checks every token, then passes the call on with the scope it allows | tools, notes |
| Autograph hub | `127.0.0.1:9101` | the one MCP endpoint: Basic Memory's note tools plus every connector's tools; refuses write tools to read-only tokens | sign-in, tokens, OAuth |
| Basic Memory | `127.0.0.1:8765` | MCP tools over the Markdown folder (read, write, search, recent, context) | everything above it |
| Scheduler | cron or launchd, once a minute, on every machine | starts what `_meta/jobs.toml` says is due on this machine | the services |

A call from an AI app goes edge → gateway → hub → notes or a connector tool:

1. The gateway checks the bearer token and sends the call to the hub with an `X-Autograph-Scope` header: `read`,
   `read write`, plus `run` when you ticked it. It also sends `X-Autograph-Client` (the app's registered name) and
   `X-Autograph-Token-Id` (a stable id for that app's grant). It sets all three itself and drops any copy a client sent.
2. The hub looks the tool up. Connector tools carry the MCP `readOnlyHint`; Basic Memory's read tools are listed in the
   hub. A tool that is not read-only needs `write`. A tool can declare that it needs `run` instead (the agents
   connector's job tools do); apps without `run` don't see those tools at all.
3. Without the permission it needs, the hub answers 403 with `X-Autograph-Needs: write` (or `run`), and the gateway
   turns that into an OAuth `insufficient_scope` step-up, so the app can ask you for it.

Jobs (`autograph-agents`): the job tools only add rows to a queue. A worker runs one job at a time through a root-owned
launcher (`deploy/linux/agents/`), as a separate Linux user, under a memory cap and a firewall rule that lets it reach
only the gateway and HTTPS. Each job gets its own token from `autograph gateway job-token`, never wider than the asking
app's grant and never including `run`, revoked when the job ends.

The hub applies the connector's guard (`guard = "guard"` in its manifest) to every call made with a job token: reads
pass; a job may create and edit up to 25 notes, addressed by file path, and the note as it was is kept first so
`agent_undo` can put it back; deleting or moving notes, a 26th note and anything under `_meta/` are held as major
steps (not run) and the finished job waits for one yes in the chat that asked (`agent_approve`, once, within 24 hours,
refused if a note or commit changed since). After an edit job on a repo the worker, not the job, pushes its branches as
`pi-run/<job>/<branch>` with draft PRs; commits on the default branch wait for a yes like any other major step.

## Data flow

| Piece | Role |
|---|---|
| Data folder | Your notes: a git repo, by default `~/autograph`, with a clone on any other machine that needs one |
| Connectors | One package each, run by the scheduler on whichever machine its job names |
| Vault filter | Runs over changed notes, and as a fail-closed gate before every git commit, mirror run and messages ingest |
| Git sync | `autograph sync git`, the same on every machine: filter, commit, pull with rebase, push |
| Mirror | `autograph sync mirror`: two-way Markdown mirror to `@mirror`, any folder or rclone remote (iCloud Drive, for the Files app) |

## Connectors

A connector is a folder with a `connector.toml`. Its id is its path with dashes (`connectors/google/contacts` is
`google-contacts`), and its `type` says what kind of data it brings in (`contacts`, `notes`, `messages`, ...), so
`autograph connectors` can group by type while names stay `<vendor>-<product>`. The manifest also says what it needs
(`platform`: `any` or `macos`), its access label (`read` or `read-write`), its status, what it owns in the data folder (`writes`), the
module to run, and optionally a `tools` module served by the hub. See [adding-a-connector.md](adding-a-connector.md).

## Layers an app reads, cheapest first

1. `README.md` and `index.md` at the top of the data folder: a few hundred tokens.
2. `<folder>/_index.md`: one line per note, built by `autograph index` from each note's `summary`.
3. Notes: small, topic-scoped, summary first.
4. `inbox/` and `archive/`: raw exports, kept out of search.

## Direction of each connector

Apple Notes is mirrored one way because Notes has no safe write API, locked notes cannot be read, and rich text does not
round-trip. Edit in Notes; notes that AI apps write live in the data folder. Reminders mirror one way too, except that
lines added to `tasks/to-apple.md` become real reminders. Messages are exported one way on the Mac, sent to the machine that
indexes them, and kept there only: they never enter git or the mirror. Google Contacts accepts checked adds and updates. Everything else is read only.

## Where things live

| What | Where | In git? |
|---|---|---|
| Notes, `data/` CSVs, `_meta/` (jobs, triage, sources overview) | data folder | yes, your private repo |
| Messages copies | `data/messages/` in the data folder | no (git-ignored, not mirrored) |
| Indexes (messages, documents), vault queue, gateway database | `~/.local/share/autograph/` | no |
| Job status, locks, logs | `~/.local/state/autograph/` | no |
| Credentials (Google, Spotify, iCal URLs) | `~/.config/autograph/`, mode 600 | no |

## The vault filter

Financial, health and personal information is fine in notes. What stays out is anything that belongs in a password
manager: passwords and logins, card numbers, bank account and routing numbers, government ID numbers, PINs and access
codes, API keys and private keys. One filter covers every source and every edit. Each value is replaced by
`[in Keychain: <label> · ref <id>]` and queued on that machine (mode 600, never in git or the mirror). A job on a Mac,
`autograph sync keychain`, reads the queues named by `--remote @place`, saves what is missing to Apple Keychain and
reports back, and each queue then erases the value. Likely matches it is unsure about are listed in `_meta/vault-triage.md`, by reference only, for you to decide.

See [security.md](security.md) for the threat model.
