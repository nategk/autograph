"""What is inside one file: pictures to look at, text to search, a few facts. No LLM, no network, one file at a time.

look(path, name) recognises a file by its content first and its extension second and returns a Look. Every kind of file
gets an answer; one that holds neither pictures nor text comes back as its bare type.
  pictures   photos (also camera RAW, HEIC, icons), PSD/PSB, SVG, EPS, PDF and Illustrator pages, video frames
  design     Sketch (zip and the older SQLite form), Figma/FigJam, Keynote/Pages/Numbers, InDesign, Flash (SWF, FLA),
             SketchUp, DWG, OmniGraffle, 3D meshes: their previews, embedded pictures and the words in them
  text       code, web pages, plists, chats, saved mail, old Office files; names inside archives; audio tags
Improving a reader: raise its number in REVISION, and only files of that kind are read again.
HELPERS are ordinary command-line programs (apt on Linux, Homebrew on a Mac); without one, its formats are skipped, not failed.
Files are untrusted: helpers run with a time and memory limit, macros and scripts never run, nothing is fetched."""
import base64
import bz2
import datetime as dt
import gzip
import html
import io
import itertools
import json
import lzma
import math
import mmap
import os
from pathlib import Path
import plistlib
import re
import shutil
import sqlite3
import struct
import subprocess
import tarfile
import threading
import zipfile
import zlib
from dataclasses import dataclass, field

SIDE = 2200                 # longest side kept: enough for OCR, small in memory
VIEWS = 24                  # pictures kept per file (slides, pages, video frames, embedded pictures)
TEXT = 2_000_000            # characters kept per file; code and data are capped lower, saved mail higher
CODE = 30_000
MAIL = 20_000_000
HEAVY = threading.BoundedSemaphore(2)      # large decodes and page renders at the same time
RAW = set("cr2 cr3 nef arw dng raf orf rw2 srf sr2 pef".split())
VIDEO = set("mov mp4 m4v avi mkv webm wmv flv 3gp mpg mpeg mts m2ts vob ogv dv".split())
AUDIO = set("mp3 m4a wav aif aiff aac flac ogg wma caf amr m4b m4p mid pcm".split())
LOW_VALUE = set("js mjs css map scss scssc less svn-base glif pot po lock min json xsd dtd strings".split())
FONTS = set("ttf otf ttc dfont".split())

REVISION = {"video": 1, "audio": 1}               # 1: their sound is kept for speech.py. kind -> number, 0 if absent; e.g. {"flash": 1} after teaching swf() something new
HELPERS = {"tesseract": "tesseract-ocr|tesseract", "pdftoppm": "poppler-utils|poppler", "ffmpeg": "ffmpeg|ffmpeg", "exiftool": "libimage-exiftool-perl|exiftool",
           "rsvg-convert": "librsvg2-bin|librsvg", "gs": "ghostscript|ghostscript", "vipsthumbnail": "libvips-tools|vips", "catdoc": "catdoc|catdoc",
           "7z": "7zip|sevenzip", "zstd": "zstd|zstd", "file": "file|file"}


class Unreadable(Exception):
    pass


class NoHelper(Exception):
    """A program this format needs is not installed: the file waits for it."""


@dataclass
class Look:
    kind: str = "file"
    views: list = field(default_factory=list)      # PIL RGB pictures, the most telling one first
    text: object = ()                              # an iterable of strings
    cap: int = TEXT
    read: bool = True                              # False: its words were already in the file, no OCR
    scan: object = None                            # callable -> page pictures to OCR in full (scanned PDFs)
    width: int = None
    height: int = None
    seconds: float = None
    taken: str = None
    camera: str = None
    gps: int = 0
    at: tuple = None                               # latitude, longitude
    larger: object = None                          # callable -> the picture at reading size, when views[0] is smaller
    note: str = None


# ---------- helpers ----------

def run(cmd, timeout=120, mem=2048, **kw):
    """A helper program, first in line if memory runs out, with its own memory limit."""
    cmd = [str(c) for c in cmd]
    if not shutil.which(cmd[0]) and cmd[0] == "7z" and shutil.which("7zz"):
        cmd[0] = "7zz"
    if not shutil.which(cmd[0]):
        raise NoHelper(cmd[0])
    pre = (["choom", "-n", "900", "--"] if shutil.which("choom") else []) + \
          (["prlimit", f"--as={mem * 1024 * 1024}", "--core=0", "--"] if shutil.which("prlimit") else [])
    env = dict(os.environ, OMP_THREAD_LIMIT="1", VIPS_CONCURRENCY="1", LC_ALL="C.UTF-8")
    return subprocess.run(pre + cmd, stdin=subprocess.DEVNULL, stdout=kw.pop("stdout", subprocess.PIPE),
                          stderr=subprocess.DEVNULL, timeout=timeout, env=env, **kw)


def pil():
    from PIL import Image, ImageFile
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    Image.MAX_IMAGE_PIXELS = None
    ImageFile.LOAD_TRUNCATED_IMAGES = True
    return Image


def box(size, side):
    """Longest side allowed: long page captures keep enough width to stay readable."""
    r = max(size) / max(1, min(size))
    return (min(12_000, int(side * max(1, r / 2))),) * 2


def flat(im, side=SIDE):
    """RGB on white, at most `side` pixels long (more for long page captures)."""
    Image = pil()
    fit = box(im.size, side)
    if im.mode in ("I", "I;16", "I;16B", "F"):
        lo, hi = im.getextrema()
        im = im.convert("F").point(lambda v: (v - lo) * 255.0 / ((hi - lo) or 1)).convert("L")
    if "A" in im.mode or "transparency" in im.info:
        rgba = im.convert("RGBA")
        rgba.thumbnail(fit)
        out = Image.new("RGB", rgba.size, "white")
        out.paste(rgba, mask=rgba.getchannel("A"))
        return out
    im.thumbnail(fit)
    return im.convert("RGB")


def decode(src, side=SIDE):
    """Bytes or a path -> flat picture."""
    Image = pil()
    with Image.open(io.BytesIO(src) if isinstance(src, (bytes, bytearray)) else src) as im:
        if im.format == "JPEG":
            im.draft("RGB", (side, side))
        return flat(im, side)


def quiet(fn, *a):
    try:
        return fn(*a)
    except NoHelper:
        raise
    except Exception:
        return None


def big_first(pics, n=VIEWS, least=48):
    """The largest distinct pictures, as decoded views."""
    out, seen = [], set()
    for b in pics:
        key = (len(b), bytes(b[-64:]))
        if key in seen:
            continue
        seen.add(key)
        im = quiet(decode, b, 1024)
        if im and min(im.size) >= least and max(hi - lo for lo, hi in im.getextrema()) > 8:      # not a blank one
            out.append(im)
            out.sort(key=lambda i: -i.size[0] * i.size[1])
            del out[n:]
    return out


JUNK = re.compile(r"^(?:[\$_@]|(?:NS|MS|CG|UI|CF|AV|SCT)[A-Z]|\{+[\d\-., {]|[0-9A-Fa-f\-]{16,}$|[\d.,:;%/ +\-]+$|[a-z]+(?:[A-Z][a-z]+)+$)")
WORD = re.compile(r"[^\W\d_]{3,}")


def tidy(strings, least=2):
    """Drop repeats, class names, identifiers and numbers from strings pulled out of a design file."""
    seen = set()
    for s in strings:
        s = s.strip()
        if len(s) < least or s in seen or JUNK.match(s) or not re.search(r"[^\W\d_]", s):
            continue
        if len(seen) < 400_000:
            seen.add(s)
        yield s + "\n"


def wordy(s, words):
    if sum(c.isascii() for c in s) < .7 * len(s):
        return False
    good = sum(c.isalpha() or c in " '.,-" for c in s)
    return good >= .82 * len(s) and sum(bool(re.search("[aeiouyåäöéAEIOUY]", w)) for w in WORD.findall(s)) >= words


