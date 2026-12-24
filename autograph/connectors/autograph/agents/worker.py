"""The jobs worker: runs queued jobs one at a time. A systemd user service runs `autograph run autograph-agents worker`.

For each job it stages the inputs, mints a job token (`autograph gateway job-token`, never wider than the asking
app's grant), then runs the root launcher through its one sudo rule with the job id as its only argument. While the job
runs it reads progress from the job folder, passes on a cancel (SIGTERM to the launcher, which stops the unit), and
stops a job whose output has not grown for STALL minutes. When memory is short the launcher starts nothing; the job
waits, rechecked every 30 s for up to 30 minutes. Afterwards it records the outcome, revokes the token and, when
asked, files a summary note. It never stops other sessions. If the worker restarts mid-job, that job is marked
interrupted. After an edit job on a repo it pushes the job's branches and opens draft PRs (publish.py). A finished job
with major steps held (by the hub's guard, or a push to the default branch) ends "waiting for approval": one
proposal, run only by agent_approve.

Settings (environment or ~/.config/autograph/env):
  AUTOGRAPH_AGENTS_LAUNCHER  the launcher command      default: sudo -n /usr/local/sbin/autograph-agent-launch
  AUTOGRAPH_AGENTS_RUNS      where job folders live    default: /srv/agent-runs (must match the launcher's config)
  AUTOGRAPH_AGENTS_REPOS     repos jobs may ask for    name=/path,name2=/path2"""
import json, os, queue, shlex, signal, subprocess, sys, threading, time

from autograph.core import settings

from . import adapters, inputs, publish, results, store

LAUNCHER = shlex.split(os.environ.get("AUTOGRAPH_AGENTS_LAUNCHER") or "sudo -n /usr/local/sbin/autograph-agent-launch")
RUNS = os.environ.get("AUTOGRAPH_AGENTS_RUNS") or "/srv/agent-runs"
MINUTE = float(os.environ.get("AUTOGRAPH_AGENTS_MINUTE") or 60)     # seconds in a minute (tests shrink it)
STALL_MIN, MEMORY_RETRY_MIN, MEMORY_WAIT_MIN = 10, 0.5, 30
POLL_S = float(os.environ.get("AUTOGRAPH_AGENTS_POLL") or 1.0)     # seconds between checks on a running job
TOKEN_SLACK_MIN = 10
WAIT_EXIT = 75


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def folder(jid):
    return os.path.join(RUNS, jid)


def gateway(*args):
    r = subprocess.run(settings.command("gateway", "job-token", *args), capture_output=True, text=True, timeout=60,
                       env=dict(os.environ, **settings.exported()))
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-300:] or "job-token failed")
    return json.loads(r.stdout.strip().splitlines()[-1])


