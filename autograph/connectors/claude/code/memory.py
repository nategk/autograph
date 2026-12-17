#!/usr/bin/env python3
"""Claude Code memory <-> Autograph, Autograph is the source of truth (no LLM).
For every ~/.claude/projects/*/memory/*.md (except MEMORY.md):
  - a real file (new memory, or one Claude replaced when editing) is normalised into an Autograph note (topic folder) and replaced by a symlink to it;
  - a symlink is left alone, but the Autograph note behind it is re-normalised if Claude overwrote its frontmatter.
MEMORY.md (the index Claude Code loads) is regenerated from the notes' name/description.
Env overrides for tests: CC_PROJECTS, AUTOGRAPH_DIR, AUTOGRAPH_CC_FOLDERS."""
from autograph.core import settings
import os, re, sys, glob, datetime
from autograph.core import notes as common
SRC = os.path.expanduser(os.environ.get("CC_PROJECTS", "~/.claude/projects"))
ROOT = settings.ROOT
# Where new memory notes are filed. Optional <data folder>/_meta/claude-memory-folders.json:
#   {"names": {"<memory name>": "<folder>"}, "prefixes": [["<name prefix>", "<folder>"]], "types": {"user": "ai-context"}}
# Without it, memories are filed by their type: user and feedback -> ai-context, reference -> reference, project -> projects.
def _folders():
    import json
    p = os.environ.get("AUTOGRAPH_CC_FOLDERS") or os.path.join(ROOT, "_meta", "claude-memory-folders.json")
    try: return json.load(open(p, encoding="utf-8"))
    except (OSError, ValueError): return {}
_F = _folders()
FOLDER = _F.get("names", {}); PREFIXES = [tuple(x) for x in _F.get("prefixes", [])]
TYPES = {"user": "ai-context", "feedback": "ai-context", "reference": "reference", "project": "projects", **_F.get("types", {})}
def parse(t):
    m = re.match(r"^---\n([\s\S]*?)\n---\n?([\s\S]*)$", t)
    if not m: return {}, t.strip()
    fm = {}
    for l in m.group(1).split("\n"):
        k = re.match(r"^\s*([A-Za-z_]+):\s*(.*)$", l)
        if k and k.group(2) != "": fm[k.group(1)] = k.group(2).strip().strip('"')
    return fm, m.group(2).strip()
def folder_for(name, fm):
    if name in FOLDER: return FOLDER[name]
    n = name.lower()
    for pre, f in PREFIXES:
        if n.startswith(pre.lower()): return f
    return TYPES.get(fm.get("type", ""), "ai-context")
def render(name, fm, body, permalink_src):
    desc = (fm.get("description") or fm.get("summary") or name).replace('"', "'"); typ = fm.get("type", "note")
    title = fm.get("title") or name.replace("-", " ").capitalize(); title = title.replace('"', "'")
    mod = (fm.get("modified") or fm.get("updated") or datetime.date.today().isoformat())[:19]
    out = (f'---\nid: ccmem-{name}\nname: {name}\ndescription: "{desc}"\ntitle: "{title}"\ntype: {typ}\ntags: [claude-code-memory, {typ}]\nsummary: "{desc}"\n'
           f'metadata:\n  node_type: memory\n  type: {typ}\n  modified: {mod}\nsource: "Claude Code memory (canonical copy lives in Autograph; read and write it here)"\nupdated: {mod[:10]}\nschema_version: 1\n---\n{body}\n')
    return common.keep_permalink(permalink_src, out)
def normalise(name, text, dest):
    fm, body = parse(text); name = fm.get("name") or name
    new = render(name, fm, body, dest)
    if os.path.exists(dest) and open(dest, encoding="utf-8").read() == new: return False
    os.makedirs(os.path.dirname(dest), exist_ok=True); open(dest, "w", encoding="utf-8").write(new); return True
changed = linked = 0
for mdir in sorted(glob.glob(f"{SRC}/*/memory")):
    entries = []
    for f in sorted(glob.glob(f"{mdir}/*.md")):
        if os.path.basename(f) == "MEMORY.md": continue
        stem = os.path.basename(f)[:-3].replace("_", "-")
        if os.path.islink(f):
            real = os.path.realpath(f)
            if real.startswith(os.path.realpath(ROOT) + os.sep) and os.path.exists(real):
                text = open(real, encoding="utf-8").read(); fm, _ = parse(text)
                if normalise(stem, text, real): changed += 1
                entries.append((os.path.basename(f), fm)); 
            continue
        text = open(f, encoding="utf-8").read(); fm, _ = parse(text); name = fm.get("name") or stem
        dest = f"{ROOT}/{folder_for(name, fm)}/{name}.md"
        if normalise(name, text, dest): changed += 1
        os.remove(f); os.symlink(dest, f); linked += 1
        entries.append((os.path.basename(f), parse(open(dest, encoding="utf-8").read())[0]))
    lines = [f"- [{fm.get('title', fn[:-3]).strip(chr(34))}]({fn}) — {(fm.get('description') or fm.get('summary') or '')[:140]}" for fn, fm in sorted(entries)]
    idx = f"{mdir}/MEMORY.md"; new = "\n".join(lines) + "\n"
    if (open(idx).read() if os.path.exists(idx) else "") != new: open(idx, "w").write(new)
if changed or linked: print(f"{__import__('datetime').datetime.now().isoformat(timespec='seconds')} claude memory: {changed} notes written/updated, {linked} files moved to Autograph (symlinked)")
