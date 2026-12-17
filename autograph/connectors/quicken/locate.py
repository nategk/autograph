"""Find the SQLite `data` file inside a .quicken bundle, a .quickenbackup, or a bare file.

Everything is copied into a private work dir first, so the source is never opened for
writing and never locked.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import zipfile
from pathlib import Path

SQLITE_MAGIC = b"SQLite format 3\x00"
SIDE_FILES = ("-wal", "-shm")


def _copy_data_with_sidecars(data: Path, dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / "data"
    shutil.copy2(data, out)
    for suffix in SIDE_FILES:
        side = data.with_name(data.name + suffix)
        if side.exists():
            shutil.copy2(side, dest_dir / ("data" + suffix))
    return out


def _find_data_in_dir(root: Path) -> Path | None:
    direct = root / "data"
    if direct.is_file():
        return direct
    for p in sorted(root.rglob("data")):
        if p.is_file() and p.parent.suffix == ".quicken":
            return p
    for p in sorted(root.rglob("data")):
        if p.is_file():
            return p
    return None


def snapshot(source: str | os.PathLike, work_dir: str | os.PathLike | None = None) -> Path:
    """Copy the database out of `source` and return the path of the private copy."""
    src = Path(source).expanduser()
    work = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="qbridge-"))
    work.mkdir(parents=True, exist_ok=True)

    if src.is_dir():
        data = _find_data_in_dir(src)
        if data is None:
            raise FileNotFoundError(f"no 'data' file inside bundle {src.name}")
        return _copy_data_with_sidecars(data, work)

    if not src.is_file():
        raise FileNotFoundError(str(src))

    if zipfile.is_zipfile(src):
        unpack = work / "unpacked"
        with zipfile.ZipFile(src) as zf:
            for member in zf.infolist():
                target = (unpack / member.filename).resolve()
                if not str(target).startswith(str(unpack.resolve())):
                    raise ValueError("backup archive has an unsafe path; refusing")
            zf.extractall(unpack)
        data = _find_data_in_dir(unpack)
        if data is None:
            raise FileNotFoundError(f"no 'data' file inside archive {src.name}")
        return _copy_data_with_sidecars(data, work / "db")

    return _copy_data_with_sidecars(src, work)


def header_kind(data: Path) -> str:
    """'sqlite' for a plain SQLite file, 'other' for anything else (likely encrypted)."""
    with open(data, "rb") as f:
        head = f.read(16)
    return "sqlite" if head == SQLITE_MAGIC else "other"
