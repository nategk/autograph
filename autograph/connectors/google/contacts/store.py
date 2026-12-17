"""Contacts store shared by the sync (sync.py) and the write path (write.py).
CANONICAL structured data: data/contacts/contacts.jsonl (one JSON record per contact, schema in data/contacts/schema.json, schema_version 1). It mirrors Google Contacts.
people/contacts/<name>--<id>.md notes are GENERATED views of those records; the `## Context` section under each is human/AI-owned markdown and is never overwritten.
Standard library only."""
from autograph.core import settings
import os, re, json, datetime, shutil
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = settings.ROOT
DATA = os.environ.get("AUTOGRAPH_CONTACTS_DATA", f"{ROOT}/data/contacts/contacts.jsonl"); OUT = os.environ.get("AUTOGRAPH_CONTACTS_OUT", f"{ROOT}/people/contacts")
STATE_DIR = os.environ.get("AUTOGRAPH_CONTACTS_STATE", os.path.join(settings.STATE, "contacts")); ARCH = os.environ.get("AUTOGRAPH_CONTACTS_ARCHIVE", f"{ROOT}/archive/contacts-deleted")
PEOPLE = os.environ.get("AUTOGRAPH_PEOPLE_DIR", f"{ROOT}/people"); TODAY = datetime.date.today().isoformat(); SCHEMA_VERSION = 1
FIELDS = "names,nicknames,emailAddresses,phoneNumbers,addresses,organizations,birthdays,events,relations,urls,biographies,userDefined,memberships,metadata"
START = "<!-- google-sync:start (generated from data/contacts/contacts.jsonl on every sync; do not edit inside this block; add your own notes under Context below) -->"
END = "<!-- google-sync:end -->"; CTX = "## Context (never overwritten by the sync)"
SCHEMA = {"schema_version": 1, "file": "contacts.jsonl", "one_record_per_line": True,
  "fields": {"v": "int, schema version of the record", "id": "string, Google resourceName (people/c123...)", "etag": "string, Google version tag, needed for updates", "name": "string, display name",
             "given": "string", "family": "string", "nicknames": "[string]", "org": "{name,title,department} strings", "emails": "[{value,type}]", "phones": "[{value,type}]", "addresses": "[{value,type}]",
             "birthday": "string YYYY-MM-DD or --MM-DD", "events": "[{type,date}]", "relations": "[{type,person}]", "urls": "[{value,type}]", "groups": "[string] contact labels",
             "note": "string, Google's notes field", "custom": "[{key,value}]", "updated": "string, Google update time"},
  "notes": "Source of truth is Google Contacts; this file mirrors it. Changes go to Google through write.py (validated), then this file is refreshed."}
LISTS = ("nicknames", "emails", "phones", "addresses", "events", "relations", "urls", "groups", "custom")

def slug(s):
    s = re.sub(r"[^a-z0-9]+", "-", (s or "").lower().replace("&", " and ")).strip("-"); return s[:50] or "contact"
def fdate(d):
    if not d: return ""
    y, m, dd = d.get("year"), d.get("month"), d.get("day")
    return (f"{y:04d}-" if y else "--") + (f"{m:02d}-{dd:02d}" if m and dd else "")
def _t(x): return (x.get("formattedType") or x.get("type") or "").lower()

