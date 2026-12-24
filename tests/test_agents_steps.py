"""Per-job rules, major-step proposals, agent_approve, agent_undo and the worker's branch pushes (build step 10).

The hub's guard is called the way the hub calls it; the worker runs as a subprocess against the fake launcher (see
test_agents.py); approvals and undo run in process. Note replays go to a stand-in for the notes service that acts on
the files directly."""
import json, os, subprocess, sys, time
import pytest

from test_agents import Pi

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the jobs worker is Linux only")


@pytest.fixture
def pi(tmp_path, monkeypatch):
    p = Pi(tmp_path, monkeypatch)
    from autograph.core import settings
    from autograph.connectors.autograph.agents import approvals, store, worker
    monkeypatch.setattr(settings, "ROOT", os.path.realpath(p.data))
    monkeypatch.setattr(settings, "PROJECT", "autograph")
    monkeypatch.setattr(store, "HOME", str(p.share / "agents"))
    monkeypatch.setattr(worker, "RUNS", str(p.runs))
    monkeypatch.setattr(worker, "gateway", lambda *a: {"token": "x" * 30, "token_id": "tjob"})
    for k, v in p.env.items():
        if k.startswith("AUTOGRAPH_AGENTS_"):
            monkeypatch.setenv(k, v)
    p.replays = []

    def replay(name, args):                    # the notes service, acting on files
        p.replays.append((name, args))
        src = p.data / args["identifier"]
        if name == "bm_delete":
            src.unlink()
        elif name == "bm_move":
            dest = p.data / args["destination"]; dest.parent.mkdir(parents=True, exist_ok=True); src.rename(dest)
        elif name == "bm_write":
            src.parent.mkdir(parents=True, exist_ok=True); src.write_text(args["content"])
        elif name == "bm_edit":
            src.write_text(src.read_text() + args.get("content", ""))
        return {"content": [{"type": "text", "text": f"{name} ok"}], "isError": False}
    monkeypatch.setattr(approvals, "notes_call", replay)
    return p


def running_job(pi, client="Claude", token="tjob", **kw):
    jid = pi.submit(**kw)
    pi.store.update(pi.db, jid, state="running", started=time.time(), token_id=token)
    pi.db.execute("UPDATE jobs SET client=? WHERE id=?", (client, jid))
    return jid


JOB_CTX = {"client": "pi-jobs", "token_id": "tjob", "scope": ["read", "write"]}


def write(pi, rel, text, tool="bm_write", **extra):
    """One note write by the job, the way the hub runs it: before(), the notes service, after()."""
    from autograph.connectors.autograph.agents import guard
    args = dict({"project": "autograph", "identifier": rel, "content": text}, **extra)
    if tool == "bm_edit":
        args["command"] = "append"
    verdict = guard.before(tool, args, JOB_CTX, "write")
    if verdict is None:
        f = pi.data / (rel if rel.endswith(".md") else rel + ".md")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text((f.read_text() if tool == "bm_edit" else "") + text)
        guard.after(tool, args, JOB_CTX, "write", True)
    return verdict


def finish(pi, jid, state="done"):
    from autograph.connectors.autograph.agents import worker
    return worker.finish(pi.db, jid, {"state": state})


# ---------- the hub's per-job rules ----------

def test_guard_claims_only_job_tokens_and_needs_a_running_job(pi):
    from autograph.connectors.autograph.agents import guard
    assert guard.claims(JOB_CTX) and not guard.claims({"client": "Claude", "token_id": "tjob"})
    v = guard.before("bm_read", {"identifier": "x"}, JOB_CTX, "read")
    assert v["isError"] and "no running job" in v["content"][0]["text"]
    jid = running_job(pi)
    assert guard.before("bm_read", {"identifier": "x"}, JOB_CTX, "read") is None
    pi.store.update(pi.db, jid, state="done")
    assert guard.before("bm_read", {}, JOB_CTX, "read")["isError"]           # a finished job's token gets nothing


