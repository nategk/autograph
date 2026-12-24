"""The job queue: one SQLite file in AUTOGRAPH_SHARE/agents/. The hub's tools add and read rows; the worker runs them.

States: queued, waiting for memory, starting, running, done, failed, timed out, cancelled, waiting for approval.
("starting" is the worker's hand-off to the launcher, which refuses any job not in that state.)
Two more tables hold what a job did to things outside its folder: `changes` (each note its token wrote, with the note as
it was before, for agent_undo) and `steps` (major steps held for the owner's yes: kind, plain summary, exact detail).
Limits: at most MAX_WAITING jobs queued or waiting for memory, and MAX_PER_DAY jobs in any 24 hours."""
import json, os, secrets, sqlite3, time

from autograph.core import settings

HOME = os.path.join(settings.SHARE, "agents")
DB = os.path.join(HOME, "queue.db")
STAGING = os.path.join(HOME, "staging")
MAX_WAITING, MAX_PER_DAY = 5, 30
WAITING = ("queued", "waiting for memory")
ACTIVE = ("starting", "running")
FINAL = ("done", "failed", "timed out", "cancelled")
APPROVAL = "waiting for approval"
SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
  id TEXT PRIMARY KEY, created REAL NOT NULL, agent TEXT NOT NULL, mode TEXT NOT NULL, task TEXT NOT NULL,
  inputs TEXT NOT NULL DEFAULT '[]', timeout_min INTEGER NOT NULL, save_note INTEGER NOT NULL DEFAULT 0,
  client TEXT, scope TEXT, caller_token_id TEXT, repo TEXT,
  state TEXT NOT NULL, reason TEXT, started REAL, ended REAL, waiting_since REAL,
  exit_code INTEGER, peak_memory_mb REAL, progress TEXT, launcher_pid INTEGER, cancel INTEGER NOT NULL DEFAULT 0,
  token_id TEXT, outcome TEXT, note TEXT);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, created);
CREATE TABLE IF NOT EXISTS changes(
  job_id TEXT NOT NULL, path TEXT NOT NULL, existed INTEGER NOT NULL, before BLOB, after_hash TEXT, at REAL NOT NULL,
  PRIMARY KEY(job_id, path));
CREATE TABLE IF NOT EXISTS steps(
  job_id TEXT NOT NULL, n INTEGER NOT NULL, kind TEXT NOT NULL, summary TEXT NOT NULL, detail TEXT NOT NULL,
  created REAL NOT NULL, state TEXT NOT NULL DEFAULT 'held', result TEXT, PRIMARY KEY(job_id, n));
"""
# columns added after the first release of the table (added in place on an existing queue)
LATER = {"proposal": "TEXT", "proposed_at": "REAL", "approved_at": "REAL", "approved_by": "TEXT", "pushed": "TEXT",
         "undone_at": "REAL", "undo": "TEXT"}
APPROVAL_HOURS = 24


class Full(Exception):
    """The queue or the day's quota is full."""


def connect(path=None):
    path = path or DB
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    c = sqlite3.connect(path, timeout=15, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(SCHEMA)
    have = {r[1] for r in c.execute("PRAGMA table_info(jobs)")}
    for col, kind in LATER.items():
        if col not in have:
            c.execute(f"ALTER TABLE jobs ADD COLUMN {col} {kind}")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return c


def new_id(now=None):
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(now or time.time())) + "-" + secrets.token_hex(2)


def submit(c, agent, mode, task, inputs, timeout_min, save_note, client, scope, caller_token_id, repo=None, now=None):
    now = now or time.time()
    c.execute("BEGIN IMMEDIATE")
    try:
        waiting = c.execute(f"SELECT COUNT(*) FROM jobs WHERE state IN ({','.join('?' * len(WAITING))})", WAITING).fetchone()[0]
        if waiting >= MAX_WAITING:
            raise Full(f"{waiting} jobs are already waiting; the queue holds at most {MAX_WAITING}")
        today = c.execute("SELECT COUNT(*) FROM jobs WHERE created > ?", (now - 86400,)).fetchone()[0]
        if today >= MAX_PER_DAY:
            raise Full(f"{today} jobs in the last 24 hours; the limit is {MAX_PER_DAY} a day")
        jid = new_id(now)
        while c.execute("SELECT 1 FROM jobs WHERE id=?", (jid,)).fetchone():
            jid = new_id(now)
        c.execute("INSERT INTO jobs(id, created, agent, mode, task, inputs, timeout_min, save_note, client, scope, caller_token_id,"
                  " repo, state) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'queued')",
                  (jid, now, agent, mode, task, json.dumps(inputs), int(timeout_min), int(bool(save_note)), client, scope,
                   caller_token_id, repo))
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise
    return jid


