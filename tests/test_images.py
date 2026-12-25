"""The iCloud Drive image index on synthetic pictures, with a stub in place of the model."""
import contextlib, gzip, io, json, sqlite3, struct, zipfile, zlib
from pathlib import Path
import pytest
pytest.importorskip('PIL'); np = pytest.importorskip('numpy')
from PIL import Image
from autograph.connectors.apple.icloud_drive import formats as F, images as I, labels as L, ops, tools
from test_file_ops import drive, rows   # noqa: F401  (fixture)


class Stub:
    def embed(self, im): assert im.mode == 'RGB'; return np.ones(8, dtype='float32') / 8 ** .5
    def tags(self, v): return [('screenshot', 0.9), ('document', 0.1), ('meme', 0.0)]


def picture(size=(640, 480), mode='RGB'):
    y, x = np.mgrid[0:480, 0:640]
    a = ((np.sin(x / 40) * np.cos(y / 30) + 1) * 127).astype('uint8')
    return Image.fromarray(a).convert(mode).resize(size)


def data(im, fmt):
    b = io.BytesIO(); im.save(b, fmt); return b.getvalue()


def look(tmp_path, name, b):
    p = tmp_path / ('x' + name.replace('/', '_')); p.write_bytes(b)
    o = F.look(p, name); o.text = ''.join(o.text)
    return o


def test_hash_and_modes(tmp_path):
    a = I.dhash(picture()); assert a and a == I.dhash(picture((320, 240)))
    assert I.dhash(Image.new('RGB', (50, 50), 'white')) is None          # flat pictures never count as duplicates
    for mode, fmt in (('RGBA', 'PNG'), ('LA', 'PNG'), ('P', 'GIF'), ('L', 'JPEG'), ('CMYK', 'JPEG')):
        o = look(tmp_path, 'a.' + fmt.lower(), data(picture(mode=mode), fmt))
        assert (o.views[0].mode, o.width, o.height, o.gps) == ('RGB', 640, 480, 0)


def test_long_captures_stay_readable(tmp_path):
    v = look(tmp_path, 'page.png', data(picture((900, 9000)), 'PNG')).views[0]; assert v.size == (900, 9000)
    assert max(look(tmp_path, 'photo.png', data(picture((5000, 4000)), 'PNG')).views[0].size) == F.SIDE


def zipped(files):
    b = io.BytesIO()
    with zipfile.ZipFile(b, 'w', zipfile.ZIP_DEFLATED) as z:
        for n, d in files.items(): z.writestr(n, d)
    return b.getvalue()


def test_design_files(tmp_path):
    jpg = data(picture(), 'JPEG')
    new = zipped({'document.json': '{}', 'previews/preview.png': data(picture(), 'PNG'),
                  'pages/1.json': json.dumps({'name': 'Checkout', 'attributedString': {'string': 'Pay \u201cnow\u201d'}})})
    o = look(tmp_path, 'a.sketch', new); assert o.kind == 'sketch' and len(o.views) == 1 and 'Checkout' in o.text and 'Pay “now”' in o.text
    words = zlib.compressobj(wbits=-15); body = words.compress(b'\x01Welcome back screen\x00\x07zzq\x00') + words.flush()
    fig = b'fig-kiwi' + struct.pack('<I', 1) + b''.join(struct.pack('<I', len(x)) + x for x in (b'schema', body, data(picture(), 'PNG')))
    o = look(tmp_path, 'b.fig', fig); assert o.kind == 'figma' and len(o.views) == 1 and o.text == 'Welcome back screen\n'
    old = b'\x05\x00' + jpg + b'\x00' * 40 + 'Kitchen counter'.encode('utf-16-le') + b'\x01\x02'
    o = look(tmp_path, 'c.skp', b'\xff\xfe\xff\x0e' + old); assert len(o.views) == 1 and 'Kitchen counter' in o.text


