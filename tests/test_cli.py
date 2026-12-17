import os
from conftest import ag
from autograph.core import manifest


def test_every_manifest_is_valid():
    found = manifest.connectors()
    assert len(found) >= 10
    for s in found:
        assert manifest.problems(s) == [], (s.id, manifest.problems(s))


def test_connectors_lists_every_connector_with_its_type(env):
    out = ag(env, "connectors").stdout
    assert out.split()[:2] == ["TYPE", "CONNECTOR"]
    for s in manifest.connectors():
        line = next(l for l in out.splitlines() if f" {s.id} " in f" {l} ")
        assert line.split()[0] == s.get("type")


def test_connectors_check_passes(env):
    assert "OK" in ag(env, "connectors", "--check").stdout


def test_config_uses_the_environment(env):
    env = dict(env, AUTOGRAPH_OWNER="Sam")
    out = ag(env, "config").stdout
    assert env["AUTOGRAPH_DIR"] in out and "Sam" in out


def test_env_file_is_read(env, tmp_path):
    cfg = tmp_path / "config"; cfg.mkdir(exist_ok=True)
    (cfg / "env").write_text("AUTOGRAPH_OWNER=From File\n")
    assert "From File" in ag(env, "config").stdout


def test_unknown_connector_fails_cleanly(env):
    r = ag(env, "run", "no-such-connector", check=False)
    assert r.returncode != 0 and "unknown connector" in r.stderr