def loose_strings(b):
    """Readable phrases in a binary file: UTF-16 names and labels, and ASCII with several real words."""
    for m in re.finditer(rb"(?:[\x20-\x7e\xc0-\xff]\x00){4,}", b):
        s = m[0].decode("utf-16-le", "replace")
        if wordy(s, 1):
            yield s
    for m in re.finditer(rb"[\x20-\x7e]{12,}", b):
        s = m[0].decode("latin1")
        if " " in s and wordy(s, 3):
            yield s


def carve(b, tries=80):
    """JPEG and PNG pictures embedded in a binary file."""
    hits = [m.start() for m in itertools.islice(re.finditer(rb"\xff\xd8\xff[\xc0-\xfe]|\x89PNG\r\n\x1a\n", b), 4000)]
    if len(hits) > tries:                     # spread over the file, always with the first few
        hits = hits[:20] + hits[20::max(1, len(hits) // (tries - 20))]
    for i, at in enumerate(hits):
        if b[at:at + 1] == b"\x89":
            end = b.find(b"IEND\xaeB`\x82", at)
            yield b[at:end + 8] if end > 0 else b[at:at + 8_000_000]
        else:
            end = b.find(b"\xff\xd9", at + 200)
            nxt = b.find(b"\xff\xd8\xff", at + 3, end) if end > 0 else -1
            if nxt > 0:                       # a thumbnail inside the picture's own header
                end = b.find(b"\xff\xd9", b.find(b"\xff\xd9", at + 200) + 2)
            yield b[at:end + 2] if end > 0 else b[at:at + 8_000_000]


def mapped(path):
    with open(path, "rb") as f:
        return mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)


def xmp_pictures(b):
    for m in itertools.islice(re.finditer(rb"(?:xmpGImg|xapGImg):image>([^<]{100,})<", b), 40):
        raw = quiet(base64.b64decode, re.sub(rb"&#x[aA];|\s", b"", m[1]))
        if raw:
            yield raw


def exif(path):
    """Facts from any camera file: size, when, which camera, whether it has a place."""
    p = run(["exiftool", "-j", "-n", "-fast", "-ImageWidth", "-ImageHeight", "-DateTimeOriginal", "-CreateDate", "-Make",
             "-Model", "-Composite:GPSLatitude", "-Composite:GPSLongitude", "-Orientation", path], 60)
    d = (json.loads(p.stdout or b"[{}]") or [{}])[0]
    when = str(d.get("DateTimeOriginal") or d.get("CreateDate") or "")
    return dict(width=d.get("ImageWidth"), height=d.get("ImageHeight"), camera=camera(d.get("Make"), d.get("Model")),
                taken=stamp(when), gps=1 if d.get("GPSLatitude") else 0,
                at=(d["GPSLatitude"], d["GPSLongitude"]) if isinstance(d.get("GPSLatitude"), (int, float)) and isinstance(d.get("GPSLongitude"), (int, float)) else None), d.get("Orientation")


def camera(make, model):
    make, model = str(make or "").strip(" \0"), str(model or "").strip(" \0")
    return (model if model.startswith(make) else f"{make} {model}").strip() or None


def stamp(s):
    m = re.match(r"(\d{4})[:\-](\d\d)[:\-](\d\d)[ T](\d\d:\d\d:\d\d)", str(s or ""))
    return f"{m[1]}-{m[2]}-{m[3]} {m[4]}" if m and "1970" < m[1] < "2100" else None


# ---------- pictures ----------

def picture(path, name=""):
    Image = pil()
    o = Look("image")
    try:
        im = Image.open(path)
    except Exception:
        im = None
    if im is None:
        return other_picture(path)
    with im:
        o.width, o.height = im.size
        try:
            e = im.getexif()
            sub = e.get_ifd(0x8769)
            o.taken = stamp(sub.get(36867) or e.get(306))
            o.camera = camera(e.get(271), e.get(272))
            o.at = quiet(where, e.get_ifd(0x8825))
            o.gps = 1 if o.at else 0
            turn = e.get(274)
        except Exception:
            turn = None
        big = o.width * o.height
        if big > 40_000_000 and im.format != "JPEG":
            o.views = [vips(path)]
            return o
        turn = turn if im.format not in ("HEIF", "HEIC") else None
        # a photo from a camera is looked at small, which is several times faster; if it shows a page it is read again larger
        side = 1000 if o.camera and im.format == "JPEG" else SIDE
        with HEAVY if big > 12_000_000 else threading.Lock():
            if im.format == "JPEG":
                im.draft("RGB", (side, side))
            v = flat(im, side)
        o.views = [upright(v, turn)]
        if side < SIDE < max(o.width, o.height):
            o.larger = lambda: upright(decode(path), turn)
    return o


def where(g):
    """Decimal degrees from a photo's GPS block."""
    d = lambda v: float(v[0]) + float(v[1]) / 60 + float(v[2]) / 3600
    lat, lon = d(g[2]) * (-1 if g.get(1) == "S" else 1), d(g[4]) * (-1 if g.get(3) == "W" else 1)
    return (round(lat, 5), round(lon, 5)) if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon) else None


def upright(im, turn):
    t = {3: 180, 6: 270, 8: 90}.get(turn)
    return im.rotate(t, expand=True) if t else im


def vips(path):
    out = str(path) + ".v.jpg"
    try:
        with HEAVY:
            run(["vipsthumbnail", path, "--size", f"{SIDE}x{SIDE}>", "-o", out], 900, 3072)
        return decode(out)
    finally:
        Path(out).unlink(missing_ok=True)


def other_picture(path):
    """Formats Pillow does not know: libvips, then ffmpeg."""
    im = quiet(vips, path)
    if im is None:
        p = quiet(run, ["ffmpeg", "-v", "error", "-i", path, "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"], 90)
        im = quiet(decode, p.stdout) if p and p.stdout else None
    if im is None:
        raise Unreadable("undecodable picture")
    return Look("image", [im], width=im.size[0], height=im.size[1])


def raw(path, name=""):
    facts, turn = exif(path)
    o = Look("image", **facts, note="camera raw")
    best = b""
    for tag in ("JpgFromRaw", "PreviewImage", "OtherImage", "ThumbnailImage"):
        p = run(["exiftool", "-b", "-" + tag, path], 90)
        if len(p.stdout) > len(best):
            best = p.stdout
        if len(best) > 300_000:
            break
    o.views = [upright(decode(best), turn)] if best else picture(path).views
    return o


def psd(path, name=""):
    o = Look("photoshop")
    b = mapped(path)
    o.height, o.width = struct.unpack(">II", b[14:22])
    im = None
    if b[4:6] == b"\0\1" and o.width * o.height <= 80_000_000:
        with HEAVY:
            im = quiet(decode, path)
    if im is None or len(im.getcolors(4) or range(5)) < 2:       # no flattened copy saved: the small preview instead
        p = run(["exiftool", "-b", "-PhotoshopThumbnail", path], 90)
        im = quiet(decode, p.stdout) or im
    o.views = [im] if im else []

    def words():
        for m in re.finditer(rb"Txt TEXT", b):
            n, = struct.unpack(">I", b[m.end():m.end() + 4])
            yield b[m.end() + 4:m.end() + 4 + 2 * min(n, 100_000)].decode("utf-16-be", "replace").replace("\r", "\n").strip("\0")
        for m in re.finditer(rb"8BIMluni", b):
            n, = struct.unpack(">I", b[m.end() + 4:m.end() + 8])
            if n < 500:
                yield b[m.end() + 8:m.end() + 8 + 2 * n].decode("utf-16-be", "replace").strip("\0")
    o.text = tidy(words())
    return o