def test_flash(tmp_path):
    tag = lambda code, d: struct.pack('<HI', code << 6 | 63, len(d)) + d
    text = struct.pack('<H', 1) + b'\x00' + bytes([0x80, 0]) + b'var\0' + b'<p>Vote on <b>Tuesday</b></p>\0'
    body = b'\x00' + struct.pack('<HH', 12 << 8, 24) + tag(37, text) + tag(21, struct.pack('<H', 2) + data(picture(), 'JPEG')) + tag(0, b'')
    o = look(tmp_path, 'a.swf', b'CWS\x08' + struct.pack('<I', len(body) + 8) + zlib.compress(body))
    assert o.kind == 'flash' and o.seconds == 2 and len(o.views) == 1 and 'Tuesday' in o.text


def test_packages_code_and_strangers(tmp_path):
    deck = zipped({'preview.jpg': data(picture(), 'JPEG'), 'Index/Slide-1.iwa': b'\0', 'Data/st-1.jpg': data(picture((320, 240)), 'JPEG')})
    for b in (deck, deck + b'\0' * 5000, deck[:-60]):          # whole, padded and cut short, as iCloud sends packages
        assert len(look(tmp_path, 'a.key', b).views) == 2
    assert look(tmp_path, 'a.html', b'<html><script>var x</script><p>Hello &amp; hi</p></html>').text.strip() == 'Hello & hi'
    assert look(tmp_path, 'a.gpx', b'<?xml version="1.0"?><gpx><name>Ride</name><trkpt lat="1.23"/></gpx>').text == 'Ride\n'
    assert look(tmp_path, 'notes.txt.gz', gzip.compress(b'packed words here')).text == 'packed words here'
    assert 'inside/a.txt' in look(tmp_path, 'a.zip', zipped({'inside/a.txt': 'x'})).text
    m = b'From a@b.c Mon\nSubject: Lunch\n\nSee you there\n--x\nContent-Type: image/png\nContent-Transfer-Encoding: base64\n\nAAAA\n'
    t = look(tmp_path, 'mbox', m).text; assert 'Lunch' in t and 'See you there' in t and 'AAAA' not in t
    assert look(tmp_path, 'odd.xyz', b'\x00\x01\x02' * 50).kind == 'binary'
    with pytest.raises(F.Unreadable): look(tmp_path, 'bad.png', b'\x89PNG\r\n\x1a\nnope')


def test_index_find_and_moves_carry_tags(drive, monkeypatch):
    m, cat, state = drive
    monkeypatch.setattr(I, 'ocr', lambda im, f: 'Boarding pass AB1234')
    big, small = data(picture(), 'PNG'), data(picture((320, 240)), 'PNG')
    files = {'Downloads/big.png': big, 'Downloads/small.png': small, 'Downloads/broken.png': b'\x89PNG\r\n\x1a\nnot',
             'Downloads/again.bin': big, 'Desktop/a.php': b'<?php echo "zebra crossing"; ?>'}
    with contextlib.closing(sqlite3.connect(cat)) as c, c:
        c.execute("DELETE FROM files WHERE extension='jpg'")
        for p, b in files.items():
            (m / p).write_bytes(b)
            ops.insert_row(c, p, ops.mount_entry(p))
    monkeypatch.setattr(I, 'STATE', state)
    c = I.connect(state / 'images.db'); monkeypatch.setattr(I, 'DB', state / 'images.db'); monkeypatch.setattr(I, "RESERVE", 0); I.sync(c, cat, 1)
    assert I.work(c, I.Source(str(m)), Stub()) == 'caught_up'
    got = dict(c.execute('SELECT s.path, i.kind FROM seen s JOIN items i ON i.id=s.item'))
    assert {p: got[p] for p in files} == {'Downloads/big.png': 'image', 'Downloads/small.png': 'image', 'Downloads/broken.png': 'damaged',
                                          'Downloads/again.bin': 'image', 'Desktop/a.php': 'text'}
    assert c.execute("SELECT count(*) FROM seen WHERE status!='indexed' AND size>0").fetchone()[0] == 0     # no file is missed
    assert ops.find(group='tag')['rows'] == [dict(tag='screenshot', n=3, bytes=2 * len(big) + len(small))]
    assert ops.find(tag='screenshot', folder='Downloads')['matches'] == 3
    dup = [r for r in ops.find(group='exact-dupes')['rows'] if 'again.bin' in r['paths']]
    assert dup and dup[0]['n'] == 2 and dup[0]['bytes'] == len(big)
    assert ops.find(group='visual-dupes')['rows'][0]['n'] == 3
    top = {r['folder']: r['bytes'] for r in ops.find(group='folder')['rows']}
    assert top['Downloads'] == ops.find('Downloads')['bytes']
    assert ops.find('Downloads', group='folder')['rows'][0]['folder'].startswith('Downloads/')
    for x in (ops, tools): monkeypatch.setattr(x, 'CAT', cat)
    monkeypatch.setattr(tools, 'IMAGES', state / 'images.db'); monkeypatch.setattr(tools, 'DB', state / 'index.db')
    hit = {r['path'] for r in tools.search({'query': 'boarding', 'scope': 'text'})['results']}
    assert {'Downloads/big.png', 'Downloads/small.png', 'Downloads/again.bin'} == hit
    assert 'zebra' in tools.read({'path': 'Desktop/a.php'})['text']
    ops.run_plan([{'op': 'mv', 'from': 'Downloads/big.png', 'to': 'Documents/Inbox/'},
                  {'op': 'cp', 'from': 'Downloads/small.png', 'to': 'Desktop/'}])
    assert {r['path'] for r in ops.find(tag='screenshot')['rows']} == {'Documents/Inbox/big.png', 'Downloads/small.png', 'Desktop/small.png',
                                                                      'Downloads/again.bin'}
    I.sync(c, cat, 1)
    assert c.execute("SELECT count(*) FROM seen WHERE status='pending'").fetchone()[0] == 0     # nothing analysed twice
    c.close()


