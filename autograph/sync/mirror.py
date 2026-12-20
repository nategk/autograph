#!/usr/bin/env python3
"""Two-way mirror: the data folder ($AUTOGRAPH_DIR)  <->  a folder of Markdown files somewhere else, so phones and other apps can
read and edit notes (for example iCloud Drive > Documents/Autograph). Run it on one machine only: that machine is the merge point.
Where the mirror lives, and how it is reached, is a location: AUTOGRAPH_MIRROR, default `@mirror` from _meta/locations.toml.
A local folder (iCloud Drive's own folder on a Mac) or anything rclone reaches works; this module never knows which.
Guards: three-way merge against the last synced hash; conflicts keep BOTH versions (the data folder wins the path, the mirror's edit is saved as
<name>.conflict-mirror-<ts>.md and flagged); deletes are soft (moved to archive/mirror-deleted/<date>/ in the data folder, or _archive/<date>/ in the mirror);
mass-change brake; .md only, <=1MB, no hidden files.
Usage: autograph sync mirror [--dry-run] [--force]   Env: AUTOGRAPH_DIR, AUTOGRAPH_MIRROR, AUTOGRAPH_SYNC_STATE (tests)."""
from autograph.core import settings
from autograph.transport.store import open_store
import os, sys, re, json, shutil, hashlib, subprocess, tempfile, fcntl, datetime
ROOT = settings.ROOT
TARGET = os.environ.get("AUTOGRAPH_MIRROR") or "@mirror"
STATE_DIR = os.environ.get("AUTOGRAPH_SYNC_STATE", os.path.join(settings.SHARE, "mirror-sync"))
EXCLUDE_TOP = {"archive", "private", "scripts", "server", "mac", "notes-apple", "data"}   # never mirrored
EXCLUDE_PREFIX = ("people/contacts/",)      # one note per Google contact: far too many small files for a phone-facing mirror
MAX_BYTES = 1_000_000
DRY = "--dry-run" in sys.argv; FORCE = "--force" in sys.argv
NOW = datetime.datetime.now(); DAY = NOW.strftime("%Y-%m-%d"); TS = NOW.strftime("%Y%m%d-%H%M%S")
events = []
def log(m): print(f"{NOW.isoformat(timespec='seconds')} {m}", flush=True)
def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(65536), b""): h.update(b)
    return h.hexdigest()
def eligible(rel):
    parts = rel.split("/")
    if any(x.startswith(".") for x in parts) or not rel.endswith(".md"): return False
    if rel.startswith(EXCLUDE_PREFIX): return False
    return not (len(parts) > 1 and parts[0] in EXCLUDE_TOP) and parts[0] != "_archive"
def local_files():
    out = {}
    for d, dirs, files in os.walk(ROOT):
        dirs[:] = [x for x in dirs if not x.startswith(".")]
        for f in files:
            p = os.path.join(d, f); rel = os.path.relpath(p, ROOT)
            if eligible(rel) and not os.path.islink(p) and os.path.getsize(p) <= MAX_BYTES: out[rel] = sha(p)
    return out
def remote_files(store):
    listed = store.list()
    if listed is None: store.ensure(); return {}
    return {p: m for p, m in listed.items() if eligible(p) and m[0] <= MAX_BYTES}
def write_atomic(dst, src):
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True); t = dst + ".sync-tmp"; shutil.copyfile(src, t); os.replace(t, dst)

