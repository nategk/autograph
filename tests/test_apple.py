"""apple-notes and apple-reminders on any OS, with made-up JXA output (AUTOGRAPH_APPLE_FAKE)."""
import json
from conftest import ag


def fake(tmp_path):
    d = tmp_path / "fake"; d.mkdir()
    note = {"id": "x-coredata://n1", "name": "Trip ideas", "folder": "Notes", "account": "iCloud", "locked": False,
            "created": "2026-01-02T10:00:00Z", "modified": "2026-01-03T10:00:00Z"}
    (d / "notes_list.json").write_text(json.dumps([note]))
    (d / "notes_body.json").write_text(json.dumps({note["id"]: "<div><b>Lisbon</b></div><ul><li>tram 28</li></ul>"}))
    (d / "reminders_export.json").write_text(json.dumps([{"id": "r1", "name": "Buy stamps", "list": "Errands", "completed": False,
                                                          "flagged": False, "due": None, "body": None, "modified": "2026-01-03"}]))
    return str(d)


def test_notes_mirror(env, tmp_path):
    env = dict(env, AUTOGRAPH_APPLE_FAKE=fake(tmp_path))
    ag(env, "run", "apple-notes")
    files = list((tmp_path / "data" / "notes-apple").rglob("*.md"))
    assert len(files) == 1
    text = files[0].read_text()
    assert "title: \"Trip ideas\"" in text and "**Lisbon**" in text and "tram 28" in text


def test_reminders_mirror_and_write_back(env, tmp_path):
    env = dict(env, AUTOGRAPH_APPLE_FAKE=fake(tmp_path))
    tasks = tmp_path / "data" / "tasks"; tasks.mkdir()
    (tasks / "to-apple.md").write_text("# To Apple\n\n- [ ] Call the dentist | list: Errands\n")
    ag(env, "run", "apple-reminders")
    assert "Buy stamps" in "".join(p.read_text() for p in tasks.glob("*.md") if p.name != "to-apple.md")
    assert "added to Errands" in (tasks / "to-apple.md").read_text()
