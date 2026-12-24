"""The hub's per-job rules (`guard = "guard"` in connector.toml; contract in autograph/core/mcp.py).

A job reaches notes and other Autograph tools with its own token (client pi-jobs). For every tool call made with one,
the hub asks before() first and tells after() how it went. The rules come from the call itself, never from the
agent's words:

  reads                                  pass
  bm_write / bm_edit, up to 25 notes     pass; the note as it was is kept first, so agent_undo can put it back
  bm_delete, bm_move                     held as a major step for the owner's yes (it does not run now)
  a 26th note, anything under _meta/     held the same way
  any other change (other connectors' write tools, folder deletes, notes in other projects)   refused

A held step answers the agent at once ("held for the owner's yes; carry on"), so the job finishes everything else and
ends with all its major steps in one proposal. A token whose job is not running gets nothing."""
import os

from . import notes, store

JOB_CLIENT = "pi-jobs"
NOTE_WRITES = ("bm_write", "bm_edit")
NOTE_MAJOR = ("bm_delete", "bm_move")


def _db():
    return store.connect()


def claims(context):
    """True for calls made with a job token: the hub then routes every one of them through before() and after()."""
    return (context or {}).get("client") == JOB_CLIENT


def _answer(text, error=False):
    return {"content": [{"type": "text", "text": text}], "isError": error}


def _job(c, context):
    job = store.by_token(c, (context or {}).get("token_id"))
    if not job or job["state"] not in store.ACTIVE:
        return None
    return job


def _held(c, job, kind, summary, detail):
    n = store.hold(c, job["id"], kind, summary, detail)
    return _answer(f"Held as major step {n}, waiting for the owner's yes: {summary}. It has NOT run. Carry on with the "
                   "rest of the task, and say in your final answer which steps you held and why.")


def before(name, arguments, context, need):
    """None to let the call through; otherwise the MCP result to answer with instead."""
    c = _db()
    job = _job(c, context)
    if job is None:
        return _answer("this job token belongs to no running job", error=True)
    if need == "read":
        return None
    args = dict(arguments or {})
    try:
        if name in NOTE_WRITES:
            rel = notes.rel_path(args, must_exist=name == "bm_edit")
            if rel.startswith(notes.META):
                return _held(c, job, "note", f"{name} on {rel} (a settings file under _meta/)",
                             {"tool": name, "arguments": args, "paths": [rel], "checksum": notes.digest(notes.read(rel))})
            if not notes.touched(c, job["id"], rel) and notes.count(c, job["id"]) >= notes.MAX_CHANGES:
                return _held(c, job, "note", f"{name} on {rel} (more than {notes.MAX_CHANGES} notes changed in one job)",
                             {"tool": name, "arguments": args, "paths": [rel], "checksum": notes.digest(notes.read(rel))})
            notes.snapshot(c, job["id"], rel)
            return None
        if name in NOTE_MAJOR:
            if args.get("path") or args.get("recursive") or args.get("destination_project"):
                raise notes.Refused("jobs can't delete or move whole folders, or move notes between projects")
            rel = notes.rel_path(args, must_exist=True)
            paths, summary = [rel], f"delete note {rel}"
            if name == "bm_move":
                dest = (args.get("destination") or "").strip()
                if dest.endswith("/"):
                    dest += os.path.basename(rel)
                dest = notes.rel_path({"identifier": dest, "project": args.get("project")}, must_exist=False)
                if os.path.exists(notes.full(dest)):
                    raise notes.Refused(f"{dest} already exists")
                paths, summary = [rel, dest], f"move note {rel} to {dest}"
            return _held(c, job, "note", summary, {"tool": name, "arguments": args, "paths": paths,
                                                    "checksum": notes.digest(notes.read(rel))})
    except notes.Refused as e:
        return _answer(str(e), error=True)
    return _answer(f"{name} is not available to jobs: a job changes notes with bm_write and bm_edit only "
                   "(deleting or moving notes waits for the owner's yes)", error=True)


def after(name, arguments, context, need, ok):
    if name not in NOTE_WRITES or need == "read":
        return
    c = _db()
    job = store.by_token(c, (context or {}).get("token_id"))
    if not job:
        return
    try:
        rel = notes.rel_path(dict(arguments or {}), must_exist=False)
    except notes.Refused:
        return
    notes.settle(c, job["id"], rel, ok)
