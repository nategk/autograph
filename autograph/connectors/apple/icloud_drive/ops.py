"""File operations on iCloud Drive: move, rename, copy, mkdir, put, trash, undo. Used by `autograph files` (Claude Code,
scripts) and by the hub's files_* write tools, so both get the same rules, one undo history and an index that stays
current.

How: this module only touches a local folder, the setup's mount of iCloud Drive (AUTOGRAPH_ICLOUD_MOUNT, default
~/icloud). On an rclone mount a rename is one server-side iCloud call and the mount's view stays coherent; copies go
through the mount too. After a batch each destination folder is listed once as it is live, through the transport layer
(`autograph transfer ls` on the location AUTOGRAPH_ICLOUD_LIVE names, e.g. @icloud-drive), to confirm the change arrived.

Rules: paths are relative to iCloud Drive and must be inside ROOTS (Documents, Desktop, Downloads, Shortcuts); the
Autograph mirror (Documents/Autograph) is off limits; nothing is ever overwritten; there is no delete (trash moves items
to `.Trash (Autograph)/<date>/` at the drive root; `empty_trash` purges days older than 30).

Index: every success updates the catalog (AUTOGRAPH_ICLOUD_DB) and the text index (files/index.db) in place, and
AUTOGRAPH_ICLOUD_INDEX_HOOK (a shell command, optional) runs after each batch, e.g. to regenerate index.md.
Log: files/ops.db (one row per operation; undo reads it)."""
import concurrent.futures as cf
import contextlib
import datetime as dt
import fcntl
import fnmatch
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time

from autograph.core import settings
from autograph.connectors.apple.icloud_drive.paths import MIRROR_PATH, ROOTS, TRASH, in_mirror, normalize, split, valid

MOUNT = Path(os.path.expanduser(os.environ.get("AUTOGRAPH_ICLOUD_MOUNT") or "~/icloud"))
LIVE = os.environ.get("AUTOGRAPH_ICLOUD_LIVE") or ""      # location for live checks, e.g. @icloud-drive
CAT = Path(os.environ.get("AUTOGRAPH_ICLOUD_DB") or Path(settings.SHARE) / "icloud-index" / "icloud.db")
STATE = Path(settings.SHARE) / "files"
TEXT = STATE / "index.db"
LOG = STATE / "ops.db"
WORKERS = 4
CHAT_LIMIT = 20          # chat calls touching more items get a preview first
PREVIEW_TTL = 3600
TRASH_DAYS = 30
LOGIN_HINT = "iCloud login problem: run `rclone reconnect iCloud:` on the Pi, then resume."

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA busy_timeout=15000;
CREATE TABLE IF NOT EXISTS ops(
 id TEXT PRIMARY KEY, batch TEXT NOT NULL, seq INTEGER NOT NULL, kind TEXT NOT NULL, src TEXT, dst TEXT,
 is_dir INTEGER, size INTEGER, caller TEXT, at TEXT NOT NULL, state TEXT NOT NULL, error TEXT, snapshot TEXT);
