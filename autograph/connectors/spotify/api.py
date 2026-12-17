#!/usr/bin/env python3
"""Spotify -> Autograph (server-side, no LLM). Stdlib only; run with `python3 -I`.

  spotify.py setup <client_id>        save the app's Client ID (~/.config/autograph/spotify/client.json, mode 600)
  spotify.py auth-url                 print the one-time authorization URL (PKCE; no client secret needed)
  spotify.py auth-finish '<url>'      paste the URL Spotify redirected to (http://127.0.0.1:8888/callback?code=...)
  spotify.py plays                    poll "recently played" (last 50) into ~/.local/share/autograph/spotify/history.db  (hourly cron)
  spotify.py sync [--full]            playlists + liked songs + followed/saved + top items -> music/, data/spotify/ (daily cron)
  spotify.py status

Credentials and tokens: ~/.config/autograph/spotify/ only. Raw play history: ~/.local/share/autograph/spotify/ (outside the repo).
Spotify API notes (checked 2026-12-12): Personal-tier apps need a Premium owner; playlist contents come from
GET /playlists/{id}/items (field `item`, formerly `track`); loopback redirect must be http://127.0.0.1:PORT (not localhost).
Extended streaming history (privacy page export) is imported by history.py.
"""
from autograph.core import settings
import os, sys, re, csv, json, time, base64, hashlib, secrets, html, collections, urllib.request, urllib.parse, urllib.error
from . import common as sc

BLOCK = {"hit": False}
API = "https://api.spotify.com/v1"
ACCOUNTS = "https://accounts.spotify.com"
SCOPES = "user-library-read playlist-read-private playlist-read-collaborative user-read-recently-played user-top-read user-follow-read"
DEFAULT_REDIRECT = "http://127.0.0.1:8888/callback"


class ApiError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status, self.body = status, body


class Blocked(ApiError):
    """Spotify said stop for a long time (quota). Everything stands down until `until`."""


def blocked_file(): return os.path.join(sc.DATA, "blocked.json")


def blocked_for():
    try:
        return max(0, json.load(open(blocked_file()))["until"] - time.time())
    except (OSError, ValueError, KeyError):
        return 0


# ---------------------------------------------------------------- config / tokens
def cpath(n): return os.path.join(sc.CONF, n)


def load(n, default=None):
    try:
        return json.load(open(cpath(n) if not os.path.isabs(n) else n))
    except (OSError, ValueError):
        return default


def save_private(path, obj):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(obj, fh, indent=1)
    os.replace(tmp, path)


def http(url, data=None, headers=None, method=None, tries=5):
    body = urllib.parse.urlencode(data).encode() if isinstance(data, dict) else data
    for i in range(tries):
        time.sleep(0.25)  # pace requests: bursts trigger rate limits
        req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            txt = e.read().decode("utf-8", "replace")
            if e.code == 429:
                wait = int(e.headers.get("Retry-After", "5") or 5)
                quota = '"QUOTA_EXCEEDED"' in txt
                if "accounts.spotify.com" not in url and (quota or wait > 120 or i == tries - 1):
                    os.makedirs(sc.DATA, mode=0o700, exist_ok=True)
                    save_private(blocked_file(), {"until": time.time() + wait + 60, "reason": "quota" if quota else "rate limit", "retry_after": wait})
                    raise Blocked(429, f"{'quota exceeded' if quota else 'rate limited'}, Retry-After={wait}s (~{wait / 3600:.1f}h); standing down")
                time.sleep(min(wait, 120) + 1); continue
            if e.code >= 500 and i < tries - 1:
                time.sleep(2 ** i); continue
            raise ApiError(e.code, txt)
        except (urllib.error.URLError, TimeoutError) as e:
            if i == tries - 1:
                raise ApiError(0, str(e))
            time.sleep(2 ** i)


def client():
    c = load("client.json")
    if not c or not c.get("client_id"):
        return None
    return c


def token(force=False):
    t = load("token.json")
    c = client()
    if not t or not c:
        return None
    if force or t["expires_at"] - 60 < time.time():
        try:
            r = http(ACCOUNTS + "/api/token", {"grant_type": "refresh_token", "refresh_token": t["refresh_token"], "client_id": c["client_id"]},
                     {"Content-Type": "application/x-www-form-urlencoded"})
        except ApiError as e:
            if e.status == 400:
                sys.exit(f"spotify: refresh token rejected ({e}). Re-run: spotify.py auth-url")
            raise
        t.update(access_token=r["access_token"], expires_at=time.time() + r.get("expires_in", 3600), scope=r.get("scope", t.get("scope")))
        if r.get("refresh_token"):
            t["refresh_token"] = r["refresh_token"]
        save_private(cpath("token.json"), t)
    return t["access_token"]


