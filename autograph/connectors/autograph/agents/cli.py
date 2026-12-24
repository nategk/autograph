"""autograph agents list | show JOB | cancel JOB | doctor

  list     the last 20 jobs
  show     one job's status and result (as JSON)
  cancel   cancel a queued job or stop a running one
  doctor   check everything a job needs on this machine; exits 1 if anything is missing"""
import grp, json, os, pwd, shutil, subprocess, sys

from . import results, store, tools, worker

CONFIG = "/etc/autograph-agents.conf"


def launcher_config(path=CONFIG):
    cfg = {}
    for line in open(path, encoding="utf-8").read().splitlines():
        line = line.split("#", 1)[0].strip()
        if "=" in line:
            k, v = (x.strip() for x in line.split("=", 1)); cfg[k] = v
    return cfg


def doctor():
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
    for ok, name, fix in checks:
        print(("ok    " if ok else "FAIL  ") + name + ("" if ok or not fix else f"\n      fix: {fix}"))
    bad = sum(1 for ok, *_ in checks if not ok)
    print("agents doctor: OK" if not bad else f"agents doctor: {bad} problem(s)")
    return 1 if bad else 0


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
        print(json.dumps(dict(status=tools._summary(c, job), result=results.build(job, worker.folder(job["id"]))), indent=1, ensure_ascii=False))
        return 0
    if cmd == "doctor":
        return doctor()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
