"""Validated write path to Google Contacts (two-way). Used by the contact_add / contact_update tools and by the inbox fallback.
Rules: every request is validated strictly and rejected with reasons (nothing is guessed); duplicates are detected before creating; updates only ADD list entries
(emails, phones, addresses, urls, nicknames) and set simple fields, they never remove anything; there is NO delete. Anything that looks like a password, card or account
number is refused (it belongs in Apple Keychain, not in a contact). After each write the Google record is re-read into data/contacts/contacts.jsonl and the note regenerated.
Needs the Google sign-in with the contacts scope (read + write)."""
from autograph.core import settings
import os, sys, re, json, time, datetime, urllib.error
HERE = os.path.dirname(os.path.abspath(__file__))
from autograph.connectors.google import auth as G
from autograph.core import vault as VF
from . import store as S
BASE = "https://people.googleapis.com/v1"; WRITE_SCOPE = "https://www.googleapis.com/auth/contacts"
EMAIL = re.compile(r"^[^@\s<>,;()\"]+@[^@\s<>,;()\"]+\.[A-Za-z]{2,}$"); TYPES = {"home", "work", "mobile", "other", "main", "school", "homefax", "workfax", "pager", "iphone"}
ALLOWED = {"name", "given", "family", "nicknames", "emails", "phones", "org", "title", "department", "addresses", "birthday", "urls", "note"}
LIST_FIELDS = {"emails": "emailAddresses", "phones": "phoneNumbers", "addresses": "addresses", "urls": "urls", "nicknames": "nicknames"}
CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

class WriteError(Exception): pass
def need_write():
    if WRITE_SCOPE not in G.granted(): raise G.NotReady("Google contacts WRITE access has not been granted (the sign-in must include the contacts permission)")

def _s(v, field, errs, maxlen=200):
    if not isinstance(v, str): errs.append(f"{field} must be text"); return ""
    v = v.strip()
    if CTRL.search(v): errs.append(f"{field} contains control characters"); return ""
    if len(v) > maxlen: errs.append(f"{field} is longer than {maxlen} characters"); return ""
    return v
def _items(v, field, errs, check):
    out = []
    for x in ([v] if isinstance(v, (str, dict)) else v if isinstance(v, list) else None) or ([] if v in (None, "", []) else [None]):
        if x is None: errs.append(f"{field} must be text, an object {{value,type}}, or a list of those"); continue
        val, typ = (x, "") if isinstance(x, str) else (x.get("value", ""), x.get("type", "")) if isinstance(x, dict) else (None, "")
        val = _s(val if val is not None else "", field, errs, 300)
        if not val: errs.append(f"{field}: empty value"); continue
        typ = _s(typ or "", field + " type", errs, 20).lower()
        if typ and typ not in TYPES: errs.append(f"{field}: type '{typ}' not one of {sorted(TYPES)}"); continue
        r = check(val)
        if r is None: errs.append(f"{field}: '{val}' is not a valid {field.rstrip('s')}"); continue
        out.append({"value": r, "type": typ})
    return out
def _email(v): return v.lower() if EMAIL.match(v) else None
def _phone(v):
    d = re.sub(r"\D", "", v)
    return v if re.fullmatch(r"\+?[\d\s().-]+", v) and 7 <= len(d) <= 15 else None
