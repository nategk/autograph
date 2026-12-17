#!/usr/bin/env python3
"""Universal vault filter for everything that enters Autograph (any source: Google syncs, AI apps over MCP, iCloud edits, imports).
Financial, health and personal information is fine in the notes. What is NOT: things normally kept in a password vault: passwords, logins, card numbers,
bank account / routing numbers, SSN / passport / licence numbers, PINs and access codes, API keys, private keys.
Each such value is replaced in the note by a pointer  [in Keychain: <label>]  and queued (value kept only in ~/.local/share/autograph/vault/, mode 600, never in
the repo, never synced to iCloud) for `autograph sync keychain` (macOS) to check Apple Keychain and save it there if it is not already. Uncertain matches are HELD for the owner to triage.
_meta/vault-triage.md lists what is waiting / held (never the values).

  autograph vault scrub [--apply] [--all | --changed] [paths...]   find (and with --apply remove) vault-class values; default is a dry run over everything
  autograph vault export-pending                                   JSON lines of items waiting to be saved to Keychain (values included; read by `autograph sync keychain`, locally or over ssh)
  autograph vault ack ID... --status saved|exists|held [--reason T]  Mac job reports back; values of saved/exists items are erased from the queue
  autograph vault triage                                           rewrite _meta/vault-triage.md      autograph vault status
Fail-closed: callers (git-sync, iCloud sync) do not commit/mirror if this errors."""
from autograph.core import settings
import os, re, sys, json, time, fcntl, hashlib, datetime
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = settings.ROOT
VAULT = os.environ.get("AUTOGRAPH_VAULT_DIR", os.path.join(settings.SHARE, "vault")); QUEUE = f"{VAULT}/queue.json"; LAST = f"{VAULT}/last_scrub"
TRIAGE = f"{ROOT}/_meta/vault-triage.md"
SKIP_DIRS = {".git", "archive", "scripts", "server", "mac", "node_modules", "__pycache__", ".basic-memory"}
SKIP_FILES = {"_meta/vault-triage.md"}
NOT_SECRET_WORDS = {"volume", "size", "model", "style", "product", "item", "part", "sku", "serial", "version", "tracking", "order", "invoice", "ticket", "case", "reference", "ref", "line", "page", "chapter", "room", "unit", "zip", "postal", "area", "country", "dial", "post", "promo", "dress", "color", "colour", "airport", "source", "status", "error", "html", "country", "time", "area", "street"}
STOP_VALUES = {"none", "hidden", "redacted", "changed", "stored", "saved", "keychain", "required", "expired", "set", "unset", "reset", "empty", "blank", "unknown", "tbd", "n/a", "yes", "no"}
OTP_LINE = re.compile(r"(?i)verif|one[- ]?time|\botp\b|security code|login code|log[- ]?in|sign[- ]?in|authenticat|2fa|two[- ]factor|confirm|\byour .{0,25}code\b|code is|is your|expires? in|valid for|do not share|don'?t share|never share")
PROMO_LINE = re.compile(r"(?i)promo|coupon|discount|referral|\binvite|gift|% off|\buse code\b|enter code|with code|tracking|order #|order number|reservation|booking|appointment|zip|postal")
DOOR_LINE = re.compile(r"(?i)door|gate|lockbox|garage|building|entry|\baccess\b|alarm|keypad|wifi|wi-fi")
SPECIFIC_CODE = re.compile(r"(?i)pin|passcode|door|gate|access|alarm|wifi|wi-fi|lockbox|keypad|garage|security|combo|combination|2fa|otp")
EPHEMERAL = {}          # source -> one-time codes removed this run (never queued: they expire in minutes and are worthless in Keychain)
POINTER = re.compile(r"\[in Keychain: [^\]\n]*\]|\[REDACTED[^\]\n]*\]")

def luhn(s):
    d = [int(c) for c in s if c.isdigit()]
    if not 13 <= len(d) <= 19: return False
    t = 0
    for i, x in enumerate(reversed(d)): t += (x * 2 - 9 if x * 2 > 9 else x * 2) if i % 2 else x
    return t % 10 == 0
