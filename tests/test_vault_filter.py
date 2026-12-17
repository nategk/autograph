import json, os
from conftest import ag

NOTE = "---\ntitle: test\n---\nWifi password: correct-horse-battery\nCard 4111 1111 1111 1111 exp 12/30\nNothing secret here.\n"


def test_scrub_replaces_values_and_queues_them(env):
    p = os.path.join(env["AUTOGRAPH_DIR"], "notes", "a.md"); os.makedirs(os.path.dirname(p))
    open(p, "w").write(NOTE)
    dry = ag(env, "vault", "scrub", "--all").stdout
    assert "2 value(s)" in dry and open(p).read() == NOTE          # a dry run changes nothing
    ag(env, "vault", "scrub", "--apply", "--all")
    text = open(p).read()
    assert "correct-horse-battery" not in text and "4111 1111 1111 1111" not in text
    assert text.count("[in Keychain:") == 2 and "Nothing secret here." in text
    triage = open(os.path.join(env["AUTOGRAPH_DIR"], "_meta", "vault-triage.md")).read()
    assert "correct-horse-battery" not in triage                     # the triage note never holds values
    q = os.path.join(env["AUTOGRAPH_SHARE"], "vault", "queue.json")
    assert oct(os.stat(q).st_mode & 0o777) == "0o600"