def test_guard_counts_notes_and_holds_the_26th_meta_deletes_and_moves(pi):
    jid = running_job(pi)
    (pi.data / "keep.md").write_text("keep\n")
    for i in range(25):
        assert write(pi, f"notes/n{i}.md", f"note {i}\n") is None
    assert write(pi, "notes/n3", "again\n", tool="bm_edit") is None             # the same note again is not a new one
    v = write(pi, "notes/n25.md", "one too many\n")
    assert not v["isError"] and "major step 1" in v["content"][0]["text"] and "NOT run" in v["content"][0]["text"]
    assert not (pi.data / "notes" / "n25.md").exists()
    assert "major step 2" in write(pi, "_meta/jobs.toml", "x = 1\n")["content"][0]["text"]
    from autograph.connectors.autograph.agents import guard
    v = guard.before("bm_delete", {"project": "autograph", "identifier": "keep.md"}, JOB_CTX, "write")
    assert "major step 3" in v["content"][0]["text"] and (pi.data / "keep.md").exists()
    v = guard.before("bm_move", {"project": "autograph", "identifier": "keep.md", "destination": "archive/"}, JOB_CTX, "write")
    assert "move note keep.md to archive/keep.md" in v["content"][0]["text"]
    steps = pi.store.steps(pi.db, jid)
    assert [s["summary"].split(" (")[0] for s in steps] == ["bm_write on notes/n25.md", "bm_write on _meta/jobs.toml",
                                                            "delete note keep.md", "move note keep.md to archive/keep.md"]
    assert len(pi.store.changes(pi.db, jid)) == 25


@pytest.mark.parametrize("tool,args,why", [
    ("bm_write", {"project": "autograph", "title": "T", "directory": "x", "content": "c"}, "file path"),
    ("bm_write", {"project": "main", "identifier": "a.md", "content": "c"}, "project"),
    ("bm_write", {"project": "autograph", "identifier": "../outside.md", "content": "c"}, "bad note path"),
    ("bm_write", {"project": "autograph", "identifier": ".git/config", "content": "c"}, "bad note path"),
    ("bm_edit", {"project": "autograph", "identifier": "Some Title", "command": "append"}, "file path"),
    ("bm_delete", {"project": "autograph", "path": "notes", "recursive": True}, "whole folders"),
    ("contact_add", {"name": "x"}, "not available to jobs"),
    ("bm_project_create", {"name": "x"}, "not available to jobs"),
])
def test_guard_refuses_what_jobs_cant_do(pi, tool, args, why):
    from autograph.connectors.autograph.agents import guard
    running_job(pi)
    v = guard.before(tool, args, JOB_CTX, "write")
    assert v["isError"] and why in v["content"][0]["text"]


def test_a_failed_first_write_is_not_logged(pi):
    from autograph.connectors.autograph.agents import guard
    jid = running_job(pi)
    args = {"project": "autograph", "identifier": "x.md", "content": "c"}
    assert guard.before("bm_write", args, JOB_CTX, "write") is None
    guard.after("bm_write", args, JOB_CTX, "write", False)                     # the notes service said no
    assert pi.store.changes(pi.db, jid) == []


def test_hub_routes_job_tokens_through_the_guard(monkeypatch):
    pytest.importorskip("fastapi"); pytest.importorskip("httpx")
    import test_services as ts
    from autograph.core import mcp
    import importlib
    hub = importlib.import_module("autograph.services.hub.app")
    peek = mcp.tool("demo_peek", "Peek", "Reads.", {"q": {"type": "string"}})
    monkeypatch.setattr(hub, "TOOLS", {"demo_peek": (peek, lambda a: {"got": a.get("q")}, "demo")})
    monkeypatch.setattr(hub.httpx, "AsyncClient", ts.client_for(ts.notes_app()))
    monkeypatch.setattr(hub, "NOTES", "http://loopback")
    seen = []

    class G:
        claims = staticmethod(lambda ctx: ctx.get("client") == "pi-jobs")
        @staticmethod
        def before(name, args, ctx, need):
            seen.append(("before", name, need))
            return mcp.text_result("held") if name == "bm_delete" else None
        @staticmethod
        def after(name, args, ctx, need, ok):
            seen.append(("after", name, ok))
    monkeypatch.setattr(hub, "GUARDS", [G])
    job = {"X-Autograph-Scope": "read write", "X-Autograph-Client": "pi-jobs", "X-Autograph-Token-Id": "tjob"}
    r = ts.call(hub.app, "/mcp", ts.tools_call("bm_write", {"identifier": "a.md"}), job)
    assert r.json()["result"] == {"echo": "bm_write"}
    assert ts.call(hub.app, "/mcp", ts.tools_call("bm_delete"), job).json()["result"]["content"][0]["text"] == "held"
    ts.call(hub.app, "/mcp", ts.tools_call("demo_peek", {"q": "z"}), job)
    assert seen == [("before", "bm_write", "write"), ("after", "bm_write", True), ("before", "bm_delete", "write"),
                    ("before", "demo_peek", "read"), ("after", "demo_peek", True)]
    batch = [ts.tools_call("bm_read"), ts.tools_call("bm_write")]
    assert "one at a time" in ts.call(hub.app, "/mcp", batch, job).json()["error"]["message"]
    seen.clear()
    ts.call(hub.app, "/mcp", ts.tools_call("bm_write"), {"X-Autograph-Scope": "read write", "X-Autograph-Client": "Claude"})
    assert seen == []                                                           # apps' own calls are not the guard's

    class Broken(G):
        @staticmethod
        def before(*a):
            raise RuntimeError("boom")
    monkeypatch.setattr(hub, "GUARDS", [Broken])
    r = ts.call(hub.app, "/mcp", ts.tools_call("bm_write"), job).json()["result"]
    assert r["isError"] and "refused" in r["content"][0]["text"]               # fails closed


