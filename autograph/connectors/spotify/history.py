#!/usr/bin/env python3
"""Import Spotify's "Extended streaming history" export into ~/.local/share/autograph/spotify/history.db and rebuild the history notes.

  autograph run spotify history import <zip|dir|json>...   import now (idempotent: re-importing the same data changes nothing)
  autograph run spotify history inbox                      import anything new in ~/.local/share/autograph/spotify/inbox/ (run nightly by cron)

How to get the export: spotify.com/account/privacy -> "Download your data" -> tick *Extended streaming history*
-> Request. Spotify emails a link in up to ~30 days; download `my_spotify_data.zip` and drop it into
~/.local/share/autograph/spotify/inbox/ where the job runs (or run `import` on it). Also understands the basic account-data
`StreamingHistory_music_*.json` files (no URIs or skip flags, so less detail).

Privacy: only timestamp, track/episode, artist, album, ms played, skipped flag and platform family are kept.
IP addresses, usernames, user agents, countries and offline/incognito fields in the export are discarded.
Raw rows stay in ~/.local/share/autograph/spotify (outside the git repo); the notes get aggregates only.
Run with `python3 -I`.
"""
from autograph.core import settings
import os, sys, re, json, zipfile, hashlib, subprocess
from . import common as sc

AUDIO = re.compile(r"(^|/)(Streaming_History_Audio_[^/]*|StreamingHistory(_music|_podcast)?_?\d*)\.json$", re.I)
MAX_MEMBER = 2 * 1024 ** 3


def platform(p):
    p = (p or "").lower()
    for k in ("android", "ios", "iphone", "ipad", "windows", "osx", "mac", "linux", "web_player", "cast", "tv", "partner", "sonos"):
        if k in p:
            return {"iphone": "ios", "ipad": "ios", "osx": "mac"}.get(k, k)
    return p.split(" ")[0][:20] or None


def convert(rec):
    """One export record -> row dict, or None for unusable rows (no track/episode identity)."""
    if "ts" in rec:  # extended format
        ms = rec.get("ms_played")
        uri = rec.get("spotify_track_uri") or rec.get("spotify_episode_uri")
        if not uri or ms is None:
            return None
        ep = bool(rec.get("spotify_episode_uri")) and not rec.get("spotify_track_uri")
        skipped = rec.get("skipped")
        if skipped is None and rec.get("reason_end"):
            skipped = rec["reason_end"] in ("fwdbtn", "backbtn")
        return dict(ts=sc.norm_ts(rec["ts"]), uri=uri, kind="episode" if ep else "track",
                    track=rec.get("episode_name") if ep else rec.get("master_metadata_track_name"),
                    artist=None if ep else rec.get("master_metadata_album_artist_name"),
                    album=None if ep else rec.get("master_metadata_album_album_name"),
                    show=rec.get("episode_show_name") if ep else None, ms_played=int(ms),
                    skipped=None if skipped is None else int(bool(skipped)), platform=platform(rec.get("platform")))
    if "endTime" in rec:  # basic account-data format
        name, art = rec.get("trackName"), rec.get("artistName")
        if not name:
            return None
        uri = "local:" + hashlib.sha1(f"{art}|{name}".encode()).hexdigest()[:16]
        return dict(ts=sc.norm_ts(rec["endTime"]), uri=uri, kind="track", track=name, artist=art, album=None, show=None,
                    ms_played=int(rec.get("msPlayed", 0)), skipped=None, platform=None)
    return None


def records(path):
    """Yield parsed JSON arrays from a zip, directory or json file. Archive members are read in memory, never extracted."""
    if os.path.isdir(path):
        for root, _, fs in os.walk(path):
            for f in sorted(fs):
                p = os.path.join(root, f)
                if f.lower().endswith(".zip"):
                    yield from records(p)
                elif AUDIO.search(p):
                    yield p, json.load(open(p, encoding="utf-8"))
    elif zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            for i in z.infolist():
                if AUDIO.search(i.filename) and not i.is_dir():
                    if i.file_size > MAX_MEMBER:
                        print("skip oversized member", i.filename); continue
                    yield f"{path}!{i.filename}", json.loads(z.read(i).decode("utf-8"))
    elif path.lower().endswith(".json"):
        yield path, json.load(open(path, encoding="utf-8"))


def do_import(paths):
    c = sc.db()
    files = seen = new = up = bad = 0
    for p in paths:
        for name, data in records(p):
            if not isinstance(data, list):
                continue
            files += 1
            rows = []
            for rec in data:
                seen += 1
                r = convert(rec) if isinstance(rec, dict) else None
                if r:
                    rows.append(r)
                else:
                    bad += 1
            n, u = sc.add_plays(c, rows, "export")
            new += n; up += u
            print(f"  {os.path.basename(name)}: {len(rows)} usable of {len(data)}")
    print(f"imported {files} files: {seen} records, {new} new rows, {up} API rows upgraded with durations, {bad} without track identity (skipped)")
    return files


def render_and_index():
    sc.render_history()
    subprocess.run(settings.command("index"), check=False)


def inbox():
    d = os.path.join(sc.DATA, "inbox")
    os.makedirs(d, mode=0o700, exist_ok=True)
    stf = os.path.join(sc.DATA, "imported.json")
    try:
        done = json.load(open(stf))
    except (OSError, ValueError):
        done = {}
    todo = []
    for f in sorted(os.listdir(d)):
        p = os.path.join(d, f)
        if os.path.isfile(p) and f.lower().endswith((".zip", ".json")):
            h = hashlib.sha256()
            with open(p, "rb") as fh:
                for blk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(blk)
            if h.hexdigest() not in done:
                todo.append((p, h.hexdigest()))
    if not todo:
        return
    with sc.lock():
        total = 0
        for p, h in todo:
            print("inbox:", p)
            if do_import([p]):
                done[h] = os.path.basename(p)
                total += 1
        json.dump(done, open(stf, "w"))
        if total:
            render_and_index()


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["import"] and len(a) > 1:
        with sc.lock():
            if do_import(a[1:]):
                render_and_index()
    elif a[:1] == ["inbox"]:
        inbox()
    else:
        sys.exit(__doc__)
