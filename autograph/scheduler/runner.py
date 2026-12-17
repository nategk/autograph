#!/usr/bin/env python3
"""One scheduler for every recurring Autograph job. Cron calls `autograph jobs tick` once a minute; this reads _meta/jobs.toml, starts whatever is due
(each job detached, with its own lock, timeout, nice level and log), records the result, and keeps _meta/sources.md up to date.
No dependencies (python3 stdlib only).

  autograph jobs tick [--at "YYYY-MM-DD HH:MM"] [--dry-run]   start due jobs (cron entry; --at/--dry-run for testing)
  autograph jobs list                                          every job: schedule, next run, last result
  autograph jobs run NAME                                      run one job now, in the foreground
  autograph jobs check                                         validate _meta/jobs.toml
  autograph jobs sources                                       regenerate _meta/sources.md
State (outside the repo): ~/.local/state/autograph/jobs/{status,logs,lock}/ ; override with AUTOGRAPH_JOBS_STATE. Config override: AUTOGRAPH_JOBS_CONF."""
from autograph.core import settings
import os, sys, re, json, time, fcntl, signal, subprocess, datetime, tomllib
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = settings.ROOT
CONF = os.environ.get("AUTOGRAPH_JOBS_CONF", f"{ROOT}/_meta/jobs.toml")
STATE = os.environ.get("AUTOGRAPH_JOBS_STATE", os.path.join(settings.STATE, "jobs"))
NOTE = os.environ.get("AUTOGRAPH_JOBS_NOTE", f"{ROOT}/_meta/sources.md")
DT = datetime.datetime; TD = datetime.timedelta
DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]

# ---------------- cron expressions (5 fields, local time, standard semantics) ----------------
def _field(s, lo, hi):
    out = set()
    for part in s.split(","):
        step = 1
        if "/" in part: part, st = part.split("/", 1); step = int(st)
        if part == "*": a, b = lo, hi
        elif "-" in part: a, b = (int(x) for x in part.split("-", 1))
        else: a = int(part); b = hi if step > 1 else a
        if a < lo or b > hi or a > b or step < 1: raise ValueError(f"field '{s}' out of range {lo}-{hi}")
        out.update(range(a, b + 1, step))
    return out
class Cron:
    def __init__(self, expr):
        f = expr.split()
        if len(f) != 5: raise ValueError("need 5 fields: minute hour day-of-month month day-of-week")
        self.expr = expr; self.min = _field(f[0], 0, 59); self.hour = _field(f[1], 0, 23); self.dom = _field(f[2], 1, 31); self.mon = _field(f[3], 1, 12)
        self.dow = {x % 7 for x in _field(f[4], 0, 7)}; self.dom_star = f[2].startswith("*"); self.dow_star = f[4].startswith("*")
    def day_ok(self, d):
        if d.month not in self.mon: return False
        dm, dw = d.day in self.dom, ((d.weekday() + 1) % 7) in self.dow
        if self.dom_star and self.dow_star: return True
        if self.dom_star: return dw
        if self.dow_star: return dm
        return dm or dw
    def matches(self, t): return t.minute in self.min and t.hour in self.hour and self.day_ok(t)
    def next_after(self, t):
        t = t.replace(second=0, microsecond=0) + TD(minutes=1); d0 = t.date()
        for i in range(800):
            day = d0 + TD(days=i)
            if self.day_ok(day):
                for h in sorted(self.hour):
                    for m in sorted(self.min):
                        c = DT(day.year, day.month, day.day, h, m)
                        if c >= t: return c
        return None
