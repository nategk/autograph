import os, shutil
from conftest import ag, REPO


def _install(env):
    meta = os.path.join(env["AUTOGRAPH_DIR"], "_meta"); os.makedirs(meta)
    shutil.copy(os.path.join(REPO, "examples", "jobs.toml"), meta)
    shutil.copy(os.path.join(REPO, "examples", "locations.toml"), meta)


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


JOBS = '''default_host = "server"
[job.here]
schedule = "* * * * *"
command = "echo here > here.txt"
writes = "here.txt"
[job.there]
host = "mac"
schedule = "* * * * *"
command = "autograph transfer copy outbox @drop"
writes = "@drop"
'''


def _jobs(env, text, locations=None):
    meta = os.path.join(env["AUTOGRAPH_DIR"], "_meta"); os.makedirs(meta, exist_ok=True)
    open(os.path.join(meta, "jobs.toml"), "w").write(text)
    if locations is not None:
        open(os.path.join(meta, "locations.toml"), "w").write(locations)


def test_each_machine_starts_only_its_own_jobs(env):
    _jobs(env, JOBS, '[location]\n[location.mac]\ndrop = "/tmp/drop"\n')
    assert "would start ['here']" in ag(env, "jobs", "tick", "--dry-run").stdout
    mac = dict(env, AUTOGRAPH_HOST="mac")
    assert "would start ['there']" in ag(mac, "jobs", "tick", "--dry-run").stdout
    assert "runs on mac" in ag(env, "jobs", "list").stdout
    r = ag(env, "jobs", "run", "there", check=False)
    assert r.returncode == 2 and "runs on mac" in r.stdout


def test_check_names_a_missing_location_and_a_retired_field(env):
    _jobs(env, JOBS + '[job.old]\nexternal = true\nschedule = "* * * * *"\ncommand = "true"\nwrites = "x"\n', "[location]\n")
    out = ag(env, "jobs", "check", check=False).stdout
    assert "there: uses @drop" in out and "old: 'external' is no longer used" in out


def test_a_job_gets_the_settings_in_its_environment(env):
    _jobs(env, '[job.env]\nschedule = "* * * * *"\ncommand = "echo $AUTOGRAPH_HOST $AUTOGRAPH_SHARE > env.txt"\nwrites = "env.txt"\n')
    ag(env, "jobs", "run", "env")
    host, share = open(os.path.join(env["AUTOGRAPH_DIR"], "env.txt")).read().split()
    assert host == "server" and share == os.path.realpath(env["AUTOGRAPH_SHARE"])
