"""Live read + validated write path to ONE Google Calendar (two-way). Used by the calendar_* tools (tools.py).
Which calendar: AUTOGRAPH_GCAL_ID (the calendar's id, usually the account's email address; default "primary"). Every call
goes to that calendar only: there is no calendar argument, so no other calendar can be read or changed through these tools.
Rules: requests are validated strictly and rejected with reasons (nothing is guessed); an add that matches an existing event
(same title, same start) is refused unless confirm_duplicate; updates change only the fields given and attendees are only
ADDED, never removed; there is NO delete. Anything that looks like a password, card or account number is refused, and the
same vault filter masks such values in what is read back. Invitations are emailed only when notify=true.
Read needs the calendar.readonly or calendar.events grant, write needs calendar.events (see auth.py). Standard library only."""
from autograph.core import settings
import os, re, json, datetime, zoneinfo, urllib.parse, urllib.error, contextlib, io
from autograph.connectors.google import auth as G
from autograph.core import vault as VF
API = "https://www.googleapis.com/calendar/v3"; TZ = zoneinfo.ZoneInfo(settings.TZ)
STATE_DIR = os.environ.get("AUTOGRAPH_CAL_STATE", os.path.join(settings.STATE, "calendar"))
ALLOWED = {"title", "start", "end", "location", "description", "attendees", "recurrence", "notify"}
EMAIL = re.compile(r"^[^@\s<>,;()\"]+@[^@\s<>,;()\"]+\.[A-Za-z]{2,}$"); CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
RRULE = re.compile(r"^(RRULE|EXRULE|RDATE|EXDATE)[:;][A-Z0-9=;:,+/TZ.-]+$")

class WriteError(Exception): pass
def cal_id(): return (os.environ.get("AUTOGRAPH_GCAL_ID") or "primary").strip()
def _base(): return f"{API}/calendars/{urllib.parse.quote(cal_id(), safe='')}/events"
def need_read(): G.require("calendar")
def need_write():
    if G.SCOPE["calendar-write"] not in G.granted(): raise G.NotReady("Google Calendar WRITE access has not been granted (the sign-in must include the calendar.events permission)")

# ---------- times ----------
def parse_when(v, field, errs):
    """'YYYY-MM-DD' -> date (all day); 'YYYY-MM-DD HH:MM' / ISO datetime (offset optional, else AUTOGRAPH_TZ) -> aware datetime"""
    if not isinstance(v, str) or not v.strip(): errs.append(f"{field} must be YYYY-MM-DD or YYYY-MM-DD HH:MM"); return None
    v = v.strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v): return datetime.date.fromisoformat(v)
        d = datetime.datetime.fromisoformat(v.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=TZ)
    except ValueError: errs.append(f"{field} '{v}' is not a date (YYYY-MM-DD) or time (YYYY-MM-DD HH:MM)"); return None
def to_api(d):
    if isinstance(d, datetime.datetime): return {"dateTime": d.isoformat(), "timeZone": settings.TZ}
    return {"date": d.isoformat()}
def from_api(x):
    if not x: return None, False
    if "dateTime" in x: return datetime.datetime.fromisoformat(x["dateTime"].replace("Z", "+00:00")).astimezone(TZ), False
    return datetime.date.fromisoformat(x["date"]), True
def _range(start, end):
    errs = []; s = parse_when(start, "start", errs) if start else None; e = parse_when(end, "end", errs) if end else None
    if errs: raise ValueError("; ".join(errs))
    now = datetime.datetime.now(TZ); s = s or now.replace(hour=0, minute=0, second=0, microsecond=0)
    if not isinstance(s, datetime.datetime): s = datetime.datetime.combine(s, datetime.time(), TZ)
    if e is None: e = s + datetime.timedelta(days=14)
    elif not isinstance(e, datetime.datetime): e = datetime.datetime.combine(e + datetime.timedelta(days=1), datetime.time(), TZ)   # a date 'end' includes that whole day
    if e <= s: raise ValueError("end must be after start")
    return s, e

