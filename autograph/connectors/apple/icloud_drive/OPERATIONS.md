# iCloud Drive index and file operations

The index reads documents from a folder. Where that folder comes from is the setup's choice: a synced iCloud Drive
folder on a Mac, a mount, or a location served by `autograph transfer serve` (for example `@icloud-documents` as an
rclone remote). The indexer never writes to the source and downloads into unnamed temporary files.

- `<share>/files/index.db` stores text, FTS5 entries, content hashes and per-path progress. The SQLite WAL and SHM
  files belong to it.
- `<share>/icloud-index/icloud.db` (or `AUTOGRAPH_ICLOUD_DB`) is the filename and path catalog. Where iCloud Drive is a
  folder, `crawl.py` builds and refreshes it; any other crawler may fill the same table.
- `<share>/files/progress.json` holds recent counters. The `files_status` tool queries live counts.
- The hub serves `files_search`, `files_read` and `files_status` as read-only tools. They open local databases
  read-only and never fetch live data. The organising tools are described below. Keep the database folder outside git and the mirror.
- Supported text sources include PDFs with embedded text, DOCX, PPTX, XLSX, CSV, Markdown, TXT and basic RTF. Everything
  else is covered by the second index below. The mirror folder
  (`AUTOGRAPH_ICLOUD_FOLDER`) is excluded. Extracted text passes through the vault detector with local masking.

## Operation

Only changed paths in the catalog need work. The worker saves each file atomically and retries issues with increasing
delays. A matching size and modification time across the catalog, the read and a second look are required. A shrinkage
over 25 percent stops reconciliation for review. A locked or damaged document can remain in retry
status; after three tries the second index looks at it too.

On a small machine, run it under `deploy/linux/autograph-icloud-index.service`: it sets a CPU quota, nice 19, idle I/O
and memory ceilings, and `AUTOGRAPH_ICLOUD_INDEX_MEMORY` caps the Python process. Loosen them on bigger machines.

Check status

    cat ~/.local/share/autograph/files/progress.json
    systemctl --user status autograph-icloud-index.service

Pause it with `systemctl --user disable --now autograph-icloud-index.service`, and disable its job in
`_meta/jobs.toml` if you have one. Do not copy a live SQLite database without its WAL; use SQLite backup.

## Everything else (`images.py`, `formats.py`, `labels.py`)

`<share>/files/images.db` covers every other file in the catalog, whatever its size, and looks at PDF, Word and PowerPoint
files as pictures. `files_search` and `files_read` use both indexes; `files_images` finds pictures, video, slides and
designs by description; `files_find` groups by `tag`, `kind`, `folder` (sizes), `exact-dupes` and `visual-dupes`.

- **What is read:** photos and camera RAW, video frames, PDF pages, Photoshop, Illustrator, EPS, SVG, Sketch, Figma,
  Keynote/Pages/Numbers, InDesign, Flash, SketchUp, DWG, OmniGraffle, STL/OBJ, old Office files, code, web pages, saved
  mail, archives (names inside), audio tags. OCR reads screenshots, diagrams and scans in full. Unknown files get their type.
- **Speech:** the sound of every recording is kept small (`<share>/files/sound`, about 11 MB an hour) when the file is read,
  then transcribed on this machine in slices (`speech.py`): 30 minutes after every round of files, all the time once files are
  done, shortest recordings first. English, 24 other European languages and, more slowly, about 70 more. The text has time marks.
  Singing, crowds and distant voices come out rough. Needs the `[speech]` extra; the models (about 2.4 GB) are fetched once.
  For a better model, raise `REV` in `speech.py`: kept sound is heard again without reading the files.
- **What is not:** drawings in Flash files and in Sketch files from before 2017, beyond the
  pictures and words inside them; files inside archives beyond their names; encrypted files; `.git` and `node_modules`.
- **Size limits:** none on the file. Text kept per file is capped (2 million characters, less for generated code, more
  for mail) and the item's `note` says so. Free disk space never drops below 15 GB.
