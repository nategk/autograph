"""The iCloud Drive image index on synthetic pictures, with a stub in place of the model."""
import contextlib, gzip, io, json, sqlite3, struct, zipfile, zlib
from pathlib import Path
import pytest
pytest.importorskip('PIL'); np = pytest.importorskip('numpy')
from PIL import Image
from autograph.connectors.apple.icloud_drive import formats as F, images as I, ops, tools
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
