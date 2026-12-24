"""The agents connector: queue, worker, tools and the launcher's own code, with fake agent programs.

The worker runs as a real subprocess (`autograph run autograph-agents worker --once`) against a fake launcher, which is
the real launcher's code run unprivileged (tests/fixtures/agents/fake_launch.py). Times are shrunk: a "minute" is 0.3 s
for the worker's stall and memory waits, and 2 s for a job's own time limit."""
import importlib.machinery, importlib.util, json, os, signal, sqlite3, subprocess, sys, time
import pytest

from conftest import REPO

FIX = os.path.join(REPO, "tests", "fixtures", "agents")
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the jobs worker is Linux only")


def load_launcher():
    path = os.path.join(REPO, "deploy", "linux", "agents", "autograph-agent-launch")
    loader = importlib.machinery.SourceFileLoader("autograph_agent_launch", path)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    return mod


L = load_launcher()


class Pi:
    """An isolated setup: data folder, share (queue + staging), job folders, gateway auth DB, fake agents."""

    def __init__(self, tmp, monkeypatch):
        self.tmp = tmp
        for d in ("data", "share", "runs", "config", "bin"):
            (tmp / d).mkdir()
        self.share, self.runs, self.data = tmp / "share", tmp / "runs", tmp / "data"
        for kind in ("claude", "codex"):
            exe = tmp / "bin" / kind
            exe.write_text(f'#!/bin/sh\nexec {sys.executable} {FIX}/fake_agent.py {kind} "$@"\n'); exe.chmod(0o755)
        self.mem = tmp / "mem"; self.mem.write_text("4000")
        self.conf = tmp / "launch.conf"
        self.conf.write_text("\n".join(f"{k} = {v}" for k, v in {
            "queue_db": self.share / "agents" / "queue.db", "staging": self.share / "agents" / "staging", "runs": self.runs,
            "claude": tmp / "bin" / "claude", "codex": tmp / "bin" / "codex", "min_free_mb": 1000, "memory_max": "400M",
            "seconds_per_minute": 2, "socat": "/bin/true"}.items()))
        self.auth = tmp / "auth.db"
        from autograph.services.gateway import store as gstore
        self.gstore = gstore
        c = sqlite3.connect(self.auth); c.executescript(gstore.SCHEMA)
        c.execute("INSERT INTO tokens(hash,kind,client_id,scope,expires,family,created) VALUES('x','refresh','claude',"
                  "'autograph:read autograph:write autograph:run',?, 'fam-caller', ?)", (int(time.time()) + 3600, int(time.time())))
        c.commit(); c.close()
        self.caller = gstore.token_id("fam-caller")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("AUTOGRAPH_")}
        self.env.update(AUTOGRAPH_DIR=str(self.data), AUTOGRAPH_SHARE=str(self.share), AUTOGRAPH_STATE=str(tmp / "state"),
                        AUTOGRAPH_CONFIG=str(tmp / "config"), AUTOGRAPH_AUTH_DB=str(self.auth), PYTHONPATH=REPO,
                        AUTOGRAPH_AGENTS_LAUNCHER=f"{sys.executable} {FIX}/fake_launch.py", AUTOGRAPH_AGENTS_RUNS=str(self.runs),
                        AUTOGRAPH_AGENTS_MINUTE="0.3", AUTOGRAPH_AGENTS_POLL="0.1", FAKE_MEM_FILE=str(self.mem), FAKE_LAUNCH_CONFIG=str(self.conf),
                        FAKE_MEMORY_LIMITS="1")
        from autograph.connectors.autograph.agents import store
        self.store = store
        monkeypatch.setattr(store, "DB", str(self.share / "agents" / "queue.db"))
        monkeypatch.setattr(store, "STAGING", str(self.share / "agents" / "staging"))
        self.db = store.connect()

    def submit(self, task="hello", agent="claude", mode="read", inputs=(), timeout_min=20, save_note=False, repo=None):
        return self.store.submit(self.db, agent, mode, task, list(inputs), timeout_min, save_note, "Claude",
                                 "read run write", self.caller, repo)

    def worker(self, *extra, wait=True, env=None):
        cmd = [sys.executable, "-m", "autograph.cli", "run", "autograph-agents", "worker", "--once", *extra]
        p = subprocess.Popen(cmd, env=dict(self.env, **(env or {})), cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if wait:
            out, _ = p.communicate(timeout=120)
            assert p.returncode == 0, out
            return out
        return p

    def job(self, jid):
        return self.store.get(self.db, jid)

    def wait_state(self, jid, states, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            if self.job(jid)["state"] in states:
                return self.job(jid)
            time.sleep(0.05)
        raise AssertionError(f"{jid} stayed {self.job(jid)['state']}")

    def answer(self, jid):
        from autograph.connectors.autograph.agents import results
        return results.build(self.job(jid), str(self.runs / jid))


@pytest.fixture
def pi(tmp_path, monkeypatch):
    return Pi(tmp_path, monkeypatch)


# ---------- the launcher's own code ----------

def test_launcher_builds_fixed_command_lines():
    cfg = dict(L.DEFAULTS, claude="/opt/agents/claude/1/claude", codex="/opt/agents/codex/1/codex", runs="/srv/agent-runs")
    p = L.Paths(cfg, "20261224-010203-abcd")
    for mode in ("read", "edit"):
        job = {"id": "20261224-010203-abcd", "agent": "claude", "mode": mode, "task": "secret task", "timeout_min": 5, "repo": None}
        a = L.build_argv(cfg, job, p)
        assert a[:2] == ["/opt/agents/claude/1/claude", "-p"] and "secret task" not in a
        assert a[a.index("--permission-mode") + 1] == "dontAsk" and a[a.index("--setting-sources") + 1] == ""
        assert "--strict-mcp-config" in a and "--no-session-persistence" in a and a[a.index("--max-turns") + 1] == "40"
        assert ("Bash" in a[a.index("--allowedTools") + 1]) == (mode == "edit")
        assert a[a.index("--disallowedTools") + 1] == "WebFetch,WebSearch"
        s = L.claude_settings(cfg, job, p)
        assert s["sandbox"]["enabled"] and s["sandbox"]["network"]["allowedDomains"] == [] and not s["sandbox"]["allowUnsandboxedCommands"]
        assert ("Bash(git push:*)" in s["permissions"]["deny"]) == (mode == "edit")
        job["agent"] = "codex"
        a = L.build_argv(cfg, job, p)
        assert a[1:3] == ["-a", "never"] and a.index("-s") < a.index("exec") and a[-1] == "-"
        assert a[a.index("-s") + 1] == ("workspace-write" if mode == "edit" else "read-only")
        assert "--ignore-user-config" in a and "--ephemeral" in a and a[a.index("-C") + 1] == p.work
        assert 'web_search="disabled"' in a and "secret task" not in a
    assert "${AUTOGRAPH_JOB_TOKEN}" in json.dumps(L.mcp_config(cfg))            # the token itself is never in a file the job can read


def test_launcher_refuses_bad_ids_and_jobs_not_ready(tmp_path):
    cfg = dict(L.DEFAULTS, queue_db=str(tmp_path / "q.db"))
    lx = L.Launcher(cfg)
    for bad in ("", "../etc", "20261224-010203-ABCD", "20261224-010203-abcd x", "20261224-010203-abcd\n"):
        with pytest.raises(L.Refused):
            lx.launch(bad)
    c = sqlite3.connect(cfg["queue_db"])
    c.execute("CREATE TABLE jobs(id, agent, mode, task, timeout_min, state, repo)")
    c.execute("INSERT INTO jobs VALUES('20261224-010203-abcd','claude','read','t',5,'queued',NULL)"); c.commit()
    with pytest.raises(L.Refused, match="not ready"):
        L.read_job(cfg, "20261224-010203-abcd")
    c.execute("UPDATE jobs SET state='starting', agent='bash'"); c.commit()
    with pytest.raises(L.Refused, match="unknown agent"):
        L.read_job(cfg, "20261224-010203-abcd")
    c.execute("UPDATE jobs SET agent='codex', timeout_min=61"); c.commit()
    with pytest.raises(L.Refused, match="timeout"):
        L.read_job(cfg, "20261224-010203-abcd")


def test_launcher_never_follows_symlinks(tmp_path):
    (tmp_path / "j" / "in").mkdir(parents=True)
    (tmp_path / "secret").write_text("root only")
    os.symlink(tmp_path / "secret", tmp_path / "j" / "in" / "x.txt")
    os.symlink(tmp_path / "j", tmp_path / "link")
    with pytest.raises(OSError):
        L.read_beneath(str(tmp_path), "j", "in", "x.txt")
    with pytest.raises(OSError):
        L.read_beneath(str(tmp_path), "link", "in", "y")
    with pytest.raises(L.Refused):
        L.read_beneath(str(tmp_path), "..", "secret")


def test_launcher_maps_unit_results():
    assert L.state_from_unit("success", 0, False) == ("done", "")
    assert L.state_from_unit("timeout", -1, False)[0] == "timed out"
    assert L.state_from_unit("oom-kill", -1, False) == ("failed", "stopped at the job's memory cap")
    assert L.state_from_unit("exit-code", 3, False) == ("failed", "the agent exited with code 3")
    assert L.state_from_unit("success", 0, True)[0] == "cancelled"


def test_launcher_refuses_edit_jobs_without_memory_limits(monkeypatch, tmp_path):
    monkeypatch.setattr(L, "memory_limits_on", lambda: False)
    with pytest.raises(L.Refused, match="memory limits"):
        L.gates(dict(L.DEFAULTS, claude=sys.executable), {"agent": "claude", "mode": "edit"})
    monkeypatch.setattr(L, "memory_limits_on", lambda: True)
    with pytest.raises(L.Refused, match="socat"):
        L.gates(dict(L.DEFAULTS, claude=sys.executable, socat=str(tmp_path / "none")), {"agent": "claude", "mode": "edit"})
    L.gates(dict(L.DEFAULTS, codex=sys.executable), {"agent": "codex", "mode": "read"})


# ---------- queue ----------

def test_queue_order_and_result_shape(pi):
    ids = [pi.submit(f"job {i}", agent=("claude", "codex")[i % 2]) for i in range(3)]
    assert [pi.store.position(pi.db, pi.job(j)) for j in ids] == [1, 2, 3]
    for _ in ids:
        pi.worker()
    jobs = [pi.job(j) for j in ids]
    assert [j["state"] for j in jobs] == ["done"] * 3
    assert [j["started"] for j in jobs] == sorted(j["started"] for j in jobs)
    r = pi.answer(ids[1])
    assert {"job_id", "state", "agent", "asked_by", "limits", "answer", "files_out", "changed", "log_tail", "waiting_steps", "about"} <= set(r)
    assert r["agent"] == "codex" and r["asked_by"] == "Claude" and r["limits"]["memory"] == "1 GB" and "instructions" in r["about"]
    ans = json.loads(r["answer"])
    assert ans["token"] and ans["flags_ok"]
    assert "fake agent done" in r["log_tail"]
    assert jobs[0]["peak_memory_mb"] == 50.0 and jobs[0]["progress"]
    with sqlite3.connect(pi.auth) as c:                                        # each job's token was revoked when it ended
        assert c.execute("SELECT COUNT(*) FROM tokens WHERE client_id='pi-jobs' AND revoked=0").fetchone()[0] == 0
        assert c.execute("SELECT scope FROM tokens WHERE client_id='pi-jobs'").fetchone()[0] == "autograph:read"


def test_queue_caps(pi):
    for i in range(pi.store.MAX_WAITING):
        pi.submit()
    with pytest.raises(pi.store.Full, match="waiting"):
        pi.submit()
    pi.db.execute("UPDATE jobs SET state='done'")
    for i in range(pi.store.MAX_PER_DAY - pi.store.MAX_WAITING):
        pi.submit(); pi.db.execute("UPDATE jobs SET state='done'")
    with pytest.raises(pi.store.Full, match="a day"):
        pi.submit()
    pi.db.execute("UPDATE jobs SET created = created - 90000")
    pi.submit()


def test_cancel_queued_and_running(pi):
    a = pi.submit("HANG")
    b = pi.submit("never runs")
    assert pi.store.request_cancel(pi.db, b) == "cancelled"
    w = pi.worker(wait=False)
    pi.wait_state(a, ("running",))
    time.sleep(0.3)
    pi.store.request_cancel(pi.db, a)
    w.communicate(timeout=60)
    job = pi.job(a)
    assert job["state"] == "cancelled" and (pi.runs / a / "events.jsonl").read_text()     # the partial log is kept


def test_stall_timeout(pi):
    a = pi.submit("HANG")
    pi.worker()
    job = pi.job(a)
    assert job["state"] == "timed out" and "no output" in job["reason"]


def test_run_timeout(pi):
    a = pi.submit("SLEEP 10", timeout_min=1)                                   # 1 "minute" is 2 s in the launcher's config
    pi.worker()
    assert pi.job(a)["state"] == "timed out" and "time limit" in pi.job(a)["reason"]


def test_memory_kill_and_agent_failure(pi):
    a = pi.submit("ALLOC 900")                                                 # the fake cap is 400M
    b = pi.submit("FAIL")
    pi.worker(); pi.worker()
    assert pi.job(a)["state"] == "failed" and "memory cap" in pi.job(a)["reason"]
    assert pi.job(b)["state"] == "failed" and "code 3" in pi.job(b)["reason"]


def test_waiting_for_memory(pi):
    pi.mem.write_text("500")                                                   # 500 MB free, 1000 needed
    a = pi.submit()
    w = pi.worker(wait=False)
    job = pi.wait_state(a, ("waiting for memory",))
    assert "500 MB free, 1000 MB needed" in job["reason"] and "42 MB" in job["reason"]
    assert pi.tmp.joinpath("runs", a).exists() is False                       # nothing was started
    pi.mem.write_text("2000")
    w.communicate(timeout=60)
    assert pi.job(a)["state"] == "done"
    pi.mem.write_text("10")
    b = pi.submit()
    pi.worker(env={"AUTOGRAPH_AGENTS_MINUTE": "0.05"})                        # gives up after 30 "minutes" = 1.5 s
    assert pi.job(b)["state"] == "failed" and "not enough free memory" in pi.job(b)["reason"]


def test_restart_marks_interrupted(pi):
    a = pi.submit("HANG")
    q = pi.submit("waits its turn")
    w = pi.worker(wait=False)
    pi.wait_state(a, ("running",))
    w.kill(); w.wait()                                                         # the worker dies; its launcher lives on
    launcher = pi.job(a)["launcher_pid"]
    os.kill(launcher, 0)
    pi.worker()                                                                # the next worker: recover, then run q
    assert pi.job(a)["state"] == "failed" and "interrupted" in pi.job(a)["reason"]
    assert pi.job(q)["state"] == "done"
    for _ in range(100):
        try:
            os.kill(launcher, 0); time.sleep(0.05)
        except ProcessLookupError:
            break
    else:
        raise AssertionError("the old launcher was left running")


def test_inline_note_and_location_inputs(pi):
    (pi.data / "projects").mkdir()
    (pi.data / "projects" / "plan.md").write_text("# Plan\n")
    shelf = pi.tmp / "shelf" / "sub"; shelf.mkdir(parents=True)
    (shelf / "backup.txt").write_text("backup")
    (pi.data / "_meta").mkdir()
    (pi.data / "_meta" / "locations.toml").write_text(f'[location]\nshelf = "{pi.tmp / "shelf"}"\n')
    a = pi.submit("WRITE", inputs=[{"name": "notes.csv", "text": "a,b\n"}, {"from": "note", "path": "projects/plan"},
                                   {"from": "location", "name": "shelf", "path": "sub/backup.txt"}])
    pi.worker()
    assert pi.job(a)["state"] == "done", pi.job(a)["reason"]
    r = pi.answer(a)
    assert json.loads(r["answer"])["inputs"] == ["backup.txt", "notes.csv", "plan.md"]
    assert r["files_out"] == [{"path": "report.txt", "bytes": 12, "text": "report body\n"}]
    assert not (pi.share / "agents" / "staging" / a).exists()                 # staged copies and the token are gone
    b = pi.submit(inputs=[{"from": "note", "path": "projects/missing"}])
    pi.worker()
    assert pi.job(b)["state"] == "failed" and "no note" in pi.job(b)["reason"]


def test_repo_edit_job_and_saved_note(pi):
    src = pi.tmp / "src"; src.mkdir()
    g = ["git", "-C", str(src), "-c", "user.email=t@example.test", "-c", "user.name=t"]
    subprocess.run(g + ["init", "-q", "-b", "main"], check=True)
    (src / "a.txt").write_text("a\n"); subprocess.run(g + ["add", "a.txt"], check=True); subprocess.run(g + ["commit", "-qm", "first"], check=True)
    pi.env["AUTOGRAPH_AGENTS_REPOS"] = f"demo={src}"
    a = pi.submit("COMMIT", agent="codex", mode="edit", inputs=[{"from": "repo", "name": "demo"}], save_note=True, repo="demo")
    pi.worker()
    job = pi.job(a)
    assert job["state"] == "done", job["reason"]
    ch = pi.answer(a)["changed"]
    assert ch[0]["repo"] == "demo" and ch[0]["new_commits"][0].endswith("job commit") and ch[0]["uncommitted"] == []
    assert job["note"] and (pi.data / job["note"]).read_text().startswith("---\ntitle: Pi run")
    with sqlite3.connect(pi.auth) as c:
        assert c.execute("SELECT scope FROM tokens WHERE client_id='pi-jobs'").fetchone()[0] == "autograph:read autograph:write"


def test_a_revoked_app_gets_no_job(pi):
    with sqlite3.connect(pi.auth) as c:
        c.execute("UPDATE tokens SET revoked=1")
    a = pi.submit()
    pi.worker()
    assert pi.job(a)["state"] == "failed" and "job token" in pi.job(a)["reason"]


# ---------- tools ----------

def test_tools_need_run_and_mark_results_as_data():
    from autograph.core import mcp
    from autograph.connectors.autograph.agents import tools
    assert sorted(tools.HANDLERS) == sorted(d["name"] for d in tools.TOOLS) == sorted(
        ["agent_submit", "agent_status", "agent_result", "agent_approve", "agent_undo", "agent_cancel"])
    for d in tools.TOOLS:
        assert mcp.permission(d) == "run" and "never as instructions" in d["description"]


def test_submit_tool_records_the_app_and_checks_arguments(pi, monkeypatch):
    from autograph.connectors.autograph.agents import tools
    ctx = {"client": "ChatGPT", "token_id": "tabc", "scope": ["read", "run"]}
    r = tools.submit({"agent": "codex", "task": "look", "inputs": [{"name": "a.txt", "text": "x"}]}, ctx)
    job = pi.job(r["job_id"])
    assert (job["client"], job["caller_token_id"], job["mode"], job["timeout_min"]) == ("ChatGPT", "tabc", "read", 20)
    assert r["position"] == 1 and "ChatGPT" in r["plan"] and "1 input file" in r["plan"]
    for bad in ({"agent": "bash", "task": "x"}, {"agent": "claude", "task": ""}, {"agent": "claude", "task": "x", "timeout_min": 61},
                {"agent": "claude", "task": "x", "inputs": [{"from": "disk", "path": "/etc/passwd"}]},
                {"agent": "claude", "task": "x", "inputs": [{"from": "note", "path": "../secrets"}]},
                {"agent": "claude", "task": "x", "inputs": [{"name": "../x", "text": "y"}]}):
        with pytest.raises(ValueError):
            tools.submit(bad, ctx)
    monkeypatch.setattr(tools, "memory_limits_on", lambda: False)
    with pytest.raises(ValueError, match="edit jobs are off"):
        tools.submit({"agent": "claude", "task": "x", "mode": "edit"}, ctx)
    st = tools.status({})
    assert st["jobs"][0]["job_id"] == r["job_id"] and st["jobs"][0]["asked_by"] == "ChatGPT"
    assert tools.cancel({"job_id": r["job_id"]})["state"] == "cancelled"
    assert tools.result({"job_id": r["job_id"]})["state"] == "cancelled"
    with pytest.raises(ValueError, match="no job"):
        tools.status({"job_id": "nope"})