CREATE INDEX IF NOT EXISTS ops_batch ON ops(batch, seq);
CREATE INDEX IF NOT EXISTS ops_at ON ops(at);
CREATE TABLE IF NOT EXISTS previews(batch TEXT PRIMARY KEY, plan TEXT NOT NULL, caller TEXT, created REAL NOT NULL);
"""


class LoginError(RuntimeError):
    pass


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def new_id(prefix):
    """Readable and unique: batches get a short random tail, items (made by the hundred per second) a long one."""
    return f"{prefix}{dt.datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2 if prefix in ('b', 'p') else 8)}"


# ---------- connections ----------

def log_db():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    c = sqlite3.connect(LOG, timeout=15)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


@contextlib.contextmanager
def index_dbs():
    """Writable catalog (+ text index when present). Changes commit together per operation."""
    cat = sqlite3.connect(CAT, timeout=60)
    cat.execute("PRAGMA busy_timeout=60000")
    txt = None
    if TEXT.exists():
        txt = sqlite3.connect(TEXT, timeout=30)
        txt.execute("PRAGMA busy_timeout=30000")
    try:
        yield cat, txt
    finally:
        cat.close()
        if txt:
            txt.close()


@contextlib.contextmanager
def batch_lock(wait=30):
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    f = open(STATE / "ops.lock", "a")
    until = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.monotonic() > until:
                f.close()
                raise RuntimeError("Another file operation is running. Try again shortly.")
            time.sleep(0.5)
    try:
        yield
    finally:
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()


# ---------- live checks ----------

def live_list(path):
    """One folder as it is on iCloud right now: {name: entry}, None if missing. Goes through the transport layer
    (`autograph transfer ls`) when AUTOGRAPH_ICLOUD_LIVE names the location of the drive (e.g. @icloud-drive); without
    it, the mount itself is listed."""
    if not LIVE:
        p = on_mount(path)
        if not p.is_dir():
            return None
        out = {}
        for e in os.scandir(p):
            st = e.stat(follow_symlinks=False)
            out[e.name] = {"Name": e.name, "IsDir": e.is_dir(follow_symlinks=False), "Size": 0 if e.is_dir() else st.st_size}
        return out
    p = subprocess.run([sys.executable, "-m", "autograph", "transfer", "ls", LIVE.rstrip("/") + "/" + path],
                       capture_output=True, text=True, timeout=300)
    if p.returncode == 4:
        raise LoginError(LOGIN_HINT)
    if p.returncode == 3:
        return None
    if p.returncode:
        raise RuntimeError(f"could not list {path}: {p.stderr.strip()[-200:]}")
    return {e["Name"]: e for e in json.loads(p.stdout or "[]")}


def mount_ok():
    return os.path.ismount(MOUNT) and (MOUNT / "Documents").is_dir()


def on_mount(path):
    return MOUNT / path


# ---------- rules ----------

def check_path(path, what="path"):
    p = normalize(path)
    if p.split("/", 1)[0] not in ROOTS:
        raise ValueError(f"{what} must be inside {', '.join(ROOTS)}")
    if in_mirror(p):
        raise ValueError(f"{what} is inside {MIRROR_PATH}, which the Autograph sync owns; change notes there instead")
    if len(p.split("/")) < 2:
        raise ValueError(f"{what} cannot be a root folder itself ({p})")
    return p


def free_name(dst, taken=()):
    """'a/b.pdf' -> 'a/b (2).pdf' (first name free on the mount and not already planned)."""
    parent, _, name = dst.rpartition("/")
    stem, dot, ext = name.rpartition(".") if "." in name.lstrip(".") else (name, "", "")
    for n in range(2, 1000):
        cand = f"{parent}/{stem} ({n}){dot}{ext}"
        if cand not in taken and not os.path.lexists(on_mount(cand)):
            return cand
    raise ValueError("no free name for " + dst)


def expand(plan):
    """Normalise a plan: list of {op, from, to} (op: mv|cp|mkdir|trash). `to` ending in '/' or naming an existing
    folder means 'into that folder'. Returns (items, problems) without changing anything."""
    items, problems, seen_dst = [], [], set()
    for i, raw in enumerate(plan):
        op = raw.get("op", "mv")
        try:
            if op == "mkdir":
                dst = check_path(raw.get("to") or raw.get("path"), "folder")
                if os.path.lexists(on_mount(dst)):
                    problems.append(dict(item=i, op=op, to=dst, problem="already exists (left as is)"))
                    continue
                items.append(dict(op=op, src=None, dst=dst, is_dir=1, size=0))
                continue
            src = check_path(raw.get("from"), "from")
            st = os.lstat(on_mount(src)) if os.path.lexists(on_mount(src)) else None
            if st is None:
                problems.append(dict(item=i, op=op, **{"from": src}, problem="not found"))
                continue
            is_dir = 1 if os.path.isdir(on_mount(src)) else 0
            if op == "trash":
                day = dt.date.today().isoformat()
                dst = f"{TRASH}/{day}/{src}"
                if os.path.lexists(on_mount(dst)) or dst in seen_dst:
                    dst = free_name(dst, seen_dst)
            elif op in ("mv", "cp", "rename"):
                to = raw.get("to") or ""
                if op == "rename":                      # to is a new name in the same folder
                    if "/" in to.strip("/") or not valid(to):
                        raise ValueError("rename takes a new name, not a path")
                    dst, op = src.rpartition("/")[0] + "/" + to, "mv"
                else:
                    into = to.endswith("/")
                    target = normalize(to.rstrip("/"))
                    if into or (os.path.isdir(on_mount(target)) and target != src):   # like mv: an existing folder means "into it"
                        target = target + "/" + os.path.basename(src)
                    dst = check_path(target, "to")
                if dst == src:
                    problems.append(dict(item=i, op=op, **{"from": src}, problem="already there"))
                    continue
                if is_dir and (dst + "/").startswith(src + "/"):
                    problems.append(dict(item=i, op=op, **{"from": src}, to=dst, problem="cannot move a folder into itself"))
                    continue
                if os.path.lexists(on_mount(dst)) or dst in seen_dst:
                    if raw.get("on_conflict") == "rename":
                        dst = free_name(dst, seen_dst)
                    else:
                        problems.append(dict(item=i, op=op, **{"from": src}, to=dst, problem="destination exists (nothing is overwritten; use on_conflict=rename)"))
                        continue
            else:
                raise ValueError("unknown op " + str(op))
            seen_dst.add(dst)
            items.append(dict(op=op, src=src, dst=dst, is_dir=is_dir, size=0 if is_dir else st.st_size))
        except ValueError as e:
            problems.append(dict(item=i, op=op, **{"from": raw.get("from")}, to=raw.get("to"), problem=str(e)))
    return items, problems


def summary(items, problems, sample=8):
    by_op, dests = {}, {}
    for it in items:
        by_op[it["op"]] = by_op.get(it["op"], 0) + 1
        d = it["dst"].rpartition("/")[0]
        dests[d] = dests.get(d, 0) + 1
    top = sorted(dests.items(), key=lambda kv: -kv[1])[:15]
    return dict(count=len(items), by_op=by_op, size_bytes=sum(i["size"] for i in items),
                destinations=[dict(folder=k, items=v) for k, v in top], more_destinations=max(0, len(dests) - 15),
                sample=[{"op": i["op"], "from": i["src"], "to": i["dst"]} for i in items[:sample]],
                problems=problems[:50], more_problems=max(0, len(problems) - 50))


# ---------- index updates ----------

def _like(path):
    return path.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"


def _two_level(path):
    return len(path.split("/")) <= 2


def mount_entry(path):
    """An lsjson-style entry for one item, from the mount (used when the index had no row for it)."""
    st = os.lstat(on_mount(path))
    d = os.path.isdir(on_mount(path))
    return {"IsDir": d, "Size": 0 if d else st.st_size,
            "ModTime": dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc).isoformat().replace("+00:00", "Z")}


def index_move(cat, txt, src, dst, is_dir, live=None):
    """Rewrite catalog (and text index) paths from src to dst, for the item and everything under it."""
    live = live or (mount_entry(dst) if os.path.lexists(on_mount(dst)) else None)
    root, top, parent = split(dst)
    name = dst.rsplit("/", 1)[-1]
    with cat:
        if is_dir:
            n = len(src)
            cat.execute(f"""UPDATE files SET path=?||substr(path,?), parent=CASE WHEN parent=? THEN ? ELSE ?||substr(parent,?) END,
                root=?, top_level=? WHERE path LIKE ? ESCAPE '\\'""", (dst, n + 1, src, dst, dst, n + 1, root, top, _like(src)))
        cat.execute("DELETE FROM files WHERE path=?", (dst,))      # stale row, if any
        cat.execute("UPDATE files SET path=?, name=?, parent=?, root=?, top_level=? WHERE path=?", (dst, name, parent, root, top, src))
        if is_dir:
            if _two_level(dst):                                   # top-level folders have no row of their own
                cat.execute("DELETE FROM files WHERE path=?", (dst,))
            elif not cat.execute("SELECT 1 FROM files WHERE path=?", (dst,)).fetchone():
                insert_row(cat, dst, live or {"IsDir": True, "Size": 0})
        elif not cat.execute("SELECT 1 FROM files WHERE path=?", (dst,)).fetchone() and live:
            insert_row(cat, dst, live)
    if txt:
        with txt:
            if is_dir:
                txt.execute("UPDATE docs SET path=?||substr(path,?) WHERE path LIKE ? ESCAPE '\\'", (dst, len(src) + 1, _like(src)))
            else:
                txt.execute("UPDATE docs SET path=? WHERE path=?", (dst, src))


def images_db():
    return TEXT.parent / "images.db"


def images_move(src, dst, copy=False):
    """Carry what images.py knows along with a move or copy. Best effort: it finds anything missed by itself."""
    if not images_db().exists():
        return
    try:
        with contextlib.closing(sqlite3.connect(images_db(), timeout=30)) as c, c:
            where, args = "path=? OR path LIKE ? ESCAPE '\\'", (src, _like(src))
            if copy:
                cols = [r[1] for r in c.execute("PRAGMA table_info(seen)") if r[1] != "path"]
                c.execute(f"INSERT OR IGNORE INTO seen(path,{','.join(cols)}) SELECT ?||substr(path,?),{','.join(cols)} FROM seen WHERE {where}",
                          (dst, len(src) + 1, *args))
            else:
                c.execute(f"UPDATE OR REPLACE seen SET path=?||substr(path,?) WHERE {where}", (dst, len(src) + 1, *args))
    except sqlite3.Error:
        pass


def insert_row(cat, path, entry):
    root, top, parent = split(path)
    name = path.rsplit("/", 1)[-1]
    is_dir = 1 if entry.get("IsDir") else 0
    if is_dir and _two_level(path):
        return
    ext = name.rsplit(".", 1)[-1].lower() if not is_dir and "." in name else None
    ts = now()
    cat.execute("""INSERT INTO files(path,name,parent,top_level,is_dir,size,extension,mime_type,mod_time,first_seen,last_seen,root)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET size=excluded.size, mod_time=excluded.mod_time,
        last_seen=excluded.last_seen""",
        (path, name, parent, top, is_dir, entry.get("Size") or 0, ext,
         entry.get("MimeType"), entry.get("ModTime"), ts, ts, root))


def snapshot_rows(cat, path):
    cur = cat.execute("""SELECT path,name,parent,top_level,is_dir,size,extension,mime_type,mod_time,first_seen,last_seen,root
        FROM files WHERE path=? OR path LIKE ? ESCAPE '\\'""", (path, _like(path)))
    return [list(r) for r in cur]


def index_remove(cat, path):
    rows = snapshot_rows(cat, path)
    with cat:
        cat.execute("DELETE FROM files WHERE path=? OR path LIKE ? ESCAPE '\\'", (path, _like(path)))
    return rows


def index_restore(cat, rows):
    with cat:
        cat.executemany("""INSERT OR REPLACE INTO files(path,name,parent,top_level,is_dir,size,extension,mime_type,mod_time,
            first_seen,last_seen,root) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", rows)


