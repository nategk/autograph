"""What is said in audio and video -> text in the everything index, on this machine (no LLM, nothing leaves it).

images.py reads each recording once and keeps its sound here, small (<share>/files/sound/<sha>.ogg, about 11 MB an hour), so
a film is never downloaded twice, not even for a better speech model later. This module then listens, a slice at a time:
  1. silence and noise are cut away (Silero VAD), so only stretches with a voice are transcribed
  2. the language is recognised every few minutes (Whisper tiny)
  3. English goes to Parakeet v2, other European languages to Parakeet Ultra, the rest to Whisper turbo
The words join the file's other text in images.db, with the time in front of each paragraph ("[0:12:30] ..."), so search and
files_read find them. Progress is saved every few minutes inside a recording; a stop loses only those minutes.
Models are fetched once from the sherpa-onnx releases, checked against the SHA-256 below, and kept in AUTOGRAPH_SPEECH_MODEL
(default <share>/models/speech). Runs in its own process after each round of images.py; by hand:
  autograph run apple-icloud-drive speech [--budget SECONDS] [--fetch]
Needs the [speech] extra and ffmpeg. For a better model: change MODELS or engine() and raise REV; kept sound is heard again."""
from autograph.core import settings, vault
import argparse
import contextlib
import ctypes
import fcntl
import gc
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tarfile
import time
import urllib.request

from . import formats
from .extract import chunks

STATE = Path(settings.SHARE) / "files"
SOUND = STATE / "sound"
HOME = Path(os.path.expanduser(os.environ.get("AUTOGRAPH_SPEECH_MODEL") or Path(settings.SHARE) / "models" / "speech"))
THREADS = int(os.environ.get("AUTOGRAPH_SPEECH_THREADS") or 2)
REV = 1
RATE = 16000
BLOCK = 300                 # seconds of sound between saves
PARAGRAPH = 30              # seconds between time marks
LONGEST = 18                # seconds of speech in one piece: these models lose words on long clips
LIMIT = 28                  # never more than this: Whisper drops what comes after 30 seconds
SCHEMA = """CREATE TABLE IF NOT EXISTS speech(item INTEGER PRIMARY KEY REFERENCES items ON DELETE CASCADE, status TEXT NOT NULL,
 seconds REAL, heard REAL NOT NULL DEFAULT 0, begins INTEGER, languages TEXT, words INTEGER NOT NULL DEFAULT 0,
 attempts INTEGER NOT NULL DEFAULT 0, reason TEXT, rev INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS speech_queue ON speech(status);"""

RELEASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
PARAKEET = ("encoder.int8.onnx", "encoder.int8.weights", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")
MODELS = {   # name: (file in the release, SHA-256, what is kept of it)
    "vad": ("silero_vad.onnx", "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6", ("silero_vad.onnx",)),
    "language": ("sherpa-onnx-whisper-tiny.tar.bz2", "c46116994e539aa165266d96b325252728429c12535eb9d8b6a2b10f129e66b1",
                 ("tiny-encoder.int8.onnx", "tiny-decoder.int8.onnx")),
    "english": ("sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2", "624433efdbb37737d72289eb1fe3e192c0adbb7b4a66dab2df99025bd96f887a", PARAKEET),
    "european": ("sherpa-onnx-nemo-parakeet-tdt-0.6b-ultra-int8.tar.bz2", "6dcd52ec6163fbbd7315521f3b7b619ab59192518f9e56af495234dd59b0e533", PARAKEET),
    "world": ("sherpa-onnx-whisper-turbo.tar.bz2", "b11acbbcd660b44a8e0df33724feb5aaa709cf65668f2823d59f656312544f22",
              ("turbo-encoder.int8.onnx", "turbo-decoder.int8.onnx", "turbo-tokens.txt")),
}
EUROPEAN = set("bg hr cs da nl en et fi fr de el hu it lv lt mt pl pt ro sk sl es sv ru uk".split())
WIDE = set("zh yue ja ko ar hi ur bn ta te th vi id ms tl he tr fa".split())       # believed even when only some pieces are in it
ODD = set("nn haw cy la jw mi sa br oc yo sn ln tt bo ht fo lb".split())                  # what noise and music are usually taken for


def installed():
    return importlib.util.find_spec("sherpa_onnx") is not None


# ---------- models ----------

def model(name):
    """The folder of a model, fetched on first use."""
    file, sha, keep = MODELS[name]
    home = HOME / name
    if all((home / k).exists() for k in keep):
        return home
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    got = home / (file + ".part")
    try:
        h = hashlib.sha256()
        with urllib.request.urlopen(RELEASE + file, timeout=60) as r, open(got, "wb") as f:
            while b := r.read(1 << 20):
                h.update(b)
                f.write(b)
        if h.hexdigest() != sha:
            raise RuntimeError(f"{file}: not the file expected (SHA-256 differs)")
        if file.endswith(".onnx"):
            got.replace(home / file)
            return home
        with tarfile.open(got, "r:bz2") as t:
            for m in t:
                base = m.name.rsplit("/", 1)[-1]
                if m.isfile() and base in keep:
                    with open(home / (base + ".part"), "wb") as f:
                        src = t.extractfile(m)
                        while b := src.read(1 << 20):
                            f.write(b)
                    (home / (base + ".part")).replace(home / base)
        if not all((home / k).exists() for k in keep):
            raise RuntimeError(f"{file}: files are missing in it")
        return home
    finally:
        got.unlink(missing_ok=True)


class Ears:
    """Voice detection, language and transcription; one large model in memory at a time (the largest takes about 2 GB)."""

    def __init__(self, threads=THREADS):
        import numpy
        import sherpa_onnx
        self.np, self.so, self.threads = numpy, sherpa_onnx, threads
        self.name = self.big = self.lid = None

    def recognise(self):
        d, sherpa_onnx, threads = model("language"), self.so, self.threads
        self.lid = sherpa_onnx.SpokenLanguageIdentification(sherpa_onnx.SpokenLanguageIdentificationConfig(
            whisper=sherpa_onnx.SpokenLanguageIdentificationWhisperConfig(encoder=str(d / "tiny-encoder.int8.onnx"),
                                                                          decoder=str(d / "tiny-decoder.int8.onnx")), num_threads=threads))

    def voices(self):
        c = self.so.VadModelConfig()
        c.silero_vad.model = str(model("vad") / "silero_vad.onnx")
        c.silero_vad.threshold = .4
        c.silero_vad.min_silence_duration = .35
        c.silero_vad.min_speech_duration = .25
        c.silero_vad.max_speech_duration = LONGEST
        c.sample_rate = RATE
        return self.so.VoiceActivityDetector(c, buffer_size_in_seconds=90)

    def language(self, x):
        if self.lid is None:
            if self.name == "world":
                self.drop()
            self.recognise()
        s = self.lid.create_stream()
        s.accept_waveform(RATE, x[:28 * RATE])
        return self.lid.compute(s)

    def drop(self):
        self.big = self.name = None
        gc.collect()
        with contextlib.suppress(OSError, AttributeError):          # give it back to the system (Linux keeps it otherwise)
            ctypes.CDLL("libc.so.6").malloc_trim(0)

    def load(self, name):
        if name == self.name:
            return
        if name == "world":
            self.lid = None
        self.drop()                               # the old one leaves memory first
        d, rec = model(name), self.so.OfflineRecognizer
        if name == "world":
            self.big = rec.from_whisper(encoder=str(d / "turbo-encoder.int8.onnx"), decoder=str(d / "turbo-decoder.int8.onnx"),
                                        tokens=str(d / "turbo-tokens.txt"), language="", num_threads=self.threads)
        else:
            self.big = rec.from_transducer(encoder=str(d / PARAKEET[0]), decoder=str(d / PARAKEET[2]), joiner=str(d / PARAKEET[3]),
                                           tokens=str(d / PARAKEET[4]), num_threads=self.threads, model_type="nemo_transducer")
        self.name = name

    def hear(self, x):
        peak = float(self.np.abs(x).max()) if len(x) else 0
        if peak < 1e-4:
            return ""
        s = self.big.create_stream()
        s.accept_waveform(RATE, x * min(30, .9 / peak))        # these models miss very quiet speech
        self.big.decode_stream(s)
        return s.result.text.strip()


def engine(langs):
    """Which model hears a stretch, from the languages recognised in it."""
    langs = set(langs)
    if langs == {"en"}:
        return "english"
    if len(langs) == 1 and not langs <= EUROPEAN | ODD:
        return "world"
    return "european"                    # also when the two disagree: noise is often taken for a rare language


# ---------- keeping the sound ----------

def keep(path, sha, home=None):
    """The first sound track of a recording, small and mono. 'pending' when there is one, else 'no_sound'."""
    home = home or SOUND
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    out = home / f"{sha.hex()}.ogg"
    part = home / f"{sha.hex()}.part.ogg"
    try:
        formats.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", path, "-map", "0:a:0", "-vn", "-sn", "-dn", "-map_metadata", "-1", "-ac", "1", "-ar", RATE,
                     "-c:a", "libopus", "-b:a", "24k", "-application", "voip", part], 4 * 3600)
        if part.exists() and part.stat().st_size > 600:        # a damaged file still gives its first part
            part.replace(out)
            return "pending"
    except subprocess.TimeoutExpired:
        pass
    finally:
        part.unlink(missing_ok=True)
    return "no_sound"