def stage(c, job):
    """Inputs and the job token into STAGING/<job>/. Raises with a plain reason when something can't be fetched."""
    d = os.path.join(store.STAGING, job["id"])
    os.makedirs(d, mode=0o700, exist_ok=True)
    try:
        names = inputs.stage(job, d)
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"inputs: {e}")
    scope = "read write" if job["mode"] == "edit" else "read"
    try:
        t = gateway("mint", job["id"], "--caller", job["caller_token_id"] or "", "--scope", scope,
                    "--minutes", str(job["timeout_min"] + TOKEN_SLACK_MIN))
    except (RuntimeError, ValueError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"job token: {e}")
    tok = os.path.join(d, "token")
    if os.path.exists(tok):
        os.unlink(tok)
    fd = os.open(tok, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(t["token"])
    store.update(c, job["id"], token_id=t["token_id"])
    return names


def _reader(stream, q):
    for line in stream:
        q.put(line)
    q.put(None)


def _lines(q):
    out = []
    while True:
        try:
            line = q.get_nowait()
        except queue.Empty:
            return out, False
        if line is None:
            return out, True
        out.append(line)


def launch_once(c, job):
    """Run the launcher once. Returns (outcome dict, stalled)."""
    jid = job["id"]
    p = subprocess.Popen(LAUNCHER + [jid], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    store.update(c, jid, launcher_pid=p.pid)
    q, eq = queue.Queue(), queue.Queue()
    threading.Thread(target=_reader, args=(p.stdout, q), daemon=True).start()
    threading.Thread(target=_reader, args=(p.stderr, eq), daemon=True).start()
    lines, started, stalled, signalled = [], False, False, False
    events = os.path.join(folder(jid), "events.jsonl")
    last_size, last_change = -1, time.time()
    while p.poll() is None:
        time.sleep(POLL_S)
        new, _ = _lines(q); lines += new
        if not started and any('"started"' in l for l in new):
            started = True; last_change = time.time()
            store.update(c, jid, state="running", started=time.time(), reason=None)
        if started:
            try:
                size = os.path.getsize(events)
            except OSError:
                size = last_size
            if size != last_size:
                last_size, last_change = size, time.time()
                prog = adapters.progress(job["agent"], folder(jid))
                if prog:
                    store.update(c, jid, progress=prog)
            elif not signalled and time.time() - last_change > STALL_MIN * MINUTE:
                stalled = signalled = True
                p.send_signal(signal.SIGTERM)
        if not signalled and (store.get(c, jid) or {}).get("cancel"):
            signalled = True
            p.send_signal(signal.SIGTERM)
    try:
        p.wait(timeout=30)
    except subprocess.TimeoutExpired:
        p.kill()
    time.sleep(0.05)
    deadline = time.time() + 5
    done = False
    while not done and time.time() < deadline:
        new, done = _lines(q); lines += new
        if not done:
            time.sleep(0.05)
    err, _ = _lines(eq)
    outcome = None
    for l in reversed(lines):
        try:
            o = json.loads(l)
        except ValueError:
            continue
        if isinstance(o, dict) and "state" in o:
            outcome = o; break
    if outcome is None:
        outcome = {"state": "failed", "reason": "the launcher gave no answer: " + "".join(err).strip()[-300:]}
    outcome.setdefault("launcher_exit", p.returncode)
    return outcome, stalled


def run_job(c, job):
    jid = job["id"]
    log(f"job {jid}: {job['agent']} {job['mode']} for {job.get('client')}")
    try:
        stage(c, job)
    except RuntimeError as e:
        return finish(c, jid, {"state": "failed", "reason": str(e)})
    give_up = time.time() + MEMORY_WAIT_MIN * MINUTE
    while True:
        if (store.get(c, jid) or {}).get("cancel"):
            return finish(c, jid, {"state": "cancelled", "reason": "cancelled before it started"})
        store.update(c, jid, state="starting")
        outcome, stalled = launch_once(c, job)
        if outcome.get("state") != "waiting for memory":
            break
        why = (f"{outcome.get('available_mb')} MB free, {outcome.get('needed_mb')} MB needed"
               + (f"; other Claude/Codex processes hold {outcome['other_agents_mb']} MB" if outcome.get("other_agents_mb") else ""))
        if time.time() >= give_up:
            return finish(c, jid, {"state": "failed", "reason": f"not enough free memory for {MEMORY_WAIT_MIN} minutes ({why})"})
        cur = store.get(c, jid)
        store.update(c, jid, state="waiting for memory", reason=why, waiting_since=cur.get("waiting_since") or time.time())
        wake = time.time() + MEMORY_RETRY_MIN * MINUTE
        while time.time() < wake and not (store.get(c, jid) or {}).get("cancel"):
            time.sleep(min(POLL_S, max(0.01, wake - time.time())))
    if stalled and outcome.get("state") == "cancelled":
        outcome.update(state="timed out", reason=f"no output for {STALL_MIN} minutes, so it was stopped")
    return finish(c, jid, outcome)


def finish(c, jid, outcome):
    job = store.get(c, jid)
    prog = adapters.progress(job["agent"], folder(jid)) if os.path.isdir(folder(jid)) else ""
    store.update(c, jid, state=outcome.get("state", "failed"), reason=outcome.get("reason") or None, ended=time.time(),
                 exit_code=outcome.get("exit_code"), peak_memory_mb=outcome.get("peak_memory_mb"), cancel=0,
                 progress=prog or job.get("progress"), outcome=json.dumps(outcome))
    try:
        gateway("revoke", jid)
    except Exception as e:                       # the token also expires on its own (timeout + 10 minutes)
        log(f"job {jid}: could not revoke its token: {e}")
    d = os.path.join(store.STAGING, jid)
    if os.path.isdir(d):
        import shutil
        shutil.rmtree(d, ignore_errors=True)
    job = store.get(c, jid)
    propose(c, job)
    job = store.get(c, jid)
    if job["save_note"] and job["state"] in store.FINAL + (store.APPROVAL,):
        try:
            store.update(c, jid, note=save_note(job))
        except OSError as e:
            log(f"job {jid}: could not save its note: {e}")
    log(f"job {jid}: {job['state']}{' (' + job['reason'] + ')' if job.get('reason') else ''}")
    return store.get(c, jid)


def propose(c, job):
    """A done job: push its branches, then gather every held major step into one proposal. Any other end: drop them."""
    jid = job["id"]
    if job["state"] == "done" and job["mode"] == "edit" and job.get("repo"):
        src = inputs.repos().get(job["repo"])
        if src:
            try:
                pushed = publish.publish(c, job, folder(jid), src)
            except (RuntimeError, OSError, subprocess.SubprocessError) as e:
                pushed = [{"error": f"could not publish: {e}"}]
            store.update(c, jid, pushed=json.dumps(pushed))
            for p in pushed:
                log(f"job {jid}: " + (f"pushed {p['branch']}" + (f", draft PR {p['pr']}" if p.get("pr") else "")
                                      if "commits" in p and "error" not in p else f"not pushed: {p}"))
    held = store.steps(c, jid, "held")
    if not held:
        return
    if job["state"] != "done":
        c.execute("UPDATE steps SET state='dropped', result='the job did not finish' WHERE job_id=? AND state='held'", (jid,))
        return
    store.update(c, jid, state=store.APPROVAL, proposal=store.digest(held), proposed_at=time.time(),
                 reason=f"{len(held)} major step{'s' * (len(held) != 1)} waiting for a yes")


def save_note(job):
    """journal/pi-runs/<date>-<job>.md in the data folder: who asked, what ran, the answer."""
    res = results.build(job, folder(job["id"]), include_files=False)
    rel = f"journal/pi-runs/{job['id'][:8]}-{job['id']}.md"
    path = os.path.join(settings.ROOT, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    took = f"{(job['ended'] - job['started']) / 60:.1f} min" if job.get("started") and job.get("ended") else "-"
    text = (f"---\ntitle: Pi run {job['id']}\ntype: pi-run\ntags:\n- pi-run\n- {job['agent']}\n---\n\n"
            f"# Pi run {job['id']}\n\n- asked by: {job.get('client') or '?'}\n- agent: {job['agent']} ({job['mode']})\n"
            f"- state: {job['state']}{' (' + job['reason'] + ')' if job.get('reason') else ''}\n- took: {took}\n\n"
            f"## Task\n\n{job['task']}\n\n## Answer\n\n{res.get('answer') or '(none)'}\n")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return rel


def _is_launcher(pid, jid):
    try:
        cmd = open(f"/proc/{pid}/cmdline", "rb").read().split(b"\0")
    except OSError:
        return False
    return jid.encode() in cmd and any(os.path.basename(LAUNCHER[-1]).encode() in a for a in cmd)


def recover(c):
    """At start: a job that was starting or running when the worker stopped is marked interrupted; one that was waiting
    for memory goes back to the queue."""
    for job in [dict(r) for r in c.execute("SELECT * FROM jobs WHERE state IN ('starting', 'running', 'waiting for memory')")]:
        pid = job.get("launcher_pid")
        if pid and _is_launcher(pid, job["id"]):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        if job["state"] == "waiting for memory":
            store.update(c, job["id"], state="queued", reason=None)
            continue
        finish(c, job["id"], {"state": "failed", "reason": "interrupted: the worker restarted while this job was running"})


def main(argv):
    once = "--once" in argv
    c = store.connect()
    recover(c)
    log(f"agents worker: queue {store.DB}, job folders {RUNS}")
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    while not stop:
        job = store.claim_next(c)
        if job:
            run_job(c, job)
            if once:
                return 0
        elif once:
            return 0
        else:
            time.sleep(POLL_S * 2)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
