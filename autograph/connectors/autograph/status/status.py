"""autograph status [--json] [--watch]: what is running on this machine now, how far indexing is, and which jobs need attention.
Reads systemd, the scheduler's records and the progress files the indexers write. Changes nothing."""
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from autograph.core import settings

PROGRESS = {"documents": "files/progress.json", "everything else": "files/images-progress.json"}      # under AUTOGRAPH_SHARE
UNITS = {"documents": "autograph-icloud-index", "everything else": "autograph-icloud-images"}


def _out(cmd):
    try:
        env = dict(os.environ)
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")        # cron and bare shells lack it
        return subprocess.run(cmd, capture_output=True, text=True, timeout=25, stdin=subprocess.DEVNULL, env=env).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def services():
    names = [n for n in (line.split()[0] for line in _out(["systemctl", "--user", "list-unit-files", "autograph*.service", "--no-legend", "--no-pager"]).splitlines() if line.split())
             if "@" not in n]
    out = []
    for block in _out(["systemctl", "--user", "show", *names, "-p", "Id,Description,ActiveState,SubState,Result,ActiveEnterTimestamp,MemoryCurrent,NRestarts"]).split("\n\n") if names else []:
        d = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if d.get("Id"):
            mem = d.get("MemoryCurrent", "")
            out.append({"service": d["Id"].removesuffix(".service"), "what": d.get("Description"), "state": d.get("ActiveState"),
                        **({"since": d["ActiveEnterTimestamp"]} if d.get("ActiveState") == "active" else {"last_result": d.get("Result")}),
                        **({"memory_mb": int(mem) >> 20} if mem.isdigit() and int(mem) < 1 << 40 else {})})
    return sorted(out, key=lambda s: (s["state"] != "active", s["service"]))


def indexing(running=()):
    out = {}
    for name, file in PROGRESS.items():
        try:
            d = json.loads((Path(settings.SHARE) / file).read_text())
        except (OSError, ValueError):
            continue
        total = d.get("files") or d.get("candidates") or 0
        left = sum(d.get(k, 0) for k in ("pending", "retry", "working"))
        r = {"files": total, "done": total - left, "percent": round(100 * (total - left) / total, 1) if total else None, "phase": d.get("phase"),
             "updated": d.get("updated"), "waiting_to_retry": d.get("retry", 0), "running": UNITS[name] in running}
        if d.get("bytes_left"):
            r["gb_left"] = round(d["bytes_left"] / 1e9, 1)
        if d.get("files_per_hour"):
            r["files_per_hour"] = d["files_per_hour"]
            slow = d["bytes_left"] / 1e6 / d["mb_per_s"] / 3600 if d.get("mb_per_s") and d.get("bytes_left") else 0
            r["hours_left_about"] = round(max(left / d["files_per_hour"], slow), 1)
        if d.get("db_bytes"):
            r["index_mb"] = d["db_bytes"] >> 20
        if d.get("now"):
            r["large_files_in_hand"] = d["now"]
        out[name] = r
    try:
        d = json.loads((Path(settings.SHARE) / "files/speech-progress.json").read_text())
        if d.get("files"):
            left = d["hours"] - d["hours_heard"]
            out["speech"] = {"files": d["files"], "done": d["files"] - d["pending"], "percent": round(100 * (1 - d["pending"] / d["files"]), 1),
                             "phase": d["phase"], "updated": d["updated"], "waiting_to_retry": 0, "running": d["phase"] == "listening" and UNITS["everything else"] in running,
                             "hours_of_sound": d["hours"], "hours_heard": d["hours_heard"], "sound_mb": d["sound_mb"],
                             **({"listening_hours_left_about": round(left / d["times_real_time"], 1)} if d.get("times_real_time") else {})}
    except (OSError, ValueError, KeyError):
        pass
    return out


def machine():
    r = {"time": dt.datetime.now().isoformat(timespec="seconds"), "load": round(os.getloadavg()[0], 1), "cores": os.cpu_count(),
         "disk_free_gb": round(shutil.disk_usage(settings.SHARE).free / 1e9)}
    try:
        r["memory_free_mb"] = int(_out(["free", "-m"]).splitlines()[1].split()[-1])
        r["temperature_c"] = round(int(open("/sys/class/thermal/thermal_zone0/temp").read()) / 1000)
        r["up_hours"] = round(float(open("/proc/uptime").read().split()[0]) / 3600, 1)
    except (OSError, IndexError, ValueError):
        pass
    return r


def collect(jobs="attention"):
    s = services()
    try:
        every = json.loads(_out(settings.command("jobs", "list", "--json")) or "[]")
    except ValueError:
        every = []
    bad = [j for j in every if j["overdue"] or j["status"] in ("fail", "timeout", "interrupted")]
    return {"machine": machine(), "indexing": indexing({x["service"] for x in s if x["state"] == "active"}), "services": s,
            "jobs": {"total": len(every), "running": [j["job"] for j in every if j["status"] == "running"],
                     "need_attention": bad, **({"all": every} if jobs == "all" else {})}}


def show(d):
    m = d["machine"]
    print(f"{m['time']}  load {m['load']}/{m['cores']}  {m.get('temperature_c', '?')} °C  {m.get('memory_free_mb', '?')} MB memory free  {m['disk_free_gb']} GB disk free")
    print("\nIndexing")
    for k, r in d["indexing"].items():
        extra = "".join([f", {r['hours_heard']} of {r['hours_of_sound']} h of sound heard so far" if "hours_of_sound" in r else "", f", {r['gb_left']} GB to read" if r.get("gb_left") else "", f", {r['files_per_hour']:,} files/h" if r.get("files_per_hour") else "",
                         f", about {r['hours_left_about']} h left" if r.get("hours_left_about") else "", f", {r['waiting_to_retry']} to retry" if r["waiting_to_retry"] else ""])
        print(f"  {k:16} {r['done']:>8,} of {r['files']:,} ({r['percent']}%)  {'running' if r['running'] else r['phase']}{extra}")
    print("\nServices")
    for s in d["services"]:
        print(f"  {'●' if s['state'] == 'active' else '○'} {s['service']:26} {s['state']:10} {str(s.get('memory_mb', '')) + ' MB' if s.get('memory_mb') else '':>8}  {s['what']}")
    j = d["jobs"]
    print(f"\nScheduled jobs: {j['total']}, running now: {', '.join(j['running']) or 'none'}")
    for x in j["need_attention"]:
        print(f"  ! {x['job']}: {'overdue' if x['overdue'] else x['status']} (last {x['last']}) {x['detail']}")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "-h" in argv or "--help" in argv:
        print(__doc__); return 0
    while True:
        d = collect("all" if "--json" in argv else "attention")
        if "--json" in argv:
            print(json.dumps(d, indent=1)); return 0
        if "--watch" in argv:
            print("\033[2J\033[H", end="")
        show(d)
        if "--watch" not in argv:
            return 0
        time.sleep(15)


if __name__ == "__main__":
    sys.exit(main())