def waiting(c):
    return c.execute("SELECT 1 FROM speech WHERE status='pending' LIMIT 1").fetchone() is not None


def progress(c, phase=None, **more):
    n = {r[0]: r[1:] for r in c.execute("SELECT status, count(*), coalesce(sum(seconds),0), coalesce(sum(heard),0) FROM speech WHERE status!='no_sound' GROUP BY status")}
    kept = sum(f.stat().st_size for f in SOUND.glob("*.ogg")) if SOUND.exists() else 0
    file = STATE / "speech-progress.json"
    if phase is None:                       # images.py passing by: new recordings, same pace
        try:
            old = json.loads(file.read_text())
            phase, more = "waiting its turn", {k: old[k] for k in ("times_real_time",) if k in old}
        except (OSError, ValueError):
            phase = "waiting its turn"
    d = dict(phase=phase, updated=time.strftime("%Y-%m-%dT%H:%M:%S"), files=sum(v[0] for v in n.values()), pending=n.get("pending", (0,))[0],
             gave_up=n.get("gave_up", (0,))[0], hours=round(sum(v[1] for v in n.values()) / 3600, 1),
             hours_heard=round(sum(v[2] for v in n.values()) / 3600, 1), sound_mb=kept >> 20, **more)
    t = file.with_suffix(".tmp")
    t.write_text(json.dumps(d, indent=1) + "\n")
    t.replace(file)
    return d


# ---------- listening ----------

def clock(s):
    s = int(s)
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}"