def test_labels_places_and_learning(tmp_path, monkeypatch):
    monkeypatch.setattr(L, 'HOME', tmp_path / 'labels'); monkeypatch.setattr(L.time, 'sleep', lambda s: None)
    axis = lambda i: np.eye(8, dtype='float32')[i]
    where = {'the flag of peru': 1, 'a photo of dog': 2, 'a photo of beagle': 3, 'a photo of poodle': 4, 'a photo of husky': 5}
    class Words:
        def text(self, strs): return np.stack([axis(where.get(s.lower(), 0)) for s in strs])
    lists = {'geonames': ['Peru', 'Chile', 'Cuba'], 'openimages': ['Dog', 'Tree', 'Sky'], 'wikidata': ['One x', 'Two x', 'Three x']}
    real = L.names
    monkeypatch.setattr(L, 'names', lambda spec: lists.get(spec['source']) or real(spec))
    (tmp_path / 'labels').mkdir()
    np.savez(tmp_path / 'labels/towns.npz', at=np.array([[52.52, 13.4], [40.71, -74.0]], 'f4'), label=np.array(['Berlin, Germany', 'New York City, United States']))
    monkeypatch.setattr(L, 'towns', lambda: None)
    assert L.refresh(Words(), budget=-1) is False and L.registry()['catalogues'].get('flags') is None      # out of time: carries on later
    assert L.refresh(Words()) is True; lab = L.Labels()
    assert [n for n, p in lab.match([axis(1)])] == ['flag of Peru'] and lab.place(52.5, 13.3) == 'Berlin, Germany' and lab.place(0, 0) is None and lab.place(-40, -100) is None
    c = I.connect(tmp_path / 'images.db')
    with c:
        for i in range(40):
            c.execute("INSERT INTO items(id,kind,lat,lon) VALUES(?,'image',40.7,-74.1)", (i + 1,))
            v = axis(2) + axis(3 + i % 3) * .6
            c.execute('INSERT INTO views VALUES(?,0,?)', (i + 1, I.pack(v / np.linalg.norm(v))))
    assert L.apply(c, lab) == 40 and L.apply(c, lab) == 0
    r = c.execute('SELECT place, labels FROM items WHERE id=1').fetchone(); assert r[0].startswith('New York') and 'Dog' in r[1]
    monkeypatch.setattr(L, 'kinds_of', lambda w: (dict(source='wikidata', classes='Q1', say='a photo of {}', show='{}'), ['Beagle', 'Poodle', 'Husky', 'Akita', 'Whippet']))
    assert L.learn(c, Words()) == ['kinds-of-dog'] and L.learn(c, Words()) == []          # kept because it describes them; asked once
    new = L.Labels(); assert new.rev != lab.rev and L.apply(c, new) == 40
    assert 'Beagle' in c.execute('SELECT labels FROM items WHERE id=1').fetchone()[0]
    assert c.execute("SELECT count(*) FROM words_fts WHERE words_fts MATCH 'beagle'").fetchone()[0] == 14
    with pytest.raises(ValueError): L.get('https://example.com/list.csv')
    assert L.clean(['Dog', 'dog', 'Q123', '<b>', 'x' * 99]) == ['Dog']
    c.close()


