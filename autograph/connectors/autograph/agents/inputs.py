"""Job inputs: checked when a job is submitted, copied into its staging folder by the worker before it starts.

  {"name": "notes.csv", "text": "..."}                         inline text, up to 2 MB in all
  {"from": "note", "path": "projects/plan"}                    a note (or file) in the data folder
  {"from": "icloud", "path": "Finance/statement.csv"}          a file in iCloud Drive's Documents (location @icloud-documents)
  {"from": "location", "name": "quicken-backups", "path": "..."} a file in a named location (_meta/locations.toml)
  {"from": "repo", "name": "my-repo"}                          a git repo named in AUTOGRAPH_AGENTS_REPOS (name=/path,...),
                                                               handed over as a bundle and cloned into work/<name>
Pi-side files come through `autograph transfer copy`, so this connector never knows how a location is reached.
The agent never fetches inputs itself; the launcher copies the staged files into the job's read-only in/ folder."""
import os, re, shutil, subprocess, tempfile

from autograph.core import settings

INLINE_MAX = 2 * 1024 * 1024
FILE_MAX = 50 * 1024 * 1024
MAX_INPUTS = 20
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ ()+-]{0,99}")
ICLOUD = os.environ.get("AUTOGRAPH_AGENTS_ICLOUD_LOCATION", "icloud-documents")


def repos():
    """name -> local path, from AUTOGRAPH_AGENTS_REPOS ("name=/path,name2=/path2")."""
    out = {}
    for part in os.environ.get("AUTOGRAPH_AGENTS_REPOS", "").split(","):
        if "=" in part:
            k, v = (x.strip() for x in part.split("=", 1))
            if NAME.fullmatch(k) and v:
                out[k] = os.path.expanduser(v)
    return out


def _rel(path):
    path = (path or "").strip().strip("/")
    parts = path.split("/")
    if not path or any(p in ("", ".", "..") for p in parts) or "\\" in path:
        raise ValueError(f"bad path {path!r}: use a relative path without . or ..")
    return path


def check(inputs):
    """Validate the shape of a submitted inputs list. Returns (inputs, repo name or None)."""
    if inputs is None:
        return [], None
    if not isinstance(inputs, list) or len(inputs) > MAX_INPUTS:
        raise ValueError(f"inputs must be a list of at most {MAX_INPUTS} items")
    total, names, repo = 0, set(), None
    for i in inputs:
        if not isinstance(i, dict):
            raise ValueError("each input is an object")
        src = i.get("from")
        if src is None:
            if set(i) != {"name", "text"} or not isinstance(i["text"], str):
                raise ValueError('inline inputs are {"name": ..., "text": ...}')
            name = i["name"]
            total += len(i["text"].encode("utf-8"))
        elif src in ("note", "icloud"):
            if set(i) != {"from", "path"}:
                raise ValueError(f'{src} inputs are {{"from": "{src}", "path": ...}}')
            name = _rel(i["path"]).rsplit("/", 1)[-1]
            if src == "note" and "." not in name:
                name += ".md"
        elif src == "location":
            if set(i) != {"from", "name", "path"} or not NAME.fullmatch(str(i["name"])):
                raise ValueError('location inputs are {"from": "location", "name": ..., "path": ...}')
            name = _rel(i["path"]).rsplit("/", 1)[-1]
        elif src == "repo":
            if set(i) != {"from", "name"} or i["name"] not in repos():
                raise ValueError(f"repo inputs name one of: {', '.join(sorted(repos())) or 'none are set up (AUTOGRAPH_AGENTS_REPOS)'}")
            if repo:
                raise ValueError("one repo per job")
            repo = i["name"]
            continue
        else:
            raise ValueError(f"unknown input source {src!r}")
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ValueError(f"bad input file name {name!r}")
        if name in names:
            raise ValueError(f"two inputs are both named {name!r}")
        names.add(name)
    if total > INLINE_MAX:
        raise ValueError("inline inputs are limited to 2 MB in all")
    return inputs, repo


def _transfer(src, base, dest_dir):
    """Copy one file from a location with `autograph transfer copy SRC_DIR DEST --include NAME`."""
    with tempfile.TemporaryDirectory(dir=dest_dir) as tmp:
        r = subprocess.run(settings.command("transfer", "copy", src, tmp, "--include", base),
                           capture_output=True, text=True, timeout=600, env=dict(os.environ, **settings.exported()))
        got = os.path.join(tmp, base)
        if r.returncode != 0 or not os.path.isfile(got):
            raise RuntimeError(f"could not copy {base} from {src}: {(r.stderr or r.stdout).strip()[-200:] or 'not found'}")
        if os.path.getsize(got) > FILE_MAX:
            raise RuntimeError(f"{base} is larger than {FILE_MAX // (1024 * 1024)} MB")
        shutil.move(got, os.path.join(dest_dir, base))


def stage(job, folder):
    """Copy a job's inputs into folder/in/ (and a repo into folder/repo.bundle). Returns the list of file names."""
    import json
    inputs, repo = check(json.loads(job["inputs"] or "[]"))
    dest = os.path.join(folder, "in")
    os.makedirs(dest, mode=0o700, exist_ok=True)
    names = []
    for i in inputs:
        src = i.get("from")
        if src is None:
            with open(os.path.join(dest, i["name"]), "x", encoding="utf-8") as f:
                f.write(i["text"])
            names.append(i["name"])
        elif src == "note":
            rel = _rel(i["path"])
            path = os.path.realpath(os.path.join(settings.ROOT, rel))
            if not os.path.isfile(path) and os.path.isfile(path + ".md"):
                path += ".md"
            if not path.startswith(settings.ROOT + os.sep) or not os.path.isfile(path):
                raise RuntimeError(f"no note at {rel}")
            if os.path.getsize(path) > FILE_MAX:
                raise RuntimeError(f"{rel} is too large")
            name = os.path.basename(path)
            shutil.copyfile(path, os.path.join(dest, name))
            names.append(name)
        elif src == "repo":
            continue
        else:
            rel = _rel(i["path"])
            where = ICLOUD if src == "icloud" else i["name"]
            d, _, base = rel.rpartition("/")
            _transfer("@" + where + ("/" + d if d else ""), base, dest)
            names.append(base)
    if repo:
        r = subprocess.run(["git", "-C", repos()[repo], "bundle", "create", os.path.join(folder, "repo.bundle"), "--all"],
                           capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise RuntimeError(f"could not bundle repo {repo}: {r.stderr.strip()[-200:]}")
    return names