def secretish(v):
    v = v.strip(".,;:)(\"'")
    if len(v) < 3 or v.lower() in STOP_VALUES or v.startswith("["): return False
    return bool(re.search(r"\d", v) or re.search(r"[!@#$%^&*_+=-]", v) or (re.search(r"[A-Z]", v) and re.search(r"[a-z]", v) and len(v) >= 8))

# (kind, regex, value group, confidence, label group or None, needs secretish)   rule = how it was recognised (shown in the triage note)
P = [
 ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"), 0, "high", None, False),
 ("API key", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}|\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}|\bAKIA[0-9A-Z]{16}\b|\bxox[baprs]-[A-Za-z0-9-]{10,}|\beyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{10,}"), 0, "high", None, False),
 ("password", re.compile(r"(?i)\b((?:wi-?fi |login |account |email |bank |router |admin )?(?:password|passwd|pwd|passcode))\b[^A-Za-z0-9\n]{0,6}[:=][ \t]*([^\s'\"`,;)<>]{3,})"), 2, "high", 1, False),
 ("password", re.compile(r"(?i)\b((?:wi-?fi |login |account |email |bank |router |admin )?(?:password|passwd|pwd|passcode))\s+is\s+([^\s'\"`,;)<>]{3,})"), 2, "high", 1, True),
 ("password", re.compile(r"(?<=://)[^/\s:@]+:([^/\s@]{3,})(?=@)"), 1, "high", None, False),
 ("login", re.compile(r"(?i)\b(username|user name|login|user id)\b[^A-Za-z0-9\n]{0,4}[:=][ \t]*([^\s'\"`,;)<>]{3,})(?=[^\n]{0,40}\b(?:password|passwd|pwd)\b)"), 2, "high", 1, False),
 ("code", re.compile(r"(?i)\b((?:[a-z]+ )?(?:code|pin|2fa|otp))(?:[^A-Za-z0-9\n]{0,6}[:=][ \t]*|[ \t]+(?:is[ \t]+)?)(?=[A-Za-z0-9#*-]*\d)([A-Za-z0-9#*-]{3,})"), 2, "high", 1, False),
 ("account number", re.compile(r"(?i)\b(account|acct|routing|aba|iban|swift|credit card|debit card|card|cvv|cvc|ssn|social security|passport|licen[cs]e|member(?:ship)? (?:id|number)|policy|tax id|ein|itin)\b(?:[ \t]+(?:number|no\.?|num|#|id))?[^A-Za-z0-9\n]{0,12}((?:\d[ -]?){5,}\d|[A-Z]{2}\d{2}[A-Z0-9 ]{10,30})"), 2, "high", 1, False),
 ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), 0, "high", None, False),
 ("card number", re.compile(r"(?<![\w/=.#-])(?:\d[ -]?){12,18}\d(?![\w/-])"), 0, "high", None, False),
 ("token", re.compile(r"(?i)\b(?:api[_ -]?key|access key|client secret|secret|token|bearer|credential|auth(?:orization)?|private key|key)\b[^A-Za-z0-9\n]{0,6}[:=]?[ \t]*[`\"']?((?=[A-Za-z0-9+/_-]*\d)(?=[A-Za-z0-9+/_-]*[A-Za-z])[A-Za-z0-9+/_-]{24,})"), 1, "low", None, False),
]

RULES = {("code", 1, False, "high", 2): "'code'/'PIN'/'2FA' followed by a value containing digits", ("private key", None, False, "high", 0): "PEM private-key block", ("API key", None, False, "high", 0): "known API-key/token format",
         ("password", 1, False, "high", 2): "word 'password' followed by : or = and a value", ("password", 1, True, "high", 2): "'password is <value>' with a secret-looking value",
         ("password", None, False, "high", 1): "user:password inside a URL", ("login", 1, False, "high", 2): "username/login next to a password",
         ("code", 1, False, "high", 2): "'code'/'PIN'/'2FA' followed by a value containing digits", ("account number", 1, False, "high", 2): "account/routing/card/SSN/passport label followed by a long number",
         ("SSN", None, False, "high", 0): "SSN pattern 123-45-6789", ("card number", None, False, "high", 0): "13-19 digit number that passes the card checksum (Luhn)",
         ("token", None, False, "low", 1): "GUESS: 24+ character letters+digits value right after a key/token/secret label, not a known key format"}
