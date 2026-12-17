#!/usr/bin/env python3
"""File Messages exports into the data folder: inbox -> data/messages/, then the vault filter. Runs wherever the
data folder and the index live; it never knows how the files arrived (a transfer from another machine, or the same one).

Safety, in order, every run:
  1. Refuses to file anything unless git ignores data/messages/, so texts can never be committed or pushed.
  2. Takes only names the export writes (<chat>--<id>/<YYYY>-<MM>.md and _index.md); skips anything still being copied
     (hidden files, *.tmp, *.partial) and rejects any other path.
  3. Files them (folder mode 700), runs the vault filter on exactly those files, and only then removes them from the
     inbox. If the filter fails, the inbox keeps them and the next run tries again (fail-closed). Values are never logged.
Usage: autograph run apple-messages ingest [--inbox DIR]     (default AUTOGRAPH_SHARE/inbox/apple-messages)"""
from autograph.core import settings
import argparse, os, re, shutil, subprocess, sys

DEST_REL = "data/messages"
MONTH = re.compile(r"^[a-z0-9-]{1,60}--[0-9a-f]{6}/\d{4}-\d{2}\.md$")
SKIP = (".tmp", ".partial", ".transfer-tmp")


def log(*a): print(*a, flush=True)


def ignored(root):
    r = subprocess.run(["git", "-C", root, "check-ignore", "-q", f"{DEST_REL}/x.md"], capture_output=True)
    return r.returncode == 0


def arrived(inbox):
    """(good, rejected): relative paths ready to file, and names this connector never writes."""
    good, bad = [], []
    for folder, dirs, files in os.walk(inbox):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for f in files:
            if f.startswith(".") or f.endswith(SKIP):
                continue
            rel = os.path.relpath(os.path.join(folder, f), inbox).replace(os.sep, "/")
            (good if rel == "_index.md" or MONTH.match(rel) else bad).append(rel)
    return sorted(good), sorted(bad)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="autograph run apple-messages ingest")
    ap.add_argument("--inbox", default=os.path.join(settings.SHARE, "inbox", "apple-messages"))
    a = ap.parse_args(argv)
    root = settings.ROOT
    if not os.path.isdir(a.inbox):
        log("nothing to file: inbox does not exist yet"); return 0
    if not ignored(root):
        log(f"refused: git does not ignore {DEST_REL}/ in the data folder; add it to .gitignore first"); return 1
    good, bad = arrived(a.inbox)
    for rel in bad:
        log(f"left in the inbox (not a Messages export name): {rel}")
    if not good:
        log("nothing to file"); return 1 if bad else 0
    dest = os.path.join(root, DEST_REL)
    os.makedirs(dest, mode=0o700, exist_ok=True); os.chmod(dest, 0o700)
    for rel in good:
        src, dst = os.path.join(a.inbox, rel), os.path.join(dest, rel)
        os.makedirs(os.path.dirname(dst), mode=0o700, exist_ok=True)
        shutil.copyfile(src, dst + ".tmp"); os.replace(dst + ".tmp", dst)
    months = [f"{DEST_REL}/{rel}" for rel in good if rel != "_index.md"]
    if months:
        r = subprocess.run(settings.command("vault", "scrub", "--apply", *months), cwd=root, capture_output=True, text=True)
        if r.returncode:
            log("vault filter failed; the inbox keeps these files and the next run tries again")
            return 1
        m = re.search(r"vault filter: (\d+) value", r.stdout)
        if m and int(m.group(1)):
            log(f"vault filter: {m.group(1)} value(s) replaced with Keychain pointers (counts only)")
        subprocess.run(settings.command("vault", "triage"), cwd=root, capture_output=True)
    for rel in good:
        os.remove(os.path.join(a.inbox, rel))
    for folder, dirs, files in os.walk(a.inbox, topdown=False):
        if folder != a.inbox and not os.listdir(folder):
            os.rmdir(folder)
    log(f"filed {len(good)} file(s) under {DEST_REL}/")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