def normalize(p, gmap=None):
    """Google People API person -> canonical record (schema v1)"""
    gmap = gmap or {}; nm = (p.get("names") or [{}])[0]; org = (p.get("organizations") or [{}])[0]
    name = nm.get("displayName") or org.get("name") or (p.get("emailAddresses") or [{}])[0].get("value", "") or "(no name)"
    groups = sorted({gmap.get(m.get("contactGroupMembership", {}).get("contactGroupResourceName", ""), "") for m in p.get("memberships", [])} - {"", "myContacts", "My Contacts", "starred", "Starred"})
    bd = next((fdate(b["date"]) for b in p.get("birthdays", []) if b.get("date")), "")
    srcs = p.get("metadata", {}).get("sources", [{}]); upd = (srcs[0] if srcs else {}).get("updateTime", "")
    return {"v": SCHEMA_VERSION, "id": p.get("resourceName", ""), "etag": p.get("etag", ""), "name": name, "given": nm.get("givenName", ""), "family": nm.get("familyName", ""),
            "nicknames": [x["value"] for x in p.get("nicknames", []) if x.get("value")], "org": {"name": org.get("name", ""), "title": org.get("title", ""), "department": org.get("department", "")},
            "emails": [{"value": e.get("value", ""), "type": _t(e)} for e in p.get("emailAddresses", [])], "phones": [{"value": e.get("value", ""), "type": _t(e)} for e in p.get("phoneNumbers", [])],
            "addresses": [{"value": (a.get("formattedValue") or "").replace("\n", ", "), "type": _t(a)} for a in p.get("addresses", [])], "birthday": bd,
            "events": [{"type": _t(e) or "event", "date": fdate(e["date"])} for e in p.get("events", []) if e.get("date")], "relations": [{"type": _t(r) or "related", "person": r.get("person", "")} for r in p.get("relations", [])],
            "urls": [{"value": u.get("value", ""), "type": _t(u)} for u in p.get("urls", [])], "groups": groups, "note": "\n".join(b.get("value", "") for b in p.get("biographies", []) if b.get("value")),
            "custom": [{"key": u.get("key", ""), "value": u.get("value", "")} for u in p.get("userDefined", [])], "updated": upd}

def validate_record(r):
    errs = []
    for k in ("id", "name", "etag", "given", "family", "birthday", "note", "updated"):
        if not isinstance(r.get(k, ""), str): errs.append(f"{k} must be a string")
    for k in LISTS:
        if not isinstance(r.get(k, []), list): errs.append(f"{k} must be a list")
    if not r.get("id"): errs.append("id missing")
    return errs

def load():
    recs = {}
    if os.path.exists(DATA):
        for n, line in enumerate(open(DATA, encoding="utf-8"), 1):
            if not line.strip(): continue
            r = json.loads(line)
            if validate_record(r): raise ValueError(f"{DATA} line {n}: {validate_record(r)}")
            recs[r["id"]] = r
    return recs
def save(recs):
    for r in recs.values():
        e = validate_record(r)
        if e: raise ValueError(f"refusing to save invalid record {r.get('id')}: {e}")
    os.makedirs(os.path.dirname(DATA), exist_ok=True)
    tmp = DATA + ".tmp"; open(tmp, "w", encoding="utf-8").write("".join(json.dumps(recs[i], ensure_ascii=False, sort_keys=True) + "\n" for i in sorted(recs)))
    os.replace(tmp, DATA)
    sp = os.path.join(os.path.dirname(DATA), "schema.json")
    if not os.path.exists(sp): json.dump(SCHEMA, open(sp, "w"), indent=1)

def block(r):
    L = []; o = r.get("org") or {}
    if o.get("name") or o.get("title"): L.append("- Work: " + ", ".join(x for x in (o.get("title"), o.get("department"), o.get("name")) if x))
    for e in r["emails"]: L.append(f"- Email: {e['value']}" + (f" ({e['type']})" if e["type"] else ""))
    for t in r["phones"]: L.append(f"- Phone: {t['value']}" + (f" ({t['type']})" if t["type"] else ""))
    for a in r["addresses"]: L.append(f"- Address: {a['value']}" + (f" ({a['type']})" if a["type"] else ""))
    if r["birthday"]: L.append(f"- Birthday: {r['birthday']}")
    for e in r["events"]: L.append(f"- {e['type'].capitalize()}: {e['date']}")
    for x in r["relations"]: L.append(f"- {x['type'].capitalize()}: {x['person']}")
    for u in r["urls"]: L.append(f"- Link: {u['value']}" + (f" ({u['type']})" if u["type"] else ""))
    if r["nicknames"]: L.append("- Nickname: " + ", ".join(r["nicknames"]))
    if r["groups"]: L.append("- Groups: " + ", ".join(r["groups"]))
    if r["note"].strip(): L.append("- Google note: " + r["note"].strip().replace("\n", " ↵ "))
    for u in r["custom"]:
        if (u["key"] or u["value"]): L.append(f"- Custom: {u['key']}: {u['value']}")
    out = "\n".join(L) or "- (no details saved in Google Contacts)"
    if os.path.exists(f"{PEOPLE}/{slug(r['name'])}.md"): out += f"\n- See also: [[{slug(r['name'])}]]"
    return out