def find(text):
    """list of dicts {start,end,kind,conf,words,value} for vault-class values in text (non-overlapping)"""
    skip = [m.span() for m in POINTER.finditer(text)]
    inside = lambda a, b: any(a >= s and b <= e for s, e in skip)
    found = []
    for kind, rx, g, conf, lg, needs in P:
        for m in rx.finditer(text):
            kind_override = None; conf_override = None
            a, b = m.span(g); v = text[a:b]
            if inside(a, b) or not v.strip(): continue
            words = (m.group(lg) if lg else kind).strip() if lg else kind
            if kind == "code" and words.lower().split()[0] in NOT_SECRET_WORDS: continue
            if kind == "code":
                ls = text.rfind("\n", 0, a) + 1; le = text.find("\n", b); line = text[ls:(len(text) if le < 0 else le)]
                if DOOR_LINE.search(line): pass                                  # door / gate / alarm / wifi codes are real vault items
                elif PROMO_LINE.search(line) and not OTP_LINE.search(line): continue   # promo / coupon / order / reservation codes are not secrets
                elif OTP_LINE.search(line): kind_override = "one-time code"
                if kind_override != "one-time code" and not (SPECIFIC_CODE.search(words) or DOOR_LINE.search(line)): conf_override = "low"     # a bare "code 1234": a guess, left in the text
            if kind == "card number" and not luhn(v): continue
            if kind == "token" and (re.fullmatch(r"[0-9a-fA-F]+", v) or re.match(r"https?:|spotify:", v)): continue   # plain hex = a checksum/commit hash, not a secret
            if needs and not secretish(v): continue
            if kind == "password" and lg and not needs and not (secretish(v) or re.fullmatch(r"[a-z]{7,}", v.strip(".,"))) : continue     # "password: use the link" is prose, "password: hunter2" is not
            if kind == "password" and lg and not needs and v.lower().strip(".,") in STOP_VALUES: continue
            found.append(dict(rule=RULES.get((kind, lg, needs, conf, g), kind), start=a, end=b, kind=("one-time code" if kind == "code" and kind_override == "one-time code" else "card number" if kind == "account number" and re.search(r"(?i)card", words) else kind), conf=conf_override or conf, words=words.lower(), value=v))
    found.sort(key=lambda f: (f["start"], -(f["end"] - f["start"]))); out = []; last = -1
    for f in found:
        if f["start"] >= last: out.append(f); last = f["end"]
    return out

def _lock():
    os.makedirs(VAULT, mode=0o700, exist_ok=True); fd = os.open(f"{VAULT}/.lock", os.O_CREAT | os.O_RDWR, 0o600); fcntl.flock(fd, fcntl.LOCK_EX); return fd
def load_queue():
    try: return json.load(open(QUEUE))
    except Exception: return {}
