"""Speech in recordings: keeping the sound, bookmarks, languages. The speech models are replaced by a stub."""
import contextlib, json, shutil, subprocess
import pytest
np = pytest.importorskip('numpy'); pytest.importorskip('PIL')
from autograph.connectors.apple.icloud_drive import images as I, speech as S
needs_ffmpeg = pytest.mark.skipif(not (shutil.which('ffmpeg') and shutil.which('ffprobe')), reason='ffmpeg')


class Ears:
    np = np; name = None
    def __init__(self, lang='en'): self.lang, self.heard = lang, []
    def language(self, x): return self.lang
    def load(self, name): self.name = name
    def hear(self, x): self.heard.append(len(x)); return f'word{len(self.heard)}.'


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(S, 'STATE', tmp_path); monkeypatch.setattr(S, 'SOUND', tmp_path / 'sound'); (tmp_path / 'sound').mkdir()
    with contextlib.closing(I.connect(tmp_path / 'images.db')) as c:
        yield c


def recording(c, sha=b'\x01' * 32, seconds=1000, before='Title of a song\n'):
    with c:
        item = c.execute("INSERT INTO items(sha,kind,seconds,chars) VALUES(?,'audio',?,?)", (sha, seconds, len(before))).lastrowid
        c.execute('INSERT INTO words(item,pos,text) VALUES(?,0,?)', (item, before))
        c.execute("INSERT INTO speech(item,status,seconds) VALUES(?,'pending',?)", (item, seconds))
    (S.SOUND / f'{sha.hex()}.ogg').write_bytes(b'x')
    return item


def talk(seconds=1000, every=50):
    def pieces(file, start, ears):
        for at in range(0, seconds, every):
            if at >= start: yield at, np.ones(10 * S.RATE, 'float32')
    return pieces


def text(c, item): return ''.join(r[0] for r in c.execute('SELECT text FROM words WHERE item=? AND pos<(1<<40) ORDER BY pos', (item,)))


def test_which_model():
    assert [S.engine(x) for x in (['en', 'en'], ['es', 'es'], ['en', 'it'], ['ja', 'ja'], ['ja', 'en'], ['haw', 'cy'], ['nn', 'nn'])] == \
        ['english', 'european', 'european', 'world', 'european', 'european', 'european']


def test_a_stop_loses_nothing_and_repeats_nothing(db, monkeypatch):
    monkeypatch.setattr(S, 'pieces', talk()); monkeypatch.setattr(S, 'length', lambda f: 1000)
    item, ears = recording(db), Ears()
    monkeypatch.setattr(S.time, 'monotonic', lambda: len(ears.heard))    # one second per piece heard
    assert S.run(db, ears, 5) is False                                   # time is up after the first block
    r = db.execute('SELECT * FROM speech').fetchone(); assert r['status'] == 'pending' and 300 <= r['heard'] < 400 and r['attempts'] == 0
    assert S.run(db, ears, 60) is True
    t = text(db, item); assert len(ears.heard) == 20 and [t.count(f'word{n}.') for n in range(1, 21)] == [1] * 20
    assert t.startswith('Title of a song\n') and '\n[0:00:00] word1.' in t and '[0:15:50] word20.' in t and t.count('Spoken words') == 1
    assert db.execute('SELECT chars FROM items').fetchone()[0] == len(t)
    r = db.execute('SELECT * FROM speech').fetchone(); assert (r['status'], r['heard'], r['words']) == ('done', 1000, 20) and set(json.loads(r['languages'])) == {'en'}
    assert db.execute("SELECT count(*) FROM words_fts WHERE words_fts MATCH 'word20'").fetchone()[0] == 1
    monkeypatch.setattr(S, 'REV', 2); S.prepare(db)                      # a better model: only the spoken part goes
    assert text(db, item) == 'Title of a song\n' and db.execute('SELECT status, heard FROM speech').fetchone()[:] == ('pending', 0)
    assert S.run(db, ears, 60) is True and text(db, item).count('Spoken words') == 1


def test_bad_recordings_do_not_block_others(db, monkeypatch):
    def pieces(file, start, ears):
        if '01' in file.name: raise RuntimeError('broken')
        yield 1, np.ones(S.RATE, 'float32')
    monkeypatch.setattr(S, 'pieces', pieces); monkeypatch.setattr(S, 'length', lambda f: 5)
    bad, good, gone = recording(db), recording(db, b'\x02' * 32), recording(db, b'\x03' * 32)
    (S.SOUND / ('03' * 32 + '.ogg')).unlink()
    assert S.run(db, Ears(), 60) is True
    assert {r[0]: r[1] for r in db.execute('SELECT item, status FROM speech')} == {bad: 'gave_up', good: 'done', gone: 'gave_up'}
    assert S.progress(db, 'x')['files'] == 3


def test_short_pieces_are_joined_for_whisper():
    e = Ears('ja'); said, langs = S.transcribe([(i * 5, np.ones(4 * S.RATE, 'float32')) for i in range(12)], e)
    assert e.name == 'world' and e.heard == [24 * S.RATE, 24 * S.RATE] and [a for a, _ in said] == [0, 30]


def test_long_pieces_are_cut_at_a_pause():
    x = np.ones(60 * S.RATE, 'float32'); x[22 * S.RATE:23 * S.RATE] = 0
    out = list(S.cut(100, x, np)); assert 122 < out[1][0] < 123 and sum(len(p) for _, p in out) == len(x) and max(len(p) for _, p in out) <= S.LIMIT * S.RATE


def test_two_languages_in_one_stretch():
    e = Ears(); e.language = lambda x: 'zh' if len(x) > 5 * S.RATE else 'en'
    used = []; e.load = lambda name: (used.append(name), setattr(e, 'name', name))
    said, langs = S.transcribe([(0, np.ones(4 * S.RATE, 'float32')), (10, np.ones(6 * S.RATE, 'float32')), (20, np.ones(3 * S.RATE, 'float32'))], e)
    assert used == ['european', 'world'] and [a for a, _ in said] == [0, 10, 20] and langs == ['en', 'zh', 'en']


@needs_ffmpeg
def test_keeping_sound(tmp_path):
    def make(name, *args): subprocess.run(['ffmpeg', '-v', 'error', '-y', *args, str(tmp_path / name)], check=True); return tmp_path / name
    tone, pic = ['-f', 'lavfi', '-i', 'sine=d=3'], ['-f', 'lavfi', '-i', 'color=d=1:s=64x64']
    home = tmp_path / 'sound'
    assert S.keep(make('a.wav', *tone), b'\x0a', home) == 'pending' and 2.9 < S.length(home / '0a.ogg') < 3.2
    assert S.keep(make('b.mkv', *pic, '-c:v', 'mjpeg'), b'\x0b', home) == 'no_sound' and [p.name for p in home.iterdir()] == ['0a.ogg']
