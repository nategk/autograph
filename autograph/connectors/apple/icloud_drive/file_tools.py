"""Chat tools for organising iCloud Drive. Thin wrappers around ops.py (the same core `autograph files` uses), so the
rules, the undo history and the index updates are identical. Looking uses the index first (files_find); changes touch
live iCloud. Calls that would change more than ops.CHAT_LIMIT items return a preview; files_apply runs it.
Bigger reorganisations are meant for Claude Code on the Pi with `autograph files`."""
import base64
import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path

from autograph.core import settings
from autograph.core.mcp import tool
from autograph.connectors.apple.icloud_drive import ops

CALLER = "chat"
WHERE = (" Paths are relative to iCloud Drive and start with Documents/, Desktop/, Downloads/ or Shortcuts/ (a path without"
         " one means Documents). Documents/Autograph (the notes mirror) is off limits.")
ITEMS = {"type": "array", "maxItems": 200, "items": {"type": "object", "properties": {
    "from": {"type": "string"}, "to": {"type": "string", "description": "Destination. Ending in / (or an existing folder) means into that folder."},
    "on_conflict": {"type": "string", "enum": ["refuse", "rename"]}}, "required": ["from", "to"]}}
PATHS = {"type": "array", "maxItems": 200, "items": {"type": "string"}}

MAX_BYTES = 20 * 1024 * 1024           # files_write: one base64 string in one call
UPLOAD_MAX_BYTES = 100 * 1024 * 1024   # chunked uploads: pieces wait on disk, joined once in memory at finish
MAX_CHUNKS = 10000
UPLOAD_TTL_HOURS = 24
UPLOAD_ID = re.compile(r"u\d{8}-\d{6}-[0-9a-f]{16}")

