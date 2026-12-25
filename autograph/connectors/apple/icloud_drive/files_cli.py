"""autograph files: look at and organise iCloud Drive (Documents, Desktop, Downloads, Shortcuts) from the Pi.

Look (from the index, fast, no iCloud calls):
  autograph files find [--in FOLDER] [--ext pdf,jpg] [--name 'IMG_*'] [--larger 10M] [--older 90] [--newer 7]
                       [--group folder|parent|ext|year|kind|tag|dupes|exact-dupes|visual-dupes] [--tag screenshot] [--limit N] [--json]
  autograph files images "red bike" [--in FOLDER]      pictures, video and designs by what they show
Look (live iCloud):
  autograph files ls FOLDER          autograph files stat PATH...
Change (each run is one batch with an id; nothing is overwritten; nothing is deleted):
  autograph files mv SRC... DEST     (DEST ending in / or an existing folder: into it; else a rename/move to DEST)
  autograph files rename PATH NEWNAME
  autograph files cp SRC... DEST
  autograph files mkdir FOLDER...
  autograph files put PATH [--from LOCALFILE]   (stdin when no --from)
  autograph files trash PATH...      (to `.Trash (Autograph)/<date>/`; emptied after 30 days)
  autograph files apply PLAN.jsonl   one {"op":"mv|cp|rename|mkdir|trash","from":...,"to":...} per line
  add --dry-run to any change to see what would happen; --on-conflict rename to get "name (2)" instead of refusing
Afterwards:
  autograph files history [-n 20] [--batch ID]     autograph files undo BATCH     autograph files resume BATCH
  autograph files empty-trash [--days 30] [--dry-run]     autograph files doctor [--offline]
Paths are relative to iCloud Drive (Documents/Finance/x.pdf); a path without a root folder means Documents."""
import argparse
import json
import os
import sys

from autograph.connectors.apple.icloud_drive import ops


def size_arg(s):
    s = s.strip().upper()
    mult = {"K": 1e3, "M": 1e6, "G": 1e9}.get(s[-1:], 1)
    return int(float(s[:-1] if s[-1:] in "KMG" else s) * mult)


def human(n):
    n = n or 0
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000