def test_gps_and_better_readers(drive, monkeypatch):
    assert F.where({1: 'S', 2: (33, 30, 0), 3: 'E', 4: (151, 12, 0)}) == (-33.5, 151.2)
    assert F.spot('+37.7749-122.4194+010.0/') == (37.7749, -122.4194)
    m, cat, state = drive
    for k, v in (('STATE', state), ('DB', state / 'images.db'), ('RESERVE', 0)): monkeypatch.setattr(I, k, v)
    (m / 'Desktop/n.php').write_text('<?php // hello there')
    with contextlib.closing(sqlite3.connect(cat)) as c, c: ops.insert_row(c, 'Desktop/n.php', ops.mount_entry('Desktop/n.php'))
    c = I.connect(state / 'images.db'); I.sync(c, cat, 1); I.work(c, I.Source(str(m)), Stub())
    waiting = lambda: [r[0] for r in c.execute("SELECT path FROM seen WHERE status='pending'")]
    I.sync(c, cat, 1); assert not waiting()
    monkeypatch.setitem(F.REVISION, 'text', 1); I.sync(c, cat, 1); assert 'Desktop/n.php' in waiting()
    I.work(c, I.Source(str(m)), Stub()); I.sync(c, cat, 1); assert not waiting()
    monkeypatch.setattr(F.shutil, 'which', lambda p: None)
    with pytest.raises(F.NoHelper): F.run(['ffmpeg'])
    c.close()


def test_a_folder_is_enough(tmp_path, monkeypatch):
    """A Mac: iCloud Drive is a folder and document packages are folders. Same catalog, same index, no other setup."""
    from autograph.connectors.apple.icloud_drive import crawl as C
    d = tmp_path / 'drive'; (d / 'Documents/Decks/plan.key/Data').mkdir(parents=True); (d / 'Desktop').mkdir()
    (d / 'Documents/Decks/plan.key/preview.jpg').write_bytes(data(picture(), 'JPEG')); (d / 'Desktop/shot.png').write_bytes(data(picture(), 'PNG'))
    for n in 'ab': (d / f'Desktop/{n}.txt').write_text(n)
    db = tmp_path / 'icloud.db'
    assert C.crawl(d, db)['added'] == 5 and C.crawl(d, db) == dict(entries=5, added=0, changed=0, gone=0)
    for k, v in (('STATE', tmp_path), ('DB', tmp_path / 'images.db'), ('RESERVE', 0)): monkeypatch.setattr(I, k, v)
    monkeypatch.setattr(I, 'ocr', lambda im, f: '')
    c = I.connect(tmp_path / 'images.db'); I.sync(c, db, 1); assert I.work(c, I.Source(str(d)), Stub()) == 'caught_up'
    assert dict(c.execute('SELECT s.path, i.kind FROM seen s JOIN items i ON i.id=s.item')) == {'Documents/Decks/plan.key': 'iwork', 'Desktop/shot.png': 'image'}
    c.close()
    (d / 'Desktop/shot.png').unlink(); assert C.crawl(d, db)['gone'] == 1
    import shutil; shutil.rmtree(d / 'Documents/Decks')
    with pytest.raises(RuntimeError): C.crawl(d, db)