def api(path, params=None, _retry=True):
    url = path if path.startswith("http") else API + path
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    try:
        return http(url, headers={"Authorization": "Bearer " + token()})
    except ApiError as e:
        if e.status == 401 and _retry:
            token(force=True)
            return api(path, params, False)
        raise


def pages(path, params=None, key=None):
    """Yield items across `next` links. key: dig into a nested paging object (e.g. 'artists')."""
    data = api(path, params)
    while True:
        pg = data[key] if key else data
        yield from pg.get("items") or []
        if not pg.get("next"):
            return
        data = api(pg["next"])


# ---------------------------------------------------------------- auth commands
def cmd_setup(cid):
    if not re.fullmatch(r"[0-9a-f]{32}", cid):
        sys.exit("Client ID should be 32 hex characters (Dashboard -> your app -> Settings). Never pass a client secret; not needed.")
    save_private(cpath("client.json"), {"client_id": cid, "redirect_uri": DEFAULT_REDIRECT})
    print("saved", cpath("client.json"))


def b64u(b): return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def cmd_auth_url():
    c = client() or sys.exit("run: spotify.py setup <client_id> first")
    ver = secrets.token_urlsafe(64)[:100]
    state = secrets.token_urlsafe(16)
    ru = c.get("redirect_uri", DEFAULT_REDIRECT)
    save_private(cpath("pending.json"), {"verifier": ver, "state": state, "redirect_uri": ru})
    print(ACCOUNTS + "/authorize?" + urllib.parse.urlencode({
        "client_id": c["client_id"], "response_type": "code", "redirect_uri": ru, "scope": SCOPES, "state": state,
        "code_challenge_method": "S256", "code_challenge": b64u(hashlib.sha256(ver.encode()).digest())}))


def cmd_auth_finish(url):
    c, p = client(), load("pending.json")
    if not c or not p:
        sys.exit("run auth-url first")
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(url.strip()).query)
    if "error" in qs:
        sys.exit("Spotify refused: " + qs["error"][0])
    if qs.get("state", [""])[0] != p["state"] or "code" not in qs:
        sys.exit("URL has no code or the state does not match the latest auth-url; run auth-url again and use the newest link")
    r = http(ACCOUNTS + "/api/token", {"grant_type": "authorization_code", "code": qs["code"][0], "redirect_uri": p["redirect_uri"],
                                       "client_id": c["client_id"], "code_verifier": p["verifier"]},
             {"Content-Type": "application/x-www-form-urlencoded"})
    save_private(cpath("token.json"), {"access_token": r["access_token"], "refresh_token": r["refresh_token"],
                                       "expires_at": time.time() + r.get("expires_in", 3600), "scope": r.get("scope")})
    os.remove(cpath("pending.json"))
    me = api("/me")
    print("authorized as", me.get("display_name") or me.get("id"))


# ---------------------------------------------------------------- data shaping
def names(objs): return [o.get("name", "?") for o in objs or [] if o]


def shape(it):
    """Playlist/library entry -> compact dict (None when unavailable). Accepts `item` (2026) or legacy `track`."""
    if not it:
        return None
    if it.get("is_local"):
        kind = "local"
    else:
        kind = it.get("type", "track")
    if kind == "episode":
        sh = it.get("show") or {}
        return dict(k="episode", a=[sh.get("name", "?")], ai=[], t=it.get("name", "?"), al="", y=(it.get("release_date") or "")[:4], u=it.get("uri", ""), ms=it.get("duration_ms") or 0)
    al = it.get("album") or {}
    return dict(k=kind, a=names(it.get("artists")), ai=[a.get("id") for a in it.get("artists") or [] if a and a.get("id")], t=it.get("name", "?"),
                al=al.get("name", ""), y=(al.get("release_date") or "")[:4], u=it.get("uri", ""), ms=it.get("duration_ms") or 0)


def entry(x):
    s = shape(x.get("item") or x.get("track"))
    if s:
        s["d"] = (x.get("added_at") or "")[:10]
        if x.get("is_local"):
            s["k"] = "local"
    return s