def main():
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    lock = open(os.path.join(STATE_DIR, "lock"), "w")
    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError: log("another sync is running"); return 0
    if not DRY and os.environ.get("AUTOGRAPH_NO_VAULT") != "1":     # tests set AUTOGRAPH_NO_VAULT=1
        r = subprocess.run(settings.command("vault", "scrub", "--apply", "--changed"), capture_output=True, text=True)
        if r.returncode: log("VAULT FILTER ERROR - not syncing this run: " + (r.stderr or r.stdout)[-200:]); return 5
    store = open_store(TARGET)
    sp = os.path.join(STATE_DIR, "state.json")
    st = json.load(open(sp)) if os.path.exists(sp) else {}
    qd = {k[3:]: v["h"] for k, v in st.items() if k.startswith("!q:")}; st = {k: v for k, v in st.items() if not k.startswith("!q:")}
    L = local_files(); R = remote_files(store)
    if not R and len(st) > 10 and not FORCE: log("the mirror's listing is empty but state tracks files; refusing (looks like an outage)"); return 2
    tmp = tempfile.mkdtemp(prefix="icsync-")
    try:
        # which remote files changed since last sync? (metadata first, then hash of a downloaded copy)
        probe = [p for p, m in R.items() if p not in st or [m[0], m[1]] != st[p].get("m")]
        if probe: store.fetch(probe, os.path.join(tmp, "in"))
        RH = {}
        for p in R:
            f = os.path.join(tmp, "in", p)
            if p in probe: RH[p] = sha(f) if os.path.exists(f) else None
            else: RH[p] = st[p]["h"]
        up, down, conflicts, rdel, ldel, same, quarantine = [], [], [], [], [], [], []
        bad_read = {p for p in probe if p in R and not (os.path.exists(os.path.join(tmp, "in", p)) and os.path.getsize(os.path.join(tmp, "in", p)) == R[p][0])}
        for p in sorted(bad_read): events.append(f"READ MISMATCH (size differs from the mirror's listing or download failed), skipped this run: `{p}`")
        for p in sorted(set(L) | set(R) | set(st)):
            l, r, b = L.get(p), RH.get(p) if p in R else None, st.get(p, {}).get("h")
            if p in bad_read: continue
            if l is None and r is None: continue
            if p in qd and l is None and r == qd[p]: continue      # still quarantined, unchanged since last time
            if b is None:
                if l and r: (same if l == r else conflicts).append(p)
                elif l: up.append(p)
                else: down.append(p)
            elif l == b and r == b: pass
            elif r is None:                       # gone from the mirror
                if l == b: ldel.append(p)
                else: up.append(p)                # edited locally after delete: local wins, re-create
            elif l is None:                       # gone from the data folder
                if r == b: rdel.append(p)
                else: down.append(p)              # edited in the mirror after local delete: restore
            elif l != b and r == b: up.append(p)
            elif l == b and r != b: down.append(p)
            else: (same if l == r else conflicts).append(p)
        n = len(rdel) + len(ldel)
        log(f"plan: up={len(up)} down={len(down)} conflicts={len(conflicts)} soft-delete(remote={len(rdel)}, local={len(ldel)}) already-equal={len(same)} tracked={len(st)}")
        if n > max(10, len(st) // 5) and not FORCE: log(f"mass-delete brake: {n} deletions planned; refusing (use --force after checking)"); return 3
        if DRY: [log(f"  {k}: {v[:8]}") for k, v in (("up", up), ("down", down), ("conflict", conflicts), ("rdel", rdel), ("ldel", ldel)) if v]; return 0
        # inbound
        want_in = down + conflicts
        if want_in:
            miss = [p for p in want_in if not os.path.exists(os.path.join(tmp, "in", p))]
            if miss: store.fetch(miss, os.path.join(tmp, "in"))
        for p in list(want_in):                   # verify every extra download against the listing before trusting it
            f = os.path.join(tmp, "in", p)
            if not (os.path.exists(f) and os.path.getsize(f) == R[p][0]):
                events.append(f"READ MISMATCH on download, skipped: `{p}`"); want_in.remove(p); [x.remove(p) for x in (down, conflicts) if p in x]
        skipped = set()
        for p in down:                            # import
            dst = os.path.join(ROOT, p)
            if (sha(dst) if os.path.exists(dst) else None) != L.get(p): skipped.add(p); events.append(f"SKIPPED import, the data folder changed meanwhile: `{p}`"); continue
            write_atomic(dst, os.path.join(tmp, "in", p)); L[p] = RH[p]
        for p in conflicts:                       # keep both
            stem = p[:-3]; cp = f"{stem}.conflict-mirror-{TS}.md"; txt = open(os.path.join(tmp, "in", p), encoding="utf8", errors="replace").read()
            txt = re.sub(r"(?m)^permalink: (.*)$", lambda m: f"permalink: {m.group(1).strip()}-conflict-{TS}", txt, count=1)
            os.makedirs(os.path.dirname(os.path.join(ROOT, cp)) or ".", exist_ok=True); open(os.path.join(ROOT, cp), "w", encoding="utf8").write(txt)
            events.append(f"CONFLICT `{p}`: the data folder's version kept; the mirror's version is saved as `{cp}`. Merge by hand, then delete the copy."); up.append(p)
        for p in ldel:                            # soft delete in the data folder
            dst = os.path.join(ROOT, "archive", "mirror-deleted", DAY, p); os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.move(os.path.join(ROOT, p), dst); L.pop(p, None); events.append(f"Removed in the mirror, archived in the data folder: `{p}` -> `archive/mirror-deleted/{DAY}/{p}`")
        if rdel and up:                           # a move/rename in the data folder (same content, new path) becomes a real move in the mirror, never an archive + re-import
            byhash = {}
            for p in rdel: byhash.setdefault(st[p]["h"], []).append(p)
            for p in list(up):
                if p not in R and L.get(p) in byhash and byhash[L[p]]:
                    old = byhash[L[p]].pop(0); store.move(old, p); up.remove(p); rdel.remove(old); log(f"moved in the mirror: {old} -> {p}")
        for p in rdel:                            # soft delete in the mirror
            store.move(p, f"_archive/{DAY}/{p}"); events.append(f"Removed in the data folder, archived in the mirror: `{p}` -> `_archive/{DAY}/{p}`")
        up = [p for p in up if p in L or os.path.exists(os.path.join(ROOT, p))]
        if up: store.put(up, ROOT)
        # record new state from a fresh listing
        R2 = remote_files(store); L2 = local_files(); new = {}
        for p in set(L2) & set(R2):
            if p in quarantine: continue
            if p in up and R2[p][0] != os.path.getsize(os.path.join(ROOT, p)): events.append(f"UPLOAD SIZE MISMATCH, will retry next run: `{p}`"); skipped.add(p)
            if p in skipped or L2[p] != L.get(p):          # not verifiably equal on both sides: keep the old base so the next run re-evaluates
                if p in st: new[p] = st[p]
                continue
            new[p] = {"h": L2[p], "m": list(R2[p])}
        handled = set(rdel) | set(ldel) | set(quarantine)
        for p, v in st.items():
            if p not in new and p not in handled and (p in L2 or p in R2): new[p] = v
        for p in set(qd) | set(quarantine):
            if p in R2 and RH.get(p) and (p in quarantine or RH[p] == qd.get(p)): new["!q:" + p] = {"h": RH[p]}
        json.dump(new, open(sp + ".tmp", "w")); os.replace(sp + ".tmp", sp)
        if events and not DRY:
            ep = os.path.join(ROOT, "_meta", "sync-conflicts.md"); head = "---\ntitle: Mirror sync events\ntype: log\nsummary: Conflicts, quarantines and soft deletes from the two-way mirror.\n---\n# Mirror sync events\n"
            old = re.split(r"^# [^\n]* sync events\n", open(ep, encoding="utf8").read(), maxsplit=1, flags=re.M)[-1] if os.path.exists(ep) else ""   # after the heading, never the frontmatter title
            open(ep, "w", encoding="utf8").write(head + f"\n## {NOW.isoformat(timespec='seconds')}\n" + "\n".join("- " + e for e in events) + "\n" + old[:20000])
        log("done: " + (f"{len(events)} events (see _meta/sync-conflicts.md)" if events else "no events")); return 0
    finally: shutil.rmtree(tmp, ignore_errors=True)
if __name__ == "__main__":
    try: sys.exit(main())
    except Exception as e: log("ERROR " + str(e)[:300]); sys.exit(1)