# ---------- reading ----------
def _mask(text):
    """the universal vault filter: high-confidence passwords, card/account numbers and codes never leave as values"""
    if not text: return text
    for f in reversed([f for f in VF.find(text) if f["conf"] == "high"]): text = text[:f["start"]] + f"[REDACTED {f['kind']}]" + text[f["end"]:]
    return text
def brief(ev, full=False):
    s, allday = from_api(ev.get("start")); e, _ = from_api(ev.get("end"))
    if allday and e: e = e - datetime.timedelta(days=1)          # Google's all-day end is exclusive; show the last day
    out = {"id": ev.get("id"), "title": _mask((ev.get("summary") or "(no title)").strip()), "start": s.isoformat() if s else None, "end": e.isoformat() if e else None, "all_day": allday}
    if ev.get("location"): out["location"] = _mask(ev["location"])
    if ev.get("recurringEventId"): out["series_id"] = ev["recurringEventId"]
    if ev.get("recurrence"): out["recurrence"] = ev["recurrence"]
    if ev.get("status") and ev["status"] != "confirmed": out["status"] = ev["status"]
    if ev.get("attendees"): out["attendees"] = [{"email": a.get("email", ""), "response": a.get("responseStatus", "")} | ({"name": a["displayName"]} if a.get("displayName") else {}) for a in ev["attendees"]][: 50 if full else 10]
    desc = _mask(ev.get("description") or "")
    if desc: out["description"] = desc if full else (desc[:300] + ("…" if len(desc) > 300 else ""))
    if full:
        for k in ("htmlLink", "hangoutLink", "created", "updated"):
            if ev.get(k): out[k] = ev[k]
        if (ev.get("organizer") or {}).get("email"): out["organizer"] = ev["organizer"]["email"]
    return out
def events(start=None, end=None, query=None, limit=50):
    need_read(); s, e = _range(start, end); limit = max(1, min(int(limit or 50), 250))
    p = {"timeMin": s.isoformat(), "timeMax": e.isoformat(), "singleEvents": "true", "orderBy": "startTime", "maxResults": 250, "timeZone": settings.TZ}
    if query: p["q"] = str(query)[:200]
    out = []
    for ev in G.pages(_base(), p, "items"):
        if ev.get("status") == "cancelled": continue
        out.append(brief(ev))
        if len(out) >= limit: break
    return {"calendar": cal_id(), "from": s.isoformat(), "to": e.isoformat(), "count": len(out), "events": out, "truncated": len(out) >= limit}
def _fetch(eid):
    if not isinstance(eid, str) or not re.fullmatch(r"[A-Za-z0-9_@.-]{1,1024}", eid or ""): raise ValueError("event id must be the id from calendar_events")
    try: return G.get(f"{_base()}/{urllib.parse.quote(eid, safe='')}")
    except urllib.error.HTTPError as e:
        if e.code in (404, 410): return None
        raise
def event(eid):
    need_read(); ev = _fetch(eid)
    if not ev or ev.get("status") == "cancelled": return {"ok": False, "status": "not_found", "message": "No such event on this calendar."}
    return dict(brief(ev, full=True), calendar=cal_id())

# ---------- writing ----------
def _s(v, field, errs, maxlen):
    if not isinstance(v, str): errs.append(f"{field} must be text"); return ""
    v = v.strip()
    if CTRL.search(v.replace("\n", "").replace("\t", "") if field == "description" else v): errs.append(f"{field} contains control characters"); return ""
    if len(v) > maxlen: errs.append(f"{field} is longer than {maxlen} characters"); return ""
    return v
