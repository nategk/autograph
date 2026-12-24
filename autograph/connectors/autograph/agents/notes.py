"""What a job does to notes: where a note call lands on disk, the note as it was before the job first touched it, and
putting it back (agent_undo).

Jobs address notes by file path in the data folder's project (identifier="projects/plan.md"), so every change is
known before it happens. Before the first change to a note, its bytes (or the fact it did not exist) go into the
queue's `changes` table; after each change, a hash of what the job left. Undo puts back each note the job left as it
was, and skips (and names) any note someone changed after the job. Notes live in a git repo too, so nothing here is the
only copy. The files are written directly; the notes service picks the change up from disk like any other edit."""
import hashlib, os, time

from autograph.core import settings

MAX_CHANGES = 25          # notes one job may change without a yes
META = "_meta/"           # settings: always a major step


class Refused(ValueError):
    """A note call a job may not make, with the reason in plain words."""


def _project_ok(project):
    p = (project or "").strip()
    return p in (settings.PROJECT, "") or p.rsplit("/", 1)[-1] == settings.PROJECT


def rel_path(arguments, must_exist):
    """The data-folder path a note call addresses, or Refused. `must_exist` for edits, deletes and moves."""
    if not _project_ok(arguments.get("project")):
        raise Refused(f"jobs change notes in the {settings.PROJECT!r} project only")
    ident = (arguments.get("identifier") or "").strip()
    if not ident:
        raise Refused("jobs address notes by file path: pass identifier='folder/name.md' (title and directory, "
                      "and whole-folder paths, are not available to jobs)")
    if ident.startswith(("memory://", "http:", "https:")):
        raise Refused("jobs address notes by file path ('folder/name.md'), not by URL or permalink")
    ident = ident.lstrip("/")
    if ident.startswith(settings.PROJECT + "/"):
        ident = ident[len(settings.PROJECT) + 1:]
    parts = ident.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts) or "\\" in ident:
        raise Refused(f"bad note path {ident!r}")
    if not os.path.splitext(parts[-1])[1]:
        ident += ".md"
    full = os.path.realpath(os.path.join(settings.ROOT, ident))
    if not full.startswith(settings.ROOT + os.sep):
        raise Refused(f"{ident} is outside the notes")
    if must_exist and not os.path.isfile(full):
        raise Refused(f"no note at {ident}: jobs address notes by their file path ('folder/name.md')")
    return ident


def full(rel):
    return os.path.join(settings.ROOT, rel)


def read(rel):
    try:
        with open(full(rel), "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def digest(data):
    return None if data is None else hashlib.sha256(data).hexdigest()


def snapshot(c, jid, rel, now=None):
    """Keep the note as it is now, before the job's first change to it (later changes keep the first copy)."""
    data = read(rel)
    c.execute("INSERT OR IGNORE INTO changes(job_id, path, existed, before, at) VALUES(?,?,?,?,?)",
              (jid, rel, int(data is not None), data, now or time.time()))


def settle(c, jid, rel, ok):
    """After the notes service answered: remember what the job left, or forget a first change that did not happen."""
    data = read(rel)
    row = c.execute("SELECT existed, before, after_hash FROM changes WHERE job_id=? AND path=?", (jid, rel)).fetchone()
    if not row:
        return
    if not ok and row["after_hash"] is None and digest(data) == digest(row["before"] if row["existed"] else None):
        c.execute("DELETE FROM changes WHERE job_id=? AND path=?", (jid, rel))
        return
    c.execute("UPDATE changes SET after_hash=? WHERE job_id=? AND path=?", (digest(data) or "gone", jid, rel))


def count(c, jid):
    return c.execute("SELECT COUNT(*) FROM changes WHERE job_id=?", (jid,)).fetchone()[0]


def touched(c, jid, rel):
    return c.execute("SELECT 1 FROM changes WHERE job_id=? AND path=?", (jid, rel)).fetchone() is not None


def _write(rel, data):
    path = full(rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".undo-tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def undo(c, jid):
    """Put back every note the job changed. Returns {"restored": [...], "removed": [...], "skipped": [{path, why}]}."""
    out = {"restored": [], "removed": [], "skipped": []}
    for r in c.execute("SELECT * FROM changes WHERE job_id=? ORDER BY at DESC, path", (jid,)).fetchall():
        rel, now = r["path"], read(r["path"])
        left = r["after_hash"]
        if left and (digest(now) or "gone") != left:
            out["skipped"].append({"path": rel, "why": "changed by someone else after the job; left as it is now"})
            continue
        if r["existed"]:
            if now != r["before"]:
                _write(rel, r["before"])
            out["restored"].append(rel)
        else:
            if now is not None:
                os.unlink(full(rel))
            out["removed"].append(rel)
    return out
