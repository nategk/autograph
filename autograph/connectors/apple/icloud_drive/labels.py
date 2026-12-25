"""Finer labels for pictures ("flag of Paraguay", "Golden Gate Bridge", "espresso") and place names for photos, without an LLM.

A catalogue is a list of names from an open source, turned once into SigLIP text vectors on this machine. A picture's own
stored vector is then compared with every name, so new catalogues also label everything indexed before, without reading
the files again. Only public lists are downloaded (data, never programs or models), and only general words such as "dog"
are ever sent: no picture, file name or text leaves the machine.
  sources   Open Images (20,000 everyday things), GeoNames (countries for flags; towns for GPS), Wikidata (well-known
            landmarks, brands, paintings, and any class the learner picks)
  learning  learn(): when many files carry a broad label, look up the kinds of that thing on Wikidata, try them on those
            files, and keep the catalogue only if it describes enough of them. Every decision is recorded in catalogues.json
  autograph run apple-icloud-drive labels --refresh | --learn | --list | --add NAME --words "a,b,c" | --remove NAME
Files live in <share>/labels: catalogues.json, NAME.txt (names) and NAME.npy (vectors), towns.npz."""
from autograph.core import settings
import csv
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.parse
import urllib.request
import zipfile

HOME = Path(settings.SHARE) / "labels"
AGENT = "autograph-labels/1.0"
SCALE, BIAS = 117.33, -12.93        # SigLIP base's own calibration: cosine -> probability that text and picture match
SURE = .12                          # labels below this, or under half as likely as the best one, are not kept
KEEP = 5                            # labels per file
PLACE = 1 << 40                     # position of the label line in the words table, after any real text
WIKIDATA = "https://query.wikidata.org/sparql"
START = {   # the catalogues every installation begins with: source, what it is compared as, how it is shown
    "flags": dict(source="geonames", say="the flag of {}", show="flag of {}"),
    "landmarks": dict(source="wikidata", classes="Q570116 Q4989906 Q2319498 Q12280 Q839954 Q23413 Q16560 Q11303", links=35, say="{}", show="{}"),
    "brands": dict(source="wikidata", classes="Q4830453 Q891723 Q6881511 Q431289 Q35127 Q786820 Q18388277", links=45, logo=True, say="the logo of {}", show="{} logo"),
    "paintings": dict(source="wikidata", classes="Q3305213", links=22, say="{}, a famous painting", show="{} (painting)"),
    "common": dict(source="openimages", short=True, say="a photo of {}", show="{}"),
    "things": dict(source="openimages", say="a photo of {}", show="{}"),        # large: last
}


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def get(url, data=None, accept="*/*"):
    if not url.startswith(("https://query.wikidata.org/", "https://www.wikidata.org/", "https://download.geonames.org/", "https://storage.googleapis.com/openimages/")):
        raise ValueError("not a known list source: " + url)
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode() if data else None, headers={"User-Agent": AGENT, "Accept": accept})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read(64 << 20)


def clean(names):
    """Short plain names only: a downloaded list is data, whatever it says."""
    out = {}
    for n in names:
        n = re.sub(r"\s+", " ", str(n)).strip()
        if 2 <= len(n) <= 60 and not re.fullmatch(r"Q\d+", n) and not re.search(r"[<>{}\[\]\\|]|https?:", n):
            out.setdefault(n.lower(), n)
    return list(out.values())


def sparql(body, limit):
    rows = csv.DictReader(io.StringIO(get(WIKIDATA, {"query": f'SELECT ?l (MAX(?s) AS ?n) WHERE {{ {body} ?i wikibase:sitelinks ?s . '
                          f'?i rdfs:label ?l FILTER(lang(?l)="en") }} GROUP BY ?l ORDER BY DESC(?n) LIMIT {limit}'}, "text/csv").decode()))
    return [r["l"] for r in rows]


