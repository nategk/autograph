"""autograph transfer: locations, plans for each method, and local copies and moves (no network, no rclone or ssh run)."""
import os, subprocess
import pytest
from conftest import ag
from autograph.transport import location, copy, remote


TABLE = {"server": "ssh:me@box", "inbox": "@server:.local/share/autograph/inbox", "cloud": "rclone:drive:Backups", "here": "/tmp/x"}


def test_locations_parse_and_build_on_each_other():
    assert str(location.parse("@inbox/messages", TABLE)) == "ssh:me@box:.local/share/autograph/inbox/messages"
    assert location.parse("@cloud", TABLE).rclone == "drive:Backups"
    assert location.parse("@here/a", TABLE).path == "/tmp/x/a"
    assert location.parse("ssh:me@box", TABLE).path == ""
    for bad in ("@nope", "@cloud/../x", "ftp:host:path", "rclone:drive"):
        with pytest.raises(ValueError):
            location.parse(bad, TABLE)
    assert location.used_names('a @inbox/x "me@box" @cloud') == ["cloud", "inbox"]


def test_a_machine_can_override_a_name(tmp_path):
    f = tmp_path / "locations.toml"
    f.write_text('[location]\ninbox = "ssh:me@box:inbox"\n[location.server]\ninbox = "~/inbox"\n')
    assert location.names(str(f), host="mac")["inbox"] == "ssh:me@box:inbox"
    assert location.names(str(f), host="server")["inbox"] == "~/inbox"


def test_each_method_gets_the_right_command():
    [rc] = copy.plan(location.parse("@cloud", TABLE), location.parse("/tmp/in"), ignore_existing=True, include=["*.zip"])
    assert rc[:4] == ["rclone", "copy", "drive:Backups", "/tmp/in"] and "--ignore-existing" in rc and "*.zip" in rc
    mk, rs = copy.plan(location.parse("/tmp/out"), location.parse("@inbox", TABLE), move=True)
    assert mk[0] == "ssh" and "mkdir -p" in mk[-1]
    assert rs[0] == "rsync" and "--remove-source-files" in rs and rs[-1] == "me@box:.local/share/autograph/inbox"
    assert copy.plan(location.parse("/a"), location.parse("/b")) == []
    with pytest.raises(ValueError):
        copy.plan(location.parse("@cloud", TABLE), location.parse("@inbox", TABLE))
    assert remote.autograph_argv(location.parse("ssh:me@box"), "vault", "status")[-1] == "autograph vault status"


def test_local_copy_and_move_never_delete_at_the_destination(tmp_path):
    src, dst = tmp_path / "out", tmp_path / "in"
    (src / "chat").mkdir(parents=True); (src / "chat" / "2026-01.md").write_text("a"); (src / ".hidden").write_text("x")
    (dst / "old").mkdir(parents=True); (dst / "old" / "keep.md").write_text("k")
    assert copy.copy(str(src), str(dst), log=lambda *_: None) == 0
    assert (dst / "chat" / "2026-01.md").read_text() == "a" and (dst / "old" / "keep.md").exists() and not (dst / ".hidden").exists()
    assert copy.copy(str(src), str(dst), move=True, log=lambda *_: None) == 0
    assert not (src / "chat" / "2026-01.md").exists() and (dst / "chat" / "2026-01.md").exists()


def test_the_command_resolves_named_locations(env, tmp_path):
    meta = os.path.join(env["AUTOGRAPH_DIR"], "_meta"); os.makedirs(meta)
    drop = tmp_path / "drop"
    open(os.path.join(meta, "locations.toml"), "w").write(f'[location]\ndrop = "{drop}"\n')
    src = tmp_path / "out"; src.mkdir(); (src / "f.md").write_text("hi")
    ag(env, "transfer", "copy", str(src), "@drop/sub")
    assert (drop / "sub" / "f.md").read_text() == "hi"
    assert "@drop" in ag(env, "transfer", "locations").stdout
    out = ag(env, "transfer", "serve", "@drop", "--", "ls", "{}").stdout
    assert "sub" in out
