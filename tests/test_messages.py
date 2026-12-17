"""apple-messages: export -> transfer -> ingest on made-up messages (no real Messages database, no network)."""
import os, sqlite3, subprocess
from conftest import ag

APPLE = 978307200
MSGS = [(1, "See you at 6", 0), (2, "password: FakeTesting1234", 1), (3, "Great", 0)]


def chat_db(path):
    c = sqlite3.connect(path)
    c.executescript("""
    create table message(ROWID integer primary key, date integer, text text, attributedBody blob, is_from_me int, handle_id int,
        associated_message_type int, cache_has_attachments int, item_type int, service text);
    create table chat(ROWID integer primary key, guid text, chat_identifier text, display_name text);
    create table chat_message_join(chat_id int, message_id int);
    create table chat_handle_join(chat_id int, handle_id int);
    create table handle(ROWID integer primary key, id text);
    create table message_attachment_join(message_id int, attachment_id int);
    create table attachment(ROWID integer primary key, mime_type text);
    insert into chat values(1, 'iMessage;-;+15550100', '+15550100', 'Test friend');
    insert into handle values(1, '+15550100');
    insert into chat_handle_join values(1, 1);""")
    for rid, text, mine in MSGS:
        c.execute("insert into message values(?,?,?,null,?,1,0,0,0,'iMessage')", (rid, (1767268800 - APPLE + rid * 60) * 10**9, text, mine))
        c.execute("insert into chat_message_join values(1, ?)", (rid,))
    c.commit(); c.close()


def test_export_transfer_ingest(env, tmp_path):
    db = tmp_path / "chat.db"; chat_db(db)
    outbox, inbox = tmp_path / "outbox", tmp_path / "inbox"
    ag(env, "run", "apple-messages", "export", "--db", str(db), "--outbox", str(outbox), "--contacts", str(tmp_path / "none"))
    files = sorted(str(p.relative_to(outbox)) for p in outbox.rglob("*.md"))
    assert files[0] == "_index.md" and files[1].startswith("test-friend--") and files[1].endswith("/2026-01.md")
    ag(env, "transfer", "copy", str(outbox), str(inbox), "--move")
    assert not list(outbox.rglob("*.md"))

    data = env["AUTOGRAPH_DIR"]
    subprocess.run(["git", "init", "-q", data], check=True)
    r = ag(env, "run", "apple-messages", "ingest", "--inbox", str(inbox), check=False)
    assert r.returncode == 1 and "refused" in r.stdout and list(inbox.rglob("*.md"))      # not ignored by git: nothing filed

    open(os.path.join(data, ".gitignore"), "w").write("data/messages/\n")
    (inbox / ".partial-file.md").write_text("half")                                     # still arriving: left alone
    ag(env, "run", "apple-messages", "ingest", "--inbox", str(inbox))
    month = next((tmp_path / "data" / "data" / "messages").glob("test-friend--*/2026-01.md")).read_text()
    assert "See you at 6" in month and "FakeTesting1234" not in month and "in Keychain" in month
    assert [p.name for p in inbox.rglob("*.md")] == [".partial-file.md"]
    assert oct(os.stat(os.path.join(data, "data", "messages")).st_mode)[-3:] == "700"