def index_copy(cat, txt, src, dst, is_dir, live=None):
    live = live or (mount_entry(dst) if os.path.lexists(on_mount(dst)) else None)
    rows = snapshot_rows(cat, src) if is_dir else [r for r in snapshot_rows(cat, src) if r[0] == src]
    ts = now()
    out = []
    for r in rows:
        p = dst + r[0][len(src):]
        root, top, parent = split(p)
        out.append([p, p.rsplit("/", 1)[-1], parent, top, r[4], r[5], r[6], r[7], r[8], ts, ts, root])
    out = [r for r in out if not (r[4] and _two_level(r[0]))]
    if not rows and live:
        with cat:
            insert_row(cat, dst, live)
    else:
        index_restore(cat, out)
    if txt and rows:
        with txt:
            for r in rows:
                if r[4]:
                    continue
                txt.execute("""INSERT OR IGNORE INTO docs(path,size,modified,ext,priority,rev,body,status,attempts,retry,reason,checked)
                    SELECT ?,size,modified,ext,priority,rev,body,status,attempts,retry,reason,checked FROM docs WHERE path=?""",
                    (dst + r[0][len(src):], r[0]))


def run_hook():
    hook = os.environ.get("AUTOGRAPH_ICLOUD_INDEX_HOOK")
    if hook:          # in the background: nobody waits for the summary
        subprocess.Popen(hook, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


# ---------- doing it ----------

def _retry(fn, tries=3):
    for n in range(tries):
        try:
            return fn()
        except OSError as e:
            if n == tries - 1:
                raise
            time.sleep(2 * (n + 1))


def _do(it):
    src, dst = it["src"], it["dst"]
    if it["op"] == "mkdir":
        _retry(lambda: os.makedirs(on_mount(dst), exist_ok=False))
    elif it["op"] in ("mv", "trash"):
        if os.path.lexists(on_mount(dst)):
            raise FileExistsError("destination appeared meanwhile: " + dst)
        _retry(lambda: os.makedirs(on_mount(dst).parent, exist_ok=True))
        _retry(lambda: os.rename(on_mount(src), on_mount(dst)))
    elif it["op"] == "cp":
        if os.path.lexists(on_mount(dst)):
            raise FileExistsError("destination appeared meanwhile: " + dst)
        _retry(lambda: os.makedirs(on_mount(dst).parent, exist_ok=True))
        tmp = on_mount(dst).with_name("." + on_mount(dst).name + ".part")
        if it["is_dir"]:
            shutil.copytree(on_mount(src), tmp)
        else:
            shutil.copy2(on_mount(src), tmp)
        broken = [f for f in ([tmp] if tmp.is_file() else tmp.rglob("*")) if f.is_file() and _broken_package(f)]
        if broken:
            shutil.rmtree(tmp) if tmp.is_dir() else tmp.unlink()
            raise RuntimeError("iCloud does not deliver document packages (Keynote, Pages...) intact, so a copy would not open. "
                               "Move it, or duplicate it on a Mac: " + (broken[0].name if it["is_dir"] else src))
        os.rename(tmp, on_mount(dst))
    else:
        raise ValueError(it["op"])


def _broken_package(f):
    """A zip without its index: iCloud lists a package's size on disk but sends a zip of another length, padded or cut."""
    with open(f, "rb") as h:
        if h.read(4) != b"PK\3\4":
            return False
        h.seek(max(0, f.stat().st_size - 65557))
        tail = h.read()
    at = tail.rfind(b"PK\5\6")
    extra = tail[at + 22 + int.from_bytes(tail[at + 20:at + 22], "little"):]
    return at < 0 or bool(extra) and not extra.strip(b"\0")


def verify(items):
    """List each destination folder once on live iCloud; mark items whose destination is missing or the wrong size."""
    by_parent = {}
    for it in items:
        if it.get("state") == "done":
            by_parent.setdefault(it["dst"].rpartition("/")[0], []).append(it)
    for parent, group in by_parent.items():
        listing = None
        for attempt in range(4):
            listing = live_list(parent) or {}
            missing = [it for it in group if it["dst"].rpartition("/")[2] not in listing]
            if not missing:
                break
            time.sleep(3 * (attempt + 1))      # uploads and copies can take a moment to appear
        for it in group:
            e = listing.get(it["dst"].rpartition("/")[2])
            if e is None:
                it["state"], it["error"] = "unverified", "not found on iCloud after the change"
            elif not it["is_dir"] and it["op"] != "mkdir" and it["size"] and e.get("Size") != it["size"]:
                it["state"], it["error"] = "unverified", f"size on iCloud {e.get('Size')} != {it['size']}"
            it["live"] = e


def _index_one(cat, txt, it):
    live = it.get("live")
    if it["op"] == "mv":
        index_move(cat, txt, it["src"], it["dst"], it["is_dir"], live)
        images_move(it["src"], it["dst"])
    elif it["op"] == "trash":
        index_remove(cat, it["src"])
    elif it["op"] == "cp":
        index_copy(cat, txt, it["src"], it["dst"], it["is_dir"], live)
        images_move(it["src"], it["dst"], copy=True)
    elif it["op"] in ("mkdir", "put"):
        with cat:
            insert_row(cat, it["dst"], live or {"IsDir": it["op"] == "mkdir", "Size": it["size"]})


def apply(items, caller="cli", batch=None, kind_prefix=""):
    """Run already-expanded items. Each item is logged (pending first, then its result) and indexed as soon as it
    finishes, so an interrupted batch can still be undone or resumed. Returns a result dict with the batch id."""
    if not mount_ok():
        raise RuntimeError(f"iCloud Drive is not mounted at {MOUNT}")
    batch = batch or new_id("b")
    with batch_lock(), contextlib.closing(log_db()) as log, index_dbs() as (cat, txt):
        stopped = None
        index_behind = []
        for seq, it in enumerate(items):
            if it["op"] == "trash":          # what the index knew, so undo can restore it
                it["snapshot"] = snapshot_rows(cat, it["src"])
            it["id"] = new_id("o")
        with log:
            log.executemany("INSERT INTO ops VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            [(it["id"], batch, seq, kind_prefix + it["op"], it["src"], it["dst"], it["is_dir"], it["size"],
                              caller, now(), "pending", None, json.dumps(it["snapshot"]) if it.get("snapshot") else None)
                             for seq, it in enumerate(items)])

        def one(it):
            try:
                _do(it)
                it["state"] = "done"
            except LoginError:
                raise
            except Exception as e:
                it["state"], it["error"] = "failed", f"{type(e).__name__}: {str(e)[:200]}"
            return it

        def record(it):                       # main thread only: sqlite connections stay on one thread
            if it["state"] == "done":
                try:
                    _index_one(cat, txt, it)
                except sqlite3.Error as e:    # the change happened; the index catches up at the next refresh
                    it["error"] = f"index not updated ({e}); the next refresh will pick it up"
                    index_behind.append(it["dst"])
            with log:
                log.execute("UPDATE ops SET state=?, error=?, at=? WHERE id=?", (it["state"], it.get("error"), now(), it["id"]))

        # folders and mkdirs run one at a time in order (later items may depend on them); files in parallel
        pending = list(items)
        with cf.ThreadPoolExecutor(max_workers=WORKERS) as pool:
            while pending and not stopped:
                if pending[0]["is_dir"] or pending[0]["op"] == "mkdir":
                    chunk = [pending.pop(0)]
                else:
                    chunk = []
                    while pending and not (pending[0]["is_dir"] or pending[0]["op"] == "mkdir") and len(chunk) < 64:
                        chunk.append(pending.pop(0))
                futures = {pool.submit(one, it): it for it in chunk}
                for f in cf.as_completed(futures):
                    it = futures[f]
                    try:
                        f.result()
                    except LoginError as e:
                        stopped = str(e)
                        it["state"] = "not_run"
                    record(it)
        for it in items:
            if "state" not in it:
                it["state"] = "not_run"
                with log:
                    log.execute("UPDATE ops SET state='not_run' WHERE id=?", (it["id"],))
        try:
            verify(items)
        except LoginError as e:
            stopped = stopped or str(e)
        with log:
            for it in items:
                if it["state"] == "unverified":
                    log.execute("UPDATE ops SET state=?, error=? WHERE id=?", (it["state"], it.get("error"), it["id"]))
    if any(it.get("state") == "done" for it in items):
        run_hook()
    counts = {}
    for it in items:
        counts[it["state"]] = counts.get(it["state"], 0) + 1
    out = dict(batch=batch, counts=counts,
               failed=[{"op": i["op"], "from": i["src"], "to": i["dst"], "error": i.get("error")} for i in items if i["state"] != "done"][:50])
    if index_behind:
        out["index_behind"] = index_behind[:20]
    if stopped:
        out["stopped"] = stopped
        out["resume"] = f"autograph files resume {batch}"
    return out