def describe(expr):
    f = expr.split()
    if len(f) != 5: return expr
    m, h, dom, mon, dow = f
    if expr.strip() == "* * * * *": return "every minute"
    if m.isdigit() and h.startswith("*/") and dom == mon == dow == "*": return f"every {h[2:]} hours at :{int(m):02d}"
    if m.startswith("*/") and h == dom == mon == dow == "*": return f"every {m[2:]} min"
    if m.isdigit() and h == "*" and dom == mon == dow == "*": return f"hourly at :{int(m):02d}"
    if m.isdigit() and h.isdigit() and dom == mon == "*":
        t = f"{int(h):02d}:{int(m):02d}"
        if dow == "*": return f"daily {t}"
        names = {"1-6": "Mon-Sat", "1-5": "Mon-Fri", "0": "Sunday", "7": "Sunday"}
        if dow in names: return f"{names[dow]} {t}" if "-" in dow else f"weekly {names[dow]} {t}"
        if dow.isdigit(): return f"weekly {DAYS[int(dow) % 7]} {t}"
    return expr

# ---------------- config ----------------
def load():
    if not os.path.exists(CONF): sys.exit(f"no jobs file at {CONF}: copy examples/jobs.toml there, or set AUTOGRAPH_DIR / AUTOGRAPH_JOBS_CONF")
    with open(CONF, "rb") as f: raw = tomllib.load(f)
    jobs = []
    for name, j in raw.get("job", {}).items():
        j = dict(j); j["name"] = name; j.setdefault("enabled", True); j.setdefault("external", False); j.setdefault("cwd", ROOT); j.setdefault("timeout", 3600)
        j.setdefault("nice", 0); j.setdefault("idle_io", False); j.setdefault("feed", name); j.setdefault("writes", ""); j.setdefault("what", "")
        j["cron"] = Cron(j["schedule"]) if j.get("schedule") and not j.get("schedule_text") else None
        jobs.append(j)
    return raw, jobs
def validate(jobs):
    errs, seen = [], set()
    for j in jobs:
        n = j["name"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", n): errs.append(f"{n}: name must be lowercase letters, digits, dashes")
        if n in seen: errs.append(f"{n}: duplicate")
        seen.add(n)
        if not j["external"] and not j.get("command"): errs.append(f"{n}: missing command")
        if not j["external"] and not j.get("schedule"): errs.append(f"{n}: missing schedule")
        if not j["writes"]: errs.append(f"{n}: missing 'writes' (where it lands)")
        if not j["external"] and not os.path.isdir(j["cwd"]): errs.append(f"{n}: cwd {j['cwd']} does not exist")
    return errs

# ---------------- state ----------------
def _p(kind, name, ext): d = f"{STATE}/{kind}"; os.makedirs(d, exist_ok=True); return f"{d}/{name}.{ext}"
def read_status(name):
    try: return json.load(open(_p("status", name, "json")))
    except Exception: return None
def write_status(name, st):
    p = _p("status", name, "json"); json.dump(st, open(p + ".tmp", "w")); os.replace(p + ".tmp", p)
def iso(t=None): return (t or DT.now()).isoformat(timespec="seconds")

# ---------------- running ----------------
def exec_job(j):
    name = j["name"]; lk = open(_p("lock", name, "lock"), "w")
    try: fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError: return 0                                    # still running from an earlier tick: never overlap
    prev = read_status(name) or {}
    if prev.get("status") == "running": prev["status"] = "interrupted"; write_status(name, prev)   # a crashed runner left this behind
    start = DT.now(); st = {"name": name, "status": "running", "last_start": iso(start), "last_end": None, "rc": None, "secs": None, "history": prev.get("history", [])}
    write_status(name, st)
    wrap = (["nice", "-n", str(j["nice"])] if j["nice"] else []) + (["ionice", "-c", "3"] if j["idle_io"] else [])
    logp = _p("logs", name, "log")
    with open(logp, "w") as lf:
        lf.write(f"== {iso(start)} start: {j['command']}\n"); lf.flush()
        try:
            p = subprocess.Popen(wrap + ["/bin/bash", "-c", j["command"]], cwd=j["cwd"], stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
            try: rc = p.wait(timeout=j["timeout"]); status = "ok" if rc == 0 else "fail"
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGTERM); time.sleep(10)
                try: os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError: pass
                rc, status = 124, "timeout"
        except Exception as e: rc, status = 127, "fail"; lf.write(f"runner could not start the job: {e}\n")
        lf.write(f"== {iso()} end rc={rc} status={status}\n")
    end = DT.now(); st.update(status=status, rc=rc, last_end=iso(end), secs=int((end - start).total_seconds()))
    st["history"] = (st["history"] + [[iso(start), rc, st["secs"]]])[-10:]
    if status == "ok": st["last_ok"] = iso(end)
    else: st["last_ok"] = prev.get("last_ok")
    write_status(name, st); return rc

def tick(at=None, dry=False):
    raw, jobs = load(); errs = validate(jobs)
    if errs: print("jobs.toml problems:", *errs, sep="\n  "); return 2
    now = (at or DT.now()).replace(second=0, microsecond=0); due = []
    for j in jobs:
        if j["external"] or not j["enabled"] or j["cron"] is None: continue
        if j["cron"].matches(now): due.append(j["name"])
    if dry: print(f"{now:%Y-%m-%d %H:%M} ({DAYS[(now.weekday()+1)%7]}): would start {due or 'nothing'}"); return 0
    for n in due:
        subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), "exec", n], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return 0

