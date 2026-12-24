"""Running a job's held major steps once the owner says yes (agent_approve), and undoing a job (agent_undo).

An approval runs exactly the steps the proposal showed, once, within APPROVAL_HOURS, and only for the app that asked
for the job. Before anything runs, every step is checked against what it was proposed on: a note must still be the
revision the job saw, a commit must still be the commit shown. If one check fails nothing runs. Each step and its
result are logged with the approving app and the time. It can't prove a person said yes: the chat is trusted for that.

Note steps are replayed on the notes service with the exact arguments the job sent (and logged for undo first); a push
to the default branch goes through publish.push_default."""
import json, os, time

from autograph.core import mcp

from . import inputs, notes, publish, store

NOTES_URL = (os.environ.get("AUTOGRAPH_NOTES_URL") or "http://127.0.0.1:8765").rstrip("/") + "/mcp"


def notes_call(name, arguments):
    """Replay one note tool call on the notes service (tests replace this)."""
    return mcp.call_service(NOTES_URL, name, arguments)


def expire(c, now=None):
    """Proposals older than APPROVAL_HOURS: their steps never run. Returns the job ids."""
    now = now or time.time()
    cut = now - store.APPROVAL_HOURS * 3600
    ids = [r[0] for r in c.execute("SELECT id FROM jobs WHERE state=? AND proposed_at < ?", (store.APPROVAL, cut))]
    for jid in ids:
        c.execute("UPDATE steps SET state='expired', result='no yes within 24 hours' WHERE job_id=? AND state='held'", (jid,))
        store.update(c, jid, state="done", reason=f"approval expired: the major steps did not run (no yes within {store.APPROVAL_HOURS} hours)")
    return ids


def _check(folder, step):
    d = step["detail"]
    if step["kind"] == "push":
        publish.check_default(folder, step)
    elif step["kind"] == "note":
        if notes.digest(notes.read(d["paths"][0])) != d.get("checksum"):
            raise RuntimeError(f"step {step['n']}: {d['paths'][0]} changed since the proposal")
        if d["tool"] == "bm_move" and os.path.exists(notes.full(d["paths"][1])):
            raise RuntimeError(f"step {step['n']}: {d['paths'][1]} exists now")
    else:
        raise RuntimeError(f"step {step['n']}: unknown kind {step['kind']!r}")


def _run(c, job, folder, step):
    d = step["detail"]
    if step["kind"] == "push":
        src = inputs.repos().get(d["repo"])
        if not src:
            raise RuntimeError(f"repo {d['repo']} is no longer set up")
        return publish.push_default(job, folder, src, step)
    for p in d["paths"]:
        notes.snapshot(c, job["id"], p)
    try:
        res = notes_call(d["tool"], d["arguments"])
    finally:
        for p in d["paths"]:
            notes.settle(c, job["id"], p, True)
    text = " ".join(x.get("text", "") for x in (res or {}).get("content") or [] if isinstance(x, dict))[:300]
    if (res or {}).get("isError"):
        raise RuntimeError(text or f"{d['tool']} failed")
    return text or "done"


def approve(c, job, folder, context, proposal=None, now=None):
    now = now or time.time()
    jid = job["id"]
    expire(c, now)
    job = store.get(c, jid)
    if job["state"] != store.APPROVAL:
        done = store.steps(c, jid)
        if any(s["state"] == "ran" or s["state"] == "failed" for s in done):
            raise PermissionError(f"job {jid}'s steps were already approved (at {time.strftime('%Y-%m-%d %H:%M', time.localtime(job['approved_at'] or 0))}); "
                                  "an approval runs once")
        if any(s["state"] == "expired" for s in done):
            raise PermissionError(f"job {jid}'s approval expired: nothing ran. Submit the job again if it is still wanted")
        raise ValueError(f"job {jid} has no major steps waiting (it is {job['state']})")
    if (context or {}).get("client") != job.get("client"):
        raise PermissionError(f"only the app that asked for this job ({job.get('client')}) can approve its steps")
    held = store.steps(c, jid, "held")
    if store.digest(held) != job["proposal"] or (proposal and proposal != job["proposal"]):
        raise PermissionError("the steps waiting are not the proposal that was shown; nothing ran")
    for s in held:                                   # everything is checked before anything runs
        _check(folder, s)
    store.update(c, jid, approved_at=now, approved_by=(context or {}).get("client"))
    ran = []
    for s in held:
        try:
            out, state = _run(c, job, folder, s), "ran"
        except Exception as e:
            out, state = f"{type(e).__name__}: {str(e)[:300]}", "failed"
        c.execute("UPDATE steps SET state=?, result=? WHERE job_id=? AND n=?", (state, out, jid, s["n"]))
        ran.append({"step": s["n"], "summary": s["summary"], "state": state, "result": out})
    bad = sum(1 for r in ran if r["state"] == "failed")
    store.update(c, jid, state="done", reason=f"approved by {(context or {}).get('client')}: {len(ran) - bad} step(s) ran"
                 + (f", {bad} failed" if bad else ""))
    return ran


def undo(c, job):
    """Put back the job's notes, delete the branches it pushed (closing their draft PRs), drop steps still waiting."""
    jid = job["id"]
    if job["state"] in store.WAITING + store.ACTIVE:
        raise ValueError(f"job {jid} is {job['state']}: cancel it first (agent_cancel), then undo")
    out = notes.undo(c, jid)
    out["branches"] = [m for m in (publish.unpublish(p) for p in json.loads(job.get("pushed") or "[]")) if m]
    dropped = c.execute("UPDATE steps SET state='dropped', result='undone before approval' WHERE job_id=? AND state='held'", (jid,)).rowcount
    out["steps_dropped"] = dropped
    pushed_main = [s["summary"] for s in store.steps(c, jid) if s["kind"] == "push" and s["state"] == "ran"]
    if pushed_main:
        out["not_undone"] = [f"approved earlier, not reversed here: {s} (revert it with a new commit)" for s in pushed_main]
    upd = {"undone_at": time.time(), "undo": json.dumps(out)}
    if job["state"] == store.APPROVAL:
        upd.update(state="done", reason="undone before approval")
    store.update(c, jid, **upd)
    return out