def test_no_app_can_register_as_the_job_client(tmp_path, monkeypatch):
    pytest.importorskip("fastapi"); pytest.importorskip("webauthn")
    import importlib, test_services as ts
    monkeypatch.setenv("AUTOGRAPH_AUTH_DB", str(tmp_path / "auth.db"))
    monkeypatch.setenv("AUTOGRAPH_ISSUER", "https://example.test/autograph")
    monkeypatch.setenv("AUTOGRAPH_RP_ID", "example.test"); monkeypatch.setenv("AUTOGRAPH_ORIGINS", "https://example.test")
    for m in [m for m in sys.modules if m.startswith("autograph.services.gateway")]:
        monkeypatch.delitem(sys.modules, m)
    gw = importlib.import_module("autograph.services.gateway.app")
    path = next(r.path for r in gw.app.routes if getattr(r, "endpoint", None) is gw.register)
    for name in ("pi-jobs", " PI-JOBS ", "pi-jobs\n"):
        r = ts.call(gw.app, path, {"client_name": name, "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]})
        assert r.status_code == 400 and "reserved" in r.text, (name, r.status_code, r.text)


def test_hub_loads_the_agents_guard():
    from autograph.core import manifest
    import importlib
    hub = importlib.import_module("autograph.services.hub.app")
    assert any(g.__name__.endswith("agents.guard") for g in hub.load_guards())
    assert manifest.problems(manifest.find("autograph-agents")) == []


def test_succeeded_reads_json_and_sse():
    from autograph.core import mcp
    ok = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"content": [], "isError": False}})
    bad = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"content": [], "isError": True}})
    assert mcp.succeeded(ok) and not mcp.succeeded(bad) and mcp.succeeded(f"event: message\ndata: {ok}\n\n", "text/event-stream")
    assert not mcp.succeeded("nope") and not mcp.succeeded(json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"message": "x"}}))


# ---------- proposals, approval, undo ----------

def setup_held(pi):
    from autograph.connectors.autograph.agents import guard
    (pi.data / "old.md").write_text("old\n")
    (pi.data / "edited.md").write_text("before\n")
    (pi.data / "moved.md").write_text("moved\n")
    jid = running_job(pi)
    write(pi, "new.md", "brand new\n")
    write(pi, "edited.md", " plus job\n", tool="bm_edit")
    guard.before("bm_delete", {"project": "autograph", "identifier": "old.md"}, JOB_CTX, "write")
    guard.before("bm_move", {"project": "autograph", "identifier": "moved.md", "destination": "archive/moved.md"}, JOB_CTX, "write")
    return jid


def test_a_finished_job_with_held_steps_waits_for_one_yes(pi):
    from autograph.connectors.autograph.agents import tools
    jid = setup_held(pi)
    job = finish(pi, jid)
    assert job["state"] == "waiting for approval" and job["proposal"] and "2 major steps" in job["reason"]
    r = tools.result({"job_id": jid})
    assert [s["summary"] for s in r["waiting_steps"]] == ["delete note old.md", "move note moved.md to archive/moved.md"]
    assert r["proposal"]["id"] == job["proposal"] and r["proposal"]["expires_in_hours"] == 24.0
    assert {c["path"] for c in r["notes_changed"]} == {"new.md", "edited.md"}
    assert (pi.data / "old.md").exists() and pi.replays == []                 # nothing held has run
    with pytest.raises(PermissionError, match="only the app that asked"):
        tools.approve({"job_id": jid}, {"client": "ChatGPT"})
    with pytest.raises(PermissionError, match="not the proposal"):
        tools.approve({"job_id": jid, "proposal": "pdeadbeef"}, {"client": "Claude"})
    out = tools.approve({"job_id": jid, "proposal": job["proposal"]}, {"client": "Claude"})
    assert [x["state"] for x in out["ran"]] == ["ran", "ran"] and out["approved_by"] == "Claude"
    assert [n for n, _ in pi.replays] == ["bm_delete", "bm_move"]
    assert pi.replays[1][1] == {"project": "autograph", "identifier": "moved.md", "destination": "archive/moved.md"}
    assert not (pi.data / "old.md").exists() and (pi.data / "archive" / "moved.md").exists()
    assert pi.job(jid)["state"] == "done" and "approved by Claude" in pi.job(jid)["reason"]
    with pytest.raises(PermissionError, match="runs once"):
        tools.approve({"job_id": jid}, {"client": "Claude"})
    u = tools.undo({"job_id": jid})                                            # undo covers approved note steps too
    assert set(u["restored"]) == {"edited.md", "old.md", "moved.md"} and set(u["removed"]) == {"new.md", "archive/moved.md"}
    assert (pi.data / "old.md").read_text() == "old\n" and (pi.data / "edited.md").read_text() == "before\n"
    assert (pi.data / "moved.md").read_text() == "moved\n" and not (pi.data / "new.md").exists()
    assert not (pi.data / "archive" / "moved.md").exists()


