"""Every file in iCloud Drive -> a local, resumable index of what it shows and says (no LLM: a local SigLIP and Tesseract).

The document text index (index.py) covers text documents; this one looks at everything else, and at PDF and Office files as
pictures. For each file in the catalog (AUTOGRAPH_ICLOUD_DB), <share>/files/images.db keeps, whatever its size:
  facts       kind of file, dimensions, length, date taken, camera, place (from GPS), SHA-256 (exact duplicates)
  tags        zero-shot scores against TAGS (screenshot, people, document, ...): top tag + top 3
  labels      up to five finer names from open catalogues ("flag of Mexico", "espresso"; see labels.py)
  dhash       64-bit difference hash: identical hashes = the same picture resized or re-saved
  views       a SigLIP vector (768 bytes) per picture, page, slide or video frame, for search by description (search())
  text        words found inside (formats.py), read off the picture by OCR or spoken (speech.py), secrets masked, full-text searchable
Copies share one entry: a file with a known name, size and date, or known contents, is not analysed twice.
Files are read as in index.py, from a folder or http+unix://SOCKET, each downloaded to a private temporary file and removed:
  autograph transfer serve @icloud-drive --dir-cache 10m -- autograph run apple-icloud-drive images --source {}
On a Mac, or wherever iCloud Drive is a folder, --source is that folder and crawl.py makes the catalog; nothing else changes. The index, labels and
model are plain files under <share> with paths relative to iCloud Drive: copy them to another machine and it carries on.
The model folder (AUTOGRAPH_IMAGE_MODEL, default <share>/models/siglip) holds onnx/vision_model_quantized.onnx,
onnx/text_model_quantized.onnx and tokenizer.json (google/siglip-base-patch16-224, quantised). Needs the [images] extra.
AUTOGRAPH_IMAGE_THREADS (default 1) threads per picture; several pictures are looked at side by side. Resource limits belong to the service (deploy/linux/autograph-icloud-images.service).
Exit 0 when caught up, 75 at a checkpoint (the service restarts it); a stop loses only the files in hand."""
from autograph.core import settings, vault
import concurrent.futures as cf
import contextlib
import csv
import datetime as dt
import email.utils
import fcntl
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from urllib.parse import quote

from . import formats, labels, speech
from .extract import FORMATS, chunks
from .index import CAT, Skip, Source, _same_mtime
from .paths import MIRROR_PATH, NOT_MIRROR

STATE = Path(settings.SHARE) / "files"
DB = STATE / "images.db"
MODEL = Path(os.path.expanduser(os.environ.get("AUTOGRAPH_IMAGE_MODEL") or Path(settings.SHARE) / "models" / "siglip"))
THREADS = int(os.environ.get("AUTOGRAPH_IMAGE_THREADS") or 1)
WORKERS = 8                  # files in hand; most of the time each waits for the drive
HUGE = 1 << 30               # one of these at a time
RESERVE = 15 << 30           # disk space that always stays free
REV = 1
ALSO = ("pdf", "docx", "pptx")          # documents the text index reads, looked at here as pictures
CODE = set("php js css map scss scssc less inc tpl py pyc rb ts tsx mjs vue swift coffee haml sass class h c m cpp java sql sh pl "
           "svn-base glif pot po mo lock min json xsd dtd strings data plist html htm shtml xml yml yaml ini inf log pyi cfa".split())
PLUMBING = set("ttf otf ttc woff woff2 eot dfont pfb pfm dll exe dl_ ch_ in_ da_ cat fon dsi app bin so dylib swiftmodule "
               "gitignore gitkeep htaccess timestamp".split())
