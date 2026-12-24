"""autograph agents list | show JOB | cancel JOB | undo JOB | reap | doctor

  list     the last 20 jobs
  show     one job's status and result (as JSON)
  cancel   cancel a queued job or stop a running one
  undo     put back a job's notes and delete its branches (as agent_undo)
  reap     the 5-minute upkeep (the agents-reaper block in _meta/jobs.toml): stalled jobs, expired approvals,
           retention (queue rows 90 days; job folders 14 days, by the root tmpfiles rule), then doctor; exits 1 if
           doctor finds a problem
  doctor   check everything a job needs on this machine; exits 1 if anything is missing"""
import grp, json, os, pwd, shutil, subprocess, sys, time

from . import approvals, results, store, tools, worker

CONFIG = "/etc/autograph-agents.conf"
TMPFILES = "/etc/tmpfiles.d/autograph-agents.conf"
SERVICE = "autograph-agents.service"
KEEP_ROWS_DAYS, KEEP_STAGING_HOURS = 90, 24


def launcher_config(path=CONFIG):
    cfg = {}
    for line in open(path, encoding="utf-8").read().splitlines():
        line = line.split("#", 1)[0].strip()
        if "=" in line:
            k, v = (x.strip() for x in line.split("=", 1)); cfg[k] = v
    return cfg


