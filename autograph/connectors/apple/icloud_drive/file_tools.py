"""Chat tools for organising iCloud Drive. Thin wrappers around ops.py (the same core `autograph files` uses), so the
rules, the undo history and the index updates are identical. Looking uses the index first (files_find); changes touch
live iCloud. Calls that would change more than ops.CHAT_LIMIT items return a preview; files_apply runs it.
Bigger reorganisations are meant for Claude Code on the Pi with `autograph files`."""
import base64
import os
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
    if len(data) > 20 * 1024 * 1024:
        raise ValueError("Too large for a chat call (20 MB); use autograph files put on the Pi.")
    return ops.put(a["path"], data, CALLER, a.get("on_conflict", "refuse"))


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
    "files_trash": lambda a: _plan_or_preview([{"op": "trash", "from": p} for p in a["paths"]]),
    "files_apply": lambda a: ops.apply_preview(a["preview"], CALLER, background=True),
    "files_undo": lambda a: ops.undo(a["batch"], CALLER),
    "files_history": lambda a: ops.history(a.get("limit", 20), a.get("batch")),
}