def show(obj, as_json):
    if as_json or not isinstance(obj, dict):
        print(json.dumps(obj, indent=1, ensure_ascii=False))
        return
    print(json.dumps(obj, indent=1, ensure_ascii=False))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__); return 0
    cmd, rest = argv[0], argv[1:]
    caller = os.environ.get("AUTOGRAPH_FILES_CALLER") or ("claude-code" if os.environ.get("CLAUDECODE") else "cli")
    ap = argparse.ArgumentParser(prog=f"autograph files {cmd}")
    ap.add_argument("--json", action="store_true")
    if cmd == "find":
        ap.add_argument("--in", dest="folder"); ap.add_argument("--ext"); ap.add_argument("--name")
        ap.add_argument("--larger", type=size_arg); ap.add_argument("--smaller", type=size_arg)
        ap.add_argument("--older", type=int, help="days"); ap.add_argument("--newer", type=int, help="days")
        ap.add_argument("--dirs", action="store_true"); ap.add_argument("--group", choices=["folder", "parent", "ext", "year", "kind", "tag", "dupes", "exact-dupes", "visual-dupes"])
        ap.add_argument("--tag", help="what files show: screenshot, document, people, place, ...")
        ap.add_argument("--limit", type=int, default=200); ap.add_argument("--offset", type=int, default=0)
        a = ap.parse_args(rest)
        r = ops.find(a.folder, a.ext, a.name, a.larger, a.smaller, a.older, a.newer, a.dirs, a.limit, a.offset, a.group, a.tag)
        if a.json:
            show(r, True); return 0
        print(f"{r['matches']} matches, {human(r['bytes'])} (from the index)")
        for row in r["rows"]:
            if a.group == "dupes":
                print(f"{row['n']}x {human(row['size'])}  {row['name']}\n    " + row["paths"].replace(" | ", "\n    "))
            elif a.group in ("visual-dupes", "exact-dupes"):
                print(f"{row['n']}x {human(row['bytes'])}\n    " + row["paths"].replace(" | ", "\n    "))
            elif a.group:
                k = row.get("folder") or row.get("parent") or row.get("kind") or row.get("tag") or row.get("ext") or row.get("year")
                print(f"{row['n']:>7}  {human(row['bytes']):>9}  {k}")
            else:
                print(f"{human(row['size']):>9}  {(row['mod_time'] or '')[:10]}  {row['path']}{'/' if row['is_dir'] else ''}")
        if r.get("more"):
            print(f"... more: --offset {a.offset + a.limit}")
        return 0
    if cmd == "images":
        ap.add_argument("query"); ap.add_argument("--in", dest="folder"); ap.add_argument("--limit", type=int, default=20)
        a = ap.parse_args(rest)
        rows = ops.find_images(a.query, a.folder, a.limit)
        if a.json:
            show(rows, True)
        else:
            for r in rows:
                print(f"{r['score']:.3f}  {r['tag'] or '':<12} {r['path']}" + (f"  (+{len(r['copies'])} copies)" if r.get("copies") else ""))
        return 0
    if cmd == "ls":
        ap.add_argument("folder", nargs="?", default="Documents"); a = ap.parse_args(rest)
        rows = ops.ls(a.folder)
        if a.json:
            show(rows, True)
        else:
            for e in rows:
                print(f"{'' if e['dir'] else human(e['size']):>9}  {(e['modified'] or '')[:10]}  {e['name']}{'/' if e['dir'] else ''}")
        return 0
    if cmd == "stat":
        ap.add_argument("paths", nargs="+"); a = ap.parse_args(rest)
        show(ops.stat(a.paths), True); return 0
    if cmd in ("mv", "cp", "rename", "mkdir", "trash", "apply"):
        ap.add_argument("--dry-run", action="store_true")
        ap.add_argument("--on-conflict", choices=["refuse", "rename"], default="refuse")
        ap.add_argument("args", nargs="+")
        a = ap.parse_args(rest)
        if cmd == "apply":
            plan = []
            for f in a.args:
                with (sys.stdin if f == "-" else open(f)) as fh:
                    plan += [json.loads(line) for line in fh if line.strip()]
        elif cmd in ("mv", "cp"):
            if len(a.args) < 2:
                ap.error("give SRC... DEST")
            *srcs, dest = a.args
            if len(srcs) > 1 and not dest.endswith("/"):
                dest += "/"
            plan = [{"op": cmd, "from": s, "to": dest} for s in srcs]
        elif cmd == "rename":
            if len(a.args) != 2:
                ap.error("give PATH NEWNAME")
            plan = [{"op": "rename", "from": a.args[0], "to": a.args[1]}]
        elif cmd == "mkdir":
            plan = [{"op": "mkdir", "to": p} for p in a.args]
        else:
            plan = [{"op": "trash", "from": p} for p in a.args]
        for p in plan:
            p.setdefault("on_conflict", a.on_conflict)
        show(ops.run_plan(plan, caller, a.dry_run), a.json); return 0
    if cmd == "put":
        ap.add_argument("path"); ap.add_argument("--from", dest="src")
        ap.add_argument("--on-conflict", choices=["refuse", "rename"], default="refuse")
        a = ap.parse_args(rest)
        data = open(a.src, "rb").read() if a.src else sys.stdin.buffer.read()
        show(ops.put(a.path, data, caller, a.on_conflict), a.json); return 0
    if cmd in ("undo", "resume"):
        ap.add_argument("batch"); a = ap.parse_args(rest)
        show((ops.undo if cmd == "undo" else ops.resume)(a.batch, caller), a.json); return 0
    if cmd == "history":
        ap.add_argument("-n", type=int, default=20); ap.add_argument("--batch"); a = ap.parse_args(rest)
        show(ops.history(a.n, a.batch), True); return 0
    if cmd == "empty-trash":
        ap.add_argument("--days", type=int, default=ops.TRASH_DAYS); ap.add_argument("--dry-run", action="store_true")
        a = ap.parse_args(rest)
        show(ops.empty_trash(a.days, a.dry_run), True); return 0
    if cmd == "doctor":
        ap.add_argument("--offline", action="store_true"); a = ap.parse_args(rest)
        r = ops.doctor(live=not a.offline)
        for n in r["notes"]:
            print("ok   ", n)
        for p in r["problems"]:
            print("FAIL ", p)
        print("files doctor:", "OK" if r["ok"] else f"{len(r['problems'])} problem(s)")
        return 0 if r["ok"] else 1
    print(__doc__); return 2


if __name__ == "__main__":
    sys.exit(main())