# ---------------- sources note ----------------
def last_info(j):
    """(when, status_word, detail) for a job; externals use a log/status file's modification time."""
    if j["external"]:
        p = os.path.expanduser(j.get("status_file") or j.get("log") or "")
        if p and os.path.exists(p):
            t = DT.fromtimestamp(os.path.getmtime(p)); detail = ""
            if j.get("status_file"):
                try: detail = open(p).read().strip().split("\n")[0][:90]
                except Exception: pass
            return t, "seen", detail
        return None, "unknown", ""
    st = read_status(j["name"])
    if not st: return None, "never", ""
    t = DT.fromisoformat(st["last_start"]); return t, st["status"], f"rc={st['rc']}, {st['secs']}s" if st.get("secs") is not None else ""
def stale(j, t, now):
    if j["external"] or j["cron"] is None or t is None: return False
    nxt = j["cron"].next_after(t)
    return nxt is not None and now > nxt + TD(minutes=15 + (10 if (nxt - t) > TD(hours=3) else 0))
ICON = {"ok": "✅", "fail": "⚠ failed", "timeout": "⚠ timed out", "running": "▶ running", "never": "· not run yet", "interrupted": "⚠ interrupted", "seen": "ℹ", "unknown": "?"}
def fmt_t(t, now):
    if t is None: return "—"
    return t.strftime("%a %b %-d %H:%M") if (now - t) < TD(days=6) else t.strftime("%b %-d %H:%M")
def build_note(raw, jobs, now=None):
    now = now or DT.now(); feeds = {}
    for j in jobs: feeds.setdefault(j["feed"], []).append(j)
    rows, problems = [], []
    for feed, js in feeds.items():
        for j in js:
            t, status, detail = last_info(j); sched = (j.get("schedule_text") or describe(j.get("schedule", ""))) + ("" if j["external"] else f" (`{j['schedule']}`)")
            flag = ICON.get(status, status); isstale = (not j["enabled"] is False) and stale(j, t, now)
            if status in ("fail", "timeout", "interrupted"): problems.append(f"{j['name']} ({status})")
            elif isstale and status == "ok": flag = "⌛ overdue"; problems.append(f"{j['name']} (overdue)")
            if not j["enabled"]: flag = "paused"
            where = f"{fmt_t(t, now)}" + (f" · {detail}" if detail and status != "ok" else "")
            tag = " *(runs elsewhere)*" if j["external"] else ""
            rows.append(f"| {feed} | {j['name']}{tag} | {sched} | {j['writes']} | {where} | {flag} |")
    mine = [j for j in jobs if not j["external"]]
    body = (f"All {len(mine)} feed jobs run from one place: a single cron entry on the server calls `autograph jobs tick` every minute, which reads `_meta/jobs.toml` "
            f"(one block per job: schedule, command, where it writes). Jobs marked *runs elsewhere* are listed for reference only. "
            + (f"**Needs attention now: {'; '.join(problems)}.**" if problems else "**Nothing needs attention: every job last ran ok and none is overdue.**") + "\n\n"
            "Run history starts at the consolidation on 2026-12-15: a job shows *not run yet* until its first scheduled run after that.\n\n"
            "| Feed | Job | When it refreshes | Where it lands | Last run (Pi local time) | Status |\n|---|---|---|---|---|---|\n" + "\n".join(rows) + "\n")
    ext = [j for j in jobs if j["external"] and j.get("note")]
    if ext: body += "\n## Notes on jobs that run elsewhere\n" + "\n".join(f"- **{j['name']}**: {j['note']}" for j in ext) + "\n"
    body += ("\n## How to change a schedule or add a feed\n"
             "1. Edit `_meta/jobs.toml` on the Pi (or in the repo); each job is a `[job.<name>]` block with `schedule` (5-field cron, Pi local time), `command`, `writes`, optional `timeout`, `nice`, `idle_io`, `feed`.\n"
             "2. Check it: `autograph jobs check`. It is picked up on the next minute; no crontab edit is needed.\n"
             "3. See everything: `autograph jobs list`; run one now: `autograph jobs run <name>`; logs: `~/.local/state/autograph/jobs/logs/<name>.log`.\n"
             "4. This note is regenerated every 30 minutes by the `sources-note` job; do not edit it by hand.\n")
    return body
