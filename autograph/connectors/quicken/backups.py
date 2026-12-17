"""Keep every Quicken automatic backup in AUTOGRAPH_SHARE/quicken/backups (the archive this connector reads).

Quicken prunes its own backups past its Keep limit, so this archive is the only full history.
If AUTOGRAPH_QUICKEN_BACKUPS names a local folder (Quicken's Automatic Backups folder, or a synced copy of it), new
backups are copied from it; nothing is ever written to or deleted from that folder. When the backups live somewhere
else, the setup's jobs.toml fills the archive with `autograph transfer copy @quicken-backups ... --ignore-existing`
and this command just reports what is kept. This module never knows how a file got here."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from autograph.core import settings

BACKUP_GLOBS = ("*.quickenbackup", "*.quicken.zip", "*.zip")
ARCHIVE = Path(settings.SHARE) / "quicken" / "backups"


def source() -> str | None:
    return os.environ.get("AUTOGRAPH_QUICKEN_BACKUPS") or None


def archive_new(src_dir: str, dest_dir: str | os.PathLike = ARCHIVE) -> list[str]:
    """Copy backups from a local src_dir that dest_dir doesn't have yet. Never writes to src_dir."""
    src, dest = Path(src_dir).expanduser(), Path(dest_dir).expanduser()
    dest.mkdir(parents=True, exist_ok=True)
    copied, seen = [], set()
    for g in BACKUP_GLOBS:
        for f in sorted(src.glob(g)):
            if f in seen or not f.is_file():
                continue
            seen.add(f)
            target = dest / f.name
            if target.exists() and target.stat().st_size == f.stat().st_size:
                continue
            tmp = target.with_name(target.name + ".part")
            shutil.copy2(f, tmp)
            tmp.rename(target)
            copied.append(f.name)
    return copied


def newest(dir_: str | os.PathLike = ARCHIVE) -> Path | None:
    d = Path(dir_).expanduser()
    if not d.is_dir():
        return None
    files = [f for g in BACKUP_GLOBS for f in d.glob(g) if f.is_file()]
    return max(files, key=lambda f: (f.stat().st_mtime, f.name), default=None)


def main(argv=None) -> int:
    src = source()
    copied = []
    if src:
        if not Path(src).expanduser().is_dir():
            print("AUTOGRAPH_QUICKEN_BACKUPS must be a folder on this machine; use `autograph transfer copy` to bring remote backups here.", file=sys.stderr)
            return 1
        copied = archive_new(src)
    total = len(list(ARCHIVE.glob("*"))) if ARCHIVE.is_dir() else 0
    print(f"quicken: {len(copied)} new backup(s), {total} kept")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
