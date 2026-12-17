#!/usr/bin/env python3
"""Local full-text index of the iMessage/SMS copy in data/messages/ (filed by `ingest`, git-ignored, kept only where the data folder lives).
Index: ~/.local/share/autograph/messages/index.db (mode 600), SQLite FTS5, never in the repo, never mirrored. Incremental: only monthly files whose size/mtime changed are re-read.
Built for an LLM to triage quickly: messages are grouped into CONVERSATIONS (a burst of messages in one chat; a gap of more than 4 hours starts a new one) and each conversation
gets a start/end, size, participants, a preview and its most distinctive keywords (TF-IDF, no LLM), so a search can answer "is there anything relevant in this thread?" at a glance.
Used by the messages_* tools (tools.py in this package, served by the hub). Read-only toward the message files.
  autograph run apple-messages index [--full]     build or refresh (--full also recomputes the keyword statistics)      autograph run apple-messages index status"""
from autograph.core import settings
import os, re, sys, math, sqlite3, time, collections
ROOT = settings.ROOT
SRC = os.environ.get("AUTOGRAPH_MESSAGES_SRC", f"{ROOT}/data/messages"); DB = os.environ.get("AUTOGRAPH_MESSAGES_DB", os.path.join(settings.SHARE, "messages/index.db"))
GAP_HOURS = 4
SCHEMA = """
CREATE TABLE IF NOT EXISTS chats(folder TEXT PRIMARY KEY, name TEXT, n INT, first TEXT, last TEXT);
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, mtime REAL, size INT);
CREATE TABLE IF NOT EXISTS msgs(rid INTEGER PRIMARY KEY, folder TEXT, month TEXT, ts TEXT, sender TEXT, text TEXT, cid INTEGER);
CREATE INDEX IF NOT EXISTS msgs_chat ON msgs(folder, ts);
CREATE TABLE IF NOT EXISTS convos(cid INTEGER PRIMARY KEY, folder TEXT, start_ts TEXT, end_ts TEXT, n INT, senders TEXT, preview TEXT, keywords TEXT);
CREATE INDEX IF NOT EXISTS convos_folder ON convos(folder, start_ts);
CREATE TABLE IF NOT EXISTS df(term TEXT PRIMARY KEY, n INT);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(text, sender, content='msgs', content_rowid='rid', tokenize='porter unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS msgs_ai AFTER INSERT ON msgs BEGIN INSERT INTO fts(rowid,text,sender) VALUES(new.rid,new.text,new.sender); END;
CREATE TRIGGER IF NOT EXISTS msgs_ad AFTER DELETE ON msgs BEGIN INSERT INTO fts(fts,rowid,text,sender) VALUES('delete',old.rid,old.text,old.sender); END;
"""
LINE = re.compile(r"^- (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) \*\*(.*?):\*\* ?(.*)$")
STOP = set("""that this with have from they your what when will just like good thanks thank yeah okay haha lmao about there their would could should been were then than them into over also some very much more what's it's i'm
don't can't didn't doesn't going gonna want need know think back down here come home today tonight tomorrow yesterday right time still really maybe sure more lol yes nope sorry please hello""".split())
WORD = re.compile(r"[a-zà-ÿ]{4,}")
def connect(readonly=False):
    if readonly: return sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=30)
    os.makedirs(os.path.dirname(DB), mode=0o700, exist_ok=True)
    if not os.path.exists(DB): os.close(os.open(DB, os.O_CREAT | os.O_WRONLY, 0o600))
    c = sqlite3.connect(DB, timeout=60); c.execute("PRAGMA journal_mode=WAL")
    try: c.execute("ALTER TABLE msgs ADD COLUMN cid INTEGER")        # index created by the first version had no conversations
    except sqlite3.OperationalError: pass
    c.executescript(SCHEMA); c.execute("CREATE INDEX IF NOT EXISTS msgs_cid ON msgs(cid)")
    for sfx in ("", "-wal", "-shm"):
        try: os.chmod(DB + sfx, 0o600)
        except OSError: pass
    return c
