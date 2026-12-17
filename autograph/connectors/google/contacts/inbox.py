#!/usr/bin/env python3
"""Fallback for apps that can only write notes: drop a request note in inbox/contacts/ and the Pi (every 5 minutes) validates it with the SAME rules as the tools.
Format (strict; one key per line in the frontmatter, no other fields):
---
action: add                  # or update
contact: people/c123 | exact name | exact email     (update only)
name: Jane Doe
email: jane@example.com; jane2@example.com (work)
phone: +1 415 555 0100 (mobile)
address: 1 Main St, San Francisco CA          (several: separate with ;)
org: Acme    title: Designer    birthday: 1985-03-14 (or --03-14)    url: https://...    note: Met at SXSW
confirm_duplicate: yes       # only after a possible_duplicate answer
---
Result: done requests move to archive/contact-requests/<date>/; a rejected one stays, with `status: rejected` and `reason:` added; every outcome is appended to inbox/contacts/_results.md."""
from autograph.core import settings
import os, sys, re, shutil, datetime
HERE = os.path.dirname(os.path.abspath(__file__))
from autograph.connectors.google import auth as G
from . import write as W, store as S
INBOX = os.environ.get("AUTOGRAPH_CONTACTS_INBOX", f"{S.ROOT}/inbox/contacts"); REQARCH = f"{S.ROOT}/archive/contact-requests"; TODAY = datetime.date.today().isoformat()
KEYS = {"action", "contact", "name", "given", "family", "nickname", "email", "phone", "address", "org", "title", "department", "birthday", "url", "note", "confirm_duplicate"}
LISTS = {"nickname": ("nicknames", r"[;,]"), "email": ("emails", r"[;,]"), "phone": ("phones", r";"), "address": ("addresses", r";"), "url": ("urls", r"[;,\s]+")}
def parse(text):
    m = re.match(r"^---\n([\s\S]*?)\n---", text)
    if not m: return None, ["no frontmatter: start the file with --- and end the request block with ---"]
    kv, errs = {}, []
    for line in m.group(1).split("\n"):
        if not line.strip() or line.startswith("#"): continue
        k, sep, v = line.partition(":")
        if not sep: errs.append(f"line not in 'key: value' form: {line[:40]}"); continue
        k = k.strip().lower(); v = re.sub(r"\s+#.*$", "", v.strip()) if k != "note" else v.strip()
        if k in ("status", "reason"): continue
        if k not in KEYS: errs.append(f"unknown key '{k}' (allowed: {sorted(KEYS)})"); continue
        kv[k] = v
    return kv, errs
def to_request(kv):
    req = {}
    for k, v in kv.items():
        if k in ("action", "contact", "confirm_duplicate"): continue
        if k in LISTS:
            name, sep = LISTS[k]; items = []
            for part in re.split(sep, v):
                part = part.strip()
                if not part: continue
                m = re.match(r"^(.*?)\s*\((\w+)\)$", part); items.append({"value": m.group(1).strip(), "type": m.group(2).lower()} if m else part)
            req[name] = items
        else: req[k] = v
    if kv.get("confirm_duplicate", "").lower() in ("yes", "true", "1"): req["confirm_duplicate"] = True
    return req
def main():
    try: G.require("contacts")
    except G.NotReady as e: print("contacts inbox: waiting -", e); return 0
    if not os.path.isdir(INBOX): return 0
    n = 0
    for f in sorted(os.listdir(INBOX)):
        p = f"{INBOX}/{f}"
        if not f.endswith(".md") or f.startswith("_") or f.lower().startswith("readme"): continue
        text = open(p, encoding="utf-8").read(); kv, errs = parse(text)
        if kv is not None and re.search(r"(?m)^status:", text.split("\n---", 1)[0]): continue            # already answered (rejected earlier): wait for it to be fixed or removed
        if kv is None or errs or kv.get("action") not in ("add", "update"):
            result = {"ok": False, "status": "rejected", "errors": errs or ["action must be 'add' or 'update'"]}
        else:
            req = to_request(kv)
            try: result = W.add(req) if kv["action"] == "add" else W.update(kv.get("contact", ""), req)
            except G.NotReady as e: print("contacts inbox: waiting -", e); return 0
            except Exception as e: result = {"ok": False, "status": "error", "errors": [f"{type(e).__name__}: {str(e)[:160]}"]}
        n += 1; line = f"- {TODAY} `{f}`: {result['status']}" + (f" ({result.get('id')})" if result.get("id") else "") + ("" if result["ok"] else " - " + "; ".join(result.get("errors") or [result.get("message", "")]))
        with open(f"{INBOX}/_results.md", "a", encoding="utf-8") as r:
            if r.tell() == 0: r.write("---\ntitle: Contact request results\ntype: log\nsummary: Outcome of each contact request dropped in inbox/contacts/.\n---\n")
            r.write(line + "\n")
        if result["ok"] or result["status"] in ("exists", "no_change"):
            os.makedirs(f"{REQARCH}/{TODAY}", exist_ok=True); shutil.move(p, f"{REQARCH}/{TODAY}/{f}")
        else:
            why = "; ".join(result.get("errors") or [result.get("message", "")]).replace("\n", " ")
            open(p, "w", encoding="utf-8").write(text.replace("\n---", f"\nstatus: {result['status']}\nreason: {why}\n---", 1))      # visible to whoever wrote the request
    print(f"contacts inbox: {n} request(s) handled"); return 0
if __name__ == "__main__": sys.exit(main())