def note_name(r, state):
    if r["id"] in state["files"]: return state["files"][r["id"]]
    short = re.sub(r"[^a-z0-9]", "", r["id"].split("/")[-1].lower())[-8:] or "x"; return f"{slug(r['name'])}--{short}.md"

def write_note(r, fname, dry=False):
    """create or update the generated block + frontmatter title/summary; the Context section below is never touched. Returns True if the file changed."""
    full = f"{OUT}/{fname}"; os.makedirs(OUT, exist_ok=True); o = r.get("org") or {}
    sub = ", ".join(x for x in (o.get("title"), o.get("name")) if x)
    summary = f"Contact: {r['name']}" + (f", {sub}" if sub else "") + (f" ({', '.join(r['groups'])})" if r["groups"] else "") + "; from Google Contacts."
    synced = f"{START}\n{block(r)}\n{END}"; title = r["name"].replace('"', "'")
    if os.path.exists(full):
        cur = open(full, encoding="utf-8").read(); m = re.match(r"^---\n([\s\S]*?)\n---\n", cur); fm = m.group(1) if m else ""; rest = cur[m.end():] if m else cur
        if START in rest and END in rest: pre, after = rest.split(START, 1); _, post = after.split(END, 1); new_rest = pre + synced + post
        elif re.search(r"<!-- google-sync:start[^>]*-->", rest) and END in rest:
            pre, after = re.split(r"<!-- google-sync:start[^>]*-->", rest, 1); _, post = after.split(END, 1); new_rest = pre + synced + post     # older marker wording
        else: new_rest = synced + "\n\n" + CTX + "\n(add context here)\n"
        fm = re.sub(r'(?m)^title:.*$', f'title: "{title}"', fm); fm = re.sub(r'(?m)^summary:.*$', f'summary: "{summary}"', fm)
        new = f"---\n{fm}\n---\n{new_rest}"
        if new == cur: return False
    else:
        new = (f'---\ntitle: "{title}"\ntype: person\ntags:\n- contact\n- google-contacts\nsummary: "{summary}"\nsource: "Google Contacts mirror (data/contacts/contacts.jsonl, id {r["id"]})"\ngoogle_id: {r["id"].split("/")[-1]}\n'
               f"schema_version: {SCHEMA_VERSION}\nupdated: {TODAY}\n---\n{synced}\n\n{CTX}\n(add context here)\n")
    if not dry: tmp = full + ".tmp"; open(tmp, "w", encoding="utf-8").write(new); os.replace(tmp, full)
    return True

def archive_note(fname, dry=False):
    if fname and os.path.exists(f"{OUT}/{fname}") and not dry:
        os.makedirs(f"{ARCH}/{TODAY}", exist_ok=True); shutil.move(f"{OUT}/{fname}", f"{ARCH}/{TODAY}/{fname}"); return True
    return False

def load_state():
    p = f"{STATE_DIR}/state.json"
    try: return json.load(open(p))
    except Exception: return {"sync_token": None, "files": {}}
def save_state(st):
    os.makedirs(STATE_DIR, exist_ok=True); p = f"{STATE_DIR}/state.json"; json.dump(st, open(p + ".tmp", "w")); os.replace(p + ".tmp", p)
