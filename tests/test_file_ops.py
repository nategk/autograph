"""iCloud Drive file operations (ops.py / autograph files) against a temp folder standing in for the mount, with the
live checks going through `autograph transfer ls` on the temp folder (a local location). No live iCloud, no credentials."""
import contextlib, json, os, shutil, sqlite3, tempfile
from pathlib import Path
from unittest.mock import patch
import pytest
from autograph.connectors.apple.icloud_drive import ops, tools as ft, index as worker

SCHEMA = Path(__file__).parent / 'fixtures' / 'icloud-catalog.sql'


@pytest.fixture
def drive(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp); m = tmp / 'mount'
        for d in ('Documents/Inbox', 'Documents/Finance/Taxes', 'Documents/Autograph', 'Downloads', 'Desktop'):
            (m / d).mkdir(parents=True)
        files = {'Downloads/statement.pdf': b'pdf' * 10, 'Downloads/IMG_1.jpg': b'jpg', 'Downloads/IMG_2.jpg': b'jpg2',
                 'Documents/Inbox/note.txt': b'hello', 'Documents/Finance/Taxes/2025.pdf': b'tax', 'Documents/Autograph/x.md': b'm'}
        for p, b in files.items():
            (m / p).write_bytes(b)
        cat = tmp / 'icloud.db'
        c = sqlite3.connect(cat); c.executescript(SCHEMA.read_text())
        for p, b in files.items():
            parts = p.split('/')
            c.execute("INSERT INTO files VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (p, parts[-1], '/'.join(parts[:-1]), parts[1], 0, len(b), p.rsplit('.', 1)[-1], None, '2026-01-01T00:00:00Z', 'a', 'a', parts[0]))
        c.execute("INSERT INTO files VALUES('Documents/Finance/Taxes','Taxes','Documents/Finance','Finance',1,0,NULL,NULL,NULL,'a','a','Documents')")
        c.commit(); c.close()
        state = tmp / 'state'; state.mkdir()
        monkeypatch.setattr(ops, 'MOUNT', m); monkeypatch.setattr(ops, 'LIVE', str(m))
        monkeypatch.setattr(ops, 'CAT', cat); monkeypatch.setattr(ops, 'STATE', state)
        monkeypatch.setattr(ops, 'LOG', state / 'ops.db'); monkeypatch.setattr(ops, 'TEXT', state / 'index.db')
        monkeypatch.setattr(ops, 'mount_ok', lambda: True)
        t = worker.connect(state / 'index.db'); worker.sync(t, cat, 1); t.close()
        yield m, cat, state


def rows(cat, where='1'):
    with sqlite3.connect(cat) as c:
        return {r[0]: r[1:] for r in c.execute(f"SELECT path,parent,top_level,root FROM files WHERE {where}")}


def docs(state):
    with sqlite3.connect(state / 'index.db') as c:
        return {r[0] for r in c.execute('SELECT path FROM docs')}


def test_move_into_folder_updates_index_and_undo(drive):
    m, cat, state = drive
    r = ops.run_plan([{'op': 'mv', 'from': 'Downloads/statement.pdf', 'to': 'Documents/Finance/'}])
    assert r['counts'] == {'done': 1}
    assert (m / 'Documents/Finance/statement.pdf').exists() and not (m / 'Downloads/statement.pdf').exists()
    assert rows(cat)['Documents/Finance/statement.pdf'] == ('Documents/Finance', 'Finance', 'Documents')
    assert 'Downloads/statement.pdf' not in rows(cat)
    assert 'Documents/Finance/statement.pdf' in docs(state)
    u = ops.undo(r['batch'])
    assert u['counts'] == {'done': 1} and (m / 'Downloads/statement.pdf').exists()
    assert rows(cat)['Downloads/statement.pdf'] == ('Downloads', 'statement.pdf', 'Downloads')
    assert ops.history(5)[0]['batch'] == u['batch']


def test_folder_move_rewrites_descendants(drive):
    m, cat, state = drive
    r = ops.run_plan([{'op': 'mv', 'from': 'Documents/Finance/Taxes', 'to': 'Desktop/Old taxes'}])
    assert r['counts'] == {'done': 1}
    got = rows(cat)
    assert got['Desktop/Old taxes/2025.pdf'] == ('Desktop/Old taxes', 'Old taxes', 'Desktop')
    assert 'Desktop/Old taxes' not in got          # top-level folders have no row of their own
    assert not any(p.startswith('Documents/Finance/Taxes') for p in got)
    assert 'Desktop/Old taxes/2025.pdf' in docs(state)
    ops.undo(r['batch'])
    assert rows(cat)['Documents/Finance/Taxes/2025.pdf'][0] == 'Documents/Finance/Taxes'
    assert 'Documents/Finance/Taxes' in rows(cat)


def test_rules(drive):
    m, cat, state = drive
    (m / 'Documents/Finance/statement.pdf').write_bytes(b'other')
    r = ops.run_plan([{'op': 'mv', 'from': 'Downloads/statement.pdf', 'to': 'Documents/Finance/'}])
    assert r['count'] == 0 and 'nothing is overwritten' in r['problems'][0]['problem']
    r = ops.run_plan([{'op': 'mv', 'from': 'Downloads/statement.pdf', 'to': 'Documents/Finance/', 'on_conflict': 'rename'}])
    assert (m / 'Documents/Finance/statement (2).pdf').exists()
    for bad in ({'op': 'mv', 'from': 'Documents/Autograph/x.md', 'to': 'Desktop/'},
                {'op': 'mv', 'from': 'Downloads/IMG_1.jpg', 'to': 'Documents/Autograph/'},
                {'op': 'mv', 'from': '../etc/passwd', 'to': 'Desktop/'},
                {'op': 'mv', 'from': 'Documents/Finance', 'to': 'Documents/Finance/Taxes/'},
                {'op': 'mv', 'from': 'Downloads/missing.pdf', 'to': 'Desktop/'}):
        r = ops.run_plan([bad])
        assert r['count'] == 0 and r['problems'], bad
    assert (m / 'Downloads/IMG_1.jpg').exists() and (m / 'Documents/Autograph/x.md').exists()
    # Documents-relative paths still work
    r = ops.run_plan([{'op': 'rename', 'from': 'Inbox/note.txt', 'to': 'renamed.txt'}])
    assert (m / 'Documents/Inbox/renamed.txt').exists() and 'Documents/Inbox/renamed.txt' in rows(cat)


def test_trash_and_undo_restore_rows(drive):
    m, cat, state = drive
    r = ops.run_plan([{'op': 'trash', 'from': 'Documents/Finance/Taxes'}])
    assert r['counts'] == {'done': 1}
    assert not (m / 'Documents/Finance/Taxes').exists()
    assert list((m / ops.TRASH).glob('*/Documents/Finance/Taxes/2025.pdf'))
    assert not any(p.startswith('Documents/Finance/Taxes') for p in rows(cat))
    ops.undo(r['batch'])
    assert (m / 'Documents/Finance/Taxes/2025.pdf').exists()
    assert 'Documents/Finance/Taxes/2025.pdf' in rows(cat) and 'Documents/Finance/Taxes' in rows(cat)
    assert ops.empty_trash(0, dry_run=True)['purged'] == []      # today's folder is never older than 0 days


def test_copy_mkdir_put_and_their_undo(drive):
    m, cat, state = drive
    r = ops.run_plan([{'op': 'mkdir', 'to': 'Documents/Archive/2026'},
                      {'op': 'cp', 'from': 'Documents/Inbox/note.txt', 'to': 'Documents/Archive/2026/'}])
    assert r['counts'] == {'done': 2}
    assert (m / 'Documents/Archive/2026/note.txt').read_bytes() == b'hello'
    assert 'Documents/Archive/2026/note.txt' in rows(cat) and 'Documents/Archive/2026' in rows(cat)
    assert 'Documents/Archive/2026/note.txt' in docs(state)       # copy keeps the extracted text
    ops.undo(r['batch'])
    assert not (m / 'Documents/Archive/2026/note.txt').exists()    # the copy went to the trash, not deleted
    assert list((m / ops.TRASH).glob('*/Documents/Archive/2026/note.txt'))
    p = ops.put('Desktop/made in chat.md', b'# Plan\nhello\n')
    assert p['state'] == 'done' and (m / 'Desktop/made in chat.md').exists() and 'Desktop/made in chat.md' in rows(cat)
    with pytest.raises(FileExistsError):
        ops.put('Desktop/made in chat.md', b'again')


def test_find_from_index(drive):
    m, cat, state = drive
    r = ops.find(folder='Downloads', ext='jpg')
    assert r['matches'] == 2
    assert ops.find(name='IMG_*')['matches'] == 2
    assert ops.find(group='ext')['rows'][0]['n'] >= 2
    assert ops.find(folder='Documents')['matches'] == 2            # the mirror is left out
    assert [e['name'] for e in ops.ls('Documents')] == ['Finance', 'Inbox']


def test_login_problem_stops_and_resume(drive):
    m, cat, state = drive
    def failing(*a, **k):
        raise ops.LoginError(ops.LOGIN_HINT)
    with patch.object(ops, 'live_list', failing), patch.object(ops, '_do', failing):
        r = ops.run_plan([{'op': 'cp', 'from': 'Downloads/IMG_1.jpg', 'to': 'Desktop/'}])
    assert 'reconnect' in r['stopped'] and r['counts'] == {'not_run': 1}
    r2 = ops.resume(r['batch'])
    assert r2['counts'] == {'done': 1} and (m / 'Desktop/IMG_1.jpg').exists()


def test_chat_tools_preview_over_limit(drive, monkeypatch):
    m, cat, state = drive
    from autograph.connectors.apple.icloud_drive import file_tools as t
    for i in range(25):
        (m / f'Downloads/s{i}.png').write_bytes(b'x')
    plan = [{'from': f'Downloads/s{i}.png', 'to': 'Documents/Inbox/'} for i in range(25)]
    out = t.HANDLERS['files_move']({'items': plan})
    assert out['preview'] and out['count'] == 25 and not (m / 'Documents/Inbox/s0.png').exists()
    started = t.HANDLERS['files_apply']({'preview': out['preview']})
    assert started['running'] and started['items'] == 25
    import time
    for _ in range(100):
        states = {r['state'] for r in t.HANDLERS['files_history']({'batch': started['batch']})}
        if 'pending' not in states and len(t.HANDLERS['files_history']({'batch': started['batch']})) == 25:
            break
        time.sleep(0.1)
    assert states == {'done'} and (m / 'Documents/Inbox/s24.png').exists()
    while any(th.name.startswith('files-') for th in __import__('threading').enumerate()):
        time.sleep(0.05)                                   # let the batch release its lock
    small = t.HANDLERS['files_move']({'items': [{'from': 'Downloads/IMG_1.jpg', 'to': 'Desktop/'}]})
    assert small['counts'] == {'done': 1}
    assert t.HANDLERS['files_find']({'folder': 'Desktop'})['matches'] == 1
    w = t.HANDLERS['files_write']({'path': 'Documents/Inbox/from chat.txt', 'text': 'hi'})
    assert w['state'] == 'done'
    assert t.HANDLERS['files_undo']({'batch': small['batch']})['counts'] == {'done': 1}
    names = {d['name'] for d in t.TOOLS}
    assert {'files_find', 'files_list', 'files_move', 'files_trash', 'files_undo', 'files_apply'} <= names
    assert all(d['annotations']['readOnlyHint'] is (d['name'] in t.READ_ONLY) for d in t.TOOLS)


def test_busy_index_does_not_lose_the_change(drive):
    m, cat, state = drive
    holder = sqlite3.connect(cat); holder.execute('BEGIN IMMEDIATE')      # a refresh holding the write lock
    with patch.object(ops, 'index_dbs') as dbs:
        import contextlib
        @contextlib.contextmanager
        def quick():
            c = sqlite3.connect(cat, timeout=0.2); yield c, None; c.close()
        dbs.side_effect = quick
        r = ops.run_plan([{'op': 'mv', 'from': 'Downloads/IMG_1.jpg', 'to': 'Desktop/'}])
    holder.rollback(); holder.close()
    assert r['counts'] == {'done': 1} and r['index_behind'] == ['Desktop/IMG_1.jpg']
    assert (m / 'Desktop/IMG_1.jpg').exists()
    assert ops.history(1)[0]['done'] == 1       # logged, so it can be undone


def test_ids_stay_unique_at_volume():
    assert len({ops.new_id('o') for _ in range(20000)}) == 20000


def test_big_batch_logs_every_item(drive):
    m, cat, state = drive
    for i in range(600):
        (m / f'Downloads/n{i}.txt').write_bytes(b'x')
    r = ops.run_plan([{'op': 'mv', 'from': f'Downloads/n{i}.txt', 'to': 'Desktop/'} for i in range(600)])
    assert r['counts'] == {'done': 600}
    assert len(ops.history(batch=r['batch'])) == 600
    assert ops.find(folder='Desktop', name='n*')['matches'] == 600


def test_a_broken_package_is_never_copied(drive):
    import io, zipfile
    m, cat, state = drive
    b = io.BytesIO()
    with zipfile.ZipFile(b, 'w') as z: z.writestr('Index/Document.iwa', 'x' * 100)
    (m / 'Downloads/deck.key').write_bytes(b.getvalue() + bytes(5000))
    with contextlib.closing(sqlite3.connect(cat)) as c, c: ops.insert_row(c, 'Downloads/deck.key', ops.mount_entry('Downloads/deck.key'))
    try: r = ops.run_plan([{'op': 'cp', 'from': 'Downloads/deck.key', 'to': 'Desktop/'}])
    except RuntimeError as e: r = str(e)
    assert 'package' in str(r)
    assert not list((m / 'Desktop').glob('*deck*')) and (m / 'Downloads/deck.key').exists()


def test_chunked_upload_of_an_image(drive):
    import base64, hashlib, io
    from PIL import Image
    m, cat, state = drive
    t = ft
    img = Image.effect_noise((256, 256), 64).convert('RGB')     # noise: a PNG that does not compress away
    buf = io.BytesIO(); img.save(buf, 'PNG'); png = buf.getvalue()
    assert len(png) > 100_000
    pieces = [png[i:i + 22_000] for i in range(0, len(png), 22_000)]
    assert len(pieces) >= 5
    s = t.HANDLERS['files_upload_start']({'path': 'Desktop/noise.png', 'size': len(png),
                                          'sha256': hashlib.sha256(png).hexdigest(), 'total_chunks': len(pieces)})
    uid = s['upload_id']
    for i in reversed(range(1, len(pieces))):                    # any order
        t.HANDLERS['files_upload_chunk']({'upload_id': uid, 'index': i, 'base64': base64.b64encode(pieces[i]).decode()})
    with pytest.raises(ValueError, match='Missing pieces \\[0\\]'):
        t.HANDLERS['files_upload_finish']({'upload_id': uid})
    t.HANDLERS['files_upload_chunk']({'upload_id': uid, 'index': 0, 'base64': base64.b64encode(b'wrong').decode()})
    with pytest.raises(ValueError, match='Size mismatch'):
        t.HANDLERS['files_upload_finish']({'upload_id': uid})
    t.HANDLERS['files_upload_chunk']({'upload_id': uid, 'index': 0, 'base64': base64.b64encode(pieces[0]).decode()})  # resend replaces
    out = t.HANDLERS['files_upload_finish']({'upload_id': uid})
    assert out['state'] == 'done' and out['path'] == 'Desktop/noise.png' and out['chunks'] == len(pieces)
    assert (m / 'Desktop/noise.png').read_bytes() == png
    assert Image.open(m / 'Desktop/noise.png').size == (256, 256)
    assert not (state / 'uploads' / uid).exists()
    with pytest.raises(ValueError, match='Unknown upload'):
        t.HANDLERS['files_upload_chunk']({'upload_id': uid, 'index': 0, 'base64': 'AA=='})
    # same rules as files_write: no overwrite unless rename, mirror off limits, sha256 checked, cancel drops it
    with pytest.raises(FileExistsError):
        t.HANDLERS['files_upload_start']({'path': 'Desktop/noise.png'})
    with pytest.raises(ValueError, match='Autograph'):
        t.HANDLERS['files_upload_start']({'path': 'Documents/Autograph/x.png'})
    s2 = t.HANDLERS['files_upload_start']({'path': 'Desktop/noise.png', 'on_conflict': 'rename', 'sha256': '0' * 64})
    t.HANDLERS['files_upload_chunk']({'upload_id': s2['upload_id'], 'index': 0, 'base64': base64.b64encode(png).decode()})
    with pytest.raises(ValueError, match='sha256 mismatch'):
        t.HANDLERS['files_upload_finish']({'upload_id': s2['upload_id']})
    assert t.HANDLERS['files_upload_finish']({'upload_id': s2['upload_id'], 'cancel': True})['cancelled']
    s3 = t.HANDLERS['files_upload_start']({'path': 'Desktop/noise.png', 'on_conflict': 'rename'})
    for i, p in enumerate(pieces):
        t.HANDLERS['files_upload_chunk']({'upload_id': s3['upload_id'], 'index': i, 'base64': base64.b64encode(p).decode()})
    assert t.HANDLERS['files_upload_finish']({'upload_id': s3['upload_id']})['path'] == 'Desktop/noise (2).png'
    # text still passes the vault filter
    s4 = t.HANDLERS['files_upload_start']({'path': 'Desktop/notes.md'})
    t.HANDLERS['files_upload_chunk']({'upload_id': s4['upload_id'], 'index': 0, 'base64': base64.b64encode(b'# Notes\n').decode()})
    t.HANDLERS['files_upload_chunk']({'upload_id': s4['upload_id'], 'index': 1, 'base64': base64.b64encode(b'hello\n').decode()})
    assert t.HANDLERS['files_upload_finish']({'upload_id': s4['upload_id']})['state'] == 'done'
    assert (m / 'Desktop/notes.md').read_text() == '# Notes\nhello\n'


def test_upload_limits(drive, monkeypatch):
    import base64
    from autograph.connectors.apple.icloud_drive import file_tools as f
    m, cat, state = drive
    assert f.MAX_BYTES == 20 * 1024 * 1024 and f.UPLOAD_MAX_BYTES == 100 * 1024 * 1024
    with pytest.raises(ValueError, match='20 MB'):            # files_write stays at 20 MB
        f.write({'path': 'Desktop/big.bin', 'base64': base64.b64encode(bytes(f.MAX_BYTES + 1)).decode()})
    assert f.upload_start({'path': 'Desktop/big.bin', 'size': 60 * 1024 * 1024})['upload_id']   # past 20 MB is fine chunked
    with pytest.raises(ValueError, match='100 MB'):
        f.upload_start({'path': 'Desktop/big.bin', 'size': f.UPLOAD_MAX_BYTES + 1})
    monkeypatch.setattr(f, 'UPLOAD_MAX_BYTES', 10)            # the running total of pieces is checked too
    u = f.upload_start({'path': 'Desktop/small.bin'})['upload_id']
    f.upload_chunk({'upload_id': u, 'index': 0, 'base64': base64.b64encode(b'123456').decode()})
    with pytest.raises(ValueError, match='add up to more than'):
        f.upload_chunk({'upload_id': u, 'index': 1, 'base64': base64.b64encode(b'789012').decode()})
    f.upload_chunk({'upload_id': u, 'index': 0, 'base64': base64.b64encode(b'1234').decode()})   # replacing a piece frees its bytes
    f.upload_chunk({'upload_id': u, 'index': 1, 'base64': base64.b64encode(b'567890').decode()})
    assert f.upload_finish({'upload_id': u})['size'] == 10