def _birthday(v):
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})|--(\d{2})-(\d{2})", v)
    if not m: return None
    y, mo, d = (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m.group(1) else (None, int(m.group(4)), int(m.group(5)))
    try: datetime.date(y or 2000, mo, d)
    except ValueError: return None
    return {"year": y, "month": mo, "day": d} if y else {"month": mo, "day": d}

def validate(req, mode):
    """-> (clean dict, [error strings]). Unknown fields are errors, never ignored."""
    errs = []
    if not isinstance(req, dict): return {}, ["request must be an object"]
    unknown = sorted(set(req) - ALLOWED - ({"confirm_duplicate"} if mode == "add" else set())); errs += [f"unknown field '{u}' (allowed: {sorted(ALLOWED)})" for u in unknown]
    c = {}
    for k in ("name", "given", "family", "org", "title", "department"):
        if req.get(k) not in (None, ""): c[k] = _s(req[k], k, errs)
    if req.get("note") not in (None, ""): c["note"] = _s(req["note"], "note", errs, 2000)
    for k, chk in (("emails", _email), ("phones", _phone), ("addresses", lambda v: v), ("urls", lambda v: v if re.match(r"^https?://\S+$", v) else None)):
        if req.get(k) not in (None, "", []): c[k] = _items(req[k], k, errs, chk)
    if req.get("nicknames") not in (None, "", []): c["nicknames"] = [x["value"] for x in _items(req["nicknames"], "nicknames", errs, lambda v: v)]
    if req.get("birthday") not in (None, ""):
        b = _birthday(_s(req["birthday"], "birthday", errs, 12));
        if b is None: errs.append("birthday must be YYYY-MM-DD or --MM-DD")
        else: c["birthday"] = b
    if mode == "add" and not (c.get("name") or c.get("given") or c.get("family") or c.get("org") or c.get("emails")): errs.append("a new contact needs at least a name (or company, or an email)")
    if mode == "update" and not c: errs.append("nothing to change")
    texts = [str(v) for k, v in c.items() if isinstance(v, str)] + [x["value"] for k in ("emails", "phones", "addresses", "urls") for x in c.get(k, [])] + c.get("nicknames", [])
    hits = {f["kind"] for t in texts for f in VF.find(t) if f["conf"] == "high"}
    if hits: errs.append(f"contains something that looks like a {', '.join(sorted(hits))}: these belong in Apple Keychain, not in a contact. Remove it and try again")
    return c, errs

def norm_name(s): return re.sub(r"\s+", " ", (s or "").strip().casefold())
def digits(p): return re.sub(r"\D", "", p)[-10:]
def find_matches(c, recs):
    strong, weak = [], []
    emails = {e["value"].lower() for e in c.get("emails", [])}; phones = {digits(p["value"]) for p in c.get("phones", [])}; nm = norm_name(c.get("name") or f"{c.get('given', '')} {c.get('family', '')}")
    for r in recs.values():
        if emails & {e["value"].lower() for e in r["emails"]}: strong.append((r, "same email"))
        elif phones & {digits(p["value"]) for p in r["phones"]}: strong.append((r, "same phone number"))
        elif nm and norm_name(r["name"]) == nm: weak.append((r, "same name"))
    return strong, weak
def brief(r): return {"id": r["id"], "name": r["name"], "emails": [e["value"] for e in r["emails"]][:3], "phones": [p["value"] for p in r["phones"]][:3], "org": (r.get("org") or {}).get("name", "")}

def _body(c):
    p = {}
    given, family = c.get("given", ""), c.get("family", "")
    if c.get("name") and not (given or family):
        parts = c["name"].split(); given, family = (" ".join(parts[:-1]), parts[-1]) if len(parts) > 1 else (c["name"], "")
    if given or family: p["names"] = [{"givenName": given, "familyName": family}]
    if c.get("nicknames"): p["nicknames"] = [{"value": n} for n in c["nicknames"]]
    if c.get("emails"): p["emailAddresses"] = [{"value": e["value"], **({"type": e["type"]} if e["type"] else {})} for e in c["emails"]]
    if c.get("phones"): p["phoneNumbers"] = [{"value": e["value"], **({"type": e["type"]} if e["type"] else {})} for e in c["phones"]]
    if c.get("addresses"): p["addresses"] = [{"streetAddress": e["value"], **({"type": e["type"]} if e["type"] else {})} for e in c["addresses"]]
    if c.get("urls"): p["urls"] = [{"value": e["value"], **({"type": e["type"]} if e["type"] else {})} for e in c["urls"]]
    if c.get("org") or c.get("title") or c.get("department"): p["organizations"] = [{"name": c.get("org", ""), "title": c.get("title", ""), "department": c.get("department", "")}]
    if c.get("birthday"): p["birthdays"] = [{"date": c["birthday"]}]
    if c.get("note"): p["biographies"] = [{"value": c["note"], "contentType": "TEXT_PLAIN"}]
    return p

def _log(action, req, result):
    os.makedirs(S.STATE_DIR, exist_ok=True)
    with open(f"{S.STATE_DIR}/writes.jsonl", "a") as f: f.write(json.dumps({"ts": datetime.datetime.now().isoformat(timespec="seconds"), "action": action, "request": {k: ("[note]" if k == "note" else v) for k, v in req.items()}, "result": result}, ensure_ascii=False) + "\n")
def _gmap():
    try: return {g["resourceName"]: g.get("formattedName") or g.get("name", "") for g in G.pages(f"{BASE}/contactGroups", {"pageSize": 200}, "contactGroups")}
    except urllib.error.HTTPError: return {}
def _store(person):
    recs = S.load(); state = S.load_state(); r = S.normalize(person, _gmap()); recs[r["id"]] = r; fn = S.note_name(r, state); state["files"][r["id"]] = fn
    S.write_note(r, fn); S.save(recs); S.save_state(state); return r, fn

def add(req):
    need_write(); confirm = bool(req.get("confirm_duplicate")); c, errs = validate(req, "add")
    if errs: res = {"ok": False, "status": "rejected", "errors": errs}; _log("add", req, res); return res
    strong, weak = find_matches(c, S.load())
    if strong: res = {"ok": False, "status": "exists", "message": "A contact with the same email/phone already exists; use contact_update to add details to it.", "matches": [dict(brief(r), why=w) for r, w in strong]}; _log("add", req, res); return res
    if weak and not confirm: res = {"ok": False, "status": "possible_duplicate", "message": "A contact with this name exists. If it is a different person, call again with confirm_duplicate=true; otherwise use contact_update.", "matches": [dict(brief(r), why=w) for r, w in weak]}; _log("add", req, res); return res
    person = G.request("POST", f"{BASE}/people:createContact", _body(c), {"personFields": S.FIELDS})
    if not person.get("resourceName"): raise WriteError("Google did not return the new contact")
    r, fn = _store(person); res = {"ok": True, "status": "created", "id": r["id"], "name": r["name"], "note": f"people/contacts/{fn}"}; _log("add", req, res); return res

def update(ref, changes):
    need_write(); recs = S.load(); c, errs = validate(changes, "update")
    if errs: res = {"ok": False, "status": "rejected", "errors": errs}; _log("update", dict(changes, ref=ref), res); return res
    if isinstance(ref, str) and ref.startswith("people/"): target = recs.get(ref)
    else:
        key = str(ref).strip().lower(); cand = [r for r in recs.values() if key == r["name"].lower() or key in {e["value"].lower() for e in r["emails"]}]
        if len(cand) > 1: res = {"ok": False, "status": "ambiguous", "message": "More than one contact matches; pass the id.", "matches": [brief(r) for r in cand]}; _log("update", dict(changes, ref=ref), res); return res
        target = cand[0] if cand else None
    if not target: res = {"ok": False, "status": "not_found", "message": "No such contact in the mirror; search first, or add it."}; _log("update", dict(changes, ref=ref), res); return res
    person = G.get(f"{BASE}/{target['id']}", {"personFields": S.FIELDS}); body = {"etag": person.get("etag", target["etag"])}; fields = []
    add_body = _body(c)
    for key, gf in (("emails", "emailAddresses"), ("phones", "phoneNumbers"), ("addresses", "addresses"), ("urls", "urls"), ("nicknames", "nicknames")):
        if gf in add_body:
            have = person.get(gf, []); sig = lambda x: re.sub(r"\W", "", (x.get("value") or x.get("streetAddress") or x.get("formattedValue") or "").lower()) if gf != "phoneNumbers" else digits(x.get("value", ""))
            new = [x for x in add_body[gf] if sig(x) not in {sig(h) for h in have}]
            if new: body[gf] = have + new; fields.append(gf)
    if "names" in add_body: body["names"] = [dict((person.get("names") or [{}])[0], **add_body["names"][0])]; fields.append("names")
    if "organizations" in add_body: o = dict((person.get("organizations") or [{}])[0]); o.update({k: v for k, v in add_body["organizations"][0].items() if v}); body["organizations"] = [o]; fields.append("organizations")
    if "birthdays" in add_body: body["birthdays"] = add_body["birthdays"]; fields.append("birthdays")
    if "biographies" in add_body:       # notes are appended, never overwritten
        old = (person.get("biographies") or [{}])[0].get("value", ""); stamp = datetime.date.today().isoformat()
        body["biographies"] = [{"value": (old + "\n" if old else "") + f"[{stamp}] " + add_body["biographies"][0]["value"], "contentType": "TEXT_PLAIN"}]; fields.append("biographies")
    if not fields: res = {"ok": True, "status": "no_change", "id": target["id"], "message": "Everything requested is already on the contact."}; _log("update", dict(changes, ref=ref), res); return res
    out = G.request("PATCH", f"{BASE}/{target['id']}:updateContact", body, {"updatePersonFields": ",".join(fields), "personFields": S.FIELDS})
    r, fn = _store(out if out.get("resourceName") else dict(person, **body)); res = {"ok": True, "status": "updated", "id": r["id"], "name": r["name"], "changed": fields, "note": f"people/contacts/{fn}"}; _log("update", dict(changes, ref=ref), res); return res

def search(query, limit=10):
    q = (query or "").strip().lower(); out = []
    if not q: return []
    for r in S.load().values():
        hay = " ".join([r["name"], r.get("org", {}).get("name", ""), " ".join(e["value"] for e in r["emails"]), " ".join(digits(p["value"]) for p in r["phones"]), " ".join(r["nicknames"])]).lower()
        if q in hay or digits(q) and len(digits(q)) >= 4 and digits(q) in hay: out.append(brief(r))
        if len(out) >= max(1, min(int(limit), 25)): break
    return out