def line(r, dated=True):
    a = ", ".join(r["a"]) or "?"
    if r["k"] == "episode":
        s = f"{a} — {r['t']} (podcast)"
    else:
        s = f"{a} — {r['t']}" + (f" · {r['al']}" if r["al"] else "") + (f" ({r['y']})" if r["y"] else "")
        if r["k"] == "local":
            s += " [local file]"
    return s + (f" · +{r['d']}" if dated and r.get("d") else "")


def dur(ms):
    m = ms // 60000
    return f"{m // 60}h {m % 60}m" if m >= 60 else f"{m}m"


def top_counts(rows, n, key=lambda r: r["a"]):
    c = collections.Counter(a for r in rows if r["k"] == "track" for a in set(key(r)))
    return c.most_common(n)


# ---------------------------------------------------------------- sync
def state():
    return load(os.path.join(sc.DATA, "state.json"), {})


def save_state(s):
    save_private(os.path.join(sc.DATA, "state.json"), s)


def get_playlist_rows(pl, st, full):
    """Return (rows|None, status). Uses the per-playlist cache when the snapshot is unchanged;
    when Spotify has blocked us, falls back to the stale cache (or None = not fetched yet)."""
    cache = os.path.join(sc.DATA, "playlists", pl["id"] + ".json")
    c = load(cache)
    if c and c.get("snapshot") == pl.get("snapshot_id") and not full:
        return c["rows"], c.get("status", "ok")
    if BLOCK["hit"]:
        return (c["rows"], c.get("status", "ok")) if c else (None, "pending")
    try:
        rows = [e for e in (entry(x) for x in pages(f"/playlists/{pl['id']}/items", {"limit": 50, "additional_types": "track,episode"})) if e]
        status = "ok"
    except Blocked:
        BLOCK["hit"] = True
        return (c["rows"], c.get("status", "ok")) if c else (None, "pending")
    except ApiError as e:
        if e.status not in (403, 404):
            raise
        rows, status = [], f"unavailable (HTTP {e.status}: Spotify withholds the contents of this playlist from API apps)"
    os.makedirs(os.path.dirname(cache), mode=0o700, exist_ok=True)
    save_private(cache, {"snapshot": pl.get("snapshot_id"), "rows": rows, "status": status})
    return rows, status


def render_playlist(pl, rows, status, fname):
    owner = (pl.get("owner") or {}).get("display_name") or (pl.get("owner") or {}).get("id") or "?"
    total = (pl.get("items") or pl.get("tracks") or {}).get("total", len(rows))
    desc = html.unescape(re.sub(r"<[^>]+>", "", pl.get("description") or "")).strip()
    vis = "collaborative" if pl.get("collaborative") else ("public" if pl.get("public") else "private")
    top = ", ".join(f"{a} ({n})" for a, n in top_counts(rows, 8) if n > 1)
    tl = "\n".join(f"{i}. {line(r)}" for i, r in enumerate(rows, 1))
    body = f"""# {pl.get('name')}
{desc + chr(10) if desc else ''}
Owner: {owner} · {vis} · {total} items{' · ' + dur(sum(r['ms'] for r in rows)) if rows else ''}{' · contents: ' + status if status != 'ok' else ''}
{('Most-repeated artists: ' + top) if top else ''}

## Tracks (artist — title · album (year) · +date added)
{tl or '(not available)'}"""
    sc.write_note(f"music/playlists/{fname}.md", f"Playlist: {pl.get('name')}",
                  f"Spotify playlist '{pl.get('name')}' by {owner}: {total} items" + (f"; {desc[:80]}" if desc else "") + ".",
                  body, ["playlist"], {"spotify_id": pl["id"], "owner": sc.q(owner), "items": total, "snapshot_id": pl.get("snapshot_id", "")})


def clean_playlist_dir(keep):
    d = os.path.join(sc.ROOT, "music", "playlists")
    for f in os.listdir(d) if os.path.isdir(d) else []:
        if f.endswith(".md") and f != "_index.md" and f[:-3] not in keep and "generated_by: spotify.py" in open(os.path.join(d, f), encoding="utf-8").read(800):
            os.remove(os.path.join(d, f))


def write_plays_csv(c):
    rows = c.execute("SELECT ts, artist, track, album, uri FROM plays WHERE source='api' ORDER BY ts").fetchall()
    path = os.path.join(sc.ROOT, "data", "spotify", "recent-plays-api.csv")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    import io
    buf = io.StringIO(); w = csv.writer(buf, lineterminator="\n"); w.writerow(["played_at_utc", "artist", "track", "album", "uri"]); w.writerows(rows)
    sc.write_text(path, buf.getvalue())