def test_a_note_changed_after_the_proposal_stops_the_whole_approval(pi):
    from autograph.connectors.autograph.agents import tools
    jid = setup_held(pi)
    finish(pi, jid)
    (pi.data / "moved.md").write_text("someone edited this\n")
    with pytest.raises(RuntimeError, match="moved.md changed since the proposal"):
        tools.approve({"job_id": jid}, {"client": "Claude"})
    assert pi.replays == [] and (pi.data / "old.md").exists()                # step 1 did not run either
    assert pi.job(jid)["state"] == "waiting for approval"


def test_an_expired_approval_is_refused(pi):
    from autograph.connectors.autograph.agents import tools
    jid = setup_held(pi)
    finish(pi, jid)
    pi.store.update(pi.db, jid, proposed_at=time.time() - 25 * 3600)
    with pytest.raises(PermissionError, match="expired"):
        tools.approve({"job_id": jid}, {"client": "Claude"})
    assert pi.replays == [] and pi.job(jid)["state"] == "done" and "expired" in pi.job(jid)["reason"]
    assert {s["state"] for s in pi.store.steps(pi.db, jid)} == {"expired"}


def test_undo_skips_notes_changed_since_and_drops_waiting_steps(pi):
    from autograph.connectors.autograph.agents import tools
    jid = setup_held(pi)
    finish(pi, jid)
    (pi.data / "edited.md").write_text("the owner's own edit\n")
    u = tools.undo({"job_id": jid})
    assert u["removed"] == ["new.md"] and u["skipped"][0]["path"] == "edited.md" and u["steps_dropped"] == 2
    assert (pi.data / "edited.md").read_text() == "the owner's own edit\n"
    assert pi.job(jid)["state"] == "done" and pi.job(jid)["undone_at"]
    with pytest.raises(ValueError, match="no major steps waiting"):
        tools.approve({"job_id": jid}, {"client": "Claude"})


def test_a_job_that_fails_drops_its_held_steps(pi):
    jid = setup_held(pi)
    assert finish(pi, jid, state="failed")["state"] == "failed"
    assert {s["state"] for s in pi.store.steps(pi.db, jid)} == {"dropped"}


def test_reaper_expires_and_forgets(pi, monkeypatch):
    from autograph.connectors.autograph.agents import cli
    monkeypatch.setattr(cli, "doctor", lambda quiet=False: 0)
    monkeypatch.setattr(cli, "_worker_running", lambda: True)
    jid = setup_held(pi)
    finish(pi, jid)
    old = pi.submit(); pi.store.update(pi.db, old, state="done", ended=time.time() - 91 * 86400)
    stuck = running_job(pi, token="t2"); pi.store.update(pi.db, stuck, started=time.time() - 2 * 3600, launcher_pid=None)
    assert cli.reap(now=time.time() + 25 * 3600) == 0
    assert pi.job(jid)["state"] == "done" and "expired" in pi.job(jid)["reason"]
    assert pi.job(old) is None and pi.job(stuck)["state"] == "failed" and "stalled" in pi.job(stuck)["reason"]


# ---------- the worker's pushes ----------