def _as_job_user(cfg, argv):
    user = cfg.get("job_user", "agent")
    home = os.path.expanduser("~" + user)
    try:
        r = subprocess.run(["sudo", "-n", "-u", user, "-H", "env", f"CODEX_HOME={home}/.codex", *argv], cwd="/",
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        return None, str(e)
    return r.returncode, (r.stdout + r.stderr).strip()


def signed_in(cfg, agent):
    """(ok, detail) for the job user's own sign-in to one agent."""
    path = cfg.get(agent, "")
    if agent == "codex":
        code, out = _as_job_user(cfg, [path, "login", "status"])
        ok = code == 0 and "logged in" in out.lower() and "not logged in" not in out.lower()
        return ok, [] if ok else (out.splitlines()[-1:] or ["no answer"])
    code, out = _as_job_user(cfg, [path, "auth", "status"])
    try:
        ok = bool(json.loads(out[out.index("{"):]).get("loggedIn"))
        return ok, [] if ok else ["not signed in"]
    except ValueError:
        return False, [out[-120:]]


def doctor(quiet=False):
    checks = []
    def check(name, ok, fix=""):
        checks.append((bool(ok), name, fix))
    launcher = worker.LAUNCHER[-1]
    st = os.stat(launcher) if os.path.exists(launcher) else None
    check(f"launcher {launcher} is installed, root-owned, not writable by others",
          st and st.st_uid == 0 and not st.st_mode & 0o022, "install deploy/linux/agents/autograph-agent-launch (see its README)")
    try:
        cfg = launcher_config()
        check(f"launcher config {CONFIG}", True)
    except OSError:
        cfg = {}
        check(f"launcher config {CONFIG}", False, "copy deploy/linux/agents/autograph-agents.conf there")
    for agent in ("claude", "codex"):
        path = cfg.get(agent, "")
        try:
            v = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            v = ""
        check(f"pinned {agent}: {path or '(not set)'} {v}", v, "install a pinned copy under /opt/agents and name it in the config")
    user = cfg.get("job_user", "agent")
    try:
        pw = pwd.getpwnam(user)
        groups = [g.gr_name for g in grp.getgrall() if user in g.gr_mem]
        check(f"job user {user} exists, in no extra groups", not groups, f"remove {user} from: {', '.join(groups)}")
        check(f"job user's home {pw.pw_dir} is private", os.path.isdir(pw.pw_dir) and not os.access(pw.pw_dir, os.R_OK) or os.getuid() == pw.pw_uid)
    except KeyError:
        check(f"job user {user} exists", False, "create it (deploy/linux/agents/README.md)")
    runs_group = cfg.get("runs_group", "agent-runs")
    try:
        check(f"this user is in {runs_group} (reads job folders)", grp.getgrnam(runs_group).gr_gid in os.getgroups(),
              f"usermod -aG {runs_group} $USER, then log in again (or reboot)")
    except KeyError:
        check(f"group {runs_group} exists", False)
    check(f"job folders {worker.RUNS} exist", os.path.isdir(worker.RUNS))
    r = subprocess.run(["sudo", "-n", "-l", launcher], capture_output=True, text=True)
    check("the sudo rule allows the launcher", r.returncode == 0, "install deploy/linux/agents/sudoers as /etc/sudoers.d/autograph-agents")
    fw = subprocess.run(["systemctl", "is-active", "agent-jobs-firewall.service"], capture_output=True, text=True).stdout.strip()
    check("job user firewall (agent-jobs-firewall.service) is active", fw == "active", "install deploy/linux/agents/agent-jobs.nft and its unit")
    check("kernel memory limits are on (edit jobs need them)", tools.memory_limits_on(), "add cgroup_enable=memory to the kernel command line and reboot")
    check("socat is installed (Claude Code's sandbox)", shutil.which("socat"), "apt install socat")
    try:
        store.connect().execute("SELECT 1"); check(f"queue {store.DB}", True)
    except Exception as e:
        check(f"queue {store.DB}", False, str(e))
    try:
        rule = open(TMPFILES, encoding="utf-8").read()
    except OSError:
        rule = ""
    check(f"job folders are cleared after 14 days ({TMPFILES})", worker.RUNS in rule,
          "install deploy/linux/agents/tmpfiles.conf there (root)")
    svc = user_unit_state()
    check(f"the worker ({SERVICE}, a user unit) is running", svc == "active",
          "cp deploy/linux/agents/autograph-agents.service ~/.config/systemd/user/ && systemctl --user enable --now autograph-agents")
    if cfg:
        for agent, how in (("claude", f"sudo -iu {user} {cfg.get('claude')}  then /login"),
                           ("codex", f"sudo -iu {user} {cfg.get('codex')} login --device-auth")):
            ok, detail = signed_in(cfg, agent)
            check(f"job user is signed in to {agent}" + ("" if ok else f" ({' '.join(detail)[:80]})"), ok, how)
    bad = sum(1 for ok, *_ in checks if not ok)
    for ok, name, fix in checks:
        if not (quiet and ok):
            print(("ok    " if ok else "FAIL  ") + name + ("" if ok or not fix else f"\n      fix: {fix}"))
    print("agents doctor: OK" if not bad else f"agents doctor: {bad} problem(s)")
    return 1 if bad else 0


def user_unit_state(unit=SERVICE):
    """systemctl --user is-active, also from cron (which has no XDG_RUNTIME_DIR, so no user bus by default)."""
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return subprocess.run(["systemctl", "--user", "is-active", unit], capture_output=True, text=True, env=env).stdout.strip()


def _worker_running():
    return user_unit_state() == "active"


def reap(now=None):
    """Upkeep every 5 minutes. Prints one line per thing it did."""
    now = now or time.time()
    c = store.connect()
    alive = _worker_running()
    stalled = 0
    for job in [dict(r) for r in c.execute("SELECT * FROM jobs WHERE state IN ('starting', 'running')")]:
        pid = job.get("launcher_pid")
        launcher = bool(pid) and worker._is_launcher(pid, job["id"])
        overdue = now - (job.get("started") or job["created"]) > (job["timeout_min"] + 20) * 60
        if not launcher and (overdue or not alive):
            worker.finish(c, job["id"], {"state": "failed", "reason": "stalled: its launcher is gone"
                                         + ("" if alive else " and the worker is not running")})
            stalled += 1
    expired = approvals.expire(c, now)
    forgotten = store.forget(c, now - KEEP_ROWS_DAYS * 86400)
    active = {r[0] for r in c.execute("SELECT id FROM jobs WHERE state IN ('queued', 'waiting for memory', 'starting', 'running')")}
    swept = 0
    for base in (store.STAGING, os.path.join(store.HOME, "pushes")):
        for name in (os.listdir(base) if os.path.isdir(base) else []):
            p = os.path.join(base, name)
            if name.split(".")[0] not in active and now - os.path.getmtime(p) > KEEP_STAGING_HOURS * 3600:
                shutil.rmtree(p, ignore_errors=True); swept += 1
    print(f"agents reap: worker {'running' if alive else 'NOT running'}; {stalled} stalled job(s) closed, "
          f"{len(expired)} approval(s) expired, {forgotten} old job record(s) dropped, {swept} leftover folder(s) cleared")
    return doctor(quiet=True)


def main(argv):
    cmd, rest = (argv[0], argv[1:]) if argv else ("list", [])
    c = store.connect()
    if cmd == "list":
        for j in store.recent(c, 20):
            s = tools._summary(c, j)
            print(f"{j['id']}  {j['state']:18} {j['agent']:6} {j['mode']:4}  {(j.get('client') or '?')[:14]:14}  "
                  f"{s['minutes_running'] if s['minutes_running'] is not None else '-':>5} min  {(j.get('reason') or j.get('progress') or '')[:60]}")
        return 0
    if cmd in ("show", "cancel") and rest:
        job = store.get(c, rest[0])
        if not job:
            print(f"no job {rest[0]}", file=sys.stderr); return 1
        if cmd == "cancel":
            print(store.request_cancel(c, job["id"])); return 0
        res = dict(results.build(job, worker.folder(job["id"])), **tools.details(c, job))
        print(json.dumps(dict(status=tools._summary(c, job), result=res), indent=1, ensure_ascii=False))
        return 0
    if cmd == "undo" and rest:
        job = store.get(c, rest[0])
        if not job:
            print(f"no job {rest[0]}", file=sys.stderr); return 1
        print(json.dumps(approvals.undo(c, job), indent=1)); return 0
    if cmd == "reap":
        return reap()
    if cmd == "doctor":
        return doctor()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
