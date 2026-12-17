#!/usr/bin/env python3
"""iMessage/SMS -> Autograph on the server. ONE WAY: Messages database (read-only) -> text files -> Pi.
Nothing is ever written to the Messages database, Messages.app, or anywhere in ~/Library/Messages.

Needs Full Disk Access for the python3 binary that runs it (see docs/mac-setup.md).
Resumable: state keeps the last message ROWID done, so the multi-hour first backfill can stop and continue.
Output on the server: ~/$AUTOGRAPH_PI_DIR/data/messages/<chat>--<id>/<YYYY>-<MM>.md  (gitignored, never pushed to GitHub, not mirrored to iCloud).
Secrets: this job does NOT keep its own redaction list. It follows Autograph's universal vault filter (autograph/core/vault.py, `autograph vault`, triage log in
_meta/vault-triage.md): after each upload the Pi runs that filter over exactly the files just copied, which replaces
passwords, logins, card/account/ID numbers, PINs/codes and keys with [in Keychain: label · ref id] and queues the values for autograph/sync/vault_to_keychain.py.
If the filter fails, the files are not marked as delivered and the next run retries (fail-closed). Values are never logged.
Usage: autograph run apple-messages [--max-seconds N] [--no-upload] [--db PATH] [--stage DIR] [--state DIR]
Test: --db a fixture chat.db with --no-upload."""
from autograph.core import settings
import shlex, os, sys, re, json, sqlite3, subprocess, datetime, hashlib, time, glob, argparse, shutil

HOME = os.path.expanduser("~")
ap = argparse.ArgumentParser()
ap.add_argument("--db", default=f"{HOME}/Library/Messages/chat.db")
ap.add_argument("--state", default=os.path.join(settings.STATE, "messages"))
ap.add_argument("--stage", default=os.path.join(settings.SHARE, "messages", "out"))
ap.add_argument("--max-seconds", type=int, default=1500)
ap.add_argument("--batch", type=int, default=5000)
ap.add_argument("--no-upload", action="store_true")
ap.add_argument("--contacts", default=f"{HOME}/Library/Application Support/AddressBook")
A = ap.parse_args()
PI = settings.PI_HOST
PI_DIR = f"{settings.PI_DIR}/data/messages"   # relative to the server home
STATUS = ".local/state/messages-sync/status"   # on the Pi; shown in _meta/sources.md
os.umask(0o077)
os.makedirs(A.state, exist_ok=True); os.makedirs(A.stage, exist_ok=True)
STATE_P = os.path.join(A.state, "state.json")
T0 = time.time()
APPLE_EPOCH = 978307200

def log(*a): print(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)

