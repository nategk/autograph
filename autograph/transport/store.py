"""Single-file access to a folder somewhere, for the two-way mirror. A Store lists files with their size and
modification stamp, fetches some into a local folder, puts some from a local folder, and moves one to another path.
A local folder (for example iCloud Drive's own folder on a Mac) and anything rclone reaches are supported."""
import datetime
import json
import os
import shutil
import subprocess
import tempfile

from .location import parse


class LocalStore:
    def __init__(self, path):
        self.root = path

    def __str__(self):
        return self.root

    def ensure(self):
        os.makedirs(self.root, exist_ok=True)

    def list(self):
        if not os.path.isdir(self.root):
            return None
        out = {}
        for folder, dirs, files in os.walk(self.root):
            for f in files:
                p = os.path.join(folder, f)
                if os.path.islink(p):
                    continue
                st = os.stat(p)
                stamp = datetime.datetime.fromtimestamp(st.st_mtime, datetime.timezone.utc).isoformat()
                out[os.path.relpath(p, self.root).replace(os.sep, "/")] = (st.st_size, stamp)
        return out

    def fetch(self, rels, dest):
        for rel in rels:
            a = os.path.join(self.root, rel)
            if os.path.isfile(a):
                b = os.path.join(dest, rel)
                os.makedirs(os.path.dirname(b), exist_ok=True)
                shutil.copy2(a, b)

    def put(self, rels, src):
        for rel in rels:
            b = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(b), exist_ok=True)
            tmp = b + ".sync-tmp"
            shutil.copyfile(os.path.join(src, rel), tmp)
            os.replace(tmp, b)

    def move(self, old, new):
        b = os.path.join(self.root, new)
        os.makedirs(os.path.dirname(b), exist_ok=True)
        os.replace(os.path.join(self.root, old), b)


class RcloneStore:
    def __init__(self, spec):
        self.spec = spec.rstrip("/")

    def __str__(self):
        return self.spec

    def _rc(self, *a, check=True):
        r = subprocess.run(["rclone", *a], capture_output=True, text=True, timeout=900)
        if check and r.returncode:
            raise RuntimeError(f"rclone {a[0]} failed: {(r.stderr or '')[-300:].strip()}")
        return r

    def ensure(self):
        self._rc("mkdir", self.spec)

    def list(self):
        r = self._rc("lsjson", "-R", "--files-only", "--no-mimetype", self.spec, check=False)
        if r.returncode:
            if "not found" in (r.stderr or "").lower():
                return None
            raise RuntimeError("cannot list " + self.spec + ": " + (r.stderr or "")[-200:].strip())
        return {x["Path"]: (x["Size"], x["ModTime"]) for x in json.loads(r.stdout)}

    def _files_from(self, rels):
        f = tempfile.NamedTemporaryFile("w", suffix=".lst", delete=False)
        f.write("\n".join(rels))
        f.close()
        return f.name

    def fetch(self, rels, dest):
        if not rels:
            return
        lst = self._files_from(rels)
        try:
            self._rc("copy", "--files-from-raw", lst, self.spec, dest)
        finally:
            os.remove(lst)

    def put(self, rels, src):
        if not rels:
            return
        lst = self._files_from(rels)
        try:
            self._rc("copy", "--ignore-times", "--transfers", "8", "--retries", "3", "--files-from-raw", lst, src, self.spec)
        finally:
            os.remove(lst)

    def move(self, old, new):
        self._rc("moveto", f"{self.spec}/{old}", f"{self.spec}/{new}")


def open_store(location):
    loc = parse(location) if isinstance(location, str) else location
    if loc.kind == "local":
        return LocalStore(loc.path)
    if loc.kind == "rclone":
        return RcloneStore(loc.rclone)
    raise ValueError(f"{loc}: the mirror works with a local folder or rclone:REMOTE:PATH (use an rclone sftp remote for ssh)")
