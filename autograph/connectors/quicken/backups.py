"""Copy Quicken's automatic backups into AUTOGRAPH_SHARE/quicken/backups and keep every one.

The source is AUTOGRAPH_QUICKEN_BACKUPS: a local folder, or an rclone path such as `remote:Folder/Automatic Backups`.
Nothing is ever written to or deleted from the source; rclone runs `copy --ignore-existing`, never `sync`.
Quicken prunes its own backups past its Keep limit, so this archive is the only full history."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from autograph.core import settings

BACKUP_GLOBS = ("*.quickenbackup", "*.quicken.zip", "*.zip")
ARCHIVE = Path(settings.SHARE) / "quicken" / "backups"


def source() -> str | None:
    return os.environ.get("AUTOGRAPH_QUICKEN_BACKUPS") or None


def _is_rclone(src: str) -> bool:
    return ":" in src and not os.path.exists(os.path.expanduser(src))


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


def archive_rclone(remote: str, dest_dir: str | os.PathLike = ARCHIVE) -> list[str]:
    dest = Path(dest_dir).expanduser()
    dest.mkdir(parents=True, exist_ok=True)
    before = {p.name for p in dest.iterdir()}
    subprocess.run(["rclone", "copy", "--ignore-existing", "--include", "*.quickenbackup", "--include", "*.zip",
                    remote, str(dest)], check=True)
    return sorted(p.name for p in dest.iterdir() if p.name not in before)


def newest(dir_: str | os.PathLike = ARCHIVE) -> Path | None:
    d = Path(dir_).expanduser()
    if not d.is_dir():
        return None
    files = [f for g in BACKUP_GLOBS for f in d.glob(g) if f.is_file()]
    return max(files, key=lambda f: (f.stat().st_mtime, f.name), default=None)


def main(argv=None) -> int:
    src = source()
    if not src:
        print("AUTOGRAPH_QUICKEN_BACKUPS is not set; nothing to copy.", file=sys.stderr)
        return 1
    copied = archive_rclone(src) if _is_rclone(src) else archive_new(src)
    total = len(list(ARCHIVE.glob("*"))) if ARCHIVE.is_dir() else 0
    print(f"quicken: {len(copied)} new backup(s), {total} kept")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