- **Labels:** names from open lists, matched on this machine (`labels.py`). Once a day the worker refreshes old lists and
  looks for new ones: when many files share a broad label, it fetches the well-known kinds of that thing, tries them on
  those files, and keeps the list only if it describes them. `<share>/labels/catalogues.json` records each decision.
  `autograph run apple-icloud-drive labels --list | --add NAME --words "a,b" | --remove NAME`. Only general words are sent
  to the list sources, never a picture, a file name or text.
- **It stays current:** a new or changed file in the catalog is queued by itself; moves made with `autograph files` keep
  their entries; new labels apply to old files from stored vectors. To improve a format, change its reader and raise its
  number in `formats.REVISION`: only that kind of file is read again. If a picture model is replaced, raise `REV`.
- **Progress:** `autograph status` (or `autograph_status` in a chat). Run it with `deploy/linux/autograph-icloud-images.service`.
  Helpers: `tesseract-ocr poppler-utils ghostscript librsvg2-bin libvips-tools ffmpeg libimage-exiftool-perl catdoc 7zip zstd`.

## Moving to another machine

Nothing in the index depends on the machine: paths are relative to iCloud Drive and every store is a plain file.

1. Install the framework with the `[icloud,images,speech]` extras and the helper programs (Homebrew names:
   `tesseract poppler ghostscript librsvg vips ffmpeg exiftool catdoc sevenzip zstd`).
2. Stop the old workers, then copy `<share>/files`, `<share>/labels`, `<share>/models` and the catalog. Nothing is re-read.
3. On a Mac, set `AUTOGRAPH_ICLOUD_SOURCE="$HOME/Library/Mobile Documents/com~apple~CloudDocs"` and give two jobs in
   `_meta/jobs.toml` that machine as `host`: `autograph run apple-icloud-drive crawl` and then `... images` (and `... index`).
   `AUTOGRAPH_ICLOUD_MOUNT` is the same folder for `autograph files`. Reading a file that is only in the cloud makes macOS
   download it; keep Optimise Mac Storage on so it is evicted again.

## Organising files (`autograph files`, files_* write tools)

Catalog paths are relative to the iCloud Drive root and start with a root folder: `Documents/`, `Desktop/`, `Downloads/`
or `Shortcuts/` (`AUTOGRAPH_ICLOUD_ROOTS`). A path without one means Documents, so older Documents-relative paths work.

- **Look in the index first:** `autograph files find --in Downloads --ext pdf --older 90 --group parent` (or `files_find`)
  queries the catalog. There are no iCloud calls and only summaries come back. `files ls` and `files stat` are live.
- **Change:** `mv`, `rename`, `cp`, `mkdir`, `put`, `trash`, or `apply PLAN.jsonl` for bulk work (one
  `{"op","from","to"}` per line, made by a script after you agree a scheme). Every run is one batch with an id, used by
  `files undo` and `files resume`. Add `--dry-run` to see what would happen first.
- **Rules:** nothing is overwritten (`--on-conflict rename` gives `name (2)` instead). `Documents/<mirror>` is off
  limits. Paths outside the roots cannot be named. There is no delete: `trash` moves items to `.Trash (Autograph)/<date>/`
  at the drive root, and `files empty-trash` (a daily job) purges day folders older than 30 days.
- **How:** changes go through the mount (`AUTOGRAPH_ICLOUD_MOUNT`); on an rclone mount a rename is one server-side
  call. Each batch is then checked folder by folder on the live drive with `autograph transfer ls` on
  `AUTOGRAPH_ICLOUD_LIVE` (e.g. `@icloud-drive`). A refused login stops the batch; `files resume BATCH` finishes it.
- **Index:** each success updates the catalog and the text index in place (moved text keeps its extraction), then
  runs `AUTOGRAPH_ICLOUD_INDEX_HOOK` in the background (e.g. to regenerate a summary). If the catalog is busy, the change
  still happens and is logged; the result lists it under `index_behind` and the next refresh catches up. Crawlers
  that write the catalog should commit often so these updates rarely wait.
- **Chat:** calls touching more than 20 items return a preview; `files_apply` runs it. Bigger reorganisations belong
  in Claude Code with `autograph files`.
- **Log:** `<share>/files/ops.db`. `autograph files history` lists batches; `files doctor` checks the mount, the
  catalog, the login, and a write, check and undo in `Documents/_autograph-test/`.
