# iCloud Documents search on the Pi

The Pi’s rclone connection to iCloud supports reads and writes. Autograph uses it directly to sync Markdown in both directions between the data folder and iCloud Documents/<AUTOGRAPH_ICLOUD_FOLDER>. The separate ~/icloud mount is read-only.

The document indexer runs its own read-only rclone process over a private Unix socket under the worker’s resource limits. Downloads use unnamed temporary files on the Pi. Both SQLite databases live on the Pi’s NVMe drive. The indexer leaves the originals in iCloud unchanged.

- ~/.local/share/autograph/files/index.db stores text, FTS5 entries, content hashes and per-path progress. The SQLite WAL and SHM files belong to it.
- ~/.local/share/autograph/icloud-index/icloud.db (or AUTOGRAPH_ICLOUD_DB) is the filename and path catalog. It is built by a separate crawler that is not part of this repository yet.
- ~/.local/share/autograph/files/progress.json holds recent counters. The files_status tool queries live counts.
- The hub serves files_search, files_read and files_status as read-only tools. Connected clients can search personal documents. The tools open local databases read-only and never fetch live data. Keep the private database directory outside Git and iCloud.
- Supported text sources include PDFs with embedded text, DOCX, PPTX, XLSX, CSV, Markdown, TXT and basic RTF. Scans, images, legacy Office and iWork files remain searchable by path. No OCR. The Autograph mirror folder is excluded. Extracted text passes through the vault detector with local masking. Check originals for accuracy and formatting.

## Operation

The Autograph scheduler checks hourly at minute 17. Only changed paths in the catalog need work. The catalog itself refreshes daily and weekly. The worker also starts at user service startup and resumes a long import in three-hour runs. It saves each file atomically and retries issues with increasing delays. A matching size and modification time across the catalog, download and second listing are required. A shrinkage over 25 percent stops reconciliation for review. A file over 512 MiB, very large decompressed XML or text, or a locked document can remain in retry status. Each retry is tracked in the docs table. Duplicate file bytes share one body. File status and text both depend on the latest local catalog.

The Pi has four cores. A 180 percent CPU quota, nice 19 and idle I/O are set on the user unit. The kernel disables the memory controller. Hard address-space ceilings are 1792 MiB for rclone and 896 MiB each for Python and the sole optional pdftotext child. All download threads share Python's limit. MemoryMax is also set for hosts with memory accounting. No reboot or kernel change is needed.

Check status locally

    cat ~/.local/share/autograph/files/progress.json
    systemctl --user status autograph-icloud-index.service
    journalctl --user -u autograph-icloud-index.service -n 10 --no-pager

Resume immediately

    systemctl --user start autograph-icloud-index.service

For a lasting pause, set enabled = false in the icloud-document-text block of _meta/jobs.toml, then stop and disable the unit

    systemctl --user disable --now autograph-icloud-index.service

Restore the scheduler entry and re-enable the unit to resume. Do not copy a live SQLite database without its WAL. Use SQLite backup if needed.
