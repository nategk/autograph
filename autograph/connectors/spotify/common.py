"""Shared bits for the Spotify ingest (no LLM): paths, note writing, SQLite play store, history notes.

Credentials/tokens live in ~/.config/autograph/spotify (never in the repo). Raw play history lives in
~/.local/share/autograph/spotify/history.db (outside the repo); only small aggregates and notes go into Autograph.
"""
from autograph.core import settings
import os, re, sys, json, sqlite3, datetime, unicodedata, fcntl, contextlib
HERE = os.path.dirname(os.path.abspath(__file__))
from autograph.core import notes as common

ROOT = settings.ROOT
CONF = os.environ.get("SPOTIFY_CONFIG_DIR") or os.path.join(settings.CONFIG, "spotify")
DATA = os.environ.get("SPOTIFY_DATA_DIR") or os.path.join(settings.SHARE, "spotify")
TODAY = datetime.date.today().isoformat()
MIN_MS = 30000  # Spotify counts a stream at 30 s; rows with unknown duration (API polling) count as streams


def slug(s, n=60):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:n].strip("-") or "untitled"


def q(s):
    """YAML-safe double-quoted scalar that the index builder (autograph index) can strip back to plain text."""
    return '"' + re.sub(r"\s+", " ", str(s or "")).replace("\\", " ").replace('"', "'").strip() + '"'


def write_text(path, text):
    """Write only when content changed (ignoring the `updated:` line) so git stays quiet."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = common.keep_permalink(path, text)
    try:
        cur = open(path, encoding="utf-8").read()
        strip = lambda t: re.sub(r"(?m)^updated:.*$", "", t)
        if strip(cur) == strip(text):
            return False
    except OSError:
        pass
    open(path, "w", encoding="utf-8").write(text)
    return True


def write_note(rel, title, summary, body, tags, extra=None):
    ex = "".join(f"{k}: {v}\n" for k, v in (extra or {}).items())
    text = (f"---\ntitle: {q(title)}\ntype: note\ntags: [{', '.join(['music', 'spotify'] + tags)}]\nsummary: {q(summary)}\n"
            f"source: Spotify Web API / streaming-history export, built by autograph run spotify (no LLM)\n"
            f"generated_by: spotify.py\n{ex}updated: {TODAY}\nschema_version: 1\n---\n{body.rstrip()}\n")
    return write_text(os.path.join(ROOT, rel), text)


@contextlib.contextmanager
def lock():
    os.makedirs(DATA, mode=0o700, exist_ok=True)
    fh = open(os.path.join(DATA, "lock"), "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield
    finally:
        fh.close()


def norm_ts(s):
    """-> 'YYYY-MM-DDTHH:MM:SSZ' (UTC, whole seconds) from API or export timestamps."""
    s = str(s).strip().replace(" ", "T")
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d)?)", s)
    t = m.group(1) if m else s[:19]
    return (t + ":00" if len(t) == 16 else t) + "Z"


def db():
    os.makedirs(DATA, mode=0o700, exist_ok=True)
    c = sqlite3.connect(os.path.join(DATA, "history.db"))
    c.execute("""CREATE TABLE IF NOT EXISTS plays(
        ts TEXT NOT NULL, uri TEXT NOT NULL, kind TEXT NOT NULL, track TEXT, artist TEXT, album TEXT, show TEXT,
        ms_played INTEGER, skipped INTEGER, platform TEXT, source TEXT NOT NULL, PRIMARY KEY(ts, uri))""")
    c.execute("CREATE INDEX IF NOT EXISTS plays_artist ON plays(artist)")
    return c


def add_plays(c, rows, source):
    """rows: dicts with ts, uri, kind, track, artist, album, show, ms_played, skipped, platform. Returns (new, upgraded).
    Export rows (known duration) replace API rows for the same second+uri; API rows never overwrite export rows."""
    new = up = 0
    for r in rows:
        cur = c.execute("SELECT source FROM plays WHERE ts=? AND uri=?", (r["ts"], r["uri"])).fetchone()
        vals = (r["ts"], r["uri"], r["kind"], r.get("track"), r.get("artist"), r.get("album"), r.get("show"),
                r.get("ms_played"), r.get("skipped"), r.get("platform"), source)
        if cur is None:
            c.execute("INSERT INTO plays VALUES(?,?,?,?,?,?,?,?,?,?,?)", vals); new += 1
        elif source == "export" and cur[0] != "export":
            c.execute("REPLACE INTO plays VALUES(?,?,?,?,?,?,?,?,?,?,?)", vals); up += 1
    c.commit()
    return new, up


# ---------------------------------------------------------------- history notes
CNT = f"kind='track' AND (ms_played IS NULL OR ms_played>={MIN_MS})"


def _h(ms, k):
    return f" ({ms / 3.6e6:.1f}h)" if k else ""


def _rank(c, sql, params=()):
    return c.execute(sql, params).fetchall()


def _top_lists(c, where="1=1", params=(), na=25, nt=25, nal=0):
    out = []
    a = _rank(c, f"SELECT artist, COUNT(*) n, COALESCE(SUM(ms_played),0), COUNT(ms_played) FROM plays WHERE {CNT} AND {where} AND artist<>'' GROUP BY artist ORDER BY n DESC, 3 DESC LIMIT {na}", params)
    out.append("### Top artists\n" + "\n".join(f"{i}. {r[0]} — {r[1]} plays{_h(r[2], r[3])}" for i, r in enumerate(a, 1)) if a else "")
    t = _rank(c, f"SELECT track, artist, COUNT(*) n, COALESCE(SUM(ms_played),0), COUNT(ms_played) FROM plays WHERE {CNT} AND {where} AND track<>'' GROUP BY track, artist ORDER BY n DESC, 4 DESC LIMIT {nt}", params)
    out.append("### Top tracks\n" + "\n".join(f"{i}. {r[1]} — {r[0]} — {r[2]} plays" for i, r in enumerate(t, 1)) if t else "")
    if nal:
        al = _rank(c, f"SELECT album, artist, COUNT(*) n FROM plays WHERE {CNT} AND {where} AND album<>'' GROUP BY album, artist ORDER BY n DESC LIMIT {nal}", params)
        out.append("### Top albums (by plays of their tracks)\n" + "\n".join(f"{i}. {r[1]} — {r[0]} — {r[2]} plays" for i, r in enumerate(al, 1)) if al else "")
    return "\n\n".join(x for x in out if x)


def _podcasts(c, where="1=1", params=()):
    p = _rank(c, f"SELECT show, COUNT(*) n, COALESCE(SUM(ms_played),0) FROM plays WHERE kind='episode' AND {where} AND show<>'' GROUP BY show ORDER BY 3 DESC LIMIT 10", params)
    return ("### Top podcasts (by time)\n" + "\n".join(f"{i}. {r[0]} — {r[1]} plays, {r[2] / 3.6e6:.1f}h" for i, r in enumerate(p, 1))) if p else ""


def render_history():
    c = db()
    src = _rank(c, "SELECT source, COUNT(*), MIN(ts), MAX(ts) FROM plays GROUP BY source")
    total = c.execute(f"SELECT COUNT(*) FROM plays WHERE {CNT}").fetchone()[0]
    if not src:
        write_note("music/listening-history.md", "Spotify listening history",
                   f"{settings.OWNER_S} Spotify listening history; no data collected yet.",
                   "No listening data yet. The hourly API poll only sees the last 50 plays; full history needs Spotify's extended streaming history export (drop it in ~/.local/share/autograph/spotify/inbox/ where the job runs, or run `autograph run spotify history import`).", ["history"])
        return
    cov = "\n".join(f"- {s}: {n} rows, {a[:10]} to {b[:10]}" for s, n, a, b in src)
    yrs = _rank(c, f"SELECT substr(ts,1,4) y, COUNT(*), COALESCE(SUM(ms_played),0), COUNT(ms_played), COUNT(DISTINCT artist), COALESCE(SUM(skipped),0), COUNT(skipped) FROM plays WHERE {CNT} GROUP BY y ORDER BY y")
    ytab = "\n".join(f"- {y}: {n} plays, {_h(ms, k).strip(' ()') or 'hours n/a'}, {na} artists" + (f", {100 * sk // sn}% skipped" if sn else "") for y, n, ms, k, na, sk, sn in yrs)
    recent = _rank(c, "SELECT ts, artist, track, kind, show FROM plays ORDER BY ts DESC LIMIT 40")
    rec = "\n".join(f"- {t[:10]} {t[11:16]} {a or s or '?'} — {tr or '?'}" for t, a, tr, k, s in recent)
    last12 = _top_lists(c, "ts >= date('now','-365 day')", na=20, nt=20)
    last90 = _top_lists(c, "ts >= date('now','-90 day')", na=15, nt=15)
    body = f"""Counts are streams of >=30 s (API-polled rows have no duration and count as streams). Times UTC.