READ_ONLY = {"files_find", "files_list", "files_stat", "files_history", "files_images"}
TOOLS = [
    tool("files_find", "Find files in the index",
         "Find files in the local iCloud Drive index (fast, no live calls): by folder, extension, name pattern, size, age; "
         "or summarise by folder, extension, year, or likely duplicates (same name and size). Use this first to assess "
         "before organising." + WHERE,
         {"folder": {"type": "string"}, "ext": {"type": "string", "description": "e.g. pdf or jpg,png"},
          "name": {"type": "string", "description": "Name pattern with * and ?"},
          "larger_mb": {"type": "number"}, "smaller_mb": {"type": "number"},
          "older_days": {"type": "integer"}, "newer_days": {"type": "integer"},
          "group": {"type": "string", "enum": ["folder", "parent", "ext", "year", "kind", "tag", "dupes", "exact-dupes", "visual-dupes"],
                    "description": "folder: size of everything beneath each folder; kind, tag: what files are and show; dupes: same name and size; "
                                   "exact-dupes: same contents under any name; visual-dupes: the same picture, also resized or re-saved"},
          "tag": {"type": "string", "description": "What the file shows: screenshot, ui-design, document, diagram, illustration, art, people, place, building, food, object, vehicle, animal, meme"},
          "include_folders": {"type": "boolean"},
          "limit": {"type": "integer", "minimum": 1, "maximum": 200}, "offset": {"type": "integer", "minimum": 0}}),
    tool("files_images", "Find pictures, video and designs by content",
         "Find photos, screenshots, video, slides and design files (Figma, Sketch, Photoshop...) by what they show, from a short "
         "description such as 'whiteboard sketch' or 'red bike' (local model on this machine, may be wrong)." + WHERE,
         {"query": {"type": "string"}, "folder": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 50}}, ("query",)),
    tool("files_list", "List a folder (live)", "List one iCloud Drive folder as it is right now." + WHERE,
         {"folder": {"type": "string"}}, ("folder",)),
    tool("files_stat", "Check paths (live)", "Whether paths exist, with size and date." + WHERE, {"paths": PATHS}, ("paths",)),
    tool("files_move", "Move or rename files",
         f"Move or rename files and folders. Never overwrites. Up to {ops.CHAT_LIMIT} items run now; more return a "
         "preview to show the user, then files_apply. More than 3 items run in the background (check files_history with "
         "the batch id). Returns a batch id for files_undo." + WHERE,
         {"items": ITEMS}, ("items",), read_only=False),
    tool("files_rename", "Rename one item", "Rename a file or folder in place." + WHERE,
         {"path": {"type": "string"}, "new_name": {"type": "string"}}, ("path", "new_name"), read_only=False),
    tool("files_copy", "Copy files", f"Copy files or folders (server-side). Over {ops.CHAT_LIMIT} items returns a preview." + WHERE,
         {"items": ITEMS}, ("items",), read_only=False),
    tool("files_mkdir", "Create folders", "Create folders (parents included)." + WHERE, {"paths": PATHS}, ("paths",), read_only=False),
    tool("files_write", "Save a file to iCloud",
         "Save something made in this chat as a new file (Markdown, text, CSV, or base64 for binary like PDF or PNG, up to "
         "about 20 MB), or export an Autograph note with from_note. Never overwrites unless on_conflict=rename gives it a new "
         "name. Text passes the vault filter." + WHERE,
         {"path": {"type": "string"}, "text": {"type": "string"}, "base64": {"type": "string"},
          "from_note": {"type": "string", "description": "Autograph note path, e.g. projects/plan.md"},
          "on_conflict": {"type": "string", "enum": ["refuse", "rename"]}}, ("path",), read_only=False),
    tool("files_upload_start", "Start a chunked upload",
         "Begin saving a binary file too big for one files_write call: send it in pieces with files_upload_chunk, then "
         "files_upload_finish. Same rules as files_write (new files only unless on_conflict=rename, text "
         "passes the vault filter) but up to about 100 MB. Give size and sha256 (hex, of the whole decoded file) when you know them; finish checks them. "
         f"Unfinished uploads are dropped after {UPLOAD_TTL_HOURS} hours." + WHERE,
         {"path": {"type": "string"}, "size": {"type": "integer", "minimum": 1, "description": "Total bytes of the decoded file"},
          "sha256": {"type": "string", "description": "Hex SHA-256 of the whole decoded file"},
          "total_chunks": {"type": "integer", "minimum": 1, "maximum": MAX_CHUNKS},
          "on_conflict": {"type": "string", "enum": ["refuse", "rename"]}}, ("path",), read_only=False),
    tool("files_upload_chunk", "Send one piece of an upload",
         "Send piece number index (0, 1, 2...) of an upload as base64 (cut the file's bytes into pieces and encode each one; "
         "about 30 KB of base64 per call works well). Pieces can come in any order; resending an index replaces it.",
         {"upload_id": {"type": "string"}, "index": {"type": "integer", "minimum": 0, "maximum": MAX_CHUNKS - 1},
          "base64": {"type": "string"}}, ("upload_id", "index", "base64"), read_only=False),
    tool("files_upload_finish", "Finish an upload",
         "Join the pieces 0..n-1 in order, check size and sha256 if given at start, and save the file to iCloud Drive. If a "
         "piece is missing or a check fails nothing is saved and the pieces are kept, so resend and finish again. cancel=true "
         "drops the upload instead.",
         {"upload_id": {"type": "string"}, "cancel": {"type": "boolean"}}, ("upload_id",), read_only=False),
    tool("files_trash", "Move to trash",
         "Move files or folders to the Autograph trash in iCloud Drive (kept 30 days, files_undo brings them back). "
         "There is no permanent delete." + WHERE, {"paths": PATHS}, ("paths",), read_only=False),
    tool("files_apply", "Run a preview", "Run a preview returned by files_move, files_copy or files_trash, after the user agreed.",
         {"preview": {"type": "string"}}, ("preview",), read_only=False),
    tool("files_undo", "Undo a batch", "Reverse a batch: moves go back, trash comes back, copies and new files go to the trash.",
         {"batch": {"type": "string"}}, ("batch",), read_only=False),
    tool("files_history", "Recent file operations", "Recent batches (or one batch's items) with their ids.",
         {"limit": {"type": "integer", "minimum": 1, "maximum": 100}, "batch": {"type": "string"}}),
]


