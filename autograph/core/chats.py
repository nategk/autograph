#!/usr/bin/env python3
"""Shared by every chat-export connector: turn parsed conversations into archive notes. Vendor-neutral; each connector
parses its own export format and calls write_conv / import_inbox. Exports dropped in $AUTOGRAPH_INBOX/<folder>/ become
archive/<folder>/<year>/... notes. No LLM, text only. Raw files move to $AUTOGRAPH_INBOX/_done/ (never in git)."""
from autograph.core import settings
import os, re, zipfile, glob, shutil, csv, datetime
ROOT = settings.ROOT
INBOX = os.environ.get("AUTOGRAPH_INBOX", settings.INBOX)
OUT = os.environ.get("AUTOGRAPH_ARCHIVE", f"{ROOT}/archive")
def slug(s): return (re.sub(r"[^a-z0-9]+", "-", (s or "untitled").lower()).strip("-") or "untitled")[:50]
def iso(t):
    if t is None or t == "": return ""
    if isinstance(t, (int, float)): return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return str(t)
def write_conv(src, cid, title, started, ended, msgs, extra=""):
    """msgs: [(role, ts, text)] -> archive file. Returns manifest row or None."""
    msgs = [(r, ts, t.strip()) for r, ts, t in msgs if t and t.strip()]
    if not msgs: return None
    year = (started or ended or "")[:4] or "undated"; date = (started or "")[:10] or "undated"
    title = re.sub(r"\s+", " ", title or msgs[0][2])[:90]; title = title.replace('"', "'")
    d = f"{OUT}/{src}/{year}"; os.makedirs(d, exist_ok=True); rel = f"{src}/{year}/{date}-{slug(title)}-{cid[:8]}.md"
    body = "\n\n".join(f"**{r}**" + (f" ({ts[11:16]})" if len(ts) >= 16 else "") + f":\n{t}" for r, ts, t in msgs)
    counts = {}
    fm = (f'---\nid: {src}-{cid}\ntitle: "{src} chat {date}: {title}"\ntype: log\ntags: [{src}, archive, chat]\n'
          f'summary: "Raw {src} conversation ({len(msgs)} messages) from {date}: {title[:60]}"\nsource: "{src} export"\nstarted: {started}\nended: {ended}\nmessages: {len(msgs)}\nschema_version: 1\n---\n# {title}\n\n{extra}')
    open(f"{OUT}/{rel}", "w", encoding="utf-8").write(fm + body + "\n")
    return dict(id=f"{src}-{cid}", title=title, started=started, ended=ended, messages=len(msgs), chars=len(body), redactions=sum(counts.values()), file=rel)
def manifest(src, rows):
    p = f"{OUT}/{src}/_manifest.csv"; old = {}
    if os.path.exists(p): old = {r["id"]: r for r in csv.DictReader(open(p, encoding="utf-8"))}
    for r in rows: old[r["id"]] = {k: str(v) for k, v in r.items()}
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["id", "title", "started", "ended", "messages", "chars", "redactions", "file"]); w.writeheader()
        for r in sorted(old.values(), key=lambda r: r["started"]): w.writerow(r)
def load(path):
    if path.endswith(".zip"):
        z = zipfile.ZipFile(path); return {n: z.read(n) for n in z.namelist() if n.endswith((".json", ".md", ".txt")) and not n.startswith("__MACOSX")}
    return {path: open(path, "rb").read()}
def import_inbox(folder, parse):
    """Convert every file in $AUTOGRAPH_INBOX/<folder>/ with parse(files) -> rows, then move it to _done/. Returns the count."""
    total, d = 0, f"{INBOX}/{folder}"
    if not os.path.isdir(d): print(f"{folder}: nothing to import ({d} does not exist)"); return 0
    for p in sorted(glob.glob(f"{d}/*")):
        if os.path.isdir(p) or os.path.basename(p).startswith("."): continue
        try: rows = parse(load(p))
        except Exception as e: print(f"FAILED {p}: {type(e).__name__}: {e}"); continue
        manifest(folder, rows); total += len(rows)
        done = f"{INBOX}/_done/{folder}"; os.makedirs(done, exist_ok=True); shutil.move(p, f"{done}/{os.path.basename(p)}")
        print(f"{folder}: {os.path.basename(p)} -> {len(rows)} conversations")
    print(f"{folder}: {total} conversations imported"); return total