def make_repo(pi, mp):
    origin = pi.tmp / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    src = pi.tmp / "src"
    subprocess.run(["git", "clone", "-q", str(origin), str(src)], check=True, capture_output=True)
    g = ["git", "-C", str(src), "-c", "user.email=t@example.test", "-c", "user.name=t"]
    subprocess.run(g + ["checkout", "-qb", "main"], check=True)
    (src / "a.txt").write_text("a\n"); subprocess.run(g + ["add", "a.txt"], check=True)
    subprocess.run(g + ["commit", "-qm", "first"], check=True); subprocess.run(g + ["push", "-q", "-u", "origin", "main"], check=True)
    subprocess.run(["git", "-C", str(src), "remote", "set-head", "origin", "main"], check=True)
    url = "https://github.com/o/r.git"                     # what the worker sees; git maps it back to the local origin
    subprocess.run(["git", "-C", str(src), "remote", "set-url", "origin", url], check=True)
    for k, v in (("GIT_CONFIG_COUNT", "1"), ("GIT_CONFIG_KEY_0", f"url.{origin}.insteadOf"), ("GIT_CONFIG_VALUE_0", url)):
        pi.env[k] = v; mp.setenv(k, v)
    gh = pi.tmp / "bin" / "gh"; log = pi.tmp / "gh.log"
    gh.write_text(f'#!/bin/sh\necho "$@" >> {log}\necho https://github.com/o/r/pull/7\n'); gh.chmod(0o755)
    for k, v in (("AUTOGRAPH_AGENTS_REPOS", f"demo={src}"), ("AUTOGRAPH_AGENTS_GH", str(gh))):
        pi.env[k] = v; mp.setenv(k, v)
    return origin, src, log


def heads(origin):
    out = subprocess.run(["git", "-C", str(origin), "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads"],
                         capture_output=True, text=True, check=True).stdout
    return dict(l.split() for l in out.splitlines())


def test_branch_pushes_draft_pr_and_a_held_push_to_main(pi, monkeypatch):
    from autograph.connectors.autograph.agents import tools
    origin, src, ghlog = make_repo(pi, monkeypatch)
    before = heads(origin)
    a = pi.submit("COMMIT BRANCH feature COMMIT", agent="codex", mode="edit", inputs=[{"from": "repo", "name": "demo"}], repo="demo")
    pi.worker()
    job = pi.job(a)
    assert job["state"] == "waiting for approval", job["reason"]
    pushed = json.loads(job["pushed"])
    assert pushed[0]["branch"] == f"pi-run/{a}/feature" and pushed[0]["pr"], pushed
    assert pushed[0]["pr"] == "https://github.com/o/r/pull/7"
    h = heads(origin)
    assert h["main"] == before["main"] and h[f"pi-run/{a}/feature"] == pushed[0]["commit"]     # main untouched
    assert "--draft" in ghlog.read_text()
    r = tools.result({"job_id": a})
    step = r["waiting_steps"][0]
    assert step["kind"] == "push" and "to main of demo" in step["summary"]
    clone = pi.runs / a / "work" / "demo"
    sha = subprocess.run(["git", "-C", str(clone), "rev-parse", "main"], capture_output=True, text=True).stdout.strip()
    # a commit changed after the proposal: refused, nothing pushed
    g = ["git", "-C", str(clone), "-c", "user.email=j@example.test", "-c", "user.name=j"]
    subprocess.run(g + ["checkout", "-q", "main"], check=True)
    subprocess.run(g + ["commit", "-q", "--allow-empty", "-m", "sneaky"], check=True)
    with pytest.raises(RuntimeError, match="changed since the proposal"):
        tools.approve({"job_id": a}, {"client": "Claude"})
    assert heads(origin)["main"] == before["main"]
    subprocess.run(["git", "-C", str(clone), "reset", "-q", "--hard", sha], check=True)
    out = tools.approve({"job_id": a, "proposal": r["proposal"]["id"]}, {"client": "Claude"})
    assert out["ran"][0]["state"] == "ran", out
    assert heads(origin)["main"] == sha
    u = tools.undo({"job_id": a})
    assert f"pi-run/{a}/feature" not in heads(origin) and "closed its draft PR" in u["branches"][0]
    assert "pr close https://github.com/o/r/pull/7" in ghlog.read_text() and "not reversed" in u["not_undone"][0]


def test_a_job_on_a_branch_only_needs_no_yes(pi, monkeypatch):
    origin, src, _ = make_repo(pi, monkeypatch)
    pi.env["AUTOGRAPH_AGENTS_GH"] = "off"
    a = pi.submit("BRANCH fix COMMIT", agent="claude", mode="edit", inputs=[{"from": "repo", "name": "demo"}], repo="demo")
    pi.worker()
    job = pi.job(a)
    assert job["state"] == "done", job["reason"]
    p = json.loads(job["pushed"])[0]
    assert p["branch"] == f"pi-run/{a}/fix" and p["pr"] is None and "PRs are off" in p["pr_note"]
    assert f"pi-run/{a}/fix" in heads(origin)