def start_background(items, caller, kind_prefix=""):
    """Run a batch on a thread (chat calls: iCloud takes a few seconds per item). Returns at once with the batch id;
    progress shows in history(batch=...)."""
    import threading
    batch = new_id("b")
    threading.Thread(target=apply, args=(items, caller, batch, kind_prefix), daemon=True, name="files-" + batch).start()
    return batch


def run_plan(plan, caller="cli", dry_run=False):
    items, problems = expand(plan)
    if dry_run or not items:
        return dict(dry_run=dry_run, **summary(items, problems))
    out = apply(items, caller)
    out["skipped"] = problems
    return out


def run_plan_background(plan, caller):
    items, problems = expand(plan)
    if not items:
        return dict(dry_run=False, **summary(items, problems))
    batch = start_background(items, caller)
    return dict(batch=batch, running=True, items=len(items), skipped=problems,
                next=f"Running on the Pi (a few seconds per item). Check with files_history(batch='{batch}').")


def put(path, data, caller="cli", on_conflict="refuse"):
    """Save bytes as a new file. Text passes the vault filter first."""
    dst = check_path(path, "path")
    if os.path.lexists(on_mount(dst)):
        if on_conflict != "rename":
            raise FileExistsError(f"{dst} exists (nothing is overwritten; use on_conflict=rename)")
        dst = free_name(dst)
    if dst.rsplit(".", 1)[-1].lower() in ("md", "txt", "csv", "json", "html", "tsv"):
        from autograph.core import vault      # same rule as notes: secrets become [in Keychain: ...] pointers
        text, _ = vault.scrub_text(data.decode("utf-8"), vault.title_of(data.decode("utf-8"), dst), "icloud:" + dst)
        data = text.encode("utf-8")
    item = dict(op="put", src=None, dst=dst, is_dir=0, size=len(data))
    if not mount_ok():
        raise RuntimeError(f"iCloud Drive is not mounted at {MOUNT}")
    batch = new_id("b")
    with batch_lock(), contextlib.closing(log_db()) as log, index_dbs() as (cat, txt):
        os.makedirs(on_mount(dst).parent, exist_ok=True)
        tmp = on_mount(dst).with_name("." + on_mount(dst).name + ".part")
        with open(tmp, "wb") as f:
            f.write(data)
        os.rename(tmp, on_mount(dst))
        item["state"] = "done"
        # the mount uploads in the background; wait for it to show up on iCloud
        for attempt in range(20):
            try:
                verify([item])
            except LoginError as e:
                item["state"], item["error"] = "unverified", str(e)
                break
            if item["state"] == "done":
                break
            item["state"] = "done"
            time.sleep(3)
        if item["state"] == "done":
            try:
                with cat:
                    insert_row(cat, dst, item.get("live") or {"Size": len(data)})
            except sqlite3.Error as e:
                item["error"] = f"index not updated ({e}); the next refresh will pick it up"
        with log:
            log.execute("INSERT INTO ops VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (new_id("o"), batch, 0, "put", None, dst, 0, len(data), caller, now(), item["state"], item.get("error"), None))
    run_hook()
    return dict(batch=batch, path=dst, state=item["state"], size=len(data), error=item.get("error"))


def undo(batch, caller="cli"):
    """Reverse a batch: moves go back, trash comes back, copies/puts/new folders go to the trash (never deleted)."""
    with contextlib.closing(log_db()) as log:
        rows = log.execute("SELECT * FROM ops WHERE batch=? AND state IN ('done','unverified') ORDER BY seq DESC", (batch,)).fetchall()
    if not rows:
        raise ValueError("Nothing to undo in batch " + batch)
    plan, restore = [], []
    for r in rows:
        kind = r["kind"].replace("undo-", "")
        if kind == "mv":
            plan.append(dict(op="mv", **{"from": r["dst"], "to": r["src"]}))
        elif kind == "trash":
            plan.append(dict(op="mv-trash-back", **{"from": r["dst"], "to": r["src"]}))
            if r["snapshot"]:
                restore.append(json.loads(r["snapshot"]))
        elif kind in ("cp", "put"):
            plan.append(dict(op="trash", **{"from": r["dst"]}))
        elif kind == "mkdir":
            plan.append(dict(op="rmdir", path=r["dst"]))
    items, problems = [], []
    for p in plan:
        if p["op"] == "mv-trash-back":
            src, dst = p["from"], check_path(p["to"])
            if not os.path.lexists(on_mount(src)):
                problems.append(dict(item=src, problem="no longer in the trash"))
                continue
            if os.path.lexists(on_mount(dst)):
                problems.append(dict(item=dst, problem="original place is taken again"))
                continue
            items.append(dict(op="mv", src=src, dst=dst, is_dir=1 if os.path.isdir(on_mount(src)) else 0,
                              size=0 if os.path.isdir(on_mount(src)) else os.lstat(on_mount(src)).st_size, from_trash=True))
        elif p["op"] == "rmdir":
            try:
                os.rmdir(on_mount(p["path"]))
                with index_dbs() as (cat, _):
                    index_remove(cat, p["path"])
            except OSError:
                problems.append(dict(item=p["path"], problem="folder not empty; left in place"))
        else:
            got, probs = expand([p])
            items += got
            problems += probs
    out = apply(items, caller, kind_prefix="undo-") if items else dict(batch=None, counts={})
    # trash coming back: the plain move above re-inserted nothing for rows the index had; restore the snapshot
    if restore:
        with index_dbs() as (cat, _):
            for rows_ in restore:
                index_restore(cat, rows_)
    with contextlib.closing(log_db()) as log, log:
        log.execute("UPDATE ops SET state='undone' WHERE batch=? AND state IN ('done','unverified')", (batch,))
    out["undid"] = batch
    out["problems"] = problems
    return out


def resume(batch, caller="cli"):
    """Retry the items of a batch that did not run (login stop) or failed."""
    with contextlib.closing(log_db()) as log:
        rows = log.execute("SELECT * FROM ops WHERE batch=? AND state IN ('not_run','failed','pending') ORDER BY seq", (batch,)).fetchall()
    plan = [dict(op=r["kind"], **{"from": r["src"], "to": r["dst"]}) for r in rows if r["kind"] in ("mv", "cp", "trash", "mkdir")]
    for p in plan:
        if p["op"] == "trash":
            p.pop("to")
    out = run_plan(plan, caller)
    out["resumed"] = batch
    return out


def history(limit=20, batch=None):
    with contextlib.closing(log_db()) as log:
        if batch:
            rows = log.execute("SELECT * FROM ops WHERE batch=? ORDER BY seq", (batch,)).fetchall()
            return [dict(r) | {"snapshot": None} for r in rows]
        rows = log.execute("""SELECT batch, min(at) at, caller, count(*) items, group_concat(DISTINCT kind) kinds,
            sum(state='done') done, sum(state='undone') undone, sum(state='pending') pending,
            sum(state NOT IN ('done','undone','pending')) other
            FROM ops GROUP BY batch ORDER BY max(rowid) DESC LIMIT ?""", (limit,)).fetchall()
        return [dict(r) for r in rows]


# ---------- previews (chat calls over CHAT_LIMIT items) ----------

def preview(plan, caller):
    items, problems = expand(plan)
    batch = new_id("p")
    with contextlib.closing(log_db()) as log, log:
        log.execute("DELETE FROM previews WHERE created<?", (time.time() - PREVIEW_TTL,))
        log.execute("INSERT INTO previews VALUES(?,?,?,?)", (batch, json.dumps(plan), caller, time.time()))
    return dict(preview=batch, expires_in_minutes=PREVIEW_TTL // 60, **summary(items, problems, sample=20))


def apply_preview(batch, caller, background=False):
    with contextlib.closing(log_db()) as log:
        r = log.execute("SELECT plan, created FROM previews WHERE batch=?", (batch,)).fetchone()
    if not r or time.time() - r["created"] > PREVIEW_TTL:
        raise ValueError("Unknown or expired preview; make it again.")
    with contextlib.closing(log_db()) as log, log:
        log.execute("DELETE FROM previews WHERE batch=?", (batch,))
    plan = json.loads(r["plan"])
    return run_plan_background(plan, caller) if background else run_plan(plan, caller)


# ---------- trash upkeep ----------

def empty_trash(days=TRASH_DAYS, dry_run=False):
    base = on_mount(TRASH)
    if not base.is_dir():
        return dict(purged=[])
    cutoff = dt.date.today() - dt.timedelta(days=days)
    old = sorted(d.name for d in base.iterdir() if d.is_dir() and len(d.name) == 10 and d.name < cutoff.isoformat())
    if not dry_run:
        for day in old:                     # the only real delete anywhere in this module
            shutil.rmtree(base / day)
    return dict(purged=old, dry_run=dry_run)


# ---------- looking (index first) ----------

def find(folder=None, ext=None, name=None, larger=None, smaller=None, older_days=None, newer_days=None,
         dirs=False, limit=200, offset=0, group=None, tag=None):
    """Query the catalog (not live iCloud). group: None (rows) | 'parent' | 'ext' | 'year' | 'dupes'
    | 'folder' (size of everything beneath each folder) | 'tag' (what files show) | 'kind' | 'exact-dupes' (same contents)
    | 'visual-dupes' (same picture, also resized or re-saved). tag: only files that show that."""
    where, args = ["NOT (root='Documents' AND top_level=?)"], [MIRROR_PATH.split("/", 1)[1]]
    if folder:
        f = normalize(folder)
        where.append("(path LIKE ? ESCAPE '\\' )")
        args.append(_like(f))
    if not dirs:
        where.append("is_dir=0")
    if ext:
        exts = [e.lower().lstrip(".") for e in (ext if isinstance(ext, (list, tuple)) else str(ext).split(","))]
        where.append(f"extension IN ({','.join('?' * len(exts))})")
        args += exts
    if name:
        where.append("name LIKE ? ESCAPE '\\'")
        args.append(name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("*", "%").replace("?", "_"))
    if larger is not None:
        where.append("size>=?"); args.append(int(larger))
    if smaller is not None:
        where.append("size<?"); args.append(int(smaller))
    if older_days is not None:
        where.append("mod_time < datetime('now', ?)"); args.append(f"-{int(older_days)} day")
    if newer_days is not None:
        where.append("mod_time >= datetime('now', ?)"); args.append(f"-{int(newer_days)} day")
    images = bool(tag) or group in ("tag", "kind", "visual-dupes", "exact-dupes")
    if images and not images_db().exists():
        raise ValueError("The image index has not been built yet.")
    if tag:
        where.append("path IN (SELECT s.path FROM img.seen s JOIN img.items i ON i.id=s.item WHERE i.tag=?)"); args.append(tag)
    w, lead = " AND ".join(where), []
    with contextlib.closing(sqlite3.connect(CAT.as_uri() + "?mode=ro", uri=True, timeout=10)) as c:
        if images:
            c.execute("ATTACH DATABASE ? AS img", (images_db().as_uri() + "?mode=ro",))
        joined = "JOIN img.seen s ON s.path=f.path JOIN img.items i ON i.id=s.item"
        if group in ("tag", "kind"):
            q = f"""SELECT i.{group} {group}, count(*) n, sum(f.size) bytes FROM (SELECT path, size FROM files WHERE {w}) f
                    {joined} WHERE i.{group} IS NOT NULL GROUP BY 1 ORDER BY n DESC LIMIT ? OFFSET ?"""
        elif group == "exact-dupes":         # the same contents, whatever the name; bytes = what the extra copies take up
            q = f"""SELECT count(*) n, max(f.size) size, sum(f.size)-max(f.size) bytes, group_concat(f.path, ' | ') paths
                    FROM (SELECT path, size FROM files WHERE {w} AND size>0) f {joined}
                    GROUP BY s.item HAVING n>1 ORDER BY bytes DESC LIMIT ? OFFSET ?"""
        elif group == "folder":              # everything beneath each folder one level down
            base = normalize(folder) if folder else ""
            cut = len(base) + 2 if base else 1
            q = f"""SELECT parent||CASE WHEN one='' THEN '' ELSE one END folder, count(*) n, sum(size) bytes, max(mod_time) newest FROM (
                    SELECT {"?" if base else "''"} parent, size, mod_time, CASE instr(substr(path,{cut}),'/') WHEN 0 THEN '(loose files)'
                    ELSE substr(path,{cut},instr(substr(path,{cut}),'/')-1) END one FROM files WHERE {w})
                    GROUP BY 1 ORDER BY bytes DESC LIMIT ? OFFSET ?"""
            if base:
                lead = [base + "/"]
        elif group == "visual-dupes":        # same hash and same shape (width/height within 2%)
            q = f"""SELECT i.dhash hash, count(*) n, sum(f.size) bytes, group_concat(f.path||' ('||i.width||'x'||i.height||')', ' | ') paths
                    FROM (SELECT path, size FROM files WHERE {w}) f
                    {joined} WHERE i.dhash IS NOT NULL AND i.height>0
                    GROUP BY i.dhash, round(50.0*i.width/i.height) HAVING n>1 ORDER BY bytes DESC LIMIT ? OFFSET ?"""
        elif group == "parent":
            q = f"SELECT parent, count(*) n, sum(size) bytes, max(mod_time) newest FROM files WHERE {w} GROUP BY parent ORDER BY n DESC LIMIT ? OFFSET ?"
        elif group == "ext":
            q = f"SELECT coalesce(extension,'(none)') ext, count(*) n, sum(size) bytes FROM files WHERE {w} GROUP BY 1 ORDER BY n DESC LIMIT ? OFFSET ?"
        elif group == "year":
            q = f"SELECT substr(mod_time,1,4) year, count(*) n, sum(size) bytes FROM files WHERE {w} GROUP BY 1 ORDER BY 1 DESC LIMIT ? OFFSET ?"
        elif group == "dupes":
            q = f"""SELECT name, size, count(*) n, group_concat(path, ' | ') paths FROM files WHERE {w} AND size>0
                    GROUP BY name, size HAVING n>1 ORDER BY size*n DESC LIMIT ? OFFSET ?"""
        else:
            q = f"SELECT path, size, mod_time, is_dir FROM files WHERE {w} ORDER BY path LIMIT ? OFFSET ?"
        c.row_factory = sqlite3.Row
        rows = [dict(r) for r in c.execute(q, lead + args + [int(limit), int(offset)])]
        total = c.execute(f"SELECT count(*), sum(size) FROM files WHERE {w}", args).fetchone()
    return dict(matches=total[0], bytes=total[1] or 0, rows=rows, offset=offset, more=total[0] > offset + len(rows) if not group else None)


def find_images(query, folder=None, limit=20):
    """Files by what they show. Runs in its own short process, so the hub never keeps the model in memory."""
    if not images_db().exists():
        raise ValueError("The image index has not been built yet.")
    cmd = [sys.executable, "-m", "autograph", "run", "apple-icloud-drive", "images", "--search=" + query, "--limit", str(int(limit))]
    if folder:
        cmd += ["--folder=" + normalize(folder)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if p.returncode:
        raise RuntimeError("image search failed: " + p.stderr.strip()[-200:])
    return json.loads(p.stdout)


def ls(path):
    """Live listing of one folder (iCloud, not the index)."""
    p = normalize(path) if path and path.strip("/") not in ROOTS else (path or "").strip("/")
    if p and p.split("/", 1)[0] not in ROOTS:
        raise ValueError("outside " + ", ".join(ROOTS))
    listing = live_list(p)
    if listing is None:
        raise ValueError("No such folder: " + p)
    return [dict(name=k, dir=bool(e.get("IsDir")), size=e.get("Size"), modified=e.get("ModTime")) for k, e in sorted(listing.items())
            if not (p == "Documents" and k == MIRROR_PATH.split("/", 1)[1])]


def stat(paths):
    out = []
    for raw in paths:
        p = normalize(raw)
        mp = on_mount(p)
        if os.path.lexists(mp):
            st = os.lstat(mp)
            out.append(dict(path=p, exists=True, dir=os.path.isdir(mp), size=None if os.path.isdir(mp) else st.st_size,
                            modified=dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc).isoformat(timespec="seconds")))
        else:
            out.append(dict(path=p, exists=False))
    return out


def doctor(live=True):
    """Checks: mount, catalog columns, log, login (one tiny live call), and a write/undo trial in Documents/_autograph-test."""
    probs, notes = [], []
    if not mount_ok():
        probs.append(f"iCloud Drive not mounted at {MOUNT}")
    try:
        with contextlib.closing(sqlite3.connect(CAT.as_uri() + "?mode=ro", uri=True)) as c:
            cols = [r[1] for r in c.execute("PRAGMA table_info(files)")]
            if "root" not in cols:
                probs.append("catalog has no root column (run the drive-paths migration)")
            else:
                notes.append("catalog roots: " + ", ".join(f"{r} {n}" for r, n in c.execute("SELECT root, count(*) FROM files GROUP BY root")))
    except sqlite3.Error as e:
        probs.append(f"catalog unreadable: {e}")
    log_db().close()
    if live and not probs:
        try:
            live_list("Documents")
            notes.append("iCloud login works")
            t = f"Documents/_autograph-test/doctor-{secrets.token_hex(3)}.txt"
            r = put(t, b"autograph files doctor\n", caller="doctor")
            if r["state"] != "done":
                probs.append("test write not confirmed on iCloud: " + str(r.get("error")))
            else:
                u = undo(r["batch"], caller="doctor")
                if u["counts"].get("done") != 1:
                    probs.append("test undo failed: " + json.dumps(u)[:200])
                else:
                    notes.append("write, verify and undo work")
        except LoginError as e:
            probs.append(str(e))
    return dict(ok=not probs, problems=probs, notes=notes)