def svg(path, name=""):
    o = Look("vector")
    p = run(["rsvg-convert", "--keep-aspect-ratio", "-w", "1024", "-h", "1024", "-b", "white", path], 60)
    im = quiet(decode, p.stdout)
    if im is None:
        raise Unreadable("undecodable svg")
    o.views, (o.width, o.height) = [im], im.size
    b = Path(path).read_bytes()
    o.text = tidy(html.unescape(re.sub(r"<[^>]+>", " ", m[1].decode("utf-8", "replace")))
                  for m in re.finditer(rb"(?s)<(?:text|title|desc)\b[^>]*>(.*?)</(?:text|title|desc)>", b))
    return o


# ---------- pages ----------

def pdf_facts(path):
    d = dict(line.split(":", 1) for line in run(["pdfinfo", path], 60).stdout.decode("utf-8", "replace").splitlines() if ":" in line)
    m = re.search(r"([\d.]+) x ([\d.]+)", d.get("Page size", ""))
    return int(d.get("Pages", "0").strip() or 0), *((float(m[1]), float(m[2])) if m else (0, 0))


def pdf_page(path, n, side):
    with HEAVY:
        p = run(["pdftoppm", "-f", n, "-l", n, "-scale-to", side, "-jpeg", "-singlefile", path], 180)
    return decode(p.stdout) if p.stdout else None


def pdf(path, name=""):
    pages, w, h = pdf_facts(path)
    if not pages:
        return eps(path)
    o = Look("illustrator" if name.lower().endswith(".ai") else "pdf", width=round(w), height=round(h), note=f"{pages} pages")
    for n in range(1, min(pages, 3) + 1):
        im = quiet(pdf_page, path, n, 1400)
        if im:
            o.views.append(im)
    got = run(["pdftotext", "-enc", "UTF-8", "-l", "200", path, "-"], 300).stdout.decode("utf-8", "replace")
    if re.search(r"[^\W\d_]{3}", got):
        # the document text index already covers .pdf files; keep the words of the ones it does not list
        o.text, o.read = () if name.lower().endswith(".pdf") else (got,), False
    elif min(w, h) >= 250:                        # a page-sized scan, not an icon
        o.scan = lambda: (im for n in range(1, pages + 1) if (im := quiet(pdf_page, path, n, 1900)))
    if not o.views and not got.strip():
        raise Unreadable("undecodable pdf")
    return o


def eps(path, name=""):
    o = Look("vector")
    b = mapped(path)
    out = str(path) + ".gs.png"
    try:
        with HEAVY:
            quiet(run, ["gs", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-q", "-dEPSCrop", "-sDEVICE=png16m", "-r100", "-dLastPage=1",
                        "-dTextAlphaBits=4", "-dGraphicsAlphaBits=4", "-sOutputFile=" + out, path], 150)
        im = quiet(decode, out)
    finally:
        Path(out).unlink(missing_ok=True)
    o.views = [im] if im else big_first(itertools.chain(xmp_pictures(b), carve(b)), 2)
    if im:
        o.width, o.height = im.size
    o.text = tidy(s for s in (m[1].decode("latin1") for m in re.finditer(rb"\(((?:[^()\\]|\\.){4,400})\)\s*(?:Tj|Tx|show)", b)) if wordy(s, 1))
    if not o.views:
        raise Unreadable("undecodable drawing")
    return o


# ---------- video and sound ----------

def probe(path):
    p = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path], 120)
    return json.loads(p.stdout or b"{}")


def spot(s):
    m = re.match(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)", str(s or ""))
    return (float(m[1]), float(m[2])) if m and abs(float(m[1])) <= 90 and abs(float(m[2])) <= 180 else None


