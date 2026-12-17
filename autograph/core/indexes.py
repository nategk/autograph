#!/usr/bin/env python3
"""Regenerate _index.md files from note frontmatter (no LLM). Skips hand-managed indexes (no marker, not placeholder)."""
from autograph.core import settings
import os, re, sys
from autograph.core import notes as common
ROOT = settings.ROOT
# Top-level folders that get _index.md files: AUTOGRAPH_INDEX_FOLDERS (comma-separated), or by default every top-level folder
# except hidden ones, _meta-style ones and the bulk stores (archive, data, inbox).
SKIP_TOP = {"archive", "data", "inbox"}
_env = os.environ.get("AUTOGRAPH_INDEX_FOLDERS", "").strip()
DOMAINS = [d.strip() for d in _env.split(",") if d.strip()] if _env else sorted(
    e for e in os.listdir(ROOT) if os.path.isdir(os.path.join(ROOT, e)) and not e.startswith((".", "_")) and e not in SKIP_TOP) if os.path.isdir(ROOT) else []
MARK = "<!-- auto-index -->"
BULK_DIRS = {"people/contacts"}    # one note per Google contact: summarised in a single line, not listed
def fm(p):
    t = open(p, encoding="utf-8").read(); m = re.match(r"^---\n([\s\S]*?)\n---", t); d = {}
    if m:
        for l in m.group(1).split("\n"):
            k = re.match(r"^([A-Za-z_]+):\s*(.*)$", l)
            if k: d[k.group(1)] = k.group(2).strip().strip('"')
    return d
def build(dirpath, rel):
    notes, subs = [], []
    for e in sorted(os.listdir(dirpath)):
        p = os.path.join(dirpath, e)
        if os.path.isdir(p) and not e.startswith("."):
            if build(p, f"{rel}/{e}"): subs.append(e)
        elif e.endswith(".md") and e != "_index.md": notes.append((e[:-3], fm(p)))
    if not notes and not subs: return False
    ip = os.path.join(dirpath, "_index.md"); cur = open(ip).read() if os.path.exists(ip) else ""
    if cur and MARK not in cur and "populated during migration" not in cur: return True
    titles = [d.get("title", n) for n, d in notes][:4] + [x for x in subs][:3]
    summ = ("Covers: " + "; ".join(titles))[:160].replace(":", " -", 0) if titles else rel
    lines = [f"- [[{s}/_index]] — {fm(os.path.join(dirpath, s, '_index.md')).get('summary', s)}" for s in subs]
    if rel in BULK_DIRS: lines += [f"- {len(notes)} notes, one per person, named `<name>--<id>.md`; too many to list here: search by name (or read data via search) instead of opening this index"]
    else: lines += [f"- [[{n}]] — {d.get('summary', d.get('title', n))}" for n, d in notes]
    new = (f"---\ntitle: {rel} index\ntype: index\nsummary: {summ}\n---\n{MARK}\n" + "\n".join(lines) + "\n")
    open(ip, "w", encoding="utf-8").write(common.keep_permalink(ip, new))
    return True
for d in DOMAINS:
    p = os.path.join(ROOT, d)
    if os.path.isdir(p): build(p, d)