def poll_plays():
    d = api("/me/player/recently-played", {"limit": 50})
    rows = []
    for x in d.get("items") or []:
        t = x.get("track") or {}
        if not t.get("uri"):
            continue
        rows.append(dict(ts=sc.norm_ts(x["played_at"]), uri=t["uri"], kind="track", track=t.get("name"), artist=(names(t.get("artists")) or [""])[0],
                         album=(t.get("album") or {}).get("name"), show=None, ms_played=None, skipped=None, platform="api"))
    c = sc.db()
    new, _ = sc.add_plays(c, rows, "api")
    write_plays_csv(c)
    if new >= 50:
        print(f"{sc.TODAY} warning: all 50 polled plays were new; some plays between polls may be missing")
    return new


def cmd_plays():
    if not token() or blocked_for():
        return  # not authorized yet, or Spotify told us to back off: stay silent for cron
    with sc.lock():
        poll_plays()


def genres_for(ids, cache):
    """Fill cache {artist_id: {name, genres}} for ids (batches of 50). Quietly gives up on API errors."""
    need = [i for i in ids if i not in cache]
    for i in range(0, len(need), 50):
        try:
            d = api("/artists", {"ids": ",".join(need[i:i + 50])})
        except ApiError as e:
            print(f"warning: artist genre lookup stopped ({e}); taste profile will lack some genres")
            return
        for a in d.get("artists") or []:
            if a:
                cache[a["id"]] = {"name": a.get("name"), "genres": a.get("genres") or []}


def cmd_sync(full=False):
    if not token():
        return
    b = blocked_for()
    if b:
        if sys.stdout.isatty():
            print(f"{sc.TODAY} sync skipped: Spotify asked us to back off for another {b / 3600:.1f}h")
        return
    with sc.lock():
        _sync(full)


def stage(name, fetch, max_age_h, full):
    """Run `fetch()` unless a fresh cache exists. After a Spotify block, serve stale cache (or None). Returns (data, fresh)."""
    p = os.path.join(sc.DATA, "stages", name + ".json")
    c = load(p)
    if c and not full and time.time() - c["at"] < max_age_h * 3600:
        return c["data"], True
    if not BLOCK["hit"]:
        try:
            data = fetch()
            os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
            save_private(p, {"at": time.time(), "data": data})
            return data, True
        except Blocked as e:
            BLOCK["hit"] = True
            print(f"{sc.TODAY} {e}")
    return (c["data"] if c else None), False