# ---------------- helpers ----------------
def slug(s, n=40): return (re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-") or "chat")[:n]
def digits10(s): d = re.sub(r"\D", "", s or ""); return d[-10:] if len(d) >= 10 else d
def when(v):
    if not v: return None
    secs = v / 1e9 if abs(v) > 1e11 else v
    return datetime.datetime.fromtimestamp(APPLE_EPOCH + secs)
def decode_ab(b):
    """Text from a Messages attributedBody typedstream blob (newer macOS leaves message.text NULL)."""
    if not b: return None
    i = b.find(b"NSString")
    if i < 0: return None
    b = b[i + 8:]; j = b.find(b"\x2b")
    if j < 0 or j > 12: return None
    b = b[j + 1:]
    if not b: return None
    n = b[0]
    if n == 0x81: ln, st = int.from_bytes(b[1:3], "little"), 3
    elif n == 0x82: ln, st = int.from_bytes(b[1:5], "little"), 5
    else: ln, st = n, 1
    return b[st:st + ln].decode("utf-8", "replace")
REACT = {2000: "loved", 2001: "liked", 2002: "disliked", 2003: "laughed at", 2004: "emphasized", 2005: "questioned"}

def load_contacts():
    names = {}
    for p in glob.glob(os.path.join(A.contacts, "**", "AddressBook-v22.abcddb"), recursive=True):
        try:
            c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
            who = {}
            for pk, f, l, nick, org in c.execute("select Z_PK,ZFIRSTNAME,ZLASTNAME,ZNICKNAME,ZORGANIZATION from ZABCDRECORD"):
                nm = " ".join(x for x in (f, l) if x) or nick or org
                if nm: who[pk] = nm
            for owner, num in c.execute("select ZOWNER,ZFULLNUMBER from ZABCDPHONENUMBER"):
                if owner in who and num: names[digits10(num)] = who[owner]
            for owner, em in c.execute("select ZOWNER,ZADDRESS from ZABCDEMAILADDRESS"):
                if owner in who and em: names[em.lower()] = who[owner]
            c.close()
        except Exception as e:
            log("contacts: skipped one address book:", str(e)[:80])
    return names
def name_for(handle, names):
    if not handle: return "Unknown"
    return names.get(handle.lower()) or names.get(digits10(handle)) or handle

# ---------------- main ----------------
def main():
    state = json.load(open(STATE_P)) if os.path.exists(STATE_P) else {"last_rowid": 0, "chats": {}, "total": 0, "started": datetime.datetime.now().isoformat(timespec="seconds")}
    try:
        db = sqlite3.connect(f"file:{A.db}?mode=ro", uri=True, timeout=30)   # read-only: cannot modify Messages
        db.execute("pragma query_only=1")
        top = db.execute("select max(ROWID) from message").fetchone()[0] or 0
    except sqlite3.Error as e:
        msg = str(e)
        hint = (" Full Disk Access is not granted to this python3 binary yet: System Settings > Privacy & Security > Full Disk Access." if "authoriz" in msg or "not permitted" in msg or "unable to open" in msg else "")
        log("BLOCKED: cannot read the Messages database:", msg + "." + hint)
        status(f"blocked {now()}: cannot read Messages DB (needs Full Disk Access for {sys.executable})")
        return 0
    names = load_contacts()
    chat_cache = {}
    def chat_info(cid):
        if cid in chat_cache: return chat_cache[cid]
        guid, ident, disp = db.execute("select guid,chat_identifier,display_name from chat where ROWID=?", (cid,)).fetchone()
        parts = [r[0] for r in db.execute("select h.id from chat_handle_join j join handle h on h.ROWID=j.handle_id where j.chat_id=?", (cid,))]
        if disp: label = disp
        else:
            pn = sorted({name_for(p, names) for p in parts}) or [name_for(ident, names)]
            label = ", ".join(pn[:4]) + (f" +{len(pn) - 4}" if len(pn) > 4 else "")
        folder = f"{slug(label)}--{hashlib.sha1(guid.encode()).hexdigest()[:6]}"
        chat_cache[cid] = (folder, label, [name_for(p, names) for p in parts], guid)
        return chat_cache[cid]
    done_this_run = 0
    while True:
        rows = db.execute("""select m.ROWID, m.date, m.text, m.attributedBody, m.is_from_me, m.handle_id, m.associated_message_type,
                                    m.cache_has_attachments, m.item_type, m.service, cmj.chat_id
                             from message m join chat_message_join cmj on cmj.message_id=m.ROWID
                             where m.ROWID>? order by m.ROWID limit ?""", (state["last_rowid"], A.batch)).fetchall()
        if not rows: state["last_rowid"] = max(state["last_rowid"], top); break
        ids = [r[0] for r in rows]
        att = {}
        for i in range(0, len(ids), 500):
            sub = ids[i:i + 500]
            for mid, mime in db.execute(f"select j.message_id, coalesce(a.mime_type,'file') from message_attachment_join j join attachment a on a.ROWID=j.attachment_id where j.message_id in ({','.join('?'*len(sub))})", sub):
                att.setdefault(mid, []).append(mime)
        hnd = {r[0]: r[1] for r in db.execute("select ROWID,id from handle")}
        out = {}
        for rid, date, text, ab, mine, hid, assoc, hasatt, itype, svc, cid in rows:
            dt = when(date)
            if not dt or 3000 <= (assoc or 0) < 4000: continue          # reaction removals
            t = text if text else decode_ab(ab)
            t = (t or "").replace("￼", "").strip()
            if (assoc or 0) in REACT: t = f"_{REACT[assoc]} a message_" + (f": {t}" if t else "")
            if rid in att: t = (t + " " if t else "") + " ".join(f"[attachment: {m}]" for m in att[rid])
            if not t: continue
            folder, label, parts, guid = chat_info(cid)
            who = "Me" if mine else name_for(hnd.get(hid), names)
            body = t.replace("\r", "").replace("\n", "\n  ")
            path = os.path.join(A.stage, folder, f"{dt:%Y}-{dt:%m}.md")
            out.setdefault(path, []).append((dt, f"- {dt:%Y-%m-%d %H:%M} **{who}:** {body}\n"))
            ch = state["chats"].setdefault(folder, {"label": label, "participants": parts, "count": 0, "first": f"{dt:%Y-%m-%d}", "last": f"{dt:%Y-%m-%d}"})
            ch["label"], ch["participants"] = label, parts; ch["count"] += 1
            ch["first"] = min(ch["first"], f"{dt:%Y-%m-%d}"); ch["last"] = max(ch["last"], f"{dt:%Y-%m-%d}")
            state["total"] += 1; done_this_run += 1
        for path, items in out.items():
            pend = state.setdefault("pending", [])
            rel = os.path.relpath(path, A.stage)
            if rel not in pend: pend.append(rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            new = not os.path.exists(path)
            with open(path, "a", encoding="utf-8") as f:
                if new:
                    folder = os.path.basename(os.path.dirname(path)); ym = os.path.basename(path)[:-3]
                    f.write(f'---\ntitle: "Messages: {state["chats"][folder]["label"].replace(chr(34), chr(39))} {ym}"\ntype: log\ntags: [messages, imessage, mirror]\n'
                            f'summary: "Text messages with {state["chats"][folder]["label"].replace(chr(34), chr(39))} in {ym} (read-only copy from the Mac Messages database)"\n'
                            f'source: "Mac Messages database, one-way copy; vault filter applied on the Pi"\n---\n# {state["chats"][folder]["label"]} - {ym}\n\n')
                for _, line in sorted(items, key=lambda x: x[0]): f.write(line)
        state["last_rowid"] = ids[-1]
        save(state)
        log(f"progress: rowid {state['last_rowid']}/{top} ({100 * state['last_rowid'] // max(top, 1)}%), {state['total']} messages kept")
        if time.time() - T0 > A.max_seconds: log("time budget reached; will resume next run"); break
    save(state); write_index(state)
    pct = 100 * state["last_rowid"] // max(top, 1)
    summary = f"{'backfill ' + str(pct) + '%' if state['last_rowid'] < top else 'up to date'}; {state['total']} messages, {len(state['chats'])} chats; {done_this_run} new this run"
    if not A.no_upload:
        if not upload(state): status(f"upload failed {now()}: {summary}"); return 1
        status(f"ok {now()}: {summary}")
    log(summary)
    return 0

def now(): return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
def save(state):
    tmp = STATE_P + ".tmp"; json.dump(state, open(tmp, "w")); os.replace(tmp, STATE_P)
def write_index(state):
    rows = sorted(state["chats"].items(), key=lambda kv: kv[1]["last"], reverse=True)
    lines = ["---\ntitle: Messages index\ntype: index\ntags: [messages, mirror]\nsummary: Every iMessage/SMS thread copied from the Mac, with participants, message counts and date range; open the folder for monthly files.\nsource: Mac Messages database, one-way copy\n---\n",
             f"# Messages ({state['total']} messages, {len(rows)} chats)\n", "| Chat | Folder | Messages | First | Last |", "|---|---|---|---|---|"]
    for folder, c in rows: lines.append(f"| {c['label'].replace('|', '/')} | {folder} | {c['count']} | {c['first']} | {c['last']} |")
    open(os.path.join(A.stage, "_index.md"), "w", encoding="utf-8").write("\n".join(lines) + "\n")

def sh(cmd, **k): return subprocess.run(cmd, capture_output=True, text=True, timeout=k.pop("timeout", 180), **k)
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4"]
FILTER = f"{settings.PI_CMD} vault"
def upload(state):
    if not PI: log("upload skipped: set AUTOGRAPH_PI_HOST to the server's ssh destination"); return False
    # Safety: refuse to copy texts unless the server's git will ignore them (otherwise git-sync would push them to GitHub).
    r = sh(SSH + [PI, f"cd ~/{settings.PI_DIR} && git check-ignore -q data/messages/x.md && mkdir -p data/messages && chmod 700 data/messages"])
    if r.returncode: log("upload refused: Pi cannot confirm data/messages/ is gitignored, or Pi unreachable:", r.stderr.strip()[:200]); return False
    files = sorted(set(state.get("pending", []) + ["_index.md"]))
    for i in range(0, len(files), 300):
        chunk = files[i:i + 300]
        r = subprocess.run(["rsync", "-a", "--partial", "--files-from=-", "-e", "ssh -o BatchMode=yes -o ConnectTimeout=15", A.stage + "/", f"{PI}:{PI_DIR}/"],
                           input="\n".join(chunk) + "\n", capture_output=True, text=True, timeout=7200)   # no --delete: the Pi copy is never pruned
        if r.returncode: log("rsync failed:", r.stderr.strip()[:200]); return False
        # the universal vault filter, on exactly the files just copied (fail-closed: not marked delivered unless it succeeds)
        paths = " ".join(shlex.quote(f"data/messages/{f}") for f in chunk if f != "_index.md")
        if paths:
            r = sh(SSH + [PI, f"cd ~/{settings.PI_DIR} && {FILTER} scrub --apply {paths}"])
            if r.returncode: log("vault filter failed on the Pi; will retry next run:", (r.stderr or r.stdout).strip()[:200]); return False
            m = re.search(r"vault filter: (\d+) value", r.stdout)
            if m and int(m.group(1)): log(f"vault filter: {m.group(1)} value(s) replaced with Keychain pointers (counts only)")
    sh(SSH + [PI, f"{FILTER} triage"])
    state["pending"] = []; save(state)
    return True
def status(line):
    if A.no_upload: return
    sh(SSH + [PI, f"mkdir -p ~/{os.path.dirname(STATUS)} && echo {shlex.quote(line)} > ~/{STATUS}"])

if __name__ == "__main__":
    sys.exit(main())