def names(spec):
    if spec["source"] == "words":
        return clean(spec["words"])
    if spec["source"] == "geonames":
        rows = get("https://download.geonames.org/export/dump/countryInfo.txt").decode().splitlines()
        return clean(r.split("\t")[4] for r in rows if r and not r.startswith("#"))
    if spec["source"] == "openimages":
        rows = csv.reader(io.StringIO(get("https://storage.googleapis.com/openimages/v7/oidv7-class-descriptions%s.csv" % ("-boxable" if spec.get("short") else "")).decode()))
        return clean(r[1] for r in list(rows)[1:] if len(r) > 1)
    if spec["source"] == "wikidata":
        classes = " ".join("wd:" + q for q in spec["classes"].split() if re.fullmatch(r"Q\d+", q))
        body = f"VALUES ?c {{ {classes} }} ?i wdt:{spec.get('link', 'P31')} ?c . " + ("?i wdt:P154 ?logo . " if spec.get("logo") else "")
        # the filter goes first in the query text; the sitelink count itself is bound in sparql()
        return clean(sparql(body + f"?i wikibase:sitelinks ?k FILTER(?k>{int(spec.get('links', 15))}) ", spec.get("limit", 2500)))
    raise ValueError("unknown source " + spec["source"])


def registry():
    try:
        return json.loads((HOME / "catalogues.json").read_text())
    except (OSError, ValueError):
        return {"catalogues": {}, "tried": {}}


def write(reg):
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    t = HOME / "catalogues.tmp"
    t.write_text(json.dumps(reg, indent=1, ensure_ascii=False) + "\n")
    t.replace(HOME / "catalogues.json")


def fetch(name, spec, model, until=None):
    """Download a list and turn it into vectors (about 10 names a second on a small board). A long list is done in
    slices kept on disk: past UNTIL (monotonic seconds) it returns None and the next call carries on."""
    import numpy as np
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    part, listed = HOME / f"{name}.part.npy", HOME / f"{name}.part.txt"
    if part.exists() and listed.exists():
        got, v = listed.read_text().splitlines(), [np.load(part)]
    else:
        got, v = names(spec), []
        if len(got) < 3:
            raise ValueError(f"{name}: only {len(got)} names")
        listed.write_text("\n".join(got) + "\n")
    while (done := sum(len(x) for x in v)) < len(got):
        if until and time.monotonic() > until:
            return None
        v = [np.concatenate(v + [model.text([spec["say"].format(n) for n in got[done:done + 320]]).astype("float16")])]
        np.save(HOME / f"{name}.tmp.npy", v[0])
        (HOME / f"{name}.tmp.npy").replace(part)
    part.replace(HOME / f"{name}.npy")
    listed.replace(HOME / f"{name}.txt")
    return dict(spec, size=len(got), added=now())


def towns():
    """GeoNames places of 1,000 people or more, for naming where a photo was taken."""
    import numpy as np
    base = "https://download.geonames.org/export/dump/"
    country = {r.split("\t")[0]: r.split("\t")[4] for r in get(base + "countryInfo.txt").decode().splitlines() if r and r[0] != "#"}
    region = {r.split("\t")[0]: r.split("\t")[1] for r in get(base + "admin1CodesASCII.txt").decode().splitlines() if r}
    with zipfile.ZipFile(io.BytesIO(get(base + "cities1000.zip"))) as z:
        rows = [r.split("\t") for r in z.read("cities1000.txt").decode().splitlines()]
    label = [", ".join(dict.fromkeys(x for x in (r[1], region.get(f"{r[8]}.{r[10]}"), country.get(r[8])) if x)) for r in rows]
    np.savez_compressed(HOME / "towns.tmp.npz", at=np.array([[float(r[4]), float(r[5])] for r in rows], "f4"), label=np.array(label))
    (HOME / "towns.tmp.npz").replace(HOME / "towns.npz")


def refresh(model, every_days=90, budget=None):
    """Fetch what is missing or old, for at most BUDGET seconds. A source that is down is simply tried again next time.
    Returns True when nothing is left to do."""
    until, whole = time.monotonic() + budget if budget else None, True
    reg = registry()
    for name, spec in START.items():
        if name not in reg["catalogues"] and name not in reg["tried"]:
            reg["catalogues"][name] = dict(spec, why="starting set")
    old = (dt.datetime.now() - dt.timedelta(days=every_days)).isoformat()
    for name, spec in list(reg["catalogues"].items()):
        if not (HOME / f"{name}.npy").exists() or spec["source"] != "words" and spec.get("added", "") < old:
            try:
                got = fetch(name, spec, model, until)
                if not got:
                    whole = False
                    continue
                reg["catalogues"][name] = got
                write(reg)
                print(f"labels: {name}: {reg['catalogues'][name]['size']} names", flush=True)
            except (OSError, ValueError) as e:
                print(f"labels: {name}: {e}", flush=True)
    f = HOME / "towns.npz"
    if not f.exists() or time.time() - f.stat().st_mtime > 4 * every_days * 86400:
        try:
            towns()
        except (OSError, ValueError) as e:
            print(f"labels: towns: {e}", flush=True)
    return whole