def _sync(full):
    BLOCK["hit"] = False
    st = state()
    me, _ = stage("me", lambda: (lambda m: {"id": m.get("id"), "display_name": m.get("display_name")})(api("/me")), 24 * 7, full)
    if not me:
        return print(f"{sc.TODAY} sync stopped: blocked before anything could be fetched")
    # ---- playlist list, then each playlist (per-playlist cache keyed by snapshot_id: only changed ones are fetched)
    def fetch_pls():
        keys = ("id", "name", "description", "public", "collaborative", "snapshot_id")
        return [dict({k: p.get(k) for k in keys}, owner={"id": (p.get("owner") or {}).get("id"), "display_name": (p.get("owner") or {}).get("display_name")},
                     items={"total": (p.get("items") or p.get("tracks") or {}).get("total")}) for p in pages("/me/playlists", {"limit": 50}) if p]
    pls, _ = stage("playlist-list", fetch_pls, 20, full)
    pending = 0
    all_rows, owned, keep = [], 0, set()
    if pls:
        names_seen = collections.Counter(sc.slug(pl.get("name")) for pl in pls)
        for pl in pls:
            s = sc.slug(pl.get("name"))
            fname = s if names_seen[s] == 1 else f"{s}-{pl['id'][:5].lower()}"
            keep.add(fname)
            rows, status = get_playlist_rows(pl, st, full)
            owned += (pl.get("owner") or {}).get("id") == me.get("id")
            if rows is None:
                pending += 1
                continue
            render_playlist(pl, rows, status, fname)
            all_rows += rows
        if not pending:
            clean_playlist_dir(keep)
    # ---- liked songs
    liked, _ = stage("liked", lambda: [e for e in (entry(x) for x in pages("/me/tracks", {"limit": 50})) if e], 20, full)
    if liked is not None:
        import io
        buf = io.StringIO(); w = csv.writer(buf, lineterminator="\n")
        w.writerow(["added_at", "artists", "title", "album", "release_year", "duration_s", "uri"])
        for r in liked:
            w.writerow([r["d"], "; ".join(r["a"]), r["t"], r["al"], r["y"], r["ms"] // 1000, r["u"]])
        sc.write_text(os.path.join(sc.ROOT, "data", "spotify", "liked-songs.csv"), buf.getvalue())
    # ---- followed artists, saved albums, top items (compact before caching)
    followed, _ = stage("followed", lambda: [{"id": a.get("id"), "name": a.get("name"), "genres": a.get("genres") or []}
                                             for a in pages("/me/following", {"type": "artist", "limit": 50}, key="artists")], 20, full)
    albums, _ = stage("albums", lambda: [{"added_at": x.get("added_at"), "album": {"name": x["album"].get("name"), "release_date": x["album"].get("release_date"),
                                          "artists": [{"name": n} for n in names(x["album"].get("artists"))]}} for x in pages("/me/albums", {"limit": 50}) if x.get("album")], 20, full)

    def fetch_top():
        out = {}
        for kind in ("artists", "tracks"):
            for rng in ("short_term", "medium_term", "long_term"):
                its = api(f"/me/top/{kind}", {"time_range": rng, "limit": 50}).get("items") or []
                out[f"{kind}:{rng}"] = [{"id": i.get("id"), "name": i.get("name"), "genres": i.get("genres") or [], "artists": [{"name": n} for n in names(i.get("artists"))]} for i in its]
        return out
    topc, _ = stage("top", fetch_top, 20, full)
    top = {tuple(k.split(":")): v for k, v in (topc or {}).items()}
    followed = followed or []
    albums = albums or []
    # ---- genres (cached forever in artists.json; only unseen top-400 artists cost calls)
    gc = load(os.path.join(sc.DATA, "artists.json"), {})
    for a in followed + [a for k, v in top.items() if k[0] == "artists" for a in v]:
        if a.get("id"):
            gc[a["id"]] = {"name": a.get("name"), "genres": a.get("genres") or []}
    if not BLOCK["hit"]:
        cnt = collections.Counter(r["ai"][0] for r in (liked or []) + all_rows if r.get("ai"))
        try:
            genres_for([i for i, _ in cnt.most_common(400)], gc)
        except Blocked as e:
            BLOCK["hit"] = True; print(f"{sc.TODAY} {e}")
    save_private(os.path.join(sc.DATA, "artists.json"), gc)
    gcount = collections.Counter(g for r in (liked or []) for g in {g for i in r["ai"] for g in gc.get(i, {}).get("genres", [])})
    # ---- notes (built from whatever we have; missing pieces are filled on a later run)
    if liked is not None:
        render_liked(liked)
    if liked is not None and top:
        render_taste(me, pls or [], owned, liked, all_rows, followed, top, gcount)
    render_library(followed, albums)
    # ---- plays + history
    if not BLOCK["hit"]:
        try:
            poll_plays()
        except Blocked as e:
            BLOCK["hit"] = True; print(f"{sc.TODAY} {e}")
    sc.render_history()
    complete = not BLOCK["hit"] and not pending
    if complete:
        st["last_sync"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        save_state(st)
    print(f"{sc.TODAY} {'synced' if complete else 'PARTIAL sync (resumes next run once Spotify allows)'}: {len(pls or [])} playlists "
          f"({owned} owned, {pending} not fetched yet), {len(liked or [])} liked, {len(followed)} followed artists, {len(albums)} saved albums")


def render_liked(liked):
    by_year = collections.Counter(r["d"][:4] for r in liked if r["d"])
    dec = collections.Counter(f"{int(r['y']) // 10 * 10}s" for r in liked if r["y"].isdigit())
    arts = top_counts(liked, 30)
    recent = "\n".join(f"- {line(r)}" for r in liked[:30])
    body = f"""{settings.OWNER} has **{len(liked)}** liked songs on Spotify. The complete list (one row per song with date liked, artists, title, album, release year, duration, URI) is `data/spotify/liked-songs.csv`: grep it for a specific artist, song or month instead of reading it whole.

## Liked per year (by date liked)
{', '.join(f'{y}: {n}' for y, n in sorted(by_year.items()))}

## Liked songs by release decade
{', '.join(f'{d}: {n}' for d, n in sorted(dec.items()))}

## Most-liked artists (songs liked)
{chr(10).join(f'{i}. {a} — {n}' for i, (a, n) in enumerate(arts, 1))}

## Most recently liked 30
{recent}"""
    sc.write_note("music/liked-songs.md", "Spotify liked songs",
                  f"{settings.OWNER_S} {len(liked)} liked songs: counts by year liked and release decade, most-liked artists, latest likes; full list in data/spotify/liked-songs.csv.", body, ["liked"])


def render_taste(me, pls, owned, liked, prow, followed, top, gcount):
    def tl(kind, rng):
        its = top[(kind, rng)]
        if kind == "artists":
            return "; ".join(f"{a['name']}" for a in its[:25])
        return "; ".join(f"{', '.join(names(t.get('artists'))[:1])} — {t['name']}" for t in its[:25])
    rl = {"short_term": "last ~4 weeks", "medium_term": "last ~6 months", "long_term": "~last year or more"}
    years = [int(r["y"]) for r in liked if r["y"].isdigit()]
    body = f"""Spotify account: {me.get('display_name') or me.get('id')}. {len(pls)} playlists in library ({owned} created by {settings.OWNER}), {len(liked)} liked songs, {len(followed)} followed artists.
{('Average release year of liked songs: %d.' % (sum(years) // len(years))) if years else ''}

## Top genres across liked songs (songs tagged)
{', '.join(f'{g} ({n})' for g, n in gcount.most_common(30)) or '(genre lookup unavailable)'}

## Top artists, by Spotify's own ranking
{chr(10).join(f'- {rl[r]}: {tl("artists", r)}' for r in rl)}

## Top tracks, by Spotify's own ranking
{chr(10).join(f'- {rl[r]}: {tl("tracks", r)}' for r in rl)}

## Artists with most songs across all playlists
{', '.join(f'{a} ({n})' for a, n in top_counts(prow, 30))}

Where things are: playlists `music/playlists/` (one note each), liked songs `music/liked-songs.md`, plays `music/listening-history.md`, followed artists and saved albums `music/followed-and-saved.md`."""
    sc.write_note("music/taste-profile.md", "Spotify taste profile",
                  f"{settings.OWNER_S} music taste in numbers: top genres, Spotify's top artists/tracks by period, most-playlisted artists, and where each music note lives.", body, ["taste"])


def render_library(followed, albums):
    fa = "\n".join(f"- {a['name']}" + (f" ({', '.join(a['genres'][:3])})" if a.get("genres") else "") for a in followed)
    al = "\n".join(f"- {', '.join(names(x['album'].get('artists')))} — {x['album'].get('name')} ({(x['album'].get('release_date') or '')[:4]}) · +{(x.get('added_at') or '')[:10]}"
                   for x in albums if x.get("album"))
    sc.write_note("music/followed-and-saved.md", "Spotify followed artists and saved albums",
                  f"Artists {settings.OWNER} follows ({len(followed)}) and albums they saved ({len(albums)}) on Spotify.",
                  f"## Followed artists ({len(followed)})\n{fa or '(none)'}\n\n## Saved albums ({len(albums)}) (artist — album (year) · +date saved)\n{al or '(none)'}", ["library"])


def cmd_status():
    c, t = client(), load("token.json")
    print("client id:", "set" if c else "missing", "| token:", "present" if t else "missing")
    if t:
        print("token scopes:", t.get("scope"))
    s = state()
    print("last sync:", s.get("last_sync", "never"))
    d = sc.db()
    print("history rows:", d.execute("SELECT source, COUNT(*) FROM plays GROUP BY source").fetchall())


if __name__ == "__main__":
    a = sys.argv[1:]
    try:
        if a[:1] == ["setup"] and len(a) == 2: cmd_setup(a[1])
        elif a[:1] == ["auth-url"]: cmd_auth_url()
        elif a[:1] == ["auth-finish"] and len(a) == 2: cmd_auth_finish(a[1])
        elif a[:1] == ["plays"]: cmd_plays()
        elif a[:1] == ["sync"]: cmd_sync("--full" in a)
        elif a[:1] == ["status"]: cmd_status()
        else: sys.exit(__doc__)
    except Blocked as e:
        sys.exit(f"{sc.TODAY} spotify: {e}")
    except ApiError as e:
        sys.exit(f"{sc.TODAY} spotify: {e}")