## Coverage
{cov}
- Only the extended streaming history export reaches back before API polling began; API polling keeps the last 50 plays at a time (hourly).

## Plays per year
Total counted: {total}
{ytab}

## Last 90 days
{last90 or '(none)'}

## Last 12 months
{last12 or '(none)'}

## All time
{_top_lists(c, na=30, nt=30, nal=15)}

{_podcasts(c)}

## Latest 40 plays
{rec}

Per-year detail: music/history/<year>.md. Raw rows are not in the notes (they stay in the local Spotify database on the server)."""
    write_note("music/listening-history.md", "Spotify listening history",
               f"{settings.OWNER_S} Spotify listening: plays per year, all-time/12-month/90-day top artists and tracks, latest plays.", body, ["history"])
    for y, n, *_ in yrs:
        if n < 50:
            continue
        mon = _rank(c, f"SELECT substr(ts,1,7), COUNT(*) FROM plays WHERE {CNT} AND substr(ts,1,4)=? GROUP BY 1 ORDER BY 1", (y,))
        yb = f"""## {y} at a glance
{n} counted plays. Plays per month: {', '.join(f'{m[5:]}={k}' for m, k in mon)}

{_top_lists(c, "substr(ts,1,4)=?", (y,), na=30, nt=30, nal=15)}

{_podcasts(c, "substr(ts,1,4)=?", (y,))}"""
        write_note(f"music/history/{y}.md", f"Spotify listening {y}",
                   f"What {settings.OWNER} played on Spotify in {y}: top artists, tracks, albums and plays per month.", yb, ["history", "year"], {"year": y})
