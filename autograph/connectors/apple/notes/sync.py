"""Apple Notes -> notes-apple/ in the data folder. One-way, read-only mirror (edit in Notes); incremental via notes-apple/.state.json.
Notes has no safe write API, locked notes cannot be read and rich text does not round-trip, so this never writes back.
Runs on the Mac. Usage: autograph run apple-notes [--dry-run]"""
import os, re, json, hashlib
from html.parser import HTMLParser
from autograph.connectors.apple._mac import REPO, DRY, jxa, write, slug, run
HERE = os.path.dirname(os.path.abspath(__file__))
# ---------- HTML -> markdown (Apple Notes bodies) ----------
class MD(HTMLParser):
    def __init__(self): super().__init__(); self.o = []; self.skip = 0; self.list = []; self.href = None; self.row = None
    def handle_starttag(self, t, a):
        a = dict(a)
        if t in ("style", "script"): self.skip += 1
        elif t == "img" or t == "object": self.o.append("_[attachment omitted]_")
        elif t in ("h1", "h2", "h3"): self.o.append("\n\n" + "#" * int(t[1]) + " ")
        elif t in ("p", "div"): self.o.append("\n")
        elif t == "br": self.o.append("\n")
        elif t in ("ul", "ol"): self.list.append([t, 0, "checklist" in (a.get("class") or "")])
        elif t == "li":
            l = self.list[-1] if self.list else ["ul", 0, False]; l[1] += 1
            self.o.append("\n" + "  " * (len(self.list) - 1) + ((f"{l[1]}. ") if l[0] == "ol" else "- [ ] " if l[2] else "- "))
        elif t in ("b", "strong"): self.o.append("**")
        elif t in ("i", "em"): self.o.append("_")
        elif t == "a": self.href = a.get("href"); self.o.append("[")
        elif t == "tr": self.o.append("\n| ")
        elif t == "td" or t == "th": pass
    def handle_endtag(self, t):
        if t in ("style", "script"): self.skip -= 1
        elif t in ("b", "strong"): self.o.append("**")
        elif t in ("i", "em"): self.o.append("_")
        elif t == "a": self.o.append(f"]({self.href})" if self.href else "]"); self.href = None
        elif t in ("ul", "ol"):
            if self.list: self.list.pop()
            self.o.append("\n")
        elif t in ("td", "th"): self.o.append(" | ")
        elif t in ("h1", "h2", "h3", "p", "div"): self.o.append("\n")
    def handle_data(self, d):
        if not self.skip: self.o.append(d.replace("\xa0", " "))
def to_md(h):
    p = MD(); p.feed(h or ""); t = "".join(p.o)
    t = re.sub(r"[ \t]+\n", "\n", t); t = re.sub(r"\n{3,}", "\n\n", t); return t.strip()
def sync_notes():
    d = os.path.join(REPO, "notes-apple"); sp = os.path.join(d, ".state.json")
    state = json.load(open(sp)) if os.path.exists(sp) else {}
    best = {}
    for n in jxa(os.path.join(HERE, "notes_list.js")):
        if n["id"] not in best or len(n["folder"]) > len(best[n["id"]]["folder"]): best[n["id"]] = n
    changed = [n for n in best.values() if state.get(n["id"], {}).get("modified") != n["modified"]]
    print(f"notes: {len(best)} total, {len(changed)} new/changed")
    bodies = {}; unlocked = [n["id"] for n in changed if not n["locked"]]
    for i in range(0, len(unlocked), 20): bodies.update(jxa(os.path.join(HERE, "notes_body.js"), *unlocked[i:i + 20]))
    for n in changed:
        short = hashlib.sha1(n["id"].encode()).hexdigest()[:8]
        rel = f"notes-apple/{'/'.join(slug(x, 40) for x in [n['account']] + n['folder'].split('/'))}/{slug(n['name'])}--{short}.md"
        if n["locked"]: text, counts = "_Locked note in Apple Notes: title only._", {}
        elif n["id"] not in bodies: continue
        else: text, counts = to_md(bodies[n["id"]]), {}
        title = n["name"].replace('"', "'")
        summ = re.sub(r"\s+", " ", re.sub(r"[#*_\[\]|>-]", " ", text))[:140].strip().replace('"', "'")
        fm = (f'---\nid: apple-note-{short}\ntitle: "{title}"\ntype: note\ntags: [apple-notes, mirror]\nsummary: "{summ}"\n'
              f'source: "Apple Notes mirror (read-only; edit in Notes)"\napple_id: "{n["id"]}"\nfolder: "{n["folder"]}"\ncreated: {n["created"][:10]}\nupdated: {n["modified"][:10]}\nschema_version: 1\n---\n')
        old = state.get(n["id"], {}).get("path")
        if old and old != rel and not DRY and os.path.exists(os.path.join(REPO, old)): os.remove(os.path.join(REPO, old))
        head = "" if re.match(r"#{1,3} " + re.escape(n["name"].strip()[:30]), text) else f"# {title}\n\n"
        write(os.path.join(REPO, rel), fm + head + text + "\n")
        state[n["id"]] = {"modified": n["modified"], "path": rel}
    gone = [i for i in state if i not in best]
    for i in gone:
        p = state[i]["path"]
        if not DRY and os.path.exists(os.path.join(REPO, p)): os.remove(os.path.join(REPO, p))
        del state[i]
    if gone: print(f"notes: {len(gone)} deleted in Apple Notes (files removed; history in git)")
    if not DRY: write(sp, json.dumps(state, indent=0))
if __name__ == "__main__":
    run([("notes", sync_notes)])
