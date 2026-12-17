"""Shared by the Apple connectors that run on the Mac (notes, reminders): run a JXA script with osascript, write into the
data folder, and the dry-run and fixture switches. Python 3.9 compatible, standard library only.
Test without macOS: AUTOGRAPH_APPLE_FAKE=<dir with one <script>.json per script, e.g. notes_list.json> """
import os, sys, re, json, subprocess, datetime
from autograph.core import settings
REPO = settings.ROOT   # the data folder (AUTOGRAPH_DIR), not this code checkout
DRY = "--dry-run" in sys.argv
FAKE = os.environ.get("AUTOGRAPH_APPLE_FAKE")
TODAY = datetime.date.today().isoformat()
def slug(s, n=60): return (re.sub(r"[^a-z0-9]+", "-", (s or "untitled").lower()).strip("-") or "untitled")[:n]
def jxa(path, *args):
    """Run the JXA script at `path` and return its JSON output."""
    script = os.path.basename(path)
    if FAKE:
        if script == "reminders_add.js": return {"id": "fake-" + slug(json.loads(args[0])["title"]), "list": json.loads(args[0]).get("list", "Reminders")}
        data = json.load(open(os.path.join(FAKE, script.replace(".js", ".json"))))
        if script == "notes_body.js": return {k: v for k, v in data.items() if k in args}
        return data
    r = subprocess.run(["osascript", "-l", "JavaScript", path, *args], capture_output=True, text=True, timeout=1800)
    if r.returncode: raise RuntimeError(f"{script}: {r.stderr.strip()[:300]}")
    return json.loads(r.stdout)
def write(path, text):
    if DRY: print("  [dry-run] would write", os.path.relpath(path, REPO)); return
    os.makedirs(os.path.dirname(path), exist_ok=True); open(path, "w", encoding="utf-8").write(text)
def run(steps):
    """Run (name, fn) steps in order; exit 1 on the first failure."""
    for name, fn in steps:
        try: fn()
        except Exception as e: print(f"ERROR in {name}: {e}", file=sys.stderr); sys.exit(1)