def get(c, jid):
    r = c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    return dict(r) if r else None


def recent(c, n=10):
    return [dict(r) for r in c.execute("SELECT * FROM jobs ORDER BY created DESC, id DESC LIMIT ?", (n,))]


def position(c, job):
    """1 for the next job to start, 0 when it is not waiting."""
    if job["state"] not in WAITING:
        return 0
    ahead = c.execute(f"SELECT COUNT(*) FROM jobs WHERE state IN ({','.join('?' * len(WAITING + ACTIVE))}) AND (created < ? OR (created = ? AND id < ?))",
                      WAITING + ACTIVE + (job["created"], job["created"], job["id"])).fetchone()[0]
    return ahead + 1


def update(c, jid, **fields):
    if fields:
        c.execute(f"UPDATE jobs SET {', '.join(k + '=?' for k in fields)} WHERE id=?", (*fields.values(), jid))


def claim_next(c):
    """The oldest queued job, moved to "starting" (one worker, one job at a time), or None."""
    c.execute("BEGIN IMMEDIATE")
    try:
        if c.execute(f"SELECT 1 FROM jobs WHERE state IN ({','.join('?' * len(ACTIVE))}) OR state='waiting for memory'", ACTIVE).fetchone():
            c.execute("COMMIT"); return None
        r = c.execute("SELECT id FROM jobs WHERE state='queued' ORDER BY created, id LIMIT 1").fetchone()
        if r:
            c.execute("UPDATE jobs SET state='starting' WHERE id=?", (r["id"],))
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise
    return get(c, r["id"]) if r else None


def request_cancel(c, jid, now=None):
    """Cancel now if it hasn't started; otherwise flag it for the worker. Returns the job's state after the call."""
    job = get(c, jid)
    if not job:
        raise KeyError(jid)
    if job["state"] == "queued":
        update(c, jid, state="cancelled", reason="cancelled before it started", ended=now or time.time())
    elif job["state"] in ("waiting for memory",) + ACTIVE:
        update(c, jid, cancel=1)
    return get(c, jid)["state"]


def by_token(c, token_id):
    """The job a job token belongs to (the worker records the token id when it mints it), or None."""
    if not token_id:
        return None
    r = c.execute("SELECT * FROM jobs WHERE token_id=?", (token_id,)).fetchone()
    return dict(r) if r else None


def changes(c, jid):
    return [dict(r) for r in c.execute("SELECT * FROM changes WHERE job_id=? ORDER BY at, path", (jid,))]


def steps(c, jid, state=None):
    q, args = "SELECT * FROM steps WHERE job_id=?", [jid]
    if state:
        q += " AND state=?"; args.append(state)
    out = [dict(r) for r in c.execute(q + " ORDER BY n", args)]
    for s in out:
        s["detail"] = json.loads(s["detail"])
    return out


def hold(c, jid, kind, summary, detail, now=None):
    """Record a major step for the owner's yes. Returns its number (1, 2, ...)."""
    c.execute("BEGIN IMMEDIATE")
    try:
        n = c.execute("SELECT COALESCE(MAX(n), 0) + 1 FROM steps WHERE job_id=?", (jid,)).fetchone()[0]
        c.execute("INSERT INTO steps(job_id, n, kind, summary, detail, created) VALUES(?,?,?,?,?,?)",
                  (jid, n, kind, summary, json.dumps(detail, sort_keys=True), now or time.time()))
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise
    return n


def digest(held):
    """A fingerprint of a proposal: exactly these steps, in this order."""
    import hashlib
    body = json.dumps([[s["n"], s["kind"], s["summary"], s["detail"]] for s in held], sort_keys=True)
    return "p" + hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def forget(c, before):
    """Retention: drop jobs (and their logs of changes and steps) that ended before this time. Returns how many."""
    ids = [r[0] for r in c.execute(f"SELECT id FROM jobs WHERE ended IS NOT NULL AND ended < ? AND state IN ({','.join('?' * len(FINAL))})",
                                   (before,) + FINAL)]
    for jid in ids:
        for t in ("changes", "steps"):
            c.execute(f"DELETE FROM {t} WHERE job_id=?", (jid,))
        c.execute("DELETE FROM jobs WHERE id=?", (jid,))
    return len(ids)
