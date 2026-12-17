"""Where data lives, written one way everywhere:

  /path, ~/path or path      a folder on this machine (a mounted drive or a synced cloud folder counts)
  rclone:REMOTE:PATH         anything rclone reaches: cloud drives, object storage, WebDAV, SFTP
  ssh:[USER@]HOST:PATH       a folder on another machine, copied with rsync over ssh
  ssh:[USER@]HOST            another machine, for running `autograph` there
  @NAME[/SUBPATH]            a name from _meta/locations.toml, so jobs never spell out a method

_meta/locations.toml lives in the data folder, so every machine reads the same file:

  [location]
  server = "ssh:you@server.example"
  server-inbox = "@server:.local/share/autograph/inbox"      # names can build on names
  quicken-backups = "rclone:gdrive:Quicken/Automatic Backups"

  [location.server]                                          # only on the machine whose AUTOGRAPH_HOST is "server"
  server-inbox = "~/.local/share/autograph/inbox"            # the same place, reached locally
"""
import os
import re

from autograph.core import settings, toml

KINDS = ("local", "rclone", "ssh")
NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class Location:
    def __init__(self, kind, target, path, text=""):
        self.kind = kind          # local | rclone | ssh
        self.target = target      # rclone remote name, or ssh destination; "" for local
        self.path = path          # folder (or "" for an ssh machine without a folder)
        self.text = text or str(self)

    def __str__(self):
        if self.kind == "local":
            return self.path
        return f"{self.kind}:{self.target}" + (f":{self.path}" if self.path or self.kind == "rclone" else "")

    def __repr__(self):
        return f"Location({self!s})"

    def join(self, sub):
        sub = (sub or "").strip("/")
        if not sub:
            return self
        if any(part in ("", ".", "..") for part in sub.split("/")):
            raise ValueError(f"bad sub-path {sub!r}")
        base = self.path.rstrip("/")
        path = f"{base}/{sub}" if base else sub
        return Location(self.kind, self.target, path)

    @property
    def rclone(self):
        """The location as rclone spells it (rclone also reads local paths)."""
        if self.kind == "local":
            return self.path
        if self.kind == "rclone":
            return f"{self.target}:{self.path}"
        raise ValueError("rclone cannot reach an ssh: location; use rclone:REMOTE with an sftp remote instead")

    @property
    def rsync(self):
        if self.kind == "local":
            return self.path
        if self.kind == "ssh":
            return f"{self.target}:{self.path or '.'}"
        raise ValueError("rsync cannot reach an rclone: location")


def names(path=None, host=None):
    """Every named location for a machine (default: this one), as text: the shared names, then that machine's own
    [location.<host>] table on top. Missing file: no names."""
    path = path or settings.LOCATIONS
    host = host or settings.HOST
    if not os.path.exists(path):
        return {}
    table = toml.load(path).get("location", {})
    shared = {k: v for k, v in table.items() if not isinstance(v, dict)}
    own = table.get(host) if isinstance(table.get(host), dict) else {}
    bad = [k for k in list(shared) + list(own) + [k for k, v in table.items() if isinstance(v, dict)] if not NAME.match(k)]
    if bad:
        raise ValueError(f"{path}: location and machine names must be lowercase letters, digits and dashes: {', '.join(bad)}")
    out = {k: str(v) for k, v in shared.items()}
    out.update({k: str(v) for k, v in own.items() if not isinstance(v, dict)})
    return out


def parse(text, table=None, _seen=()):
    text = (text or "").strip()
    if not text:
        raise ValueError("empty location")
    if text.startswith("@"):
        name, _, rest = text[1:].partition("/")
        base, colon, extra = name.partition(":")          # @server:path adds a folder to a machine
        table = names() if table is None else table
        if base not in table:
            raise ValueError(f"unknown location @{base}: add it to the [location] table in {settings.LOCATIONS}")
        if base in _seen:
            raise ValueError(f"location @{base} refers to itself")
        loc = parse(table[base], table, _seen + (base,))
        if colon:
            if loc.kind != "ssh" or loc.path:
                raise ValueError(f"@{base}:PATH only works when @{base} is a machine (ssh:HOST)")
            loc = Location("ssh", loc.target, extra)
        return loc.join(rest)
    m = re.match(r"^(rclone|ssh):([^:/]+)(?::(.*))?$", text)
    if m:
        kind, target, path = m.group(1), m.group(2), m.group(3) or ""
        if kind == "rclone" and m.group(3) is None:
            raise ValueError(f"{text}: write rclone:REMOTE:PATH (PATH may be empty)")
        return Location(kind, target, path, text)
    if re.match(r"^[a-z][a-z0-9+.-]*:", text) and not os.path.exists(text):
        raise ValueError(f"{text}: unknown method; use a folder, rclone:REMOTE:PATH, ssh:HOST:PATH or @name")
    return Location("local", "", os.path.abspath(os.path.expanduser(text)), text)


def used_names(command):
    """The @names a shell command refers to, for `autograph jobs check`."""
    return sorted(set(re.findall(r"(?<![\w@])@([a-z0-9][a-z0-9-]*)", command or "")))
