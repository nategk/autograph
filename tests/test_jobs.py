import os, shutil
from conftest import ag, REPO


def _install(env):
    meta = os.path.join(env["AUTOGRAPH_DIR"], "_meta"); os.makedirs(meta)
    shutil.copy(os.path.join(REPO, "examples", "jobs.toml"), meta)


def test_example_jobs_file_is_valid(env):
    _install(env)
    assert "OK:" in ag(env, "jobs", "check").stdout


def test_tick_dry_run_and_sources_note(env):
    _install(env)
    out = ag(env, "jobs", "tick", "--at", "2026-01-05 03:10", "--dry-run").stdout
    assert "claude-transcripts" in out
    ag(env, "jobs", "sources")
    note = open(os.path.join(env["AUTOGRAPH_DIR"], "_meta", "sources.md")).read()
    assert "autograph jobs tick" in note


def test_missing_jobs_file_explains_itself(env):
    r = ag(env, "jobs", "check", check=False)
    assert r.returncode != 0 and "examples/jobs.toml" in r.stderr
