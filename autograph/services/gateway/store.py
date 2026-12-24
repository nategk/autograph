from autograph.core import settings
import os, re, sqlite3, hashlib, time, secrets
DB = os.environ.get("AUTOGRAPH_AUTH_DB", os.path.join(settings.SHARE, "gateway", "auth.db"))
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS credentials(id TEXT PRIMARY KEY, public_key TEXT, sign_count INT, created INT, label TEXT);
CREATE TABLE IF NOT EXISTS clients(client_id TEXT PRIMARY KEY, name TEXT, redirect_uris TEXT, created INT);
CREATE TABLE IF NOT EXISTS codes(hash TEXT PRIMARY KEY, client_id TEXT, redirect_uri TEXT, challenge TEXT, scope TEXT, expires INT, used INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS tokens(hash TEXT PRIMARY KEY, kind TEXT, client_id TEXT, scope TEXT, expires INT, revoked INT DEFAULT 0, used INT DEFAULT 0, family TEXT, created INT);
CREATE TABLE IF NOT EXISTS enroll(hash TEXT PRIMARY KEY, expires INT, attempts INT DEFAULT 0);
"""
def db():
    os.makedirs(os.path.dirname(os.path.abspath(DB)), mode=0o700, exist_ok=True)
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    try: os.chmod(DB, 0o600)
    except OSError: pass
    return c
def h(x): return hashlib.sha256(x.encode()).hexdigest()
def now(): return int(time.time())
def meta(c, k, default=None):
    r = c.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default
def set_meta(c, k, v): c.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, v)); c.commit()
def token_id(family):
    """A stable, non-secret id for one grant (an app's sign-in, or one job): the same across refreshes."""
    return "t" + h("id:" + (family or ""))[:15]

JOB_CLIENT = "pi-jobs"          # the one client job tokens belong to; it has no redirect URIs, so it can't sign in

def grant_scope(c, tid):
    """The scope of the live grant with this token id (newest token in its family), or None if revoked or expired."""
    rows = c.execute("SELECT family, scope, created FROM tokens WHERE revoked=0 AND expires>? ORDER BY created DESC", (now(),)).fetchall()
    for r in rows:
        if token_id(r["family"]) == tid:
            return r["scope"]
    return None

def mint_job_token(job, caller_token_id, scope, minutes, prefix="autograph"):
    """A token for one job: never wider than the calling app's live grant, never `run` (a job can't start jobs), and
    gone after `minutes` or when revoked. Returns (token, token_id, expires)."""
    if not re.fullmatch(r"[A-Za-z0-9-]{6,64}", job or ""):
        raise ValueError("bad job id")
    c = db(); caller = grant_scope(c, caller_token_id)
    if caller is None:
        raise PermissionError("the app that asked for this job no longer has a live sign-in")
    want = {f"{prefix}:{s}" for s in (scope or "").split()} or set(caller.split())
    granted = [s for s in caller.split() if s in want and s != f"{prefix}:run"]
    if f"{prefix}:read" not in granted:
        raise PermissionError("a job token needs read, and the calling app's grant does not include it")
    family = "job:" + job
    c.execute("UPDATE tokens SET revoked=1 WHERE family=?", (family,))
    c.execute("INSERT OR IGNORE INTO clients VALUES(?,?,?,?)", (JOB_CLIENT, JOB_CLIENT, "[]", now()))
    tok = secrets.token_urlsafe(32); exp = now() + int(minutes) * 60
    c.execute("INSERT INTO tokens(hash,kind,client_id,scope,expires,family,created) VALUES(?,?,?,?,?,?,?)",
              (h(tok), "access", JOB_CLIENT, " ".join(granted), exp, family, now()))
    c.commit()
    return tok, token_id(family), exp

def revoke_job_token(job):
    c = db(); n = c.execute("UPDATE tokens SET revoked=1 WHERE family=? AND revoked=0", ("job:" + job,)).rowcount; c.commit()
    return n

def new_enroll_code(minutes=15):
    c = db(); code = secrets.token_urlsafe(24)
    c.execute("INSERT INTO enroll(hash,expires) VALUES(?,?)", (h(code), now()+minutes*60)); c.commit()
    return code
