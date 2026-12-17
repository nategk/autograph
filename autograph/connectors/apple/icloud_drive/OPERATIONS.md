# iCloud Drive document search: operations

The index reads documents from a folder. Where that folder comes from is the setup's choice: a synced iCloud Drive
folder on a Mac, a mount, or a location served by `autograph transfer serve` (for example `@icloud-documents` as an
rclone remote). The indexer never writes to the source and downloads into unnamed temporary files.

- `<share>/files/index.db` stores text, FTS5 entries, content hashes and per-path progress. The SQLite WAL and SHM
  files belong to it.
- `<share>/icloud-index/icloud.db` (or `AUTOGRAPH_ICLOUD_DB`) is the filename and path catalog. It is built by a
  separate crawler that is not part of this repository yet.
- `<share>/files/progress.json` holds recent counters. The `files_status` tool queries live counts.
- The hub serves `files_search`, `files_read` and `files_status` as read-only tools. They open local databases
  read-only and never fetch live data. Keep the database folder outside git and the mirror.
- Supported text sources include PDFs with embedded text, DOCX, PPTX, XLSX, CSV, Markdown, TXT and basic RTF. Scans,
  images, legacy Office and iWork files remain searchable by path. No OCR. The mirror folder
  (`AUTOGRAPH_ICLOUD_FOLDER`) is excluded. Extracted text passes through the vault detector with local masking.

## Operation

Only changed paths in the catalog need work. The worker saves each file atomically and retries issues with increasing
delays. A matching size and modification time across the catalog, the read and a second look are required. A shrinkage
over 25 percent stops reconciliation for review. A file over 512 MiB, very large decompressed XML or text, or a locked
document can remain in retry status.

On a small machine, run it under `deploy/linux/autograph-icloud-index.service`: it sets a CPU quota, nice 19, idle I/O
and memory ceilings, and `AUTOGRAPH_ICLOUD_INDEX_MEMORY` caps the Python process. Loosen them on bigger machines.

Check status

    cat ~/.local/share/autograph/files/progress.json
    systemctl --user status autograph-icloud-index.service

Pause it with `systemctl --user disable --now autograph-icloud-index.service`, and disable its job in
`_meta/jobs.toml` if you have one. Do not copy a live SQLite database without its WAL; use SQLite backup.
