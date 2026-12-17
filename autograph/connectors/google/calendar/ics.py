#!/usr/bin/env python3
"""Google Calendar (secret iCal URLs) -> calendar/upcoming.md + calendar/recurring.md. Read-only, no LLM, no OAuth.
URLs live in ~/.config/autograph/gcal-ics-urls (mode 600), one per line:  Label|https://calendar.google.com/calendar/ical/.../basic.ics
Only title, time, location are kept (no descriptions/attendees/meeting links). Needs the [calendar] extra (icalendar, recurring-ical-events)."""
from autograph.core import settings
import os, sys, re, urllib.request, datetime, zoneinfo, hashlib
from autograph.core import notes as common
import icalendar, recurring_ical_events
ROOT = settings.ROOT
OUT = os.environ.get("AUTOGRAPH_CAL_OUT", f"{ROOT}/calendar"); CFG = os.environ.get("GCAL_ICS_URLS", os.path.join(settings.CONFIG, "gcal-ics-urls"))
TZ = zoneinfo.ZoneInfo(settings.TZ); DAYS = 60
if not os.path.exists(CFG): sys.exit(0)
now = datetime.datetime.now(TZ); end = now + datetime.timedelta(days=DAYS); today = now.date().isoformat()
def fetch(u): 
    if u.startswith("file://") or os.path.exists(u): return open(u.replace("file://", ""), "rb").read()
    return urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "autograph-calendar-mirror"}), timeout=60).read()
def local(d, allday=False):
    if isinstance(d, datetime.datetime): return d.astimezone(TZ) if d.tzinfo else d.replace(tzinfo=TZ)
    return d
events, series = [], {}
for line in open(CFG, encoding="utf-8"):
    line = line.strip()
    if not line or line.startswith("#"): continue
    label, _, url = line.partition("|") if "|" in line else ("calendar", "", line)
    cal = icalendar.Calendar.from_ical(fetch(url.strip()))
    for ev in recurring_ical_events.of(cal).between(now.replace(hour=0, minute=0, second=0), end):
        if str(ev.get("STATUS", "")).upper() == "CANCELLED": continue
        s = ev["DTSTART"].dt; e = ev["DTEND"].dt if "DTEND" in ev else s
        sa = local(s); events.append(dict(cal=label.strip(), start=sa, end=local(e), day=(sa.date() if isinstance(sa, datetime.datetime) else sa), allday=not isinstance(s, datetime.datetime), title=str(ev.get("SUMMARY", "(no title)")), loc=str(ev.get("LOCATION", "") or "")))
    for ev in cal.walk("VEVENT"):
        if ev.get("RRULE") and str(ev.get("STATUS", "")).upper() != "CANCELLED":
            rule = ev["RRULE"].to_ical().decode(); key = (label, str(ev.get("SUMMARY", "")))
            series[key] = (rule, str(ev.get("SUMMARY", "(no title)")), label.strip())
events.sort(key=lambda x: (x["day"], "00:00" if x["allday"] else x["start"].strftime("%H:%M"), x["title"]))
def fmt(e):
    t = "all day" if e["allday"] else f"{e['start'].strftime('%H:%M')}-{e['end'].strftime('%H:%M')}"
    return f"- {t} — {e['title']}" + (f" ({e['loc'][:60]})" if e["loc"] else "") + (f" [{e['cal']}]" if e["cal"] != "calendar" else "")
days = {}
for e in events: days.setdefault(e["day"], []).append(e)
body = "\n\n".join(f"## {d.strftime('%a %Y-%m-%d')}\n" + "\n".join(fmt(e) for e in es) for d, es in sorted(days.items())) or "(no events)"
os.makedirs(OUT, exist_ok=True)
def write(name, fm_title, summary, text):
    dest = f"{OUT}/{name}"; new = f'---\nid: calendar-{name[:-3]}\ntitle: "{fm_title}"\ntype: note\ntags: [calendar, google, mirror]\nsummary: "{summary}"\nsource: "Google Calendar secret iCal feed (read-only mirror)"\nupdated: {today}\nschema_version: 1\n---\n# {fm_title}\n\n{text}\n'
    new = common.keep_permalink(dest, new)
    old = open(dest, encoding="utf-8").read() if os.path.exists(dest) else ""
    if re.sub(r"(?m)^updated:.*\n", "", old) != re.sub(r"(?m)^updated:.*\n", "", new): open(dest, "w", encoding="utf-8").write(new)
write("upcoming.md", "Upcoming calendar (next 60 days)", f"Google Calendar events for the next {DAYS} days ({len(events)} events), refreshed every 30 minutes. Times are in {settings.TZ}.", f"_Read-only mirror. Create or change events in Google Calendar. Refreshed every 30 minutes._\n\n" + body)
rec = "\n".join(f"- {t} [{c}] — `{r}`" for r, t, c in sorted(series.values(), key=lambda x: x[1].lower())) or "(none)"
write("recurring.md", "Recurring calendar events", f"Recurring Google Calendar series ({len(series)}) with their repeat rules.", "Repeat rules are iCalendar RRULEs (FREQ=WEEKLY;BYDAY=MO means every Monday).\n\n" + rec)
print(f"calendar: {len(events)} events next {DAYS} days, {len(series)} recurring series")
