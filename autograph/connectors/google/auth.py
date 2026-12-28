"""Google sign-in and API paging shared by the Google connectors (Calendar, Contacts). Standard library only.
No secret filtering here: the vault filter (autograph/core/vault.py) gates everything entering the data folder.
Client + token live in ~/.config/autograph/google/ (mode 600, never in a repo, never printed): client_secret.json and token.json,
written by any standard OAuth installed-app sign-in with the scopes below (see docs/configuration.md). One sign-in covers every Google connector.
GOOGLE_FAKE_DIR=<dir> serves JSON fixtures instead of calling Google (tests): file = URL path with / -> __, plus __p<pageToken> / __s<syncToken>."""
from autograph.core import settings
import os, json, time, re, urllib.request, urllib.parse, urllib.error
CONF = os.environ.get("GOOGLE_CONF", os.path.join(settings.CONFIG, "google"))
FAKE = os.environ.get("GOOGLE_FAKE_DIR")
SCOPE = {"gmail": "https://www.googleapis.com/auth/gmail.modify", "contacts": "https://www.googleapis.com/auth/contacts",
         "calendar": "https://www.googleapis.com/auth/calendar.readonly", "calendar-write": "https://www.googleapis.com/auth/calendar.events"}

class NotReady(Exception):
    """Google sign-in missing, or this scope was not granted: callers exit quietly (code 0) so a scheduled job just waits."""

def _tok(): return os.path.join(CONF, "token.json")
def granted():
    if FAKE: return set(SCOPE.values())
    try: return set(json.load(open(_tok())).get("scope", "").split())
    except Exception: return set()
def require(name):
    g = granted()
    ok = SCOPE[name] in g or (name == "contacts" and "https://www.googleapis.com/auth/contacts.readonly" in g) or (name == "calendar" and SCOPE["calendar-write"] in g)     # read-only grant is enough to read; the write grant also reads
    if not ok: raise NotReady(f"Google sign-in with {name} access has not been done yet (put client_secret.json and token.json in ~/.config/autograph/google; see docs/configuration.md)")

def _save(t):
    fd = os.open(_tok(), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f: json.dump(t, f)
def access_token():
    t = json.load(open(_tok()))
    if t.get("expires_at", 0) > time.time() + 60: return t["access_token"]
    d = json.load(open(os.path.join(CONF, "client_secret.json"))); d = d.get("installed") or d.get("web") or d
    data = urllib.parse.urlencode({"client_id": d["client_id"], "client_secret": d["client_secret"], "refresh_token": t["refresh_token"], "grant_type": "refresh_token"}).encode()
    r = json.load(urllib.request.urlopen(urllib.request.Request(d.get("token_uri", "https://oauth2.googleapis.com/token"), data), timeout=60))
    t.update(access_token=r["access_token"], expires_at=time.time() + r["expires_in"]); _save(t); return t["access_token"]

def get(url, params=None, tries=6):
    """GET JSON with retries/backoff on 429/5xx/rate-limit 403. Raises urllib HTTPError for anything else (callers handle 400/404/410 specially)."""
    if FAKE:
        name = urllib.parse.urlparse(url).path.strip("/").replace("/", "__")
        p = params or {}
        if p.get("pageToken"): name += "__p" + p["pageToken"]
        if p.get("syncToken"): name += "__s" + p["syncToken"]
        path = os.path.join(FAKE, name + ".json")
        if not os.path.exists(path): raise urllib.error.HTTPError(url, 404, "no fixture " + name, {}, None)
        return json.load(open(path))
    full = url + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")
    for i in range(tries):
        req = urllib.request.Request(full, headers={"Authorization": "Bearer " + access_token()})
        try: return json.load(urllib.request.urlopen(req, timeout=90))
        except urllib.error.HTTPError as e:
            body = e.read()[:400]
            if e.code in (429, 500, 502, 503) or (e.code == 403 and (b"ate" in body or b"uota" in body)): time.sleep(min(2 ** i, 60)); continue
            e.msg = f"{e.msg}: {body.decode('utf8', 'replace')[:200]}"; raise
        except (urllib.error.URLError, TimeoutError): time.sleep(min(2 ** i, 60))
    raise RuntimeError("Google API: gave up after retries: " + url)
def pages(url, params, key):
    """Yield items across pages; the last response's nextSyncToken is left in pages.sync_token."""
    params = dict(params); pages.sync_token = None
    while True:
        r = get(url, params)
        for x in r.get(key, []): yield x
        if r.get("nextSyncToken"): pages.sync_token = r["nextSyncToken"]
        if not r.get("nextPageToken"): return
        params["pageToken"] = r["nextPageToken"]
pages.sync_token = None

def request(method, url, body=None, params=None, retry=False):
    """POST/PATCH JSON (the contacts and calendar write paths use this). Not retried on 5xx unless retry=True, so a create is never duplicated."""
    if FAKE:
        os.makedirs(FAKE, exist_ok=True)
        with open(os.path.join(FAKE, "_writes.jsonl"), "a") as f: f.write(json.dumps({"method": method, "url": url, "params": params, "body": body}) + "\n")
        name = urllib.parse.urlparse(url).path.strip("/").replace("/", "__").replace(":", "_") + "__" + method
        path = os.path.join(FAKE, name + ".json"); return json.load(open(path)) if os.path.exists(path) else {}
    full = url + ("?" + urllib.parse.urlencode(params, doseq=True) if params else ""); data = json.dumps(body).encode() if body is not None else None
    for i in range(4 if retry else 2):
        req = urllib.request.Request(full, data=data, method=method, headers={"Authorization": "Bearer " + access_token(), "Content-Type": "application/json"})
        try: return json.load(urllib.request.urlopen(req, timeout=90))
        except urllib.error.HTTPError as e:
            text = e.read()[:400].decode("utf8", "replace")
            if e.code == 429 or (retry and e.code in (500, 502, 503)): time.sleep(2 ** i); continue
            e.msg = f"{e.msg}: {text[:200]}"; raise
    raise RuntimeError("Google API write failed after retries: " + url)
