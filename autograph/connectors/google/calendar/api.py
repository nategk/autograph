#!/usr/bin/env python3
"""Google Calendar -> calendar/upcoming.md + calendar/recurring.md through the READ-ONLY Calendar API (one Google sign-in shared with Gmail and Contacts).
Same notes as the older iCal-URL mirror (ics.py): only title, time and location are kept (no descriptions, attendees or meeting links).
Falls back to the iCal-URL mirror if only ~/.config/autograph/gcal-ics-urls exists; does nothing (exit 0) until one of the two is set up.
Calendars: only AUTOGRAPH_GCAL_ID when it is set (the one calendar the calendar_* tools read and write, see cal.py); otherwise every
calendar you have selected in Google Calendar, except holidays and contact birthdays. ~/.config/autograph/gcal-api.json
{"include": ["calendar id", ...], "exclude": ["calendar id", ...]} overrides both. Creating or changing events: the calendar_add / calendar_update tools."""
from autograph.core import settings
import os, sys, re, json, datetime, zoneinfo, urllib.parse
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = settings.ROOT
from autograph.connectors.google import auth as G
from autograph.core import notes as common
OUT = os.environ.get("AUTOGRAPH_CAL_OUT", f"{ROOT}/calendar"); CFG = os.path.join(settings.CONFIG, "gcal-api.json"); ICS_CFG = os.environ.get("GCAL_ICS_URLS", os.path.join(settings.CONFIG, "gcal-ics-urls"))
TZ = zoneinfo.ZoneInfo(settings.TZ); DAYS = 60; API = "https://www.googleapis.com/calendar/v3"

def when(x):
    """(datetime or date, all_day) from an API start/end object"""
    if "dateTime" in x: return datetime.datetime.fromisoformat(x["dateTime"].replace("Z", "+00:00")).astimezone(TZ), False
    return datetime.date.fromisoformat(x["date"]), True
def skip_calendar(c, cfg):
    cid = c["id"]
    if cfg.get("include"): return cid not in cfg["include"]
    if cid in cfg.get("exclude", []): return True
    return "#holiday@" in cid or "addressbook#contacts" in cid or not c.get("selected", True)

def main():
    try: G.require("calendar")
    except G.NotReady as e:
        if os.path.exists(ICS_CFG):
            import runpy; runpy.run_module(__package__ + ".ics", run_name="__main__"); return 0
        print("calendar: waiting -", e); return 0
    cfg = json.load(open(CFG)) if os.path.exists(CFG) else {"include": [os.environ["AUTOGRAPH_GCAL_ID"]]} if os.environ.get("AUTOGRAPH_GCAL_ID") else {}
    now = datetime.datetime.now(TZ); start = now.replace(hour=0, minute=0, second=0, microsecond=0); end = start + datetime.timedelta(days=DAYS); today = now.date().isoformat()
    cals = [c for c in G.pages(f"{API}/users/me/calendarList", {"minAccessRole": "reader", "maxResults": 250}, "items") if not skip_calendar(c, cfg)]
    events, series = [], {}
    for c in cals:
        label = (c.get("summaryOverride") or c.get("summary") or c["id"]).strip(); cid = urllib.parse.quote(c["id"], safe="")
        for ev in G.pages(f"{API}/calendars/{cid}/events", {"timeMin": start.isoformat(), "timeMax": end.isoformat(), "singleEvents": "true", "orderBy": "startTime", "maxResults": 250}, "items"):
            if ev.get("status") == "cancelled" or "start" not in ev: continue
            s, allday = when(ev["start"]); e, _ = when(ev.get("end", ev["start"]))
            events.append(dict(cal=label, start=s, end=e, day=s.date() if isinstance(s, datetime.datetime) else s, allday=allday, title=(ev.get("summary") or "(no title)").strip(), loc=(ev.get("location") or "").replace("\n", " ").strip()))
        for ev in G.pages(f"{API}/calendars/{cid}/events", {"timeMin": start.isoformat(), "singleEvents": "false", "maxResults": 250}, "items"):
            rules = [r for r in ev.get("recurrence", []) if r.upper().startswith("RRULE")]
            if rules and ev.get("status") != "cancelled": series[(label, ev.get("summary", ""))] = (rules[0].split(":", 1)[1], (ev.get("summary") or "(no title)").strip(), label)
    events.sort(key=lambda x: (x["day"], "00:00" if x["allday"] else x["start"].strftime("%H:%M"), x["title"]))
    def fmt(e):
        t = "all day" if e["allday"] else f"{e['start'].strftime('%H:%M')}-{e['end'].strftime('%H:%M')}"
        return f"- {t} — {e['title']}" + (f" ({e['loc'][:60]})" if e["loc"] else "") + (f" [{e['cal']}]" if len(cals) > 1 else "")
    days = {}
    for e in events: days.setdefault(e["day"], []).append(e)
    body = "\n\n".join(f"## {d.strftime('%a %Y-%m-%d')}\n" + "\n".join(fmt(e) for e in es) for d, es in sorted(days.items())) or "(no events)"
    os.makedirs(OUT, exist_ok=True)
    def write(name, title, summary, text):
        dest = f"{OUT}/{name}"
        new = f'---\nid: calendar-{name[:-3]}\ntitle: "{title}"\ntype: note\ntags: [calendar, google, mirror]\nsummary: "{summary}"\nsource: "Google Calendar API, read-only mirror ({len(cals)} calendars)"\nupdated: {today}\nschema_version: 1\n---\n# {title}\n\n{text}\n'
        new = common.keep_permalink(dest, new)
        old = open(dest, encoding="utf-8").read() if os.path.exists(dest) else ""
        if re.sub(r"(?m)^updated:.*\n", "", old) != re.sub(r"(?m)^updated:.*\n", "", new): open(dest, "w", encoding="utf-8").write(new)
    write("upcoming.md", "Upcoming calendar (next 60 days)", f"Google Calendar events for the next {DAYS} days ({len(events)} events), refreshed every 30 minutes. Times are in {settings.TZ}.",
          "_Mirror of the live calendar: change events with calendar_add / calendar_update (or in Google Calendar). Refreshed every 30 minutes. Calendars: " + ", ".join(sorted({(c.get('summaryOverride') or c.get('summary') or c['id']) for c in cals})) + "._\n\n" + body)
    rec = "\n".join(f"- {t} [{c}] — `{r}`" for r, t, c in sorted(series.values(), key=lambda x: x[1].lower())) or "(none)"
    write("recurring.md", "Recurring calendar events", f"Recurring Google Calendar series ({len(series)}) with their repeat rules.", "Repeat rules are iCalendar RRULEs (FREQ=WEEKLY;BYDAY=MO means every Monday).\n\n" + rec)
    print(f"calendar: {len(events)} events next {DAYS} days from {len(cals)} calendars, {len(series)} recurring series")
    return 0
if __name__ == "__main__": sys.exit(main())
