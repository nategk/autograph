"""Apple Reminders <-> tasks/ in the data folder. Lists are mirrored read-only into tasks/<list>.md; lines added to
tasks/to-apple.md become real reminders (the only write). Runs on the Mac.
Usage: autograph run apple-reminders [--dry-run] [--only mirror|to-apple]"""
import os, re, sys, json, datetime, hashlib
from autograph.connectors.apple._mac import REPO, DRY, TODAY, jxa, write, slug, run
HERE = os.path.dirname(os.path.abspath(__file__))
ONLY = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else None
def sync_reminders():
    items = jxa(os.path.join(HERE, "reminders_export.js")); cutoff = (datetime.date.today() - datetime.timedelta(days=30)).isoformat(); lists = {}
    for r in items: lists.setdefault(r["list"], []).append(r)
    for ln, rs in lists.items():
        def line(r):
            due = f" — due {r['due'][:10]}" if r.get("due") else ""; note = f" — {re.sub(chr(10), ' ', r['body'])[:80]}" if r.get("body") else ""
            flag = " ⚑" if r.get("flagged") else ""; return f"- [{'x' if r['completed'] else ' '}] {r['name']}{flag}{due}{note} <!-- rid:{hashlib.sha1(r['id'].encode()).hexdigest()[:8]} -->"
        openr = [r for r in rs if not r["completed"]]; done = [r for r in rs if r["completed"] and (r.get("completed_on") or "")[:10] >= cutoff]
        body = "\n".join(line(r) for r in sorted(openr, key=lambda r: (r.get("due") or "9999", r["name"]))) or "(none)"
        dbody = "\n".join(line(r) for r in sorted(done, key=lambda r: r.get("completed_on") or "", reverse=True)) or "(none)"
        txt = (f"## Open ({len(openr)})\n{body}\n\n## Completed in the last 30 days ({len(done)})\n{dbody}\n")
        fm = f'---\nid: reminders-{slug(ln)}\ntitle: "Reminders: {ln}"\ntype: note\ntags: [reminders, mirror]\nsummary: "Apple Reminders list {ln}: {len(openr)} open, mirrored read-only; add items via tasks/to-apple.md"\nsource: "Apple Reminders mirror"\nupdated: {TODAY}\nschema_version: 1\n---\n'
        write(os.path.join(REPO, "tasks", f"{slug(ln)}.md"), fm + f"# Reminders: {ln}\n\n" + txt)
    print(f"reminders: {len(items)} items in {len(lists)} lists")
def sync_to_apple():
    p = os.path.join(REPO, "tasks", "to-apple.md")
    if not os.path.exists(p): return
    out, n = [], 0
    for l in open(p, encoding="utf-8").read().split("\n"):
        m = re.match(r"^- \[ \] (.+)$", l)
        if not m: out.append(l); continue
        parts = [x.strip() for x in m.group(1).split("|")]; a = {"title": parts[0]}
        for x in parts[1:]:
            k, _, v = x.partition(":"); a[{"list": "list", "due": "due", "note": "note"}.get(k.strip().lower(), "note")] = v.strip()
        if DRY: print("  [dry-run] would add reminder:", a); out.append(l); continue
        try: r = jxa(os.path.join(HERE, "reminders_add.js"), json.dumps(a)); out.append(f"- [x] {a['title']} | added to {r['list']} on {TODAY}"); n += 1
        except Exception as e: out.append(l + f"  <!-- failed {TODAY}: {str(e)[:80]} -->")
    if n and not DRY: open(p, "w", encoding="utf-8").write("\n".join(out))
    print(f"to-apple: {n} reminders created")
if __name__ == "__main__":
    run([(n, f) for n, f in (("to-apple", sync_to_apple), ("mirror", sync_reminders)) if ONLY in (None, n)])