def pieces(file, start, ears):
    """(seconds from the beginning, samples) for each stretch of speech; (seconds, None) now and then where nobody speaks."""
    np = ears.np
    p = subprocess.Popen(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{start:.2f}", "-i", str(file), "-af", "highpass=f=60,dynaudnorm", "-f", "f32le",
                          "-ar", str(RATE), "-ac", "1", "-"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    vad, fed, told = ears.voices(), 0, start
    try:
        while True:
            b = p.stdout.read(512 * 4 * 32)
            x = np.frombuffer(b[:len(b) // 4 * 4], dtype="<f4")
            for i in range(0, len(x), 512):
                w = x[i:i + 512]
                vad.accept_waveform(w if len(w) == 512 else np.pad(w, (0, 512 - len(w))))
            fed += len(x)
            if not b:
                vad.flush()
            while not vad.empty():
                f = vad.front
                at, s = start + f.start / RATE, np.array(f.samples, dtype="float32")
                vad.pop()
                told = at + len(s) / RATE
                yield from cut(at, s, np)
            if not b:
                break
            here = start + fed / RATE
            if here - told > BLOCK + LONGEST and not vad.is_speech_detected():
                told = here
                yield here, None
    finally:
        p.kill()
        p.wait()


def cut(at, x, np):
    """A piece that is still too long, cut where it is quietest."""
    while len(x) > LIMIT * RATE:
        step = RATE // 10
        tail = x[LONGEST * RATE:LIMIT * RATE]
        loud = np.abs(tail[:len(tail) // step * step]).reshape(-1, step).mean(axis=1)
        n = LONGEST * RATE + int(loud.argmin()) * step + step // 2
        yield at, x[:n]
        at, x = at + n / RATE, x[n:]
    yield at, x


def packed(block, longest):
    """Short pieces joined up: Whisper takes as long over 2 seconds as over 28."""
    out = []
    for at, s in block:
        if out and out[-1][2] + len(s) <= longest * RATE:
            out[-1][1].append(s)
            out[-1][2] += len(s)
        else:
            out.append([at, [s], len(s)])
    return out


def transcribe(block, ears):
    """[(seconds, text)], languages"""
    longest = sorted((s for _, s in block), key=len, reverse=True)[:2]
    langs = [ears.language(s) for s in longest]
    if len(set(langs)) > 1 and set(langs) & WIDE:           # two languages in one stretch: each piece to its own model
        langs = [ears.language(s) for _, s in block]
        parts = {"european": [b for b, k in zip(block, langs) if k not in WIDE], "world": [b for b, k in zip(block, langs) if k in WIDE]}
    else:
        parts = {engine(langs): block}
    said = []
    for name, part in parts.items():
        if part:
            ears.load(name)
            if name == "world":
                part = [(at, ears.np.concatenate(ss)) for at, ss, _ in packed(part, 27)]
            said += [(at, ears.hear(s)) for at, s in part]
    return sorted((at, t) for at, t in said if any(ch.isalnum() for ch in t)), langs


def written(said, last=None):
    """Paragraphs with the time in front."""
    out = []
    for at, t in said:
        if last is None or at - last >= PARAGRAPH:
            out.append(f"\n[{clock(at)}] {t}")
            last = at
        else:
            out.append(" " + t)
    return "".join(out)


def add(c, item, text, heard, langs, words):
    """Append to the file's text and move the bookmark, together."""
    r = c.execute("SELECT i.chars, s.begins, s.languages FROM items i JOIN speech s ON s.item=i.id WHERE i.id=?", (item,)).fetchone()
    pos, begins = r["chars"], r["begins"]
    with c:
        if text:
            if begins is None:
                begins, text = pos, "\nSpoken words, written down by a machine (h:mm:ss):" + text
            for s in chunks([text], vault):
                c.execute("INSERT INTO words(item,pos,text) VALUES(?,?,?)", (item, pos, s))
                pos += len(s)
        had = json.loads(r["languages"] or "{}")
        for k in langs:
            had[k] = had.get(k, 0) + 1
        c.execute("UPDATE items SET chars=? WHERE id=?", (pos, item))
        c.execute("UPDATE speech SET begins=?, heard=?, languages=?, words=words+? WHERE item=?", (begins, heard, json.dumps(had), words, item))


def listen(c, row, ears, until):
    """One recording from its bookmark. True when finished, False when time is up."""
    file = SOUND / f"{row['sha'].hex()}.ogg"
    block, begun = [], row["heard"]

    def flush(upto):
        nonlocal block, begun
        said, langs = transcribe(block, ears) if block else ([], [])
        add(c, row["item"], written(said), upto, langs, sum(len(t.split()) for _, t in said))
        block, begun = [], upto
    for at, s in pieces(file, row["heard"], ears):
        if s is not None:
            block.append((at, s))
        end = at + (len(s) / RATE if s is not None else 0)
        if end - begun >= BLOCK:
            flush(end)
            progress(c, "listening", **pace())
            if time.monotonic() > until:
                return False
    flush(max(begun, row["seconds"] or 0))
    return True


_pace = [0., 0.]             # seconds of sound heard, seconds taken


def pace():
    return {"times_real_time": round(_pace[0] / _pace[1], 1)} if _pace[1] > 60 else {}


def length(file):
    try:
        return float(formats.probe(file)["format"]["duration"])
    except (KeyError, ValueError, subprocess.SubprocessError):
        return None


def prepare(c):
    """A better model hears everything again; sound whose file is gone goes too."""
    for item, begins in c.execute("SELECT item, begins FROM speech WHERE rev<? AND status IN ('done','gave_up')", (REV,)).fetchall():
        with c:
            if begins is not None:
                c.execute("DELETE FROM words WHERE item=? AND pos>=? AND pos<(1<<40)", (item, begins))
                c.execute("UPDATE items SET chars=? WHERE id=?", (begins, item))
            c.execute("UPDATE speech SET status='pending', heard=0, begins=NULL, languages=NULL, words=0, attempts=0 WHERE item=?", (item,))
    have = {r[0].hex() for r in c.execute("SELECT i.sha FROM speech s JOIN items i ON i.id=s.item")}
    for f in SOUND.glob("*.ogg"):
        if f.name.split(".")[0] not in have and time.time() - f.stat().st_mtime > 86400:
            f.unlink(missing_ok=True)


def run(c, ears, budget):
    until = time.monotonic() + budget
    prepare(c)
    while time.monotonic() < until:
        # shortest first: voice messages and clips become searchable before films and long talks
        row = c.execute("""SELECT s.item, s.seconds, s.heard, s.attempts, i.sha FROM speech s JOIN items i ON i.id=s.item WHERE s.status='pending'
            ORDER BY s.attempts, s.heard=0, s.seconds LIMIT 1""").fetchone()
        if row is None:
            return True
        file = SOUND / f"{row['sha'].hex()}.ogg"
        why = "its sound was not kept" if not file.exists() else "stopped the program three times" if row["attempts"] >= 3 else None
        if why:
            with c:
                c.execute("UPDATE speech SET status='gave_up', reason=? WHERE item=?", (why, row["item"]))
            continue
        with c:                   # counted before listening, so that a crash counts too
            c.execute("UPDATE speech SET attempts=attempts+1, seconds=coalesce(seconds,?) WHERE item=?", (length(file), row["item"]))
        row = c.execute("SELECT s.item, s.seconds, s.heard, s.attempts, i.sha FROM speech s JOIN items i ON i.id=s.item WHERE s.item=?", (row["item"],)).fetchone()
        t = time.monotonic()
        try:
            finished = listen(c, row, ears, until)
            with c:
                c.execute("UPDATE speech SET status=?, attempts=0, reason=NULL, rev=? WHERE item=?", ("done" if finished else "pending", REV, row["item"]))
        except sqlite3.Error:
            raise
        except Exception as e:
            with c:
                c.execute("UPDATE speech SET reason=?, status=CASE WHEN attempts>=3 THEN 'gave_up' ELSE 'pending' END WHERE item=?",
                          (f"{type(e).__name__}: {e}"[:160], row["item"]))
        _pace[0] += c.execute("SELECT heard FROM speech WHERE item=?", (row["item"],)).fetchone()[0] - row["heard"]
        _pace[1] += time.monotonic() - t
        progress(c, "listening", **pace())
    return not waiting(c)


def main(argv=None):
    from . import images
    ap = argparse.ArgumentParser(prog="autograph run apple-icloud-drive speech")
    ap.add_argument("--budget", type=int, default=1800, help="seconds to work before stopping at the next save")
    ap.add_argument("--fetch", action="store_true", help="only fetch the models")
    a = ap.parse_args(argv)
    os.umask(0o077)
    if a.fetch:
        for name in MODELS:
            print(name, model(name))
        return
    if not installed():
        sys.exit("speech: install the [speech] extra")
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = open(STATE / "speech.lock", "a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))         # the bookmark is already saved
    with contextlib.closing(images.connect()) as c:
        if not waiting(c) and not c.execute("SELECT 1 FROM speech WHERE rev<? AND status='done' LIMIT 1", (REV,)).fetchone():
            return
        progress(c, "listening")
        done = run(c, Ears(), a.budget)
        print(json.dumps(progress(c, "caught_up" if done else "waiting its turn", **pace())), flush=True)


if __name__ == "__main__":
    main()
