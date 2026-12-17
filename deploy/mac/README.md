# Mac agents

Two launchd agents, both installed by `install.sh` from one template. Each runs ordinary `autograph` commands
straight from your checkout (`bin/autograph`), so there is nothing to pip install on the Mac.

| Agent | Every | Runs |
| --- | --- | --- |
| `apple` | 30 min and at login | `autograph sync git`, `run apple-notes`, `run apple-reminders`, `sync git` |
| `messages` | 15 min | `autograph run apple-messages` (copies Messages to the server for indexing) |

```
AUTOGRAPH_DIR=~/autograph AUTOGRAPH_PI_HOST=you@server deploy/mac/install.sh            # both
AUTOGRAPH_DIR=~/autograph deploy/mac/install.sh apple                                    # Notes and Reminders only
```

`sync git` runs the vault filter before every commit and stops if it fails, the same as on the server.
Labels default to `com.autograph.*`; set `AUTOGRAPH_LAUNCHD_PREFIX` to change them. `PYTHON` picks the interpreter
(it needs Full Disk Access for Messages). See `docs/mac-setup.md`.