def parse(path):
    msgs = []; t = open(path, encoding="utf-8").read(); body = t.split("\n---\n", 1)[-1] if t.startswith("---") else t
    title = re.search(r'(?m)^title:\s*"?Messages:\s*(.*?)\s*·\s*\d{4}-\d{2}"?\s*$', t); name = title.group(1) if title else ""
    for line in body.split("\n"):
        m = LINE.match(line)
        if m: msgs.append([m.group(1), m.group(2), m.group(3)])
        elif msgs and line.strip() and not line.startswith("#"): msgs[-1][2] += "\n" + line.strip()       # continuation of a multi-line message
    return name, msgs
def terms(text): return [w for w in WORD.findall(text.lower()) if w not in STOP]
def _hours(a, b):
    import datetime as d
    f = "%Y-%m-%d %H:%M"; return (d.datetime.strptime(b, f) - d.datetime.strptime(a, f)).total_seconds() / 3600

def split_convos(rows):
    """rows: [(rid, ts, sender, text)] in time order -> list of lists"""
    out, cur = [], []
    for r in rows:
        if cur and _hours(cur[-1][1], r[1]) > GAP_HOURS: out.append(cur); cur = []
        cur.append(r)
    if cur: out.append(cur)
    return out
def rebuild_convos(c, folders, idf=None):
    """(re)create the conversations of these chats; keywords use the stored document frequencies"""
    N = int(c.execute("SELECT v FROM meta WHERE k='n_convos'").fetchone()[0]) if c.execute("SELECT v FROM meta WHERE k='n_convos'").fetchone() else 0
    dfmap = idf if idf is not None else ({t: n for t, n in c.execute("SELECT term, n FROM df")} if N else {})
    for folder in folders:
        c.execute("DELETE FROM convos WHERE folder=?", (folder,))
        rows = c.execute("SELECT rid, ts, sender, text FROM msgs WHERE folder=? ORDER BY ts, rid", (folder,)).fetchall()
        for conv in split_convos(rows):
            kw = ""
            if len(conv) >= 3 and dfmap:
                tf = collections.Counter(w for r in conv for w in terms(r[3]))
                sc = sorted(((n * math.log((N + 1) / (dfmap.get(w, 0) + 1)), w) for w, n in tf.items() if len(w) < 24), reverse=True)[:8]
                kw = ", ".join(w for s, w in sc if s > 1.0)
            senders = list(dict.fromkeys(r[2] for r in conv))[:4]; first = conv[0]
            cur = c.execute("INSERT INTO convos(folder,start_ts,end_ts,n,senders,preview,keywords) VALUES(?,?,?,?,?,?,?)",
                            (folder, conv[0][1], conv[-1][1], len(conv), ", ".join(senders), f"{first[2]}: {first[3][:110]}".replace("\n", " "), kw))
            c.executemany("UPDATE msgs SET cid=? WHERE rid=?", [(cur.lastrowid, r[0]) for r in conv])
def full_stats(c):
    """document frequency of each word over conversations (needs conversations to exist); then keywords for every conversation"""
    t0 = time.time(); df = collections.Counter(); n = 0; cid = None; bag = set()
    for rid, c_id, text in c.execute("SELECT rid, cid, text FROM msgs ORDER BY cid, rid"):
        if c_id != cid:
            df.update(bag); bag = set(); cid = c_id; n += 1
        bag.update(terms(text))
    df.update(bag)
    c.execute("DELETE FROM df"); c.executemany("INSERT INTO df VALUES(?,?)", [(t, k) for t, k in df.items() if k >= 2]); c.execute("INSERT OR REPLACE INTO meta VALUES('n_convos',?)", (str(n),)); c.commit()
    folders = [r[0] for r in c.execute("SELECT folder FROM chats")]
    rebuild_convos(c, folders, idf={t: k for t, k in df.items() if k >= 2}); c.commit(); print(f"keyword statistics: {n:,} conversations, {len(df):,} words, {time.time() - t0:.0f}s")