def write_note():
    raw, jobs = load(); now = DT.now(); body = build_note(raw, jobs, now)
    head = ("---\ntitle: Sources and refresh schedule\ntype: reference\ntags:\n- sources\n- schedule\n- ops\n"
            "summary: Every recurring feed into Autograph with when it refreshes, where it lands and when it last ran; generated from _meta/jobs.toml.\n"
            f"updated: {now:%Y-%m-%d}\npermalink: {settings.PROJECT}/meta/sources\n---\n")
    gen = f"Generated {now:%Y-%m-%d %H:%M} Pi local time.\n\n"
    old = open(NOTE, encoding="utf-8").read() if os.path.exists(NOTE) else ""
    prev_body = old.split("Generated ", 1)[-1].split("\n\n", 1)[-1] if "Generated " in old else None
    if prev_body == body: return False
    open(NOTE + ".tmp", "w", encoding="utf-8").write(head + gen + body); os.replace(NOTE + ".tmp", NOTE); return True

def cmd_list():
    raw, jobs = load(); now = DT.now()
    for j in jobs:
        t, status, detail = last_info(j); nxt = j["cron"].next_after(now) if j["cron"] and j["enabled"] and not j["external"] else None
        print(f"{j['name']:22} {(j.get('schedule_text') or j.get('schedule','')) [:18]:18} next {nxt:%a %m-%d %H:%M}" if nxt else f"{j['name']:22} {'(external)' if j['external'] else '(paused)':18} {'':23}", f"| last {fmt_t(t, now):16} {status:11} {detail}")
def main(argv):
    if not argv: print(__doc__); return 1
    c = argv[0]
    if c == "tick":
        at = None
        if "--at" in argv: at = DT.strptime(argv[argv.index("--at") + 1], "%Y-%m-%d %H:%M")
        return tick(at, "--dry-run" in argv)
    if c == "exec": raw, jobs = load(); return exec_job(next(j for j in jobs if j["name"] == argv[1]))
    if c == "run":
        raw, jobs = load(); j = next((j for j in jobs if j["name"] == argv[1]), None)
        if not j or j["external"]: print("no such runnable job"); return 2
        rc = exec_job(j); print(f"{j['name']}: rc={rc}; log {_p('logs', j['name'], 'log')}"); return rc
    if c == "check":
        raw, jobs = load(); errs = validate(jobs)
        print("OK: %d jobs (%d external)" % (len(jobs), sum(j["external"] for j in jobs)) if not errs else "\n".join(errs)); return 1 if errs else 0
    if c == "list": cmd_list(); return 0
    if c == "sources": print("note updated" if write_note() else "note unchanged"); return 0
    print(__doc__); return 1
if __name__ == "__main__": sys.exit(main(sys.argv[1:]))