class Labels:
    """All catalogues, loaded for matching. rev changes when any of them does."""

    def __init__(self):
        import numpy as np
        self.np, self.names, vecs, h = np, [], [], hashlib.sha256()
        self.source = []
        for name, spec in sorted(registry()["catalogues"].items()):
            f = HOME / f"{name}.npy"
            if not f.exists():
                continue
            words = (HOME / f"{name}.txt").read_text().splitlines()
            v = np.load(f)
            if len(v) != len(words):
                continue
            self.names += [spec.get("show", "{}").format(w) for w in words]
            self.source += [name] * len(words)
            vecs.append(v)
            h.update(f"{name}{len(words)}{spec.get('added')}".encode())
        self.vecs = np.concatenate(vecs).astype("float32") if vecs else np.zeros((0, 768), "f4")
        self.rev = int.from_bytes(h.digest()[:6], "big") if vecs else 0
        try:
            t = np.load(HOME / "towns.npz")
            self.at, self.town = np.radians(t["at"]), t["label"]
        except OSError:
            self.at = None

    def match(self, views):
        """Unit vectors of one file's pictures -> [(name, probability)], the most certain first."""
        np = self.np
        if not len(self.vecs):
            return []
        s = (self.vecs @ np.asarray(views, "float32").T).max(1)
        top = np.argpartition(-s, min(24, len(s) - 1))[:24]
        out, seen = [], set()
        for i in top[np.argsort(-s[top])]:
            p = 1 / (1 + float(np.exp(-(s[i] * SCALE + BIAS))))
            key = self.names[i].lower().rstrip("s")
            if p < SURE or out and p < out[0][1] / 2 or len(out) >= KEEP:
                break
            if key not in seen:
                seen.add(key)
                out.append((self.names[i], round(p, 2)))
        return out

    def place(self, lat, lon):
        """The nearest town, within 60 km."""
        np = self.np
        if self.at is None or lat is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
            return None
        a, b = np.radians(lat), np.radians(lon)
        d = np.sin((self.at[:, 0] - a) / 2) ** 2 + np.cos(a) * np.cos(self.at[:, 0]) * np.sin((self.at[:, 1] - b) / 2) ** 2
        i = int(d.argmin())
        return str(self.town[i]) if 2 * 6371 * float(np.arcsin(np.sqrt(d[i]))) < 60 else None


def line(found, place):
    return "; ".join([n for n, _ in found] + ([place] if place else []))


def store(c, item, found, place, rev):
    """Labels as data on the item, and as one searchable line after its text."""
    c.execute("UPDATE items SET labels=?, place=?, labels_rev=? WHERE id=?", (json.dumps(found, ensure_ascii=False) if found else None, place, rev, item))
    c.execute("DELETE FROM words WHERE item=? AND pos=?", (item, PLACE))
    if found or place:
        c.execute("INSERT INTO words(item,pos,text) VALUES(?,?,?)", (item, PLACE, line(found, place)))


def _vectors(np, rows):
    m = np.frombuffer(b"".join(rows), np.int8).reshape(len(rows), -1).astype("f4")
    return m / np.linalg.norm(m, axis=1, keepdims=True)


def apply(c, lab):
    """Label everything indexed before the catalogues last changed, from the stored vectors."""
    done = 0
    while todo := c.execute("""SELECT id, lat, lon FROM items WHERE labels_rev IS NOT ? AND (lat IS NOT NULL OR id IN (SELECT item FROM views))
            LIMIT 500""", (lab.rev,)).fetchall():
        with c:
            for i, lat, lon in todo:
                rows = [r[0] for r in c.execute("SELECT emb FROM views WHERE item=?", (i,))]
                store(c, i, lab.match(_vectors(lab.np, rows)) if rows else [], lab.place(lat, lon), lab.rev)
        done += len(todo)
    return done


# ---------- finding new catalogues ----------

def kinds_of(word):
    """The Wikidata class a plain word means, and the well-known kinds of it."""
    q = urllib.parse.urlencode(dict(action="wbsearchentities", search=word, language="en", type="item", limit=4, format="json"))
    for hit in json.loads(get("https://www.wikidata.org/w/api.php?" + q)).get("search", []):
        if hit.get("label", "").lower() != word.lower():
            continue
        spec = dict(source="wikidata", classes=hit["id"], link="P279", links=12, limit=400, say="a photo of {}", show="{}")
        found = [n for n in names(spec) if n.lower() != word.lower()]
        if len(found) >= 8:
            return spec, found
        time.sleep(1)
    return None, []