def save_queue(q):
    fd = os.open(QUEUE + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f: json.dump(q, f, indent=0)
    os.replace(QUEUE + ".tmp", QUEUE)

def label_for(base, f):
    w = f["words"]; kind = f["kind"]
    phrase = {"password": "password", "login": "login", "API key": "API key", "private key": "private key", "SSN": "SSN", "card number": "card number", "token": "token"}.get(kind, w if kind in ("code", "account number") else kind)
    if kind == "password" and w not in ("password", "passwd", "pwd", "passcode"): phrase = w
    return f"{base} {phrase}".strip()

def scrub_text(text, base, source, apply_queue=True):
    """(clean_text, findings). Queues values (unless apply_queue is False)."""
    fs = find(text)
    if not fs: return text, []
    out, pos = [], 0; q = None; fd = None
    if apply_queue: fd = _lock(); q = load_queue()
    for f in fs:
        lab = label_for(base, f); f["label"] = lab
        f["id"] = hashlib.sha256(f"{f['kind']}|{f['value']}".encode()).hexdigest()[:12]
        ls = text.rfind("\n", 0, f["start"]) + 1; le = text.find("\n", f["end"]); le = len(text) if le < 0 else le
        f["line"] = text.count("\n", 0, f["start"]) + 1; ctx = (text[ls:f["start"]] + "▮▮▮" + text[f["end"]:le]).strip()
        f["context"] = ctx if len(ctx) <= 110 else ("…" + ctx[max(0, ctx.find("▮▮▮") - 50):ctx.find("▮▮▮") + 50] + "…")
        if f["kind"] == "one-time code": out.append(text[pos:f["start"]]); out.append("[one-time code removed]"); pos = f["end"]; EPHEMERAL[source] = EPHEMERAL.get(source, 0) + 1; f["ephemeral"] = True; continue
        if f["conf"] == "high": out.append(text[pos:f["start"]]); out.append(f"[in Keychain: {lab} · ref {f['id'][:6]}]"); pos = f["end"]     # low confidence: flag for triage, leave the text alone
        if apply_queue:
            qid = f["id"]; it = q.get(qid); ref = dict(source=source, line=f["line"], rule=f["rule"], conf=f["conf"], context=f["context"])
            if not it: q[qid] = dict(id=qid, kind=f["kind"], label=lab, value=f["value"], sources=[source], refs=[ref], found=datetime.date.today().isoformat(), status=("pending" if f["conf"] == "high" else "held"),
                                    reason=("" if f["conf"] == "high" else "guess: no label, looks like a key/token; the note was left unchanged. Decide if it is a real secret"))
            else:
                if source not in it["sources"]: it["sources"].append(source)
                if (source, f["line"]) not in {(r["source"], r["line"]) for r in it.get("refs", [])}: it.setdefault("refs", []).append(ref)
    out.append(text[pos:])
    if apply_queue: save_queue(q); os.close(fd)
    return "".join(out), fs

def title_of(text, path):
    m = re.match(r"^---\n([\s\S]*?)\n---", text) if path.endswith(".md") else None; t = re.search(r'(?m)^title:\s*"?(.*?)"?\s*$', m.group(1)) if m else None
    return re.sub(r'[",\n\\\[\]]', "", (t.group(1) if t and t.group(1) else os.path.splitext(os.path.basename(path))[0].replace("-", " ")))     # label safe inside CSV / JSON strings

def targets(paths, changed):
    roots = paths or [ROOT]; since = 0
    if changed:
        try: since = float(open(LAST).read()) - 120
        except Exception: since = 0
    for r in roots:
        if os.path.isfile(r): yield r; continue
        for d, ds, fs in os.walk(r):
            ds[:] = [x for x in ds if x not in SKIP_DIRS and not x.startswith(".")]
            for f in fs:
                p = os.path.join(d, f)
                rel = os.path.relpath(p, ROOT)
                if not (f.endswith(".md") or (rel.startswith("data" + os.sep) and f.endswith((".csv", ".tsv", ".jsonl", ".json")))) or rel in SKIP_FILES or os.path.islink(p): continue
                if since and os.path.getmtime(p) < since: continue
                yield p

def cmd_scrub(args):
    apply = "--apply" in args; changed = "--changed" in args; paths = [a for a in args if not a.startswith("--")]; started = time.time()
    n_files = n_found = n_held = 0; kinds = {}
    for p in targets(paths, changed):
        try: t = open(p, encoding="utf-8").read()
        except Exception: continue
        new, fs = scrub_text(t, title_of(t, p), os.path.relpath(p, ROOT), apply_queue=apply)
        if not fs: continue
        hi = [f for f in fs if f["conf"] == "high"]; lo = len(fs) - len(hi); n_held += lo
        if not hi: print(f"flagged for triage (text left alone) {os.path.relpath(p, ROOT)}: {lo} low-confidence"); continue
        n_files += 1; n_found += len(hi)
        for f in hi: kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
        print(f"{'FIXED ' if apply else 'would fix'} {os.path.relpath(p, ROOT)}: " + ", ".join(sorted({f['kind'] for f in hi})) + f" ({len(hi)})" + (f" + {lo} flagged" if lo else ""))
        if apply and new != t: tmp = p + ".vf-tmp"; open(tmp, "w", encoding="utf-8").write(new); os.replace(tmp, p)
    if apply and EPHEMERAL:
        fd = _lock(); ef = f"{VAULT}/ephemeral.json"
        try: e = json.load(open(ef))
        except Exception: e = {"total": 0}
        e["total"] += sum(EPHEMERAL.values()); e["last"] = datetime.date.today().isoformat(); json.dump(e, open(ef, "w")); os.close(fd); print(f"one-time codes removed (never queued): {sum(EPHEMERAL.values())}")
    if apply and not paths:
        os.makedirs(VAULT, mode=0o700, exist_ok=True); open(LAST, "w").write(str(started))
        if n_found or not os.path.exists(TRIAGE): write_triage()
    if n_found or n_held or not changed: print(f"vault filter: {n_found} value(s) in {n_files} file(s) {'removed' if apply else 'found (dry run)'}; by kind: {kinds or '-'}; {n_held} low-confidence flagged for triage")
    return 0

def write_triage():
    q = load_queue(); by = lambda st: sorted([i for i in q.values() if i["status"] == st], key=lambda i: (i["found"], i["label"]))
    def top(i): return (i.get("refs") or [{"source": (i.get("sources") or ["?"])[0]}])[0]["source"].split("/")[0:2]
    def summary(items):
        k = {}; f = {}
        for i in items: k[i["kind"]] = k.get(i["kind"], 0) + 1; f["/".join(top(i))] = f.get("/".join(top(i)), 0) + 1
        return "By kind: " + ", ".join(f"{a} {b}" for a, b in sorted(k.items(), key=lambda x: -x[1])) + ". By location: " + ", ".join(f"`{a}` {b}" for a, b in sorted(f.items(), key=lambda x: -x[1])[:6]) + "." if items else ""
    def sec(items, cap):
        out = []
        for i in items[:cap]:
            out.append(f"- **ref `{i['id'][:6]}`** · {i['kind']} · {'GUESS' if i['status'] == 'held' and not i.get('acked') else 'matched by rule'} · found {i['found']}" + (f" · {i['reason']}" if i.get("reason") else ""))
            for r in i.get("refs", [{"source": s, "line": "?", "rule": "", "context": ""} for s in i["sources"]])[:2]:
                out.append(f"  - `{r['source']}` line {r['line']}: {r['rule']}" + (f" · context: “{r['context']}”" if r.get("context") else ""))
        if len(items) > cap: out.append(f"- … and {len(items) - cap} more (all are in the private queue; `autograph vault status`)")
        return "\n".join(out) or "- none"
    try: eph = json.load(open(f"{VAULT}/ephemeral.json"))
    except Exception: eph = {"total": 0}
    head = ("---\ntitle: Vault triage\ntype: log\ntags:\n- vault\n- keychain\nsummary: Passwords, card and account numbers found in notes: what was redacted and queued for Apple Keychain, what was only guessed and held for triage, and what was saved. References only, never the values.\n"
            f"updated: {datetime.date.today().isoformat()}\n---\n")
    body = ("The universal vault filter replaces passwords, logins, card/account/ID numbers, PINs, access codes and keys with `[in Keychain: <label> · ref <id>]` and keeps the value only in a private queue outside the repo. "
            "The Mac job (`mac/vault_to_keychain.py`) checks Apple Keychain first and saves what is missing. **Each ref below says where the value was, which rule recognised it, and shows the surrounding text with the value masked (▮▮▮). No values appear in this note.** "
            f"One-time verification codes (SMS/email login codes) are removed from the text too but never queued, since they expire in minutes: {eph.get('total', 0)} so far.\n\n"
            f"## Guesses held for triage ({len(by('held'))})\nUnlabeled look-alikes: the note was NOT changed. Decide whether each is a real secret (then save it to Keychain yourself and drop it with `autograph vault`, or remove it from the note).\n{summary(by('held'))}\n{sec(by('held'), 30)}\n\n"
            f"## Redacted, waiting for the Keychain bridge ({len(by('pending'))})\n{summary(by('pending'))}\n{sec(by('pending'), 40)}\n\n"
            f"## Done ({len(by('saved'))} saved to Keychain, {len(by('exists'))} already there)\nValues for these are erased from the queue; the pointer stays in the note. Also set aside: {len(by('ephemeral'))} one-time codes found before the rule existed, {len(by('ignored'))} promo/order codes put back in the text.\n")
    os.makedirs(os.path.dirname(TRIAGE), exist_ok=True)
    open(TRIAGE + ".tmp", "w", encoding="utf-8").write(head + body); os.replace(TRIAGE + ".tmp", TRIAGE)

def cmd_reclassify(args):
    """re-sort queued 'code' items with the current line rules (uses only the stored masked context); --restore puts promo/order codes back into the text"""
    fd = _lock(); q = load_queue(); n_e = n_i = n_r = n_g = 0
    for i in q.values():
        if i["status"] != "pending" or i["kind"] != "code": continue
        ctx = " ".join(r.get("context", "") for r in (i.get("refs") or [])[:1])
        if DOOR_LINE.search(ctx): continue
        if OTP_LINE.search(ctx): i["status"] = "ephemeral"; i["value"] = None; n_e += 1
        elif PROMO_LINE.search(ctx): i["status"] = "ignored"; n_i += 1
        else:
            m = re.search(r"([^\n]{0,24})▮▮▮", ctx); before = m.group(1) if m else ""
            if not SPECIFIC_CODE.search(before): i["status"] = "held"; i["reason"] = "bare 'code' in a text, not clearly a vault item; already replaced by a pointer. Decide: restore it, or save it to Keychain"; n_g += 1
    if "--restore" in args:
        for i in q.values():
            if i["status"] != "ignored" or not i.get("value"): continue
            for src in i.get("sources", []):
                p = os.path.join(ROOT, src)
                if not os.path.isfile(p): continue
                t = open(p, encoding="utf-8").read(); pat = re.compile(r"\[in Keychain: [^\]\n]*? · ref " + i["id"][:6] + r"\]")
                if pat.search(t): open(p, "w", encoding="utf-8").write(pat.sub(lambda m: i["value"], t)); n_r += 1
            i["status"] = "ignored-restored"; i["value"] = None
    save_queue(q); os.close(fd); write_triage(); print(f"reclassified: {n_e} one-time codes set aside, {n_i} promo/order codes ignored, {n_g} bare 'code' mentions moved to held, {n_r} restored into text"); return 0

def main(argv):
    if not argv: print(__doc__); return 1
    c, a = argv[0], argv[1:]
    if c == "scrub": return cmd_scrub(a)
    if c == "export-pending":
        for i in sorted(load_queue().values(), key=lambda i: i["id"]):
            if i["status"] == "pending" and i.get("value"): print(json.dumps({k: i[k] for k in ("id", "kind", "label", "value", "sources", "found")}, ensure_ascii=False))
        return 0
    if c == "ack":
        ids = [x for x in a if not x.startswith("--") and re.fullmatch(r"[0-9a-f]{12}", x)]; st = a[a.index("--status") + 1] if "--status" in a else ""; why = a[a.index("--reason") + 1] if "--reason" in a else ""
        if st not in ("saved", "exists", "held") or not ids: print("usage: ack ID... --status saved|exists|held [--reason TEXT]"); return 2
        fd = _lock(); q = load_queue()
        for i in ids:
            if i in q:
                q[i]["status"] = st; q[i]["reason"] = why if st == "held" else ""; q[i]["acked"] = datetime.date.today().isoformat()
                if st in ("saved", "exists"): q[i]["value"] = None
        save_queue(q); os.close(fd); write_triage(); print(f"acked {len(ids)} as {st}"); return 0
    if c == "triage": write_triage(); print("triage note written"); return 0
    if c == "reclassify": return cmd_reclassify(a)
    if c == "status":
        q = load_queue(); cnt = {}
        for i in q.values(): cnt[i["status"]] = cnt.get(i["status"], 0) + 1
        print("queue:", cnt or "empty"); return 0
    print(__doc__); return 1
if __name__ == "__main__": sys.exit(main(sys.argv[1:]))
