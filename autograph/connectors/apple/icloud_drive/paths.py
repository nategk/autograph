"""Paths in the iCloud Drive catalog: relative to the iCloud Drive root, starting with one of ROOTS
(`Documents/Finance/x.pdf`, `Desktop/notes.txt`). The catalog's `root` column is the first segment and `top_level` the
second (or the file's own name for loose files directly in a root). Older callers used paths relative to Documents;
`normalize` still accepts those."""
import os
import re

from autograph.core import settings

ROOTS = tuple(r.strip() for r in (os.environ.get("AUTOGRAPH_ICLOUD_ROOTS") or "Documents,Desktop,Downloads,Shortcuts").split(",") if r.strip())
MIRROR = re.sub(r"[^A-Za-z0-9 _.-]", "", settings.ICLOUD_FOLDER)   # the Autograph mirror folder, never indexed or changed
MIRROR_PATH = "Documents/" + MIRROR
TRASH = ".Trash (Autograph)"   # at the iCloud Drive root, outside every root: only `files undo` and the trash job touch it

# SQL fragment (catalog alias f) that leaves out the mirror
NOT_MIRROR = f"NOT (f.root='Documents' AND f.top_level='{MIRROR}')"


def valid(path):
    return isinstance(path, str) and 0 < len(path) <= 4096 and not any(t in ("", ".", "..") for t in path.split("/"))


def normalize(path):
    """'Finance/x.pdf' -> 'Documents/Finance/x.pdf'; 'Desktop/x' stays. Raises ValueError for a bad path."""
    path = (path or "").strip().strip("/")
    if not valid(path):
        raise ValueError("Use a path relative to iCloud Drive, such as Documents/Finance/statement.pdf.")
    return path if path.split("/", 1)[0] in ROOTS else "Documents/" + path


def split(path):
    """-> (root, top_level, parent) for a catalog row."""
    parts = path.split("/")
    return parts[0], (parts[1] if len(parts) > 1 else ""), "/".join(parts[:-1])


def in_mirror(path):
    return path == MIRROR_PATH or path.startswith(MIRROR_PATH + "/")
