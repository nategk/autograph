# Security model

## What is exposed

Only the gateway's paths are routed from the internet (see `deploy/linux/caddy-snippet.txt`). The hub and Basic Memory
listen on loopback only. Everything else on the server stays on your tailnet or nowhere.

The gateway is the only place tokens are checked. It tells the hub what a token allows in the `X-Autograph-Scope`
header, which it always sets itself and never copies from a client. The hub trusts that header because only loopback
can reach it, which is the same trust Basic Memory already places in loopback: anyone with a shell on the server can
read the data folder anyway. Write tools need the write scope; a read-only token gets an OAuth step-up instead.
Tools that start jobs on the server need the run scope, which the consent screen never ticks for you; apps without it
don't see those tools. A job runs as its own Linux user that can't read your home folder, reaches only the gateway and
HTTPS (an nftables rule by user id; the hub and Basic Memory are blocked), and uses a token minted for that one job. The
hub holds a job's deletes, moves, `_meta/` edits and anything past 25 notes for your yes, refuses other writes, and keeps
each note as it was before the job changed it (`agent_undo`). The job never pushes: the worker pushes its branches, and a
push to the default branch waits for your yes. The name `pi-jobs` is reserved, so no app can register as the job client.

## Who can get in

The gateway is a single-user OAuth 2.1 authorization server. Apps register themselves (dynamic client registration),
then you approve each one with your passkey and choose read, write and (rarely) run. Codes are single use with PKCE; access
and refresh tokens are stored as hashes, rotate on use, and can be revoked per app. Enrollment of a new passkey needs a
one-time link printed by `autograph gateway enroll` on the server itself, valid for 15 minutes.

There is one layer on purpose: anything the MCP connector can reach is reachable with that one approval. Keep data you would
not want any approved app to read out of the data folder.

## What never enters the data folder

The vault filter (see [architecture.md](architecture.md#the-vault-filter)) runs before every commit and every iCloud
mirror run and fails closed: if it errors, nothing is committed or mirrored. Values go to a mode 600 queue on the server
and from there to Apple Keychain.

Git history is forever. If a credential ever reached a note before the filter existed, rotate it.

## Keeping this repository clean

- CI compiles everything, runs the tests and scans the history with gitleaks.
- `tools/check-denylist.sh` refuses a push if any file or commit message holds a term from your private list
  (`~/.config/autograph/denylist`): your name, handles, host names, email addresses. Install it as a pre-push hook.
- Personal values are settings, never defaults in code.