BACKGROUND_OVER = 3   # iCloud takes a few seconds per item: more than this runs on the Pi while the chat goes on


def _plan_or_preview(plan):
    if len(plan) > ops.CHAT_LIMIT:
        out = ops.preview(plan, CALLER)
        out["next"] = "Show the user this preview. Run it with files_apply only after they agree."
        return out
    if len(plan) > BACKGROUND_OVER:
        return ops.run_plan_background(plan, CALLER)
    return ops.run_plan(plan, CALLER)


def _items(a, op):
    return [dict(op=op, **{"from": i.get("from"), "to": i.get("to")}, on_conflict=i.get("on_conflict", "refuse")) for i in a.get("items") or []]


def find(a):
    mb = lambda k: int(a[k] * 1e6) if a.get(k) is not None else None
    return ops.find(a.get("folder"), a.get("ext"), a.get("name"), mb("larger_mb"), mb("smaller_mb"), a.get("older_days"),
                    a.get("newer_days"), bool(a.get("include_folders")), a.get("limit", 50), a.get("offset", 0), a.get("group"), a.get("tag"))


def write(a):
    sources = [k for k in ("text", "base64", "from_note") if a.get(k) is not None]
    if len(sources) != 1:
        raise ValueError("Give exactly one of text, base64 or from_note.")
    if a.get("text") is not None:
        data = a["text"].encode("utf-8")
    elif a.get("base64") is not None:
        data = base64.b64decode(a["base64"], validate=True)
    else:
        root = Path(settings.ROOT).resolve()
        note = (root / a["from_note"]).resolve()
        if root not in note.parents or not note.is_file() or note.suffix != ".md":
            raise ValueError("Unknown note: use a note path like projects/plan.md")
        data = note.read_bytes()
    if len(data) > MAX_BYTES:
        raise ValueError("Too large for a chat call (20 MB); use autograph files put on the Pi.")
    return ops.put(a["path"], data, CALLER, a.get("on_conflict", "refuse"))


# chunked uploads: pieces wait on the Pi's disk (not in memory) under STATE/uploads/<id>/, one file per index
def _uploads():
    d = ops.STATE / "uploads"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d


def _upload(uid):
    if not isinstance(uid, str) or not UPLOAD_ID.fullmatch(uid) or not (_uploads() / uid / "upload.json").is_file():
        raise ValueError(f"Unknown upload {uid!r} (finished, cancelled, or older than {UPLOAD_TTL_HOURS} hours): start again")
    d = _uploads() / uid
    return d, json.loads((d / "upload.json").read_text())


def _expire_uploads():
    cutoff = time.time() - UPLOAD_TTL_HOURS * 3600
    for d in _uploads().iterdir():
        try:
            if d.is_dir() and d.stat().st_mtime < cutoff:
                shutil.rmtree(d)
        except OSError:
            pass


def upload_start(a):
    dst = ops.check_path(a["path"], "path")                 # same root / mirror rules as files_write, checked up front
    on_conflict = a.get("on_conflict", "refuse")
    if on_conflict not in ("refuse", "rename"):
        raise ValueError("on_conflict must be refuse or rename")
    if on_conflict == "refuse" and os.path.lexists(ops.on_mount(dst)):
        raise FileExistsError(f"{dst} exists (nothing is overwritten; use on_conflict=rename)")
    size, digest = a.get("size"), a.get("sha256")
    if size is not None and not 0 < int(size) <= UPLOAD_MAX_BYTES:
        raise ValueError("Too large for a chat upload (100 MB); use autograph files put on the Pi.")
    if digest is not None:
        digest = digest.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("sha256 must be 64 hex characters")
    _expire_uploads()
    uid = "u" + ops.new_id("u")[1:16] + "-" + os.urandom(8).hex()
    d = _uploads() / uid
    d.mkdir(mode=0o700)
    meta = dict(path=dst, on_conflict=on_conflict, size=size, sha256=digest, total_chunks=a.get("total_chunks"), started=time.time())
    (d / "upload.json").write_text(json.dumps(meta))
    return dict(upload_id=uid, path=dst, next="Send pieces with files_upload_chunk(upload_id, index, base64) from index 0, "
                "then files_upload_finish(upload_id).")


