"""Folder -> the file catalog (AUTOGRAPH_ICLOUD_DB), for a machine where iCloud Drive is a folder: a Mac, a mount, a copy.

  autograph run apple-icloud-drive crawl --source "$HOME/Library/Mobile Documents/com~apple~CloudDocs"
Lists names, sizes and dates only, so files kept in the cloud are not downloaded. Safe to repeat as often as wanted: it
updates what changed, keeps first_seen, and refuses to drop more than a quarter of the catalog without --force. A machine
that reaches iCloud another way can fill the same table with its own crawler; everything else only reads the table."""
from autograph.core import settings
import argparse
import contextlib
import datetime as dt
import os
from pathlib import Path
import sqlite3
import sys

from .paths import ROOTS, in_mirror, split

DB = Path(os.environ.get("AUTOGRAPH_ICLOUD_DB") or Path(settings.SHARE) / "icloud-index" / "icloud.db")
PACKAGES = (".key", ".pages", ".numbers", ".graffle", ".rtfd", ".sketch", ".band", ".xd", ".afdesign")     # folders macOS shows as one file
SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, name TEXT NOT NULL, parent TEXT NOT NULL, top_level TEXT NOT NULL,
 is_dir INTEGER NOT NULL, size INTEGER NOT NULL DEFAULT 0, extension TEXT, mime_type TEXT, mod_time TEXT, first_seen TEXT NOT NULL,
 last_seen TEXT NOT NULL, root TEXT NOT NULL DEFAULT 'Documents');
CREATE INDEX IF NOT EXISTS idx_files_top_level ON files(top_level);
CREATE INDEX IF NOT EXISTS idx_files_parent ON files(parent);
CREATE INDEX IF NOT EXISTS idx_files_extension ON files(extension);
CREATE INDEX IF NOT EXISTS idx_files_size ON files(size);
CREATE INDEX IF NOT EXISTS idx_files_mod_time ON files(mod_time);
CREATE INDEX IF NOT EXISTS idx_files_name ON files(name);
CREATE INDEX IF NOT EXISTS idx_files_root ON files(root, top_level);
CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(name, path, content='files', content_rowid='rowid');
CREATE TRIGGER IF NOT EXISTS files_ai AFTER INSERT ON files BEGIN INSERT INTO files_fts(rowid,name,path) VALUES(new.rowid,new.name,new.path); END;
CREATE TRIGGER IF NOT EXISTS files_ad AFTER DELETE ON files BEGIN INSERT INTO files_fts(files_fts,rowid,name,path) VALUES('delete',old.rowid,old.name,old.path); END;
CREATE TRIGGER IF NOT EXISTS files_au AFTER UPDATE OF name, path ON files BEGIN
 INSERT INTO files_fts(files_fts,rowid,name,path) VALUES('delete',old.rowid,old.name,old.path);
 INSERT INTO files_fts(rowid,name,path) VALUES(new.rowid,new.name,new.path); END;
"""


def package_size(folder):
    return sum(os.lstat(os.path.join(d, f)).st_size for d, _, fs in os.walk(folder) for f in fs)


def walk(source):
    """(path, is_dir, size, modified) below every root, without following links or opening files."""
    todo = [r for r in ROOTS if (source / r).is_dir()]
    while todo:
        folder = todo.pop()
        with os.scandir(source / folder) as entries:
            for e in entries:
                path = f"{folder}/{e.name}"
                if e.is_symlink() or in_mirror(path) and e.is_dir():
                    continue
                st = e.stat(follow_symlinks=False)
                when = dt.datetime.fromtimestamp(int(st.st_mtime), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                is_dir = e.is_dir()
                if is_dir and e.name.lower().endswith(PACKAGES):
                    yield path, 0, package_size(e.path), when
                    continue
                if is_dir:
                    todo.append(path)
                yield path, int(is_dir), 0 if is_dir else st.st_size, when


def crawl(source, db=DB, force=False):
    source = Path(os.path.expanduser(source))
    if not any((source / r).is_dir() for r in ROOTS):
        raise RuntimeError(f"none of {', '.join(ROOTS)} is in {source}")
    db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with contextlib.closing(sqlite3.connect(db, timeout=60)) as c:
        c.executescript(SCHEMA)
        c.execute("CREATE TEMP TABLE found(path TEXT PRIMARY KEY, is_dir, size, mod_time)")
        c.executemany("INSERT OR IGNORE INTO found VALUES(?,?,?,?)", walk(source))
        new, old = (c.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("found", "files"))
        if new < old * .75 and not force:
            raise RuntimeError(f"the listing has {new} entries and the catalog {old}: not replacing it (--force if this is right)")
        with c:
            gone = c.execute("DELETE FROM files WHERE path NOT IN (SELECT path FROM found)").rowcount
            changed = c.execute("""UPDATE files SET size=f.size, mod_time=f.mod_time, is_dir=f.is_dir, last_seen=? FROM found f
                WHERE f.path=files.path AND (f.size!=files.size OR f.mod_time IS NOT files.mod_time OR f.is_dir!=files.is_dir)""", (stamp,)).rowcount
            added = c.execute("SELECT f.* FROM found f LEFT JOIN files x ON x.path=f.path WHERE x.path IS NULL").fetchall()
            for path, is_dir, size, when in added:
                root, top, parent = split(path)
                name = path.rsplit("/", 1)[-1]
                ext = name.rsplit(".", 1)[-1].lower() if not is_dir and "." in name.strip(".") else None
                c.execute("INSERT INTO files VALUES(?,?,?,?,?,?,?,NULL,?,?,?,?)", (path, name, parent, top, is_dir, size, ext, when, stamp, stamp, root))
    return dict(entries=new, added=len(added), changed=changed, gone=gone)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="autograph run apple-icloud-drive crawl")
    ap.add_argument("--source", default=os.environ.get("AUTOGRAPH_ICLOUD_SOURCE"))
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    if not a.source:
        sys.exit("crawl: say where iCloud Drive is with --source or AUTOGRAPH_ICLOUD_SOURCE")
    try:
        print(crawl(a.source, force=a.force))
    except RuntimeError as e:
        sys.exit(f"crawl: {e}")


if __name__ == "__main__":
    main()