def build(full=False):
    c = connect(); t0 = time.time(); known = {r[0]: (r[1], r[2]) for r in c.execute("SELECT path, mtime, size FROM files")}; seen = set(); changed = 0; touched = set()
    for folder in sorted(os.listdir(SRC)):
        d = f"{SRC}/{folder}"
        if not os.path.isdir(d): continue
        for f in sorted(os.listdir(d)):
            if not re.fullmatch(r"\d{4}-\d{2}\.md", f): continue
            p = f"{folder}/{f}"; seen.add(p); st = os.stat(f"{SRC}/{p}")
            if not full and known.get(p) == (st.st_mtime, st.st_size): continue
            name, msgs = parse(f"{SRC}/{p}"); month = f[:-3]
            c.execute("DELETE FROM msgs WHERE folder=? AND month=?", (folder, month))
            c.executemany("INSERT INTO msgs(folder,month,ts,sender,text) VALUES(?,?,?,?,?)", [(folder, month, a, b, x) for a, b, x in msgs])
            c.execute("INSERT OR REPLACE INTO files VALUES(?,?,?)", (p, st.st_mtime, st.st_size)); changed += 1; touched.add((folder, name))
            if changed % 500 == 0: c.commit()
    for p in set(known) - seen:                                   # month files removed from the copy
        folder, f = p.split("/"); c.execute("DELETE FROM msgs WHERE folder=? AND month=?", (folder, f[:-3])); c.execute("DELETE FROM files WHERE path=?", (p,)); touched.add((folder, None))
    names = {folder: name for folder, name in touched if name}
    for folder in {f for f, _ in touched}:
        n, a, b = c.execute("SELECT COUNT(*), MIN(ts), MAX(ts) FROM msgs WHERE folder=?", (folder,)).fetchone(); old = c.execute("SELECT name FROM chats WHERE folder=?", (folder,)).fetchone()
        if n: c.execute("INSERT OR REPLACE INTO chats VALUES(?,?,?,?,?)", (folder, names.get(folder) or (old[0] if old else folder), n, a[:10], b[:10]))
        else: c.execute("DELETE FROM chats WHERE folder=?", (folder,)); c.execute("DELETE FROM convos WHERE folder=?", (folder,))
    c.commit()
    need_stats = full or not c.execute("SELECT 1 FROM meta WHERE k='n_convos'").fetchone() or c.execute("SELECT 1 FROM msgs WHERE cid IS NULL LIMIT 1").fetchone() and not touched
    if touched and not need_stats: rebuild_convos(c, sorted({f for f, _ in touched if c.execute("SELECT 1 FROM chats WHERE folder=?", (f,)).fetchone()})); c.commit()
    if need_stats:
        rebuild_convos(c, [r[0] for r in c.execute("SELECT folder FROM chats")], idf={}); c.commit(); full_stats(c)
    n = c.execute("SELECT COUNT(*) FROM msgs").fetchone()[0]
    print(f"messages index: {changed} month file(s) read, {n:,} messages in {c.execute('SELECT COUNT(*) FROM chats').fetchone()[0]:,} chats / {c.execute('SELECT COUNT(*) FROM convos').fetchone()[0]:,} conversations, db {os.path.getsize(DB) / 2**20:.0f} MB, {time.time() - t0:.0f}s"); return 0
def status():
    c = connect(True); print("messages:", c.execute("SELECT COUNT(*) FROM msgs").fetchone()[0], "chats:", c.execute("SELECT COUNT(*) FROM chats").fetchone()[0], "conversations:", c.execute("SELECT COUNT(*) FROM convos").fetchone()[0], "db MB:", os.path.getsize(DB) // 2**20)
if __name__ == "__main__":
    if not os.path.isdir(SRC): print("messages index: no data/messages yet"); sys.exit(0)
    status() if "status" in sys.argv else sys.exit(build("--full" in sys.argv))