def validate(req, mode):
    """-> (clean dict, [error strings]). Unknown fields are errors, never ignored."""
    errs = []
    if not isinstance(req, dict): return {}, ["request must be an object"]
    allowed = ALLOWED | ({"confirm_duplicate"} if mode == "add" else set())
    errs += [f"unknown field '{u}' (allowed: {sorted(allowed)})" for u in sorted(set(req) - allowed)]
    c = {}
    if req.get("title") not in (None, ""): c["title"] = _s(req["title"], "title", errs, 300)
    if req.get("location") not in (None, ""): c["location"] = _s(req["location"], "location", errs, 500)
    if req.get("description") not in (None, ""): c["description"] = _s(req["description"], "description", errs, 8000)
    for k in ("start", "end"):
        if req.get(k) not in (None, ""): c[k] = parse_when(req[k], k, errs)
    if req.get("attendees") not in (None, "", []):
        a = req["attendees"]; a = [a] if isinstance(a, str) else a
        if not isinstance(a, list) or not all(isinstance(x, str) for x in a): errs.append("attendees must be a list of email addresses")
        else:
            bad = [x for x in a if not EMAIL.match(x.strip())]
            if bad: errs.append(f"not valid email addresses: {bad}")
            elif len(a) > 50: errs.append("at most 50 attendees")
            else: c["attendees"] = sorted({x.strip().lower() for x in a})
    if req.get("recurrence") not in (None, "", []):
        r = req["recurrence"]; r = [r] if isinstance(r, str) else r
        if not isinstance(r, list) or not all(isinstance(x, str) and RRULE.match(x.strip().upper()) for x in r): errs.append("recurrence must be iCalendar lines such as RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=10")
        else: c["recurrence"] = [x.strip().upper() for x in r]
    if "notify" in req and not isinstance(req["notify"], bool): errs.append("notify must be true or false")
    s, e = c.get("start"), c.get("end")
    if s is not None and e is not None:
        if isinstance(s, datetime.datetime) != isinstance(e, datetime.datetime): errs.append("start and end must both be dates (all day) or both be times")
        elif e < s or (isinstance(s, datetime.datetime) and e == s): errs.append("end must be after start")
        elif e - s > datetime.timedelta(days=366): errs.append("an event cannot last more than a year (use recurrence to repeat it)")
    if mode == "add":
        if not c.get("title"): errs.append("a new event needs a title")
        if req.get("start") in (None, ""): errs.append("a new event needs a start")
    if mode == "update" and not c: errs.append("nothing to change")
    texts = [c.get(k, "") for k in ("title", "location", "description")]
    hits = {f["kind"] for t in texts if t for f in VF.find(t) if f["conf"] == "high"}
    if hits: errs.append(f"contains something that looks like a {', '.join(sorted(hits))}: these belong in Apple Keychain, not in a calendar event. Remove it and try again")
    return c, errs

def _times(c, old=None):
    """start/end for the API body. Defaults: a timed event lasts an hour; an all-day 'end' is the LAST day (inclusive)."""
    s, e = c.get("start"), c.get("end")
    if s is None and old: s, _ = from_api(old.get("start"))
    if e is None:
        if old and "start" not in c: e = None
        elif old and old.get("start") and old.get("end"):                         # moving an event keeps its length
            os_, _ = from_api(old["start"]); oe, _ = from_api(old["end"])
            if isinstance(os_, datetime.datetime) == isinstance(s, datetime.datetime): e = s + (oe - os_) - (datetime.timedelta(days=1) if not isinstance(s, datetime.datetime) else datetime.timedelta())
        if e is None and s is not None and "start" in c: e = s + datetime.timedelta(hours=1) if isinstance(s, datetime.datetime) else s
    body = {}
    if "start" in c or "end" in c:
        if isinstance(s, datetime.datetime) != isinstance(e, datetime.datetime): raise WriteError("start and end must both be dates (all day) or both be times")
        if not isinstance(e, datetime.datetime): e = e + datetime.timedelta(days=1)
        if e <= s: raise WriteError("end must be after start")
        body = {"start": to_api(s), "end": to_api(e)}
    return body

def _log(action, req, result):
    os.makedirs(STATE_DIR, exist_ok=True)
    safe = {k: ("[text]" if k == "description" else v.isoformat() if hasattr(v, "isoformat") else v) for k, v in req.items()}
    with open(os.path.join(STATE_DIR, "writes.jsonl"), "a") as f: f.write(json.dumps({"ts": datetime.datetime.now().isoformat(timespec="seconds"), "calendar": cal_id(), "action": action, "request": safe, "result": result}, ensure_ascii=False, default=str) + "\n")
