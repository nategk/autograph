"""autograph transfer: move files between locations, so connectors only ever see local folders.

  autograph transfer copy SRC DST [--move] [--ignore-existing] [--include GLOB]... [--dry-run]
      copy the files in SRC into DST (never deletes at DST; --move removes each source file once it has arrived)
  autograph transfer serve SRC [--socket PATH] [--dir-cache 10m] -- COMMAND ARGS...
      run COMMAND with "{}" replaced by SRC as a readable source (a local path, or http+unix://SOCKET for rclone)
  autograph transfer ls LOCATION
      list one folder as it is right now, as JSON (exit 3: no such folder, 4: the remote refused the login)
  autograph transfer locations
      the named locations in _meta/locations.toml and the method each uses

A location is a folder here, rclone:REMOTE:PATH, ssh:HOST:PATH, or @name[/SUBPATH] (see autograph/transport/location.py)."""
import argparse
import json
import os
import sys

from autograph.core import settings

from . import copy as copy_mod
from . import serve as serve_mod
from .location import names, parse


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if argv else 1
    cmd, rest = argv[0], argv[1:]
    try:
        if cmd == "copy":
            ap = argparse.ArgumentParser(prog="autograph transfer copy")
            ap.add_argument("src")
            ap.add_argument("dst")
            ap.add_argument("--move", action="store_true")
            ap.add_argument("--ignore-existing", action="store_true")
            ap.add_argument("--include", action="append", default=[])
            ap.add_argument("--dry-run", action="store_true")
            a = ap.parse_args(rest)
            return copy_mod.copy(a.src, a.dst, a.move, a.ignore_existing, a.include, a.dry_run)
        if cmd == "serve":
            if "--" not in rest:
                print("usage: autograph transfer serve SRC [--socket PATH] -- COMMAND ARGS...")
                return 2
            head, tail = rest[:rest.index("--")], rest[rest.index("--") + 1:]
            ap = argparse.ArgumentParser(prog="autograph transfer serve")
            ap.add_argument("src")
            ap.add_argument("--socket", default=os.path.join(settings.SHARE, "transfer", "serve.sock"))
            ap.add_argument("--dir-cache", default="1s", help="how long a folder listing may be reused, e.g. 10m")
            a = ap.parse_args(head)
            return serve_mod.run(a.src, tail, a.socket, a.dir_cache)
        if cmd == "ls":
            from . import listing
            if len(rest) != 1:
                print("usage: autograph transfer ls LOCATION", file=sys.stderr)
                return 2
            try:
                print(json.dumps(listing.ls(rest[0]), ensure_ascii=False))
                return 0
            except listing.LoginError as e:
                print(f"transfer: login refused: {e}", file=sys.stderr)
                return 4
            except FileNotFoundError as e:
                print(f"transfer: no such folder: {e}", file=sys.stderr)
                return 3
        if cmd == "locations":
            table = names()
            if not table:
                state = "has none" if os.path.exists(settings.LOCATIONS) else "not found"
                print(f"no named locations ({settings.LOCATIONS}: {state})")
            for k, v in sorted(table.items()):
                loc = parse("@" + k, table)
                print(f"@{k:22} {loc.kind:7} {loc}")
            return 0
    except (ValueError, FileNotFoundError, RuntimeError, OSError) as e:
        print(f"transfer: {e}", file=sys.stderr)
        return 2
    print(__doc__)
    return 2
