# Adding a connector

A connector brings one source into the data folder. It is a Python package under
`autograph/connectors/<vendor>/<product>/`, named `<vendor>-<product>` (for example `google-tasks`), with a `type`
that says what kind of data it brings in. Code shared by one vendor's connectors goes in `connectors/<vendor>/`
(Google sign-in is `connectors/google/auth.py`). A vendor with one product can be a single folder (`spotify`).

1. Make the package: `autograph/connectors/google/tasks/` with an empty `__init__.py`.
2. Add a `connector.toml`:

   ```toml
   name = "google-tasks"         # the folder path with dashes: connectors/google/tasks
   title = "Google Tasks"
   type = "tasks"                # notes, tasks, messages, calendar, contacts, files, places, music, films, chats, ...
   platform = "any"              # any | macos (macos only when it needs Apple apps or files)
   access = "read"               # read | read-write (no connector permanently deletes anything)
   status = "stable"             # stable | needs-external | planned
   brings_in = "Task lists"
   writes = ["tasks/google/"]    # what it owns in the data folder; no two connectors may own the same path
   main = "sync"                 # module run by `autograph run google-tasks`
   tools = "tools"               # optional: module whose tools the hub serves to AI apps
   requires = "Google sign-in files in ~/.config/autograph/google with the tasks scope."

   [scripts]                     # optional extra entry points: autograph run google-tasks <name>
   sync = "sync"
   ```

3. Write `sync.py`. Import from core and your own vendor only:

   ```python
   from autograph.core import settings, notes
   from autograph.connectors.google import auth
   ```

   Write notes under `settings.ROOT`, read credentials from `settings.CONFIG/<vendor>/`, and keep raw data in
   `settings.SHARE/<connector>/`. Never put a personal value in a default. Use `settings.TZ` for times.

   Read and write local folders only. Never name a machine, run rclone, rsync, ssh or scp, or assume which machine you
   are on: when a source lives elsewhere, take a folder argument (`--source`, `--outbox`) and let the job bring it there
   with `autograph transfer copy` or `autograph transfer serve`. A test fails the build otherwise.
4. Write notes with frontmatter (`title`, `type`, `tags`, `summary`, `updated`) and keep permalinks stable with
   `notes.keep_permalink`. A `summary` is what `_index.md` shows. When you change notes, run the vault filter over them:
   `subprocess.run(settings.command("vault", "scrub", "--apply", "--changed"))`.
5. If it writes back to the source, validate every write strictly and never delete; archive or trash at most.
6. To give AI apps tools, write `tools.py` with `TOOLS` (MCP definitions, built with `autograph.core.mcp.tool`) and
   `HANDLERS` (name to function). Mark each tool `read_only=True` or `False`: the hub asks for the write scope for
   anything that is not read-only, so a connector never sees tokens. Tool names must be unique across connectors.
7. Add a job to `examples/jobs.toml`, a test under `tests/` if it has logic worth testing, and a row to the README table.
   `autograph connectors --check` and `pytest` check the manifest and the layer rules.