def _refresh_mirror():
    """rewrite calendar/upcoming.md so the notes match at once (best effort: the 30-minute job catches up anyway)"""
    try:
        from . import api
        with contextlib.redirect_stdout(io.StringIO()): api.main()
    except Exception: pass

def add(req):
    need_write(); c, errs = validate(req, "add")
    if errs: res = {"ok": False, "status": "rejected", "errors": errs}; _log("add", req, res); return res
    times = _times(c)
    if not req.get("confirm_duplicate"):
        s = c["start"]; day = s if not isinstance(s, datetime.datetime) else s.astimezone(TZ).date()
        same = [ev for ev in events(day.isoformat(), day.isoformat(), None, 250)["events"] if ev["title"].strip().casefold() == c["title"].casefold() and ev["start"] == from_api(times["start"])[0].isoformat()]
        if same: res = {"ok": False, "status": "possible_duplicate", "message": "An event with this title already starts at this time. Use calendar_update to change it, or call again with confirm_duplicate=true if it really is a second event.", "matches": same}; _log("add", req, res); return res
    body = dict(times, summary=c["title"])
    for k, g in (("location", "location"), ("description", "description"), ("recurrence", "recurrence")):
        if c.get(k): body[g] = c[k]
    if c.get("attendees"): body["attendees"] = [{"email": a} for a in c["attendees"]]
    ev = G.request("POST", _base(), body, {"sendUpdates": "all" if req.get("notify") else "none"})
    if not ev.get("id"): raise WriteError("Google did not return the new event")
    _refresh_mirror(); res = {"ok": True, "status": "created", "event": brief(ev, full=True), "invitations_sent": bool(req.get("notify") and c.get("attendees"))}; _log("add", req, {k: v for k, v in res.items() if k != "event"} | {"id": ev["id"]}); return res

def update(eid, changes):
    need_write(); c, errs = validate(changes, "update")
    if errs: res = {"ok": False, "status": "rejected", "errors": errs}; _log("update", dict(changes, event=eid), res); return res
    old = _fetch(eid)
    if not old or old.get("status") == "cancelled": res = {"ok": False, "status": "not_found", "message": "No such event on this calendar; find it with calendar_events first."}; _log("update", dict(changes, event=eid), res); return res
    try: body = _times(c, old)
    except WriteError as e: res = {"ok": False, "status": "rejected", "errors": [str(e)]}; _log("update", dict(changes, event=eid), res); return res
    if c.get("title"): body["summary"] = c["title"]
    for k in ("location", "description", "recurrence"):
        if c.get(k): body[k] = c[k]
    if c.get("attendees"):                                                       # attendees are only added, never removed
        have = old.get("attendees") or []; known = {a.get("email", "").lower() for a in have}
        new = [{"email": a} for a in c["attendees"] if a not in known]
        if new: body["attendees"] = have + new
    def differs(k): return from_api(old.get(k))[0] != from_api(body[k])[0] if k in ("start", "end") else old.get(k) != body[k]
    body = {k: v for k, v in body.items() if differs(k)}
    if "start" in body or "end" in body: body.update(start=_times(c, old)["start"], end=_times(c, old)["end"])   # Google wants both
    changed = sorted({"time" if k in ("start", "end") else "title" if k == "summary" else k for k in body})
    if not body: res = {"ok": True, "status": "no_change", "id": eid, "message": "Everything requested is already on the event."}; _log("update", dict(changes, event=eid), res); return res
    ev = G.request("PATCH", f"{_base()}/{urllib.parse.quote(eid, safe='')}", body, {"sendUpdates": "all" if changes.get("notify") else "none"})
    ev = ev if ev.get("id") else dict(old, **body)
    _refresh_mirror(); res = {"ok": True, "status": "updated", "changed": changed, "event": brief(ev, full=True), "updates_sent": bool(changes.get("notify") and ev.get("attendees"))}; _log("update", dict(changes, event=eid), {k: v for k, v in res.items() if k != "event"} | {"id": eid}); return res