def video(path, name=""):
    d = probe(path)
    fmt, streams = d.get("format", {}), d.get("streams", [])
    tags = {k.lower(): str(v) for s in [fmt, *streams] for k, v in (s.get("tags") or {}).items()}
    seconds = float(fmt.get("duration") or 0) or None
    pics = [s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")]
    names = [tags[k] for k in ("title", "artist", "album", "genre", "comment", "description") if tags.get(k)]
    if not pics:
        if not streams:
            raise Unreadable("no media streams")
        cover = run(["ffmpeg", "-v", "error", "-i", path, "-an", "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"], 60).stdout
        im = quiet(decode, cover, 800) if cover else None
        return Look("audio", [im] if im else [], [n + "\n" for n in names], seconds=seconds)
    o = Look("video", seconds=seconds, width=pics[0].get("width"), height=pics[0].get("height"), text=[n + "\n" for n in names],
             taken=stamp(tags.get("com.apple.quicktime.creationdate") or tags.get("creation_time")),
             camera=camera(tags.get("com.apple.quicktime.make") or tags.get("make"), tags.get("com.apple.quicktime.model") or tags.get("model")),
             at=spot(tags.get("com.apple.quicktime.location.iso6709") or tags.get("location")))
    o.gps = 1 if o.at else 0
    n = min(12, max(1, int((seconds or 0) // 8) + 1))
    for i in range(n):
        at = (seconds or 0) * (i + .5) / n
        p = quiet(run, ["ffmpeg", "-v", "error", "-threads", "2", "-ss", f"{at:.2f}", "-i", path, "-frames:v", "1", "-an", "-sn",
                        "-vf", "scale='min(1600,iw)':-2", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "4", "-"], 180)
        im = quiet(decode, p.stdout) if p and p.stdout else None
        if im:
            o.views.append(im)
    if not o.views:
        p = quiet(run, ["ffmpeg", "-v", "error", "-i", path, "-frames:v", "1", "-f", "image2pipe", "-c:v", "mjpeg", "-"], 180)
        im = quiet(decode, p.stdout) if p and p.stdout else None
        if not im:
            raise Unreadable("undecodable video")
        o.views = [im]
    return o


# ---------- zip-based files ----------

class Zip:
    """A zip that may lack its index: iCloud delivers document packages (Keynote, Pages, OmniGraffle) padded or cut."""

    def __init__(self, path):
        self.path, self.z, self.salvaged = path, None, None
        try:
            self.z = zipfile.ZipFile(path)
        except zipfile.BadZipFile:
            size = os.path.getsize(path)
            b = mapped(path)
            at = b.rfind(b"PK\5\6")
            if at > 0 and at + 22 < size:                       # a complete zip followed by padding
                n, = struct.unpack("<H", b[at + 20:at + 22])
                b.close()
                os.truncate(path, at + 22 + n)
                self.z = quiet(zipfile.ZipFile, path)
        if self.z is None:
            self.salvaged = dict(self._walk())
            if not self.salvaged:
                raise Unreadable("broken zip")

    def _walk(self):
        b = mapped(self.path)
        at = 0
        while (at := b.find(b"PK\3\4", at)) >= 0 and at + 30 < len(b):
            flags, how, _, _, crc, small, large, n, x = struct.unpack("<HHHHIIIHH", b[at + 6:at + 30])
            name = b[at + 30:at + 30 + n].decode("utf-8", "replace")
            start = at + 30 + n + x
            if flags & 8 and not small:                         # length unknown: up to the next entry
                end = start
                while (end := b.find(b"PK", end)) >= 0 and b[end:end + 4] not in (b"PK\3\4", b"PK\7\x08", b"PK\1\2"):
                    end += 2
                end = end if end >= 0 else len(b)
            else:
                end = min(start + small, len(b))
            yield name, (start, end, how)
            at = max(end, at + 4)

    def names(self):
        return self.z.namelist() if self.z else list(self.salvaged)

    def size(self, name):
        if self.z:
            return self.z.getinfo(name).file_size
        start, end, _ = self.salvaged[name]
        return end - start

    def read(self, name, limit=256 * 1024 * 1024):
        if self.z:
            with self.z.open(name) as f:
                return f.read(limit)
        start, end, how = self.salvaged[name]
        b = mapped(self.path)[start:end]
        return zlib.decompressobj(-15).decompress(b, limit) if how == 8 else b[:limit]


PICS = re.compile(r"(?i)\.(?:png|jpe?g|tiff?|gif|webp|heic|bmp)$")


def unzip(path, name=""):
    z = Zip(path)
    names = z.names()
    have = set(names)
    low = name.lower()
    if "canvas.fig" in have:
        return figma(path, z)
    if "document.json" in have and any(n.startswith("pages/") for n in names):
        return sketch(z)
    if any(n.startswith("Index/") or n in ("Index.zip", "index.xml", "index.apxl", "index.apxl.gz") for n in names) or low.endswith((".key", ".pages", ".numbers")):
        return iwork(path, z)
    if "DOMDocument.xml" in have or any(n.endswith("/DOMDocument.xml") for n in names):
        o = Look("flash")
        o.text = tidy(s for n in names if n.endswith(".xml") for m in re.finditer(
            r'(?s)<characters>(.*?)</characters>|\b(?:name|libraryItemName)="([^"]{3,200})"', z.read(n).decode("utf-8", "replace"))
            for s in [html.unescape(m[1] or m[2])])
        o.views = big_first((z.read(n) for n in names if PICS.search(n)), 8)
        return o
    if "[Content_Types].xml" in have:
        pics = [n for n in names if PICS.search(n)]
        thumb = [n for n in pics if "humbnail" in n]
        pics = thumb + sorted((n for n in pics if n not in thumb), key=lambda n: -z.size(n))[:16]
        return Look("office", big_first((z.read(n) for n in pics if quiet(z.size, n)), 12))
    if low.endswith((".graffle", ".idml", ".epub", ".xd", ".afdesign", ".procreate", ".framer", ".rtfd", ".numbers-tef")):
        o = Look("design" if not low.endswith((".epub", ".rtfd")) else "document")
        o.views = big_first((z.read(n) for n in sorted((n for n in names if PICS.search(n)), key=lambda n: -z.size(n))[:20]), 12)

        def words():
            for n in names:
                e = n.lower().rsplit(".", 1)[-1]
                if e in ("plist", "gz", "graffle"):
                    b = z.read(n)
                    yield from plist_strings(gzip.decompress(b) if b[:2] == b"\x1f\x8b" else b)
                elif e in ("xml", "html", "xhtml", "htm", "json") and not n.startswith(("META-INF", "Resources")):
                    yield strip(z.read(n).decode("utf-8", "replace"))
        o.text = tidy(words())
        return o
    return Look("archive", big_first((z.read(n) for n in names if re.search(r"(?i)(?:preview|thumbnail)\.(?:png|jpe?g)$", n)), 2),
                [n + "\n" for n in names[:20_000]], note=f"{len(names)} files inside")


def json_strings(b, keys):
    rx = re.compile(rb'"(?:%s)"\s*:\s*("(?:[^"\\]|\\.)*")' % b"|".join(k.encode() for k in keys))
    for m in rx.finditer(b):
        s = quiet(json.loads, m[1].decode("utf-8", "replace"))
        if s:
            yield s


def sketch(z):
    names = z.names()
    o = Look("sketch", read=False)
    pre = [n for n in names if n.startswith("previews/")]
    pics = sorted((n for n in names if n.startswith("images/")), key=lambda n: -z.size(n))[:24]
    o.views = big_first((z.read(n) for n in pre), 2) + big_first((z.read(n) for n in pics), 12)
    o.text = tidy(s for n in names if n.startswith("pages/") or n == "document.json"
                  for s in json_strings(z.read(n, 1 << 30), ("string", "name", "stringValue")))
    return o


def sketch_sqlite(path):
    """Sketch before version 43: an archived object graph in SQLite. It has no page preview, so: its words and its pictures."""
    with sqlite3.connect(Path(path).as_uri() + "?mode=ro&immutable=1", uri=True) as c:
        row = c.execute("SELECT rowid, length(value) FROM payload WHERE name='main'").fetchone()
        out = str(path) + ".bpl"
        try:
            with c.blobopen("payload", "value", row[0], readonly=True) as src, open(out, "wb") as f:
                while block := src.read(4 * 1024 * 1024):
                    f.write(block)
            b = mapped(out)
        finally:
            Path(out).unlink(missing_ok=True)
    return Look("sketch", big_first(bplist(b, pictures=True), 16), read=False, text=tidy(labels(bplist(b))))


def labels(strings):
    """Without the archive's own field names ("do_objectID", "pages"), which every such file repeats."""
    return (s for s in strings if not re.match(r"[a-z][\w.]*$|NS\.|[A-Z][A-Za-z]+(?:ID|URL)$", s))


def bplist(b, pictures=False):
    """Strings (or the pictures) in a binary property list, read object by object without building the graph."""
    if b[:6] != b"bplist":
        return
    offs, refs, count, _top, table = struct.unpack(">6xBBQQQ", b[-32:])
    for i in range(count):
        at = int.from_bytes(b[table + i * offs:table + (i + 1) * offs], "big")
        mark = b[at]
        what, n = mark >> 4, mark & 15
        if what not in (4, 5, 6):
            continue
        at += 1
        if n == 15:
            size = 1 << (b[at] & 15)
            n = int.from_bytes(b[at + 1:at + 1 + size], "big")
            at += 1 + size
        if pictures:
            if what == 4 and n > 500 and b[at:at + 4] in (b"\x89PNG", b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xe1", b"II*\0", b"MM\0*", b"GIF8"):
                yield b[at:at + n]
            elif what == 4 and b[at:at + 6] == b"bplist":
                yield from bplist(b[at:at + n], True)
        elif what == 4:
            if b[at:at + 6] == b"bplist":
                yield from bplist(b[at:at + n])
            elif b[at:at + 11] == b"\x04\x0bstreamtyp":           # an old archived attributed string
                yield from (m[0].decode("utf-8", "replace") for m in re.finditer(rb"[\x20-\x7e\x80-\xff]{4,}", b[at:at + n]) if b" " in m[0])
        elif n < 1_000_000:
            yield b[at:at + n].decode("ascii", "replace") if what == 5 else b[at:at + 2 * n].decode("utf-16-be", "replace")


def plist_strings(b):
    if b[:6] == b"bplist":
        yield from bplist(b)
        return
    for m in re.finditer(rb"(?s)<string>(.*?)</string>", b):
        s = html.unescape(m[1].decode("utf-8", "replace"))
        if s.startswith("{\\rtf"):
            from .extract import rtf
            s = quiet(lambda: "".join(rtf(io.BytesIO(s.encode("latin1", "replace"))))) or ""
        yield s


def figma(path, z=None):
    """Figma and FigJam: the thumbnail, the pictures placed in the file, and the strings of its compact binary document."""
    o = Look("figma", read=False)
    b = z.read("canvas.fig", 1 << 30) if z else Path(path).read_bytes()
    parts, at = [], 12
    while at + 4 < len(b):
        n, = struct.unpack("<I", b[at:at + 4])
        parts.append(b[at + 4:at + 4 + n])
        at += 4 + n
    thumb = [p for p in parts if p[:4] == b"\x89PNG"]
    if z:
        thumb = [z.read(n) for n in z.names() if n == "thumbnail.png"] or thumb
        pics = sorted((n for n in z.names() if n.startswith("images/") and not n.endswith("/")), key=lambda n: -z.size(n))[:24]
        o.views = big_first(thumb, 1) + big_first((z.read(n) for n in pics), 14)
    else:
        o.views = big_first(thumb, 1)
    doc = parts[1] if len(parts) > 1 else b""
    if doc[:4] == b"\x28\xb5\x2f\xfd":
        p = subprocess.run(["zstd", "-dcq", "-M512MB"], input=doc, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=300)
        doc = p.stdout
    elif doc:
        doc = zlib.decompressobj(-15).decompress(doc, 1 << 30)
    found = (m[1] for m in re.finditer(rb"((?:[\x20-\x7e\n]|[\xc2-\xf4][\x80-\xbf]+){4,})\x00", doc))
    o.text = tidy(s for s in (quiet(f.decode) for f in found) if s and wordy(s, 1))
    return o


def snappy(b):
    """One IWA chunk (raw Snappy, no checksum)."""
    at = shift = size = 0
    while True:
        c = b[at]; at += 1
        size |= (c & 127) << shift
        shift += 7
        if c < 128:
            break
    out = bytearray()
    while at < len(b):
        c = b[at]; at += 1
        kind = c & 3
        if kind == 0:
            n = c >> 2
            if n >= 60:
                k = n - 59
                n = int.from_bytes(b[at:at + k], "little")
                at += k
            out += b[at:at + n + 1]
            at += n + 1
            continue
        if kind == 1:
            n, back = ((c >> 2) & 7) + 4, ((c >> 5) << 8) | b[at]
            at += 1
        elif kind == 2:
            n, back = (c >> 2) + 1, int.from_bytes(b[at:at + 2], "little")
            at += 2
        else:
            n, back = (c >> 2) + 1, int.from_bytes(b[at:at + 4], "little")
            at += 4
        start = len(out) - back
        if start < 0:
            break
        if back >= n:
            out += out[start:start + n]
        else:
            for i in range(n):
                out.append(out[start + i])
    return bytes(out)


def fields(b):
    """(number, value) pairs of a protobuf message: ints and byte strings."""
    at = 0

    def varint():
        nonlocal at
        v = s = 0
        while True:
            c = b[at]; at += 1
            v |= (c & 127) << s
            s += 7
            if c < 128:
                return v
    while at < len(b):
        key = varint()
        t = key & 7
        if t == 0:
            yield key >> 3, varint()
        elif t == 2:
            n = varint()
            yield key >> 3, b[at:at + n]
            at += n
        elif t in (1, 5):
            at += 8 if t == 1 else 4
        else:
            return


def iwa_text(b):
    """Text storages (type 2001 and 2005) of a Keynote, Pages or Numbers archive."""
    raw, at = [], 0
    while at + 4 <= len(b):
        n = int.from_bytes(b[at + 1:at + 4], "little")
        raw.append(snappy(b[at + 4:at + 4 + n]))
        at += 4 + n
    b, at = b"".join(raw), 0
    while at < len(b):
        n = shift = 0
        while True:
            c = b[at]; at += 1
            n |= (c & 127) << shift
            shift += 7
            if c < 128:
                break
        head = b[at:at + n]
        at += n
        for num, v in fields(head):
            if num == 2:
                info = {k: x for k, x in fields(v) if isinstance(x, int)}
                size = info.get(3, 0)
                if info.get(1) in (2001, 2005):
                    for k, x in fields(b[at:at + size]):
                        if k == 3 and isinstance(x, bytes):
                            yield x.decode("utf-8", "replace").replace("￼", " ")
                at += size


def iwork(path, z):
    o = Look("iwork", read=False)
    names = z.names()
    slides = sorted(n for n in names if re.search(r"(?:^|/)(?:st|mt)-[^/]*\.(?:jpe?g|png)$", n))
    lead = [n for n in names if re.search(r"(?i)(?:^|/)preview\.jpg$|QuickLook/Thumbnail\.jpg$", n)]
    data = sorted((n for n in names if PICS.search(n) and n not in slides and "preview" not in n.lower()), key=lambda n: -z.size(n))[:16]
    views = [quiet(decode, z.read(n), 1400) for n in lead[:1] + slides[:VIEWS]]
    o.views = [v for v in views if v]
    if len(o.views) < 4:
        o.views += big_first((z.read(n) for n in data), 12)
    quick = next((n for n in names if n.endswith("QuickLook/Preview.pdf")), None)
    if quick:
        page = str(path) + ".ql.pdf"
        try:
            Path(page).write_bytes(z.read(quick))
            count = pdf_facts(page)[0]
            step = max(1, count // VIEWS)
            pages = [quiet(pdf_page, page, n, 1200) for n in range(1, count + 1, step)][:VIEWS]
            o.views = [p for p in pages if p] or o.views
        finally:
            Path(page).unlink(missing_ok=True)

    def words():
        inner = next((n for n in names if n.endswith("Index.zip")), None)
        if inner:
            try:
                with zipfile.ZipFile(io.BytesIO(z.read(inner))) as i:
                    for n in i.namelist():
                        if n.endswith(".iwa") and "Master" not in n and "Template" not in n:
                            yield from quiet(lambda: list(iwa_text(i.read(n)))) or ()
            except zipfile.BadZipFile:
                pass
        for n in names:
            if n.endswith(".iwa") and "Master" not in n and "Template" not in n:
                yield from quiet(lambda: list(iwa_text(z.read(n)))) or ()
            elif re.search(r"(?:^|/)index\.(?:xml|apxl)(?:\.gz)?$", n):
                b = z.read(n, 1 << 29)
                b = gzip.decompress(b) if n.endswith(".gz") else b
                for m in re.finditer(rb"(?s)<sf:p\b[^>]*>(.*?)</sf:p>|<sf:ct\b[^>]*\bsfa:s=\"([^\"]+)\"", b):
                    yield html.unescape(re.sub(r"<[^>]+>", " ", (m[1] or m[2]).decode("utf-8", "replace")))
    o.text = tidy(words())
    if not o.views and not names:
        raise Unreadable("empty package")
    return o


# ---------- Flash ----------

def swf(path, name=""):
    """Flash movies are never played: the size, the text drawn in them, link and label strings, and their pictures."""
    b = Path(path).read_bytes()
    if b[:3] == b"CWS":
        b = b[:8] + zlib.decompressobj().decompress(b[8:], 1 << 30)
    elif b[:3] == b"ZWS":
        d = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[lzma._decode_filter_properties(lzma.FILTER_LZMA1, b[12:17])])
        b = b[:8] + d.decompress(b[17:], 1 << 30)
    bits = b[8] >> 3
    val = int.from_bytes(b[8:8 + 17], "big") >> (17 * 8 - 5 - 4 * bits)
    lim = [(val >> (bits * (3 - i))) & ((1 << bits) - 1) for i in range(4)]
    o = Look("flash", width=max(0, (lim[1] - lim[0]) // 20), height=max(0, (lim[3] - lim[2]) // 20))
    start = 8 + (5 + 4 * bits + 7) // 8
    rate, frames = struct.unpack("<HH", b[start:start + 4])
    o.seconds = round(frames * 256 / rate, 1) if rate else None
    fonts, tables, pics, words = {}, b"", [], []

    def rgb(w, h, px):
        Image = pil()
        s = io.BytesIO()
        Image.frombytes("RGB", (w, h), px).save(s, "PNG", compress_level=1)
        return s.getvalue()

    def tags(at, end):
        while at + 2 <= end:
            head, = struct.unpack("<H", b[at:at + 2])
            code, n = head >> 6, head & 63
            at += 2
            if n == 63:
                n, = struct.unpack("<I", b[at:at + 4])
                at += 4
            yield code, at, min(at + n, end)
            at += n

    def walk(at, end):
        nonlocal tables
        for code, s, e in tags(at, end):
            d = b[s:e]
            try:
                if code == 8:
                    tables = d
                elif code == 6:
                    pics.append(tables[:-2] + d[4:] if tables[:2] == b"\xff\xd8" else d[2:])
                elif code in (21, 35, 90):
                    skip = {21: 2, 35: 6, 90: 8}[code]
                    p = d[skip:skip + struct.unpack("<I", d[2:6])[0]] if code != 21 else d[2:]
                    pics.append(p[4:] if p[:4] == b"\xff\xd9\xff\xd8" else p)
                elif code in (20, 36) and d[2] == 5:                  # lossless, 32 bits a pixel
                    import numpy as np
                    w, h = struct.unpack("<HH", d[3:7])
                    if w * h <= 40_000_000:
                        px = np.frombuffer(zlib.decompress(d[7:]), np.uint8)[:w * h * 4].reshape(h, w, 4)
                        c = px[:, :, 1:].astype("u2")
                        if code == 36:                                # colours come multiplied by their opacity: onto white
                            c = np.minimum(c + (255 - px[:, :, :1].astype("u2")), 255)
                        pics.append(rgb(w, h, c.astype("u1").tobytes()))
                elif code in (20, 36) and d[2] == 3:                  # lossless with a palette
                    import numpy as np
                    w, h = struct.unpack("<HH", d[3:7])
                    k, u = d[7] + 1, 3 if code == 20 else 4
                    px = np.frombuffer(zlib.decompress(d[8:]), np.uint8)
                    pal = px[:k * u].reshape(k, u)[:, :3]
                    row = (w + 3) & ~3
                    pics.append(rgb(w, h, pal[np.minimum(px[k * u:k * u + row * h].reshape(h, row)[:, :w], k - 1)].tobytes()))
                elif code in (48, 75):                                # font: which letter each glyph is
                    fid, flags, _lang, nl = struct.unpack("<HBBB", d[:5])
                    p = 5 + nl
                    n, = struct.unpack("<H", d[p:p + 2])
                    if n:
                        wide = 4 if flags & 8 else 2
                        codes = p + 2 + int.from_bytes(d[p + 2 + n * wide:p + 2 + (n + 1) * wide], "little")
                        fonts[fid] = struct.unpack(f"<{n}H", d[codes:codes + 2 * n]) if flags & 4 or code == 75 else tuple(d[codes:codes + n])
                elif code in (13, 62):
                    fid, nl = struct.unpack("<HB", d[:3])
                    p = 3 + nl
                    fl = d[p]; p += 1
                    if code == 62:
                        p += 1
                    rest = d[p:]
                    fonts[fid] = struct.unpack(f"<{len(rest) // 2}H", rest[:len(rest) // 2 * 2]) if fl & 1 else tuple(rest)
                elif code in (11, 33):
                    words.append((code, d))
                elif code == 37:                                      # editable text
                    words.append((37, d))
                elif code == 43:
                    words.append((0, d.split(b"\0")[0].decode("utf-8", "replace")))
                elif code in (12, 59, 82):                            # scripts: only readable phrases and links
                    for m in re.finditer(rb"[\x20-\x7e\x80-\xff]{5,}", d):
                        t = m[0].decode("utf-8", "replace")
                        if t.startswith("http") or (" " in t and wordy(t, 2)):
                            words.append((0, t))
                elif code == 39:
                    walk(s + 4, e)
            except (struct.error, IndexError, zlib.error, ValueError):
                continue

    def say():
        for code, d in words:
            try:
                if code == 0:
                    yield d
                elif code == 37:
                    yield strip(edit_text(d))
                else:
                    yield static_text(d, code, fonts)
            except (struct.error, IndexError, ValueError):
                continue
    walk(start + 4, len(b))
    o.views = big_first(pics, 16)
    o.text = tidy(say())
    o.note = f"{frames} frames"
    return o


class Bits:
    def __init__(self, b, at=0):
        self.b, self.at = b, at * 8

    def __call__(self, n):
        v = 0
        for _ in range(n):
            v = v << 1 | (self.b[self.at >> 3] >> (7 - (self.at & 7))) & 1
            self.at += 1
        return v

    def byte(self):
        self.at = (self.at + 7) & ~7
        return self.at >> 3


def _rect(d, at):
    r = Bits(d, at)
    r(4 * r(5))
    return r.byte()


def edit_text(d):
    p = _rect(d, 2)
    f1, f2 = d[p], d[p + 1]
    p += 2
    p += 2 if f1 & 1 else 0                          # font
    p = d.index(b"\0", p) + 1 if f2 & 128 else p     # font class
    p += 2 if f1 & 1 or f2 & 128 else 0              # height
    p += 4 if f1 & 4 else 0                          # colour
    p += 2 if f1 & 2 else 0                          # length limit
    p += 9 if f2 & 32 else 0                         # layout
    p = d.index(b"\0", p) + 1                        # variable name
    return d[p:].split(b"\0")[0].decode("utf-8", "replace") if f1 & 128 else ""


def static_text(d, code, fonts):
    p = _rect(d, 2)
    r = Bits(d, p)                                   # matrix
    for turn in (0, 1):
        if r(1):
            r(2 * r(5))
    r(2 * r(5))
    p = r.byte()
    gb, ab = d[p], d[p + 1]
    p += 2
    out, font = [], ()
    while p < len(d) and d[p]:
        f = d[p]
        p += 1
        if f & 128:
            if f & 8:
                font = fonts.get(struct.unpack("<H", d[p:p + 2])[0], ())
                p += 2
            p += (4 if code == 33 else 3) if f & 4 else 0
            p += (2 if f & 1 else 0) + (2 if f & 2 else 0) + (2 if f & 8 else 0)
            out.append(" " if f & 1 and not f & 2 else "\n")
            n = d[p]
            p += 1
        else:
            n = f
        r = Bits(d, p)
        for _ in range(n):
            g = r(gb)
            r(ab)
            out.append(chr(font[g]) if g < len(font) else "")
        p = r.byte()
    return "".join(out)


# ---------- other design files ----------

def binary_design(path, name="", kind="design"):
    """InDesign, old Flash sources, SketchUp, DWG, After Effects, CorelDRAW...: previews and pictures inside, readable phrases."""
    b = mapped(path)
    pics = list(xmp_pictures(b))
    if name.lower().endswith(".skp"):                # SketchUp saves its own preview first, before the materials
        pics += list(itertools.islice(carve(b), 1))
    if b[:2] == b"AC" and b[13:17] != b"\0\0\0\0":
        d = quiet(dwg_preview, b)
        pics += [d] if d else []
    o = Look(kind, big_first(pics, 6))
    had = set(pics)
    o.views += big_first((x for x in carve(b) if x not in had), 16 - len(o.views))
    o.text = tidy(loose_strings(b), 4)
    o.cap = 300_000
    return o


def dwg_preview(b):
    at, = struct.unpack("<I", b[13:17])
    count, p = b[at + 20], at + 21
    for _ in range(min(count, 8)):
        code, start, size = struct.unpack("<BII", b[p:p + 9])
        p += 9
        if code == 6:
            return b[start:start + size]
        if code == 2:                                # a bitmap without its file header
            d = b[start:start + size]
            head, depth = struct.unpack("<I", d[:4])[0], struct.unpack("<H", d[14:16])[0]
            colours = struct.unpack("<I", d[32:36])[0] or (1 << depth if depth <= 8 else 0)
            return b"BM" + struct.pack("<IHHI", size + 14, 0, 0, 14 + head + 4 * colours) + d


def mesh(path, name=""):
    """STL and OBJ: a shaded picture from one corner."""
    import numpy as np
    if name.lower().endswith(".obj"):
        v, f = [], []
        with open(path, errors="replace") as src:
            for line in itertools.islice(src, 3_000_000):
                if line.startswith("v "):
                    v.append([float(x) for x in line.split()[1:4]])
                elif line.startswith("f "):
                    ix = [int(t.split("/")[0]) for t in line.split()[1:]]
                    f += [(ix[0], ix[i], ix[i + 1]) for i in range(1, len(ix) - 1)]
        v, f = np.array(v, "f4"), np.array(f)
        tri = v[np.where(f > 0, f - 1, f)]
    else:
        b = Path(path).read_bytes()
        n = struct.unpack("<I", b[80:84])[0] if len(b) > 84 else 0
        if len(b) == 84 + 50 * n and n:
            tri = np.frombuffer(b[84:], np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))["v"]
        else:
            v = re.findall(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", b)
            tri = np.array(v, "f4").reshape(-1, 3, 3)
    if not len(tri):
        raise Unreadable("empty mesh")
    size = tri.reshape(-1, 3).max(0) - tri.reshape(-1, 3).min(0)
    a, e = math.radians(35), math.radians(25)
    r = np.array([[math.cos(a), math.sin(a), 0], [math.sin(a) * math.sin(e), -math.cos(a) * math.sin(e), math.cos(e)],
                  [math.sin(a) * math.cos(e), -math.cos(a) * math.cos(e), -math.sin(e)]], "f4")
    t = np.nan_to_num(tri @ r.T)
    nrm = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    area = np.linalg.norm(nrm, axis=1)
    light = 60 + 170 * np.abs(nrm @ np.array([.4, .5, .77], "f4")) / np.maximum(area, 1e-9)
    lo, hi = t.reshape(-1, 3).min(0), t.reshape(-1, 3).max(0)
    S = 448
    scale = (S - 32) / max(hi[0] - lo[0], hi[1] - lo[1], 1e-9)
    rng = np.random.default_rng(0)
    many = 1_500_000
    pick = rng.choice(len(t), many, p=area / area.sum()) if area.sum() > 0 else rng.integers(0, len(t), many)
    u, w = rng.random((2, many, 1), "f4")
    flip = (u + w) > 1
    u, w = np.where(flip, 1 - u, u), np.where(flip, 1 - w, w)
    pt = t[pick, 0] + u * (t[pick, 1] - t[pick, 0]) + w * (t[pick, 2] - t[pick, 0])
    x = ((pt[:, 0] - lo[0]) * scale + 16).astype(int).clip(0, S - 1)
    y = (S - 16 - (pt[:, 1] - lo[1]) * scale).astype(int).clip(0, S - 1)
    order = np.argsort(pt[:, 2])[::-1]                 # far first, near last
    img = np.full((S, S), 255, "u1")
    img[y[order], x[order]] = light[pick][order].astype("u1")
    from PIL import ImageFilter
    im = pil().fromarray(img).filter(ImageFilter.MedianFilter(3)).convert("RGB")
    return Look("3d-model", [im], note="%.4g x %.4g x %.4g, %d faces" % (*size, len(tri)))


# ---------- text ----------

def strip(s):
    s = re.sub(r"(?is)<(script|style)\b.*?</\1\s*>|<!--.*?-->", " ", s)
    s = re.sub(r"(?i)<(?:br|/p|/div|/li|/tr|/h\d)\b[^>]*>", "\n", s)
    return re.sub(r"[ \t]*\n\s*", "\n", re.sub(r"[ \t]{2,}", " ", html.unescape(re.sub(r"<[^>]{0,20000}>", " ", s))))


def pieces(path, limit):
    import codecs
    with open(path, "rb") as f:
        head = f.read(4096)
        f.seek(0)
        code = "utf-16" if head[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
        if code == "utf-8-sig":
            try:
                codecs.getincrementaldecoder("utf-8")().decode(head)
            except UnicodeDecodeError:
                code = "cp1252"
        read, got = codecs.getincrementaldecoder(code)("replace"), 0
        while got <= limit and (block := f.read(65536)):
            s = read.decode(block)
            got += len(s)
            yield s


def text(path, name=""):
    e = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    with open(path, "rb") as f:
        head = f.read(4096)
    if re.match(rb"From [^\n]{5,200}\n|(?:Return-Path|Received|Delivered-To|MIME-Version|X-[\w-]+): ", head) or e in ("eml", "emlx", "mbox"):
        return Look("mail", text=mail(path), cap=MAIL)
    if e in ("gpx", "kml", "tcx"):
        raw = Path(path).read_bytes()[:80_000_000].decode("utf-8", "replace")
        times = re.findall(r"<time>([^<]+)<", raw)
        words = re.findall(r"(?s)<(?:name|desc|cmt|type|keywords|author)>(?:<!\[CDATA\[)?([^<\]]+)", raw)
        first = re.search(r'lat="([-\d.]+)" lon="([-\d.]+)"', raw)
        return Look("track", at=(float(first[1]), float(first[2])) if first else None, text=[w.strip() + "\n" for w in dict.fromkeys(words)][:5000], taken=stamp(times[0]) if times else None, gps=1)
    kind, cap = "text", CODE if e in LOW_VALUE else TEXT
    if e in ("html", "htm", "shtml", "xml", "xhtml", "svg", "webloc", "plist", "bmml", "glif", "xmp", "rss", "xib", "storyboard", "graffle") or head.lstrip()[:5].lower() in (b"<?xml", b"<html", b"<!doc"):
        big = "".join(pieces(path, 40_000_000))
        if e == "graffle" or "<plist" in big[:2000]:
            return Look("design" if e == "graffle" else "text", text=tidy(plist_strings(big.encode())), cap=cap)
        if e == "bmml":
            from urllib.parse import unquote
            return Look("design", text=tidy(unquote(w) for w in re.findall(r"<text>([^<]+)</text>", big)))
        # words only: runs of numbers (coordinates, exports) would swell the index and never be searched
        body = strip(big)
        return Look("web page" if e.startswith(("htm", "shtm")) else "text", text=(ln + "\n" for ln in body.split("\n") if re.search(r"[^\W\d_]{2}", ln)), cap=cap)
    if e == "vekter":
        return Look("design", text=tidy(json_strings(Path(path).read_bytes(), ("text", "name", "url"))))
    return Look(kind, text=(p if len(p) < 2000 or re.search(r"[^\W\d_]{3}", p[:2000]) else "" for p in pieces(path, cap)), cap=cap)


def mail(path):
    """Saved mail: sender, date, subject and the readable body. Attachments and encoded blocks are left out."""
    import quopri
    keep, header, encoded, web = [], True, False, False
    with open(path, "rb") as f:
        for line in f:
            if line.startswith(b"From ") and b"@" in line[:200]:
                header, encoded, web = True, False, False
                yield "\n---\n"
                continue
            if header or line.startswith((b"--", b"Content-")):
                low = line[:200].lower()
                if low.startswith((b"from:", b"to:", b"cc:", b"subject:", b"date:")) and header:
                    from email.header import decode_header, make_header
                    s = line.decode("utf-8", "replace").strip()
                    yield (quiet(lambda: str(make_header(decode_header(s)))) or s)[:1000] + "\n"
                elif low.startswith(b"content-transfer-encoding:"):
                    encoded = b"base64" in low
                elif low.startswith(b"content-type:"):
                    web = b"html" in low
                    encoded = encoded or not (b"text/" in low or b"multipart/" in low or b"message/" in low)
                elif line.startswith(b"--"):
                    encoded, web = False, False
                if not line.strip():
                    header = False
                continue
            if encoded or web or (len(line) > 60 and b" " not in line.strip()):
                continue
            s = line
            if b"=" in s:
                s = quopri.decodestring(s)
            yield s.decode("utf-8", "replace")


def ole(path, name=""):
    """Word, Excel and PowerPoint before 2007, and other files in the same container (old Flash sources, mail items)."""
    b = mapped(path)
    e = name.lower().rsplit(".", 1)[-1]
    if b.find("SwfDocument".encode("utf-16-le")) > 0 or e == "fla":
        return binary_design(path, name, "flash")
    want = ("WordDocument", ["catdoc", "-w", "-d", "utf-8"]), ("PowerPoint Document", ["catppt", "-d", "utf-8"]), ("Workbook", ["xls2csv", "-q", "0", "-c", " ", "-d", "utf-8"]), ("Book", ["xls2csv", "-q", "0", "-c", " ", "-d", "utf-8"])
    for stream, cmd in want:
        if b.find(stream.encode("utf-16-le")) > 0:
            p = quiet(run, cmd + [path], 120)
            got = p.stdout.decode("utf-8", "replace") if p else ""
            return Look("office", big_first(carve(b), 6), (got,) if got.strip() else tidy(loose_strings(b), 4))
    o = binary_design(path, name, "document")
    return o


def listing(path, name=""):
    """Names inside tar, 7z, rar, dmg, iso, cab... The archive is read through once and never unpacked to disk."""
    def names():
        try:
            with tarfile.open(path, "r|*") as t:
                for i, m in enumerate(t):
                    if m.isfile():
                        yield m.name + "\n"
                    t.members = []
                    if i > 200_000:
                        return
        except (tarfile.TarError, OSError, EOFError, zlib.error, lzma.LZMAError):
            return
    first = list(itertools.islice(names(), 1))
    if first:
        return Look("archive", text=names())
    p = quiet(run, ["7z", "l", "-slt", "-ba", "-p-", path], 600)
    found = re.findall(r"(?m)^Path = (.+)$", p.stdout.decode("utf-8", "replace")) if p else []
    return Look("archive", text=[n + "\n" for n in found[:200_000]], note=f"{len(found)} files inside")


def packed(path, name=""):
    """gzip, bzip2, xz: an archive of files, or one compressed file that is looked at as itself."""
    opener = {b"\x1f\x8b": gzip.open, b"BZ": bz2.open, b"\xfd7": lzma.open}[open(path, "rb").read(2)]
    out = str(path) + ".un"
    try:
        with opener(path) as f:
            head = f.read(600)
            if head[257:262] == b"ustar":
                return listing(path, name)
            with open(out, "wb") as w:
                w.write(head)
                while w.tell() < 512 * 1024 * 1024 and (block := f.read(1 << 20)):
                    w.write(block)
        inner = re.sub(r"(?i)\.(?:gz|bz2|xz|tgz)$", "", name)
        o = look(out, inner)
        if isinstance(o.text, (list, tuple)):
            return o
        o.text = list(itertools.takewhile(lambda _s, left=[o.cap]: left.__setitem__(0, left[0] - len(_s)) or left[0] > -70_000, o.text))
        return o
    finally:
        Path(out).unlink(missing_ok=True)


def font(path, name=""):
    from PIL import ImageFont
    f = quiet(ImageFont.truetype, str(path), 20)
    return Look("font", text=[" ".join(x for x in f.getname() if x) + "\n"] if f else ())


def database(path, name=""):
    if quiet(lambda: sqlite3.connect(Path(path).as_uri() + "?mode=ro&immutable=1", uri=True).execute("SELECT 1 FROM payload LIMIT 1").fetchone()):
        return sketch_sqlite(path)
    with sqlite3.connect(Path(path).as_uri() + "?mode=ro&immutable=1", uri=True) as c:
        t = quiet(lambda: [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]) or []
    return Look("database", text=[n + "\n" for n in t], note=f"{len(t)} tables")


def missing():
    """Helper programs this machine lacks: {program: (apt package, Homebrew formula)}."""
    return {k: tuple(v.split("|")) for k, v in HELPERS.items() if not shutil.which(k) and not (k == "7z" and shutil.which("7zz"))}


# ---------- which is it ----------

def look(path, name):
    path = str(path)
    e = name.lower().rsplit(".", 1)[-1] if "." in name.strip(".") else ""
    with open(path, "rb") as f:
        h = f.read(4096)
    if e == "ai" or h[:5] == b"%PDF-" or b"%PDF-" in h[:1024]:
        return pdf(path, name)
    if h[:4] == b"8BPS":
        return psd(path, name)
    if e in RAW:
        return raw(path, name)
    if h[:3] in (b"FWS", b"CWS", b"ZWS") and h[3] < 60:
        return swf(path, name)
    if h[:4] in (b"PK\3\4", b"PK\5\6"):
        return unzip(path, name)
    if h[:7] in (b"fig-kiw", b"fig-jam", b"fig-dec", b"fig-mak", b"fig-sli"):
        return figma(path)
    if h[:15] == b"SQLite format 3":
        return database(path, name)
    if h[:4] == b"%!PS" or h[:4] == b"\xc5\xd0\xd3\xc6" or e == "eps":
        return eps(path, name)
    if h[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return ole(path, name)
    if e in ("skp", "indd", "indt", "dwg", "aep", "fla", "cdr", "blend", "c4d", "max", "3ds", "itc2", "afdesign", "afphoto", "afpub", "emf", "wmf"):
        return binary_design(path, name)
    if e in ("stl", "obj") and (o := quiet(mesh, path, name)):
        return o
    if h[:2] in (b"\x1f\x8b", b"BZ") or h[:6] == b"\xfd7zXZ\0":
        return packed(path, name)
    if h[:6] == b"bplist":
        b = mapped(path)
        return Look("text", big_first(bplist(b, pictures=True), 8), tidy(labels(bplist(b))))
    if h[:6] in (b"7z\xbc\xaf'\x1c", b"Rar!\x1a\7") or h[257:262] == b"ustar" or e in ("dmg", "iso", "cab", "msi", "rar", "7z", "tar"):
        return listing(path, name)
    if e == "svg" or b"<svg" in h[:2000]:
        return quiet(svg, path, name) or text(path, name)
    if e in FONTS or h[:4] in (b"OTTO", b"ttcf"):
        return font(path, name)
    media = h[4:8] == b"ftyp" and not re.match(rb"heic|heix|hevc|mif1|msf1|avif|heif", h[8:12])
    if (e in VIDEO or media or h[4:8] in (b"moov", b"mdat", b"wide") or h[:4] == b"\x1aE\xdf\xa3" or h[:3] == b"FLV"
            or h[:4] == b"RIFF" and h[8:12] in (b"AVI ", b"WAVE") or h[:3] == b"ID3" or e in AUDIO) and b"\0" in h:
        o = quiet(video, path, name)
        if o:
            return o
        if e in VIDEO and len(h) == 4096:
            raise Unreadable("undecodable video")
    if (h[:3] == b"\xff\xd8\xff" or h[:4] in (b"\x89PNG", b"GIF8", b"II*\0", b"MM\0*", b"\0\0\1\0", b"icns") or h[:2] == b"BM"
            or h[4:8] == b"ftyp" or h[:4] == b"RIFF" and h[8:12] == b"WEBP" or e in ("jpg", "jpeg", "png", "heic", "tif", "tiff", "bmp", "gif", "webp", "tga", "jp2", "hdr", "exr", "xcf", "pct", "ico", "icns")):
        o = quiet(picture, path, name)
        if o:
            return o
        if h[:2] not in (b"BM", b"\0\0"):
            raise Unreadable("undecodable picture")
    if h and b"\0" not in h or h[:2] in (b"\xff\xfe", b"\xfe\xff"):
        odd = sum(c < 9 or 13 < c < 32 for c in h)
        if odd <= len(h) * .02:
            return text(path, name)
    kind = run(["file", "-b", path], 30).stdout.decode("utf-8", "replace").strip()
    if e in ("exe", "dll", "class", "pyc", "mo", "woff", "woff2", "cat", "swiftmodule", "fon", "bin", "o", "a", "so", "dylib", "pack", "idx"):
        return Look("binary", note=kind[:120])
    b = mapped(path) if h else b""
    if len(b) > 300_000_000:
        return Look("binary", note=kind[:120])
    return Look("binary", big_first(carve(b, 12), 3) if h else [], tidy(loose_strings(b), 6), 50_000, note=kind[:120])