def _received(d):
    return {int(f.name): f.stat().st_size for f in d.iterdir() if f.name.isdigit()}


def upload_chunk(a):
    d, meta = _upload(a["upload_id"])
    i = int(a["index"])
    if meta.get("total_chunks") and i >= meta["total_chunks"]:
        raise ValueError(f"index {i} is past total_chunks={meta['total_chunks']} (indexes start at 0)")
    data = base64.b64decode(a["base64"], validate=True)
    if not data:
        raise ValueError("Empty piece")
    got = _received(d)
    if sum(got.values()) - got.get(i, 0) + len(data) > UPLOAD_MAX_BYTES:
        raise ValueError("The pieces add up to more than 100 MB; use autograph files put on the Pi.")
    tmp = d / f".{i}.part"
    tmp.write_bytes(data)
    os.replace(tmp, d / str(i))
    os.utime(d)                                             # keeps an active upload from expiring
    got[i] = len(data)
    return dict(upload_id=a["upload_id"], index=i, bytes=len(data), received_chunks=len(got), received_bytes=sum(got.values()))


def upload_finish(a):
    d, meta = _upload(a["upload_id"])
    if a.get("cancel"):
        shutil.rmtree(d)
        return dict(upload_id=a["upload_id"], cancelled=True)
    got = _received(d)
    n = meta.get("total_chunks") or (max(got) + 1 if got else 0)
    missing = [i for i in range(n) if i not in got]
    if not got or missing:
        raise ValueError(f"Missing pieces {missing[:50] or [0]} of {n or '?'}: send them with files_upload_chunk, then finish again")
    extra = sorted(i for i in got if i >= n)
    if extra:
        raise ValueError(f"Pieces {extra[:50]} are past total_chunks={n}")
    data = b"".join((d / str(i)).read_bytes() for i in range(n))
    if meta.get("size") is not None and len(data) != meta["size"]:
        raise ValueError(f"Size mismatch: received {len(data)} bytes, expected {meta['size']}; check or resend pieces, then finish again")
    actual = hashlib.sha256(data).hexdigest()
    if meta.get("sha256") and actual != meta["sha256"]:
        raise ValueError(f"sha256 mismatch: received {actual}, expected {meta['sha256']}; check or resend pieces, then finish again")
    out = ops.put(meta["path"], data, CALLER, meta["on_conflict"])
    shutil.rmtree(d, ignore_errors=True)
    out.update(sha256=actual, chunks=n)
    return out


HANDLERS = {
    "files_find": find,
    "files_images": lambda a: ops.find_images(a["query"], a.get("folder"), a.get("limit", 20)),
    "files_list": lambda a: ops.ls(a["folder"]),
    "files_stat": lambda a: ops.stat(a["paths"]),
    "files_move": lambda a: _plan_or_preview(_items(a, "mv")),
    "files_rename": lambda a: ops.run_plan([{"op": "rename", "from": a["path"], "to": a["new_name"]}], CALLER),
    "files_copy": lambda a: _plan_or_preview(_items(a, "cp")),
    "files_mkdir": lambda a: _plan_or_preview([{"op": "mkdir", "to": p} for p in a["paths"]]),
    "files_write": write,
    "files_upload_start": upload_start,
    "files_upload_chunk": upload_chunk,
    "files_upload_finish": upload_finish,
    "files_trash": lambda a: _plan_or_preview([{"op": "trash", "from": p} for p in a["paths"]]),
    "files_apply": lambda a: ops.apply_preview(a["preview"], CALLER, background=True),
    "files_undo": lambda a: ops.undo(a["batch"], CALLER),
    "files_history": lambda a: ops.history(a.get("limit", 20), a.get("batch")),
}
