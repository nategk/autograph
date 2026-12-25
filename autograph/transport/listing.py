"""List one folder of a location as it is right now (not a cache): for checking that a change really arrived.

  ls(location_text) -> [{"Name", "IsDir", "Size", "ModTime"}]   FileNotFoundError when the folder is missing,
  LoginError when the remote refuses the login (e.g. an expired iCloud trust token)."""
import datetime as dt
import json
import os
import subprocess

from .location import parse

AUTH = ("421", "Invalid global session", "401 Unauthorized", "authentication", "trust token")


class LoginError(RuntimeError):
    pass


def ls(text):
    loc = parse(text)
    if loc.kind == "local":
        if not os.path.isdir(loc.path):
            raise FileNotFoundError(loc.path)
        out = []
        for e in os.scandir(loc.path):
            st = e.stat(follow_symlinks=False)
            out.append({"Name": e.name, "IsDir": e.is_dir(follow_symlinks=False), "Size": 0 if e.is_dir() else st.st_size,
                        "ModTime": dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc).isoformat()})
        return out
    if loc.kind != "rclone":
        raise ValueError("listing needs a local or rclone: location")
    p = subprocess.run(["rclone", "lsjson", "--no-mimetype", loc.rclone], capture_output=True, text=True, timeout=300)
    if p.returncode:
        err = p.stderr or ""
        if any(s in err for s in AUTH):
            raise LoginError(err.strip()[-300:])
        if "not found" in err.lower():
            raise FileNotFoundError(str(loc))
        raise RuntimeError(err.strip()[-300:])
    return [{k: e.get(k) for k in ("Name", "IsDir", "Size", "ModTime")} for e in json.loads(p.stdout or "[]")]