TAGS = {   # tag -> the sentence SigLIP compares the picture with
    "screenshot": "a screenshot of a phone or computer screen",
    "ui-design": "a user interface design mockup or wireframe",
    "document": "a scanned document, receipt, form or page of text",
    "diagram": "a diagram, chart, map or whiteboard sketch",
    "illustration": "an illustration, icon, logo or graphic design",
    "art": "a painting, drawing or artwork",
    "people": "a photo of people",
    "place": "a photo of a landscape, city street or travel scene",
    "building": "a photo of a building, architecture or a room interior",
    "food": "a photo of food or a meal",
    "object": "a product photo of an object, furniture or clothing",
    "vehicle": "a photo of a car, bike or vehicle",
    "animal": "a photo of a pet or animal",
    "meme": "a meme or social media post with text",
}
READS = {"screenshot", "ui-design", "document", "diagram", "illustration", "meme"}      # worth reading with OCR
SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=20000;
CREATE TABLE IF NOT EXISTS items(
 id INTEGER PRIMARY KEY, sha BLOB UNIQUE, kind TEXT, width INTEGER, height INTEGER, seconds REAL, taken TEXT, camera TEXT,
 gps INTEGER, tag TEXT, tag_score REAL, tags TEXT, dhash TEXT, chars INTEGER NOT NULL DEFAULT 0, note TEXT,
 lat REAL, lon REAL, place TEXT, labels TEXT, labels_rev INTEGER, reader INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS item_tag ON items(tag);
CREATE INDEX IF NOT EXISTS item_dhash ON items(dhash);
CREATE TABLE IF NOT EXISTS seen(
 path TEXT PRIMARY KEY, size INTEGER NOT NULL, modified TEXT NOT NULL, twin INTEGER NOT NULL, priority INTEGER NOT NULL,
 rev INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER DEFAULT 0, retry INTEGER DEFAULT 0,
 reason TEXT, checked INTEGER, item INTEGER REFERENCES items);
CREATE INDEX IF NOT EXISTS seen_queue ON seen(status, priority, retry);
CREATE INDEX IF NOT EXISTS seen_item ON seen(item);
CREATE INDEX IF NOT EXISTS seen_twin ON seen(twin);
CREATE TABLE IF NOT EXISTS views(item INTEGER NOT NULL REFERENCES items ON DELETE CASCADE, n INTEGER NOT NULL, emb BLOB NOT NULL,
 PRIMARY KEY(item, n)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS words(id INTEGER PRIMARY KEY, item INTEGER NOT NULL REFERENCES items ON DELETE CASCADE,
 pos INTEGER NOT NULL, text TEXT NOT NULL, UNIQUE(item, pos));
CREATE VIRTUAL TABLE IF NOT EXISTS words_fts USING fts5(text, content='words', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS words_add AFTER INSERT ON words BEGIN INSERT INTO words_fts(rowid, text) VALUES(new.id, new.text); END;
CREATE TRIGGER IF NOT EXISTS words_del AFTER DELETE ON words BEGIN
 INSERT INTO words_fts(words_fts, rowid, text) VALUES('delete', old.id, old.text); END;
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def connect(db=DB):
    db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    c = sqlite3.connect(db, timeout=20)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA + speech.SCHEMA)
    return c


def twin(path, size, modified):
    """The same name, size and date: the same file in another folder."""
    h = hashlib.blake2b(f"{path.rsplit('/', 1)[-1]}|{size}|{modified}".encode("utf-8", "surrogateescape"), digest_size=8)
    return int.from_bytes(h.digest(), "big", signed=True)


def rank(path, ext, size):
    """What helps organising first: Desktop and Downloads, pictures and design files, video, then code and system files."""
    low = path.lower()
    if ext in PLUMBING:
        return 7
    if ext in CODE or "/_archive/sites/" in low:
        return 6
    if size > 2 << 30:
        return 5
    if ext in formats.VIDEO or size > 200 << 20:
        return 4
    if ext == "svg" or ext == "pdf" and size < 100_000 and ("icon" in low or "glyph" in low):
        return 3
    return 0 if low.startswith(("desktop/", "downloads/")) else 1 if size > 20_000 else 2


def sync(c, cat=CAT, minimum=1000):
    """Queue every file the catalog lists; requeue changed ones; drop what is gone."""
    with contextlib.closing(sqlite3.connect(Path(cat).as_uri() + "?mode=ro", uri=True, timeout=20)) as src:
        text_only = [e for e in FORMATS if e not in ALSO]
        marks = ",".join("?" * len(text_only))
        base = f"""SELECT path, size, mod_time, extension FROM files f WHERE is_dir=0 AND {NOT_MIRROR}
            AND path NOT LIKE '%/.git/%' AND path NOT LIKE '%/node_modules/%'
            AND name NOT IN ('.DS_Store','.localized','Thumbs.db','desktop.ini') AND name NOT LIKE '.\\_%' ESCAPE '\\'"""
        rows = src.execute(base + f" AND coalesce(extension,'') NOT IN ({marks})", text_only).fetchall()
        stuck = STATE / "index.db"
        if stuck.exists():                     # documents the text index could not open get a second chance here
            with contextlib.closing(sqlite3.connect(stuck.as_uri() + "?mode=ro", uri=True, timeout=20)) as t:
                odd = [r[0] for r in t.execute("SELECT path FROM docs WHERE status='retry' AND attempts>=3")]
            have = {r[0] for r in rows}
            for p in odd:
                if p not in have:
                    rows += src.execute(base + " AND path=?", (p,)).fetchall()
    if len(rows) < minimum or len(rows) < c.execute("SELECT count(*)*.75 FROM seen").fetchone()[0]:
        raise RuntimeError("incomplete catalog")
    with c:
        c.execute("CREATE TEMP TABLE IF NOT EXISTS listed(path TEXT PRIMARY KEY)")
        c.execute("DELETE FROM listed")
        c.executemany("INSERT INTO listed VALUES(?)", ((r[0],) for r in rows))
        c.execute("DELETE FROM seen WHERE NOT EXISTS(SELECT 1 FROM listed WHERE listed.path=seen.path)")
        for path, size, modified, ext in rows:
            c.execute("""INSERT INTO seen(path,size,modified,twin,priority,rev,status) VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(path) DO UPDATE SET size=excluded.size, modified=excluded.modified, twin=excluded.twin,
                priority=excluded.priority, rev=excluded.rev, status=excluded.status, attempts=0, retry=0, reason=NULL, item=NULL
                WHERE seen.size!=excluded.size OR seen.modified!=excluded.modified OR seen.rev!=excluded.rev""",
                (path, size or 0, modified or "", twin(path, size or 0, modified or ""), rank(path, ext or "", size or 0), REV,
                 "pending" if size else "empty_file"))
        # interrupted without a clean stop (power, out of memory): those files go to the back of the queue
        c.execute("""UPDATE seen SET status=CASE WHEN attempts>=4 THEN 'gave_up' ELSE 'retry' END, reason='interrupted', priority=8, retry=0
            WHERE status='working'""")
        for kind, rev in formats.REVISION.items():        # a better reader: its files are read again, last in line
            c.execute("UPDATE seen SET status='pending', attempts=0, retry=0, item=NULL, priority=8 WHERE item IN (SELECT id FROM items WHERE kind=? AND reader<?)", (kind, rev))
        c.execute("DELETE FROM items WHERE NOT EXISTS(SELECT 1 FROM seen WHERE seen.item=items.id)")
        c.execute("INSERT OR REPLACE INTO meta VALUES('catalog',?)", (now(),))


# ---------- the model ----------

class Model:
    def __init__(self, folder=MODEL, threads=THREADS):
        import numpy as np
        import onnxruntime as ort
        self.np = np
        o = ort.SessionOptions()
        o.intra_op_num_threads = threads
        o.inter_op_num_threads = 1
        o.add_session_config_entry("session.intra_op.allow_spinning", "0")      # wait without burning the CPU share
        o.enable_cpu_mem_arena = False
        self.folder, self.opts, self.vision, self.names, self.finer = folder, o, None, list(TAGS), None

    def load(self):
        """The picture half and the tag sentences; a text search never needs them."""
        import onnxruntime as ort
        self.labels = self.text(list(TAGS.values()))
        self.vision = ort.InferenceSession(str(self.folder / "onnx/vision_model_quantized.onnx"), self.opts, providers=["CPUExecutionProvider"])
        return self

    def text(self, strs):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        np = self.np
        tok = Tokenizer.from_file(str(self.folder / "tokenizer.json"))
        tok.enable_padding(length=64, pad_id=1)
        tok.enable_truncation(64)
        sess = ort.InferenceSession(str(self.folder / "onnx/text_model_quantized.onnx"), self.opts, providers=["CPUExecutionProvider"])
        out = []
        for i in range(0, len(strs), 16):
            ids = np.array([e.ids for e in tok.encode_batch([s.lower() for s in strs[i:i + 16]])], dtype=np.int64)
            out.append(sess.run(None, {"input_ids": ids})[1])
        v = np.concatenate(out)
        return v / np.linalg.norm(v, axis=1, keepdims=True)

    def embed(self, im):
        np = self.np
        x = (np.asarray(im.convert("RGB").resize((224, 224)), dtype=np.float32) / 255 - 0.5) / 0.5
        v = self.vision.run(None, {"pixel_values": x.transpose(2, 0, 1)[None]})[1][0]
        return v / np.linalg.norm(v)

    def tags(self, v):
        np = self.np
        s = self.labels @ v
        z = np.exp((s - s.max()) * 100)
        p = z / z.sum()
        order = np.argsort(-p)[:3]
        return [(self.names[i], round(float(p[i]), 3)) for i in order]


def pack(v):
    """A unit vector in one byte per number; search() normalises it again."""
    return (v / abs(v).max() * 127).round().astype("int8").tobytes()


# ---------- one file ----------

def download(row, src, dest):
    """The whole file, whatever its size, into DEST; returns its SHA-256."""
    path, size = row["path"], row["size"]
    if any(x in ("", ".", "..") for x in path.split("/")) or path.startswith(MIRROR_PATH + "/"):
        raise Skip("invalid-path")
    digest = hashlib.sha256()
    if src.socket is None:
        p = src.root / path
        if p.is_dir() and not p.is_symlink():         # a document package, which a Mac keeps as a folder
            import zipfile
            with zipfile.ZipFile(dest, "w") as z:
                for f in sorted(p.rglob("*")):
                    if f.is_file():
                        z.write(f, f.relative_to(p))
            return hashlib.file_digest(open(dest, "rb"), "sha256").digest()
        if not p.is_file() or p.is_symlink():
            raise Skip("missing")
        if p.stat().st_size != size:
            raise Skip("size-mismatch")
        body, conn = open(p, "rb"), None
    else:
        conn = http.client.HTTPConnection("localhost", timeout=150)
        conn.sock = socket.socket(socket.AF_UNIX)
        conn.sock.settimeout(150)
        conn.sock.connect(src.socket)
        conn.request("GET", "/" + quote(path, safe="/"), headers={"Connection": "close"})
        body = conn.getresponse()
    try:
        if conn:
            if body.status != 200:
                raise Skip(f"http-{body.status}")
            if body.getheader("Content-Length") != str(size):
                raise Skip("size-mismatch")
            when = body.getheader("Last-Modified")
            if row["modified"] and when and not _same_mtime(row, email.utils.parsedate_to_datetime(when).timestamp()):
                raise Skip("mtime-mismatch")
        got, first = 0, b""
        with open(dest, "wb") as out:
            while True:
                try:
                    data = body.read(1 << 20)
                except (http.client.IncompleteRead, ConnectionError) as e:
                    data = getattr(e, "partial", b"")
                if not data:
                    break
                first = first or data[:4]
                out.write(data)
                digest.update(data)
                got += len(data)
        # iCloud zips document packages (Keynote, Pages...) on the way out, so their real length is never the listed one
        if got != size and not (got and first[:2] == b"PK"):
            raise Skip("short-read")
        return digest.digest()
    finally:
        body.close()
        if conn:
            conn.close()


def dhash(im):
    from PIL import Image
    g = im.convert("L").resize((9, 8), Image.BILINEAR)
    px = g.tobytes()
    bits = 0
    for r in range(8):
        for col in range(8):
            bits = (bits << 1) | (1 if px[r * 9 + col] > px[r * 9 + col + 1] else 0)
    # nearly flat pictures all hash alike, which would make false duplicates: no hash for them
    return f"{bits:016x}" if 8 <= bin(bits).count("1") <= 56 else None


def ocr(im, tmp):
    """Words Tesseract is reasonably sure of, line by line."""
    w, h = im.size
    if min(w, h) < 40 or w * h < 8000:
        return ""
    if max(w, h) < 1100:
        im = im.resize((w * 2, h * 2))
    im.thumbnail(formats.box(im.size, 1900))
    f = f"{tmp}.ocr.png"
    try:
        im.convert("L").save(f, compress_level=1)
        p = formats.run(["tesseract", f, "-", "-l", "eng", "--psm", "3", "tsv"], 180)
    except formats.subprocess.TimeoutExpired:
        return ""
    finally:
        Path(f).unlink(missing_ok=True)
    lines, last = [], None
    for r in csv.DictReader(io.StringIO(p.stdout.decode("utf-8", "replace")), delimiter="\t", quoting=csv.QUOTE_NONE):
        word = (r.get("text") or "").strip()
        if not word or float(r["conf"]) < 55:
            continue
        key = (r["block_num"], r["par_num"], r["line_num"])
        if key != last:
            lines.append([])
            last = key
        lines[-1].append(word)
    return "".join(" ".join(x) + "\n" for x in lines if any(sum(c.isalnum() for c in w) > 1 for w in x))


def analyse(f, name, model, scan_budget=2 * 3600):
    """Everything worth keeping about one file."""
    try:
        o = formats.look(f, name)
    except formats.NoHelper as e:
        raise Skip(f"needs {e}") from None
    except formats.Unreadable as e:            # it arrived whole and does not open: useful to know when cleaning up
        o = formats.Look("damaged", note=str(e))
    res = dict(kind=o.kind, width=o.width, height=o.height, seconds=o.seconds, taken=o.taken, camera=o.camera, gps=o.gps, note=o.note,
               tag=None, tag_score=None, tags=None, dhash=None, views=[], lat=o.at and o.at[0], lon=o.at and o.at[1])
    finer = getattr(model, "finer", None)
    if finer:
        res["place"] = finer.place(res["lat"], res["lon"])
    said = []
    if o.views:
        vecs = [model.embed(v) for v in o.views]
        mean = sum(vecs) / len(vecs)
        top = model.tags(mean / (mean @ mean) ** .5)
        if finer:
            res["labels"] = finer.match(vecs)
        res.update(tag=top[0][0], tag_score=top[0][1], tags=json.dumps(top), views=[pack(v) for v in vecs])
        if len(o.views) == 1 or o.kind in ("photoshop", "pdf", "illustrator"):
            res["dhash"] = dhash(o.views[0])
        if o.read and not o.scan and o.kind not in ("office", "3d-model", "audio", "font", "archive"):
            for i, (v, im) in enumerate(zip(vecs, o.views)):
                first = model.tags(v)
                if any(t in READS and p >= .15 for t, p in first[:2 if p_low(first) else 1]):
                    t = ocr(o.larger() if o.larger and i == 0 else im, f)
                    if t.strip() and t not in said:
                        said.append(t)

    def pages():
        yield from said
        if o.scan:
            start = time.monotonic()
            for n, im in enumerate(o.scan(), 1):
                yield ocr(im, f) + "\n"
                if time.monotonic() - start > scan_budget:
                    res["note"] = f"{o.note}, first {n} read"
                    return
    total, res["text"] = 0, []

    def capped():
        left = o.cap
        for s in o.text:
            yield s[:left]
            left -= len(s)
            if left <= 0:
                res["note"] = "; ".join(x for x in (res["note"], "only the beginning is indexed") if x)
                return
    for part in (capped, pages):
        for s in chunks(part(), vault):
            if s.strip():
                res["text"].append((total, s))
                total += len(s)
    res.update(chars=total, reader=formats.REVISION.get(o.kind, 0))
    return res


def p_low(top):
    return top[0][1] < .7


FACTS = ("kind", "width", "height", "seconds", "taken", "camera", "gps", "tag", "tag_score", "tags", "dhash", "chars", "note", "lat", "lon", "reader")


def known(c, sha):
    r = c.execute("SELECT id FROM items WHERE sha=?", (sha,)).fetchone()
    return r and r[0]


def save(c, path, sha, res, rev=None):
    with c:
        item = known(c, sha)
        if item is None:
            item = c.execute(f"INSERT INTO items(sha,{','.join(FACTS)}) VALUES(?{',?' * len(FACTS)})",
                             (sha, *(res[k] for k in FACTS))).lastrowid
            c.executemany("INSERT INTO views VALUES(?,?,?)", ((item, n, v) for n, v in enumerate(res["views"])))
            c.executemany("INSERT INTO words(item,pos,text) VALUES(?,?,?)", ((item, pos, s) for pos, s in res["text"]))
            if res.get("sound"):
                c.execute("INSERT INTO speech(item,status,seconds) VALUES(?,?,?)", (item, res["sound"], res["seconds"]))
            if rev is not None:
                labels.store(c, item, res.get("labels") or [], res.get("place"), rev)
        c.execute("UPDATE seen SET status='indexed', reason=NULL, checked=unixepoch(), retry=0, item=? WHERE path=?", (item, path))


def fail(c, row, exc):
    reason = str(exc) if isinstance(exc, Skip) else f"{type(exc).__name__}: {exc}"
    n = row["attempts"] + 1
    wait = [1800, 7200, 21600, 86400, 259200][min(n - 1, 4)]
    if reason.startswith("needs "):                  # not the drive's fault, and one program should not stop the rest
        with c:
            c.execute("UPDATE seen SET status='retry', reason=?, checked=unixepoch(), retry=unixepoch()+86400, attempts=0 WHERE path=?", (reason, row["path"]))
        return False
    drive = isinstance(exc, (Skip, OSError, http.client.HTTPException))
    with c:                       # a program error in one file is tried three times, a delivery problem until it works
        c.execute("UPDATE seen SET status=?, reason=?, attempts=?, checked=unixepoch(), retry=unixepoch()+? WHERE path=?",
                  ("gave_up" if not drive and n >= 3 else "retry", reason[:160], n, wait, row["path"]))
    return drive


def report(c, phase, **more):
    counts = dict(c.execute("SELECT status, count(*) FROM seen GROUP BY status"))
    left = c.execute("SELECT coalesce(sum(size),0) FROM seen WHERE status IN ('pending','retry','working')").fetchone()[0]
    d = dict(phase=phase, updated=now(), files=sum(counts.values()), **counts, bytes_left=left, db_bytes=DB.stat().st_size if DB.exists() else 0, **more)
    (STATE / "images-progress.tmp").write_text(json.dumps(d, indent=1) + "\n")
    (STATE / "images-progress.tmp").replace(STATE / "images-progress.json")
    speech.progress(c)
    print(json.dumps(d), flush=True)


def work(c, src, model, budget=3 * 3600, tmp=None):
    tmp = tmp or STATE / "tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(mode=0o700, parents=True)
    pending = c.execute("""SELECT path, size, modified, twin, attempts FROM seen WHERE status IN ('pending','retry')
        AND retry<=unixepoch() ORDER BY priority, path""").fetchall()
    start = updated = time.monotonic()
    done = copies = got_bytes = errors = 0

    def one(row, f):
        try:
            sha = download(row, src, f)
            with contextlib.closing(sqlite3.connect(DB_OF[0], timeout=20)) as mine:
                if known(mine, sha):
                    return sha, None
            res = analyse(f, row["path"].rsplit("/", 1)[-1], model)
            if res["kind"] in ("audio", "video"):
                res["sound"] = speech.keep(f, sha)          # heard later, without reading the file again
            return sha, res
        finally:
            for x in tmp.glob(f.name + "*"):
                x.unlink(missing_ok=True)

    DB_OF = [c.execute("PRAGMA database_list").fetchone()[2]]
    queue, window, held = iter(pending), {}, None

    def fits(row):
        used = sum(r["size"] for r in window.values())
        if row["size"] > HUGE and any(r["size"] > HUGE for r in window.values()):
            return False
        return shutil.disk_usage(tmp).free - used - 2 * row["size"] > RESERVE

    pool = cf.ThreadPoolExecutor(max_workers=WORKERS)
    try:
        while True:
            while len(window) < WORKERS and time.monotonic() - start < budget:
                row = held if held is not None else next(queue, None)
                held = None
                if row is None:
                    break
                same = c.execute("SELECT item FROM seen WHERE twin=? AND item IS NOT NULL LIMIT 1", (row["twin"],)).fetchone()
                if same:
                    with c:
                        c.execute("UPDATE seen SET status='indexed', reason=NULL, checked=unixepoch(), item=? WHERE path=?", (same[0], row["path"]))
                    copies += 1
                    continue
                if any(r["twin"] == row["twin"] for r in window.values()) or not fits(row):
                    if window:
                        held = row
                        break
                    fail(c, row, Skip("no-room"))
                    continue
                with c:
                    c.execute("UPDATE seen SET status='working', attempts=attempts+1 WHERE path=?", (row["path"],))
                window[pool.submit(one, row, tmp / f"f{done}-{len(window)}-{time.monotonic_ns()}")] = row
            if not window:
                break
            fin, _ = cf.wait(window, timeout=60, return_when=cf.FIRST_COMPLETED)
            for fut in fin:
                row = window.pop(fut)
                try:
                    sha, res = fut.result()
                    save(c, row["path"], sha, res, model.finer.rev if getattr(model, "finer", None) else None) if res else link(c, row["path"], sha)
                    got_bytes += row["size"]
                    errors = 0
                except (sqlite3.Error, MemoryError):
                    raise
                except Exception as e:
                    errors += fail(c, row, e)          # the drive: many in a row means stop and wait
                done += 1
            if errors >= 25 or not src.alive():
                report(c, "backoff")
                return "backoff"
            if time.monotonic() - updated > 60:
                mins = (time.monotonic() - start) / 60
                report(c, "indexing", files_per_hour=round((done + copies) / mins * 60), mb_per_s=round(got_bytes / 1e6 / mins / 60, 1),
                       now=sorted(r["path"].rsplit("/", 1)[-1] for r in window.values() if r["size"] > 200 << 20))
                updated = time.monotonic()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
        with c:                      # a clean stop: whatever was in hand is simply not done yet
            c.execute("UPDATE seen SET status='pending', attempts=max(0,attempts-1) WHERE status='working'")
    left = c.execute("SELECT count(*) FROM seen WHERE status IN ('pending','retry') AND retry<=unixepoch()").fetchone()[0]
    return "checkpoint" if left else "caught_up"


def link(c, path, sha):
    with c:
        c.execute("UPDATE seen SET status='indexed', reason=NULL, checked=unixepoch(), retry=0, item=? WHERE path=?", (known(c, sha), path))


# ---------- looking ----------

def search(query, limit=20, folder=None, model=None, db=DB):
    """Files that show what a description says, best first (cosine similarity with the SigLIP text vector)."""
    import numpy as np
    model = model or Model(threads=1)
    q = model.text([query])[0].astype("float32")
    best = {}
    with contextlib.closing(sqlite3.connect(Path(db).as_uri() + "?mode=ro", uri=True, timeout=10)) as c:
        where, args = "", []
        if folder:
            where = " WHERE item IN (SELECT item FROM seen WHERE path LIKE ? ESCAPE '\\')"
            args = [folder.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").rstrip("/") + "/%"]
        cur = c.execute("SELECT item, emb FROM views" + where, args)
        while chunk := cur.fetchmany(20000):
            m = np.frombuffer(b"".join(r[1] for r in chunk), dtype=np.int8).reshape(len(chunk), -1).astype("float32")
            s = (m @ q) / np.linalg.norm(m, axis=1)
            for i in np.argsort(-s)[:limit * 6]:
                best[chunk[i][0]] = max(best.get(chunk[i][0], -1), float(s[i]))
        out = []
        for item, sc in sorted(best.items(), key=lambda x: -x[1])[:limit]:
            tag, kind, seconds, fine, place = c.execute("SELECT tag, kind, seconds, labels, place FROM items WHERE id=?", (item,)).fetchone()
            sql, a = "SELECT path FROM seen WHERE item=?", [item]
            if folder:
                sql, a = sql + " AND path LIKE ? ESCAPE '\\'", a + args
            paths = [r[0] for r in c.execute(sql + " ORDER BY length(path)", a)]
            if paths:
                out.append(dict(path=paths[0], score=round(sc, 3), tag=tag, kind=kind, **({"seconds": seconds} if seconds else {}),
                                **({"labels": [n for n, _ in json.loads(fine)]} if fine else {}), **({"place": place} if place else {}),
                                **({"copies": paths[1:6]} if len(paths) > 1 else {})))
    return out


def better_labels(c, model, improve=True):
    """Finish catalogues a little at a time; once a day also look for new ones that describe these files. Then label
    earlier files with whatever is new."""
    if labels.refresh(model, budget=900) and improve:
        model.finer = labels.Labels()
        labels.apply(c, model.finer)
        labels.learn(c, model)
        with c:
            c.execute("INSERT OR REPLACE INTO meta VALUES('learned',?)", (now(),))
    model.finer = labels.Labels()
    labels.apply(c, model.finer)


def listen(c, budget):
    """Speech in its own process: its models come and go without touching this one's. True when nothing is left to hear."""
    if not speech.waiting(c):
        return True
    if not speech.installed():
        print("images: the [speech] extra is not installed; recordings wait to be heard", flush=True)
        return True
    try:                           # it stops by itself at the next save; whatever goes wrong there, files go on being read
        subprocess.run([sys.executable, "-m", speech.__name__, "--budget", str(budget)], stdin=subprocess.DEVNULL, cwd=STATE, timeout=budget + 1200)
    except subprocess.TimeoutExpired:
        print("images: speech took too long and was stopped; it carries on from its bookmark next time", flush=True)
    return not speech.waiting(c)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="autograph run apple-icloud-drive images")
    ap.add_argument("--source", default=os.environ.get("AUTOGRAPH_ICLOUD_SOURCE"))
    ap.add_argument("--search", help="find files matching a description instead of indexing")
    ap.add_argument("--folder")
    ap.add_argument("--limit", type=int, default=20)
    a = ap.parse_args(argv)
    if a.search:
        print(json.dumps(search(a.search, a.limit, a.folder), indent=1))
        return
    if not a.source:
        sys.exit("images: say where the files are with --source or AUTOGRAPH_ICLOUD_SOURCE")
    os.umask(0o077)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = open(STATE / "images.lock", "a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with contextlib.closing(connect()) as c:
        sync(c)
        waiting = c.execute("SELECT 1 FROM seen WHERE status IN ('pending','retry') AND retry<=unixepoch() LIMIT 1").fetchone()
        last = c.execute("SELECT v FROM meta WHERE k='learned'").fetchone()
        improve = not last or last[0] < (dt.datetime.now() - dt.timedelta(days=1)).isoformat()
        if not waiting and not improve and not (speech.installed() and speech.waiting(c)):
            report(c, "caught_up")
            return
        report(c, "starting")
        try:
            for k, (apt, brew) in formats.missing().items():
                print(f"images: {k} is not installed (apt: {apt}, Homebrew: {brew}); files that need it wait", flush=True)
            model = Model().load()
            model.finer = labels.Labels()
            result = work(c, Source(a.source), model) if waiting else "caught_up"
            report(c, "improving labels")     # after reading files, so that a restart never holds the reading up
            better_labels(c, model, improve)
            model = None                      # room for the speech models
            report(c, "listening")
            if not listen(c, 1800 if result != "caught_up" else 3 * 3600) and result == "caught_up":
                result = "checkpoint"
        except SystemExit:
            report(c, "stopped")
            sys.stdout.flush()
            os._exit(0)                       # without waiting for downloads in hand
        report(c, result)
        if result in ("checkpoint", "backoff"):
            sys.exit(75)


if __name__ == "__main__":
    main()