def learn(c, model, most=6, least_files=25):
    """Pick broad labels many files share, try the kinds of each, keep what describes enough of those files."""
    import numpy as np
    reg, lab, kept = registry(), Labels(), []
    known = {n.lower() for n in lab.names}
    count = {}
    for (row,) in c.execute("SELECT labels FROM items WHERE labels IS NOT NULL"):
        for name, p in json.loads(row):
            if p >= .2:
                count[name] = count.get(name, 0) + 1
    things = {n for n, s in zip(lab.names, lab.source) if s in ("common", "things")}
    tries = 0
    for word, n in sorted(count.items(), key=lambda x: -x[1]):
        if n < least_files or tries >= most:
            break
        if word not in things or word in reg["tried"]:
            continue
        tries += 1
        note = dict(when=now(), files=n)
        try:
            spec, found = kinds_of(word)
            if not spec:
                note["result"] = "no list of kinds"
            else:
                new = [x for x in found if x.lower() not in known]
                sample = [r[0] for r in c.execute("""SELECT (SELECT emb FROM views WHERE item=i.id AND n=0) FROM items i
                          WHERE labels LIKE ? AND i.id IN (SELECT item FROM views WHERE n=0) ORDER BY i.id DESC LIMIT 400""", (f'%"{word}"%',))]
                if len(new) < 5 or not sample:
                    note["result"] = "nothing new"
                else:
                    v = _vectors(np, sample)
                    e = model.text([spec["say"].format(x) for x in new])
                    p = 1 / (1 + np.exp(-(v @ e.T * SCALE + BIAS)))
                    best = p.argmax(1)
                    good = p.max(1) >= .25
                    share, variety = float(good.mean()), len(set(best[good].tolist()))
                    note.update(tried=len(new), describes=round(share, 2), different=variety)
                    if share >= .1 and good.sum() >= 5 and 3 <= variety:
                        name = "kinds-of-" + re.sub(r"[^a-z0-9]+", "-", word.lower()).strip("-")
                        np.save(HOME / f"{name}.npy", e.astype("float16"))
                        (HOME / f"{name}.txt").write_text("\n".join(new) + "\n")
                        reg["catalogues"][name] = dict(spec, size=len(new), added=now(), why=f"{n} files show '{word}'; describes {share:.0%} of a sample")
                        known |= {x.lower() for x in new}
                        note["result"] = "added"
                        kept.append(name)
                    else:
                        note["result"] = "not useful here"
        except (OSError, ValueError) as err:
            print(f"labels: {word}: {err}", flush=True)       # the source is down or busy: another day
            continue
        reg["tried"][word] = note
        write(reg)
        print(f"labels: {word}: {note}", flush=True)
        time.sleep(2)
    return kept


def main(argv=None):
    import argparse
    from . import images
    ap = argparse.ArgumentParser(prog="autograph run apple-icloud-drive labels")
    for f in ("refresh", "learn", "list"):
        ap.add_argument("--" + f, action="store_true")
    ap.add_argument("--add"); ap.add_argument("--words", default=""); ap.add_argument("--remove")
    a = ap.parse_args(argv)
    os.umask(0o077)
    reg = registry()
    if a.remove:
        gone = reg["catalogues"].pop(a.remove, None)
        reg["tried"][a.remove] = dict(when=now(), result="removed by hand")
        write(reg)
        print("removed" if gone else "no such catalogue")
    elif a.add:
        name = re.sub(r"[^a-z0-9]+", "-", a.add.lower()).strip("-")
        spec = dict(source="words", words=clean(a.words.split(",")), say="a photo of {}", show="{}", why="added by hand")
        reg["catalogues"][name] = fetch(name, spec, images.Model())
        write(reg)
        print(f"{name}: {reg['catalogues'][name]['size']} names")
    elif a.refresh or a.learn:
        m = images.Model(threads=1)
        refresh(m)
        if a.learn:
            c = images.connect()
            learn(c, m)
            c.close()
    for name, s in registry()["catalogues"].items():
        print(f"{name:28} {s.get('size', 0):>6} names  {s['source']:10} {s.get('why', '')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
