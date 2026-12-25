#!/usr/bin/env python3
"""iCloud finding aids from the catalog database icloud.db (no LLM, no file content, filenames/metadata only).
Policy per top-level folder of Documents, or per other root (Desktop, Downloads, Shortcuts) (JSON): map | docs | count | exclude
  map          -> files/<slug>.md      structure, sizes, types, date range
  docs         -> + recent document filenames
  count        -> only a line in files/_index.md   exclude -> omitted entirely
Usage: autograph run apple-icloud-drive catalog POLICY.json [OUT_DIR]   (OUT_DIR defaults to the data folder)"""
from autograph.core import settings
import sqlite3, json, os, re, sys, heapq, datetime, collections
from autograph.core import notes as common
DB = os.environ.get("AUTOGRAPH_ICLOUD_DB") or os.path.join(settings.SHARE, "icloud-index", "icloud.db")
ROOT = settings.ROOT
policy = json.load(open(sys.argv[1])); OUT = sys.argv[2] if len(sys.argv) > 2 else ROOT
DOCEXT = {"pdf", "doc", "docx", "xls", "xlsx", "csv", "txt", "md", "pages", "numbers", "key", "pptx", "ppt", "rtf", "eml", "msg", "odt"}
NOISE = re.compile(r"(^|/)(\.git|node_modules|\.DS_Store|__MACOSX|\.localized)(/|$)")
LOOSE = "(loose files in Documents root)"
from autograph.connectors.apple.icloud_drive.paths import MIRROR, ROOTS
def slug(s): return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "root"
def clean(p):
    return p
def where(top): return "Documents/(root)" if top == LOOSE else (top if top in ROOTS[1:] else "Documents/" + top)
def gb(b): return f"{b/1e9:.2f} GB" if b >= 1e8 else f"{b/1e6:.1f} MB"
c = sqlite3.connect("file:" + DB + "?mode=ro", uri=True)
agg = {}
def A(top): return agg.setdefault(top, dict(files=0, size=0, ext=collections.Counter(), lo=None, hi=None, sub=collections.defaultdict(lambda: [0, 0, None]), recent=[]))
# Documents: one finding aid per top-level folder (paths Documents/<top>/...); other roots: one per root
for path, name, parent, root, top, is_dir, size, mt in c.execute("SELECT path,name,parent,root,top_level,is_dir,size,mod_time FROM files"):
    if NOISE.search(path) or (root == "Documents" and top == MIRROR): continue
    docs = root == "Documents"; loose = parent == root
    key = (LOOSE if loose else top) if docs else root
    if is_dir:
        A(key); continue
    a = A(key); size = size or 0
    a["files"] += 1; a["size"] += size
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else "(none)"; a["ext"][ext] += 1
    if mt and mt[:4] > "2001":
        a["lo"] = min(a["lo"], mt) if a["lo"] else mt; a["hi"] = max(a["hi"], mt) if a["hi"] else mt
    if not (docs and loose):
        parts = path.split("/")[1 if docs else 0:]; sub = parts[1] if len(parts) > 2 else "(files directly here)"
        s = a["sub"][sub]; s[0] += 1; s[1] += size
        if mt and (not s[2] or mt > s[2]): s[2] = mt
    if ext in DOCEXT and mt:
        h = a["recent"]; item = (mt, path)
        if len(h) < 30: heapq.heappush(h, item)
        elif item > h[0]: heapq.heapreplace(h, item)
today = datetime.date.today().isoformat(); made = []
def fm(top, tier, a):
    return (f'---\nid: icloud-{slug(top)}\ntitle: "iCloud: {top}"\ntype: reference\ntags: [icloud, files, finding-aid]\n'
            f'summary: "Where things are in iCloud {where(top)}: {a["files"]} files, {gb(a["size"])}. Finding aid only; files stay in iCloud."\n'
            f'source: icloud.db (catalog of iCloud Drive), generated {today} by autograph run apple-icloud-drive\nupdated: {today}\nschema_version: 1\n---\n')
def body(top, tier, a):
    b = [f"**Where:** iCloud Drive > {where(top).replace('/', ' > ')}  \n**Size:** {a['files']} files, {gb(a['size'])}" + (f"  \n**Modified:** {a['lo'][:10]} to {a['hi'][:10]}" if a["lo"] else ""),
         "\n**Main file types:** " + ", ".join(f"{e} {n}" for e, n in a["ext"].most_common(6)), "\n## Subfolders (files, size, last modified)"]
    for s, (n, sz, m) in sorted(a["sub"].items(), key=lambda kv: -kv[1][1])[:25]:
        b.append(f"- {s} — {n} files, {gb(sz)}" + (f", {m[:10]}" if m else ""))
    if tier == "docs" and a["recent"]:
        b.append("\n## Most recently modified documents (path relative to iCloud Drive)")
        b += [f"- {clean(p)} ({m[:10]})" for m, p in sorted(a["recent"], reverse=True)]
    b.append("\nDeep search (where the index lives): query `icloud.db` full-text index by file name. To open a file, use the path above in iCloud Drive; Claude Code on a machine that has it can fetch it.")
    return "\n".join(b)
lines_pub, counts = [], []
for top, a in sorted(agg.items(), key=lambda kv: -kv[1]["size"]):
    tier = policy.get(top, policy.get("_default", "map"))
    if tier == "exclude": continue
    if tier == "count": counts.append(f"- {top} — {a['files']} files, {gb(a['size'])} (not indexed)"); continue
    sub = "files"; d = os.path.join(OUT, sub); os.makedirs(d, exist_ok=True)
    dest = f"{d}/{slug(top)}.md"; txt = fm(top, tier, a) + f"# iCloud: {top}\n" + body(top, tier, a) + "\n"
    open(dest, "w", encoding="utf-8").write(common.keep_permalink(dest, txt)); made.append((sub, top, tier, a))
for sub, label in (("files", "iCloud files finding aids"),):
    rows = [m for m in made if m[0] == sub]
    if not rows and sub != "files": continue
    d = os.path.join(OUT, sub); os.makedirs(d, exist_ok=True)
    L = [f"- [[{slug(t)}]] — {t}: {a['files']} files, {gb(a['size'])}" for _, t, _, a in rows]
    extra = ("\n\nNot indexed (counts only):\n" + "\n".join(counts)) if sub == "files" and counts else ""
    dest = f"{d}/_index.md"; txt = f"---\ntitle: {label}\ntype: index\nsummary: One line per iCloud top-level folder: what is there and how big. Open a folder's note for subfolders and recent documents.\nupdated: {today}\n---\n<!-- auto-index -->\n" + "\n".join(L) + extra + "\n"
    open(dest, "w", encoding="utf-8").write(common.keep_permalink(dest, txt))
print(f"wrote {len(made)} folder notes to {OUT}; {len(counts)} count-only")
