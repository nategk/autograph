"""Autograph gateway: the only service reachable from the internet. It is a single-user OAuth 2.1 authorization server
(passkey sign-in, PKCE, dynamic client registration, rotating refresh tokens) and a token-checking proxy to the hub.
It knows nothing about tools or notes: it checks the token, tells the hub what the token allows (X-Autograph-Scope),
which app is calling (X-Autograph-Client) and which grant (X-Autograph-Token-Id), and turns the hub's "needs write" or
"needs run" answer into an OAuth insufficient_scope step-up. It sets those three headers itself and never forwards a
client's copies. autograph:run (start jobs on the server) is never ticked for you on the consent screen.
See docs/architecture.md."""
from autograph.core import settings  # noqa: F401  (loads ~/.config/autograph/env)
import html
import os, json, secrets, base64, hashlib, re
from urllib.parse import urlparse, urlencode
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, HTMLResponse, StreamingResponse, Response
from starlette.background import BackgroundTask
from webauthn import (generate_registration_options, verify_registration_response,
    generate_authentication_options, verify_authentication_response, options_to_json)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (UserVerificationRequirement, AuthenticatorSelectionCriteria,
    ResidentKeyRequirement, PublicKeyCredentialDescriptor)
from .store import db, h, now, meta, set_meta, token_id, JOB_CLIENT

ISSUER = os.environ["AUTOGRAPH_ISSUER"].rstrip("/")
RP_ID = os.environ["AUTOGRAPH_RP_ID"]
ORIGINS = [o.strip() for o in os.environ["AUTOGRAPH_ORIGINS"].split(",")]
HUB = os.environ.get("AUTOGRAPH_HUB_URL", "http://127.0.0.1:9101").rstrip("/")   # the hub, on loopback
RESOURCE = ISSUER + "/mcp"
SP = os.environ.get("AUTOGRAPH_SCOPE_PREFIX", "autograph")   # OAuth scopes are <prefix>:read, :write and :run
SCOPES = [f"{SP}:read", f"{SP}:write", f"{SP}:run"]
DEFAULT_SCOPE = " ".join(SCOPES[:2])            # run is only ever granted when ticked on the consent screen
SCOPE_LABEL = {"read": "read", "write": "write", "run": "run jobs on the server (Claude Code, Codex)"}
APP = os.environ.get("AUTOGRAPH_APP_NAME", "Autograph")
ALLOWED_REDIRECT_HOSTS = {"claude.ai","claude.com","www.claude.ai","chatgpt.com","chat.openai.com","platform.openai.com"} | {
    h.strip() for h in os.environ.get("AUTOGRAPH_REDIRECT_HOSTS", "").split(",") if h.strip()}   # extra https app hosts allowed to connect
ACCESS_TTL, REFRESH_TTL, CODE_TTL = 3600, 30*86400, 300
PENDING, CHALLENGES = {}, {}   # txn -> params / challenge (in memory, short lived)

PREFIX = urlparse(ISSUER).path.rstrip("/")   # e.g. "/autograph" (empty if served at root)

class StripPrefix:
    """Accept both /autograph/x (prefix kept) and /x (prefix stripped by the proxy)."""
    def __init__(self, a): self.a = a
    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and PREFIX:
            p = scope["path"]
            if p == PREFIX or p.startswith(PREFIX + "/"):
                scope = dict(scope); scope["path"] = p[len(PREFIX):] or "/"
                scope["raw_path"] = scope["path"].encode()
        await self.a(scope, receive, send)

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

import logging, sys
logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
log = logging.getLogger("autograph-gateway")

@app.middleware("http")
async def sec_headers(request, call_next):
    r = await call_next(request)
    log.info("%s %s -> %s ua=%s", request.method, request.url.path, r.status_code, (request.headers.get("user-agent") or "-")[:60])
    r.headers["X-Frame-Options"] = "DENY"; r.headers["Referrer-Policy"] = "no-referrer"
    r.headers["Cache-Control"] = r.headers.get("Cache-Control", "no-store")
    return r

def err(code, desc, status=400): return JSONResponse({"error": code, "error_description": desc}, status_code=status)
def b64u(b): return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

def redirect_ok(uri):
    try: u = urlparse(uri)
    except Exception: return False
    if u.fragment: return False
    if u.scheme == "https" and u.hostname in ALLOWED_REDIRECT_HOSTS: return True
    return u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1")

# ---------- discovery ----------
PRM = {"resource": RESOURCE, "authorization_servers": [ISSUER], "scopes_supported": SCOPES, "bearer_methods_supported": ["header"]}
ASM = {"issuer": ISSUER, "authorization_endpoint": ISSUER+"/authorize", "token_endpoint": ISSUER+"/token",
       "registration_endpoint": ISSUER+"/register", "revocation_endpoint": ISSUER+"/revoke",
       "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"],
       "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["none"],
       "scopes_supported": SCOPES, "authorization_response_iss_parameter_supported": True,
       "client_id_metadata_document_supported": False}
@app.get("/.well-known/oauth-protected-resource")
@app.get("/.well-known/oauth-protected-resource/mcp")
@app.get("/.well-known/oauth-protected-resource" + PREFIX + "/mcp")
def prm(): return PRM
@app.get("/.well-known/oauth-authorization-server")
@app.get("/.well-known/oauth-authorization-server/mcp")
@app.get("/.well-known/oauth-authorization-server" + PREFIX)
@app.get("/.well-known/openid-configuration")
@app.get("/.well-known/openid-configuration" + PREFIX)
def asm(): return ASM

# ---------- dynamic client registration ----------
@app.post("/register")
async def register(request: Request):
    try: body = await request.json()
    except Exception: return err("invalid_client_metadata", "bad json")
    uris = body.get("redirect_uris")
    if not isinstance(uris, list) or not uris or not all(isinstance(u, str) and redirect_ok(u) for u in uris):
        return err("invalid_redirect_uri", "redirect_uri host not allowed")
    name = str(body.get("client_name", "client"))[:80]
    if re.sub(r"[^\w .@()+-]", "", name).strip().lower() == JOB_CLIENT:   # reserved: the hub applies job rules to it
        return err("invalid_client_metadata", f"client_name {JOB_CLIENT!r} is reserved")
    c = db()
    c.execute("DELETE FROM clients WHERE created < ? AND client_id NOT IN (SELECT client_id FROM tokens)", (now()-86400,))
    if c.execute("SELECT COUNT(*) FROM clients").fetchone()[0] >= 100: return err("invalid_client_metadata", "too many clients", 429)
    cid = "autograph-" + secrets.token_urlsafe(16)
    c.execute("INSERT INTO clients VALUES(?,?,?,?)", (cid, name, json.dumps(uris), now())); c.commit()
    return JSONResponse({"client_id": cid, "client_id_issued_at": now(), "client_name": name, "redirect_uris": uris,
        "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]}, status_code=201)

# ---------- authorize (passkey consent) ----------
PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><title>%(app)s access</title>
<style>:root{color-scheme:light dark}body{font:16px system-ui;max-width:28rem;margin:12vh auto;padding:0 16px}button{font:inherit;padding:.7rem 1rem;width:100%%;margin-top:1rem;border-radius:10px;border:0;background:#2563eb;color:#fff}label{display:block;margin:.4rem 0}#m{margin-top:1rem;color:#b91c1c}</style>
<h2>%(title)s</h2>%(body)s<div id=m></div>
<script>
const b2u=b=>btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\\+/g,'-').replace(/\\//g,'_').replace(/=+$/,'');
const u2b=s=>{s=s.replace(/-/g,'+').replace(/_/g,'/');while(s.length%%4)s+='=';return Uint8Array.from(atob(s),c=>c.charCodeAt(0)).buffer};
const m=t=>document.getElementById('m').textContent=t;
async function post(u,o){const r=await fetch(u,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(o)});const j=await r.json();if(!r.ok)throw new Error(j.error_description||j.error||r.status);return j}
%(js)s</script>"""
def page(title, body, js): return HTMLResponse(PAGE % {"app": html.escape(APP), "title": title, "body": body, "js": js})

@app.get("/authorize")
def authorize(request: Request):
    q = request.query_params; c = db()
    cl = c.execute("SELECT * FROM clients WHERE client_id=?", (q.get("client_id", ""),)).fetchone()
    ru = q.get("redirect_uri", "")
    if not cl or ru not in json.loads(cl["redirect_uris"]): return HTMLResponse("Unknown client or redirect URI.", status_code=400)
    def bounce(e): return Response(status_code=302, headers={"Location": ru + ("&" if "?" in ru else "?") + urlencode({"error": e, "state": q.get("state", ""), "iss": ISSUER})})
    if q.get("response_type") != "code" or q.get("code_challenge_method") != "S256" or not q.get("code_challenge"): return bounce("invalid_request")
    res = (q.get("resource") or "").rstrip("/")
    if res and res != RESOURCE: return bounce("invalid_target")
    dflt = DEFAULT_SCOPE
    req = [s for s in (q.get("scope") or dflt).split() if s in SCOPES] or dflt.split()
    if not c.execute("SELECT 1 FROM credentials").fetchone(): return HTMLResponse("No passkey enrolled yet.", status_code=400)
    txn = secrets.token_urlsafe(24)
    PENDING[txn] = {"client_id": cl["client_id"], "redirect_uri": ru, "challenge": q["code_challenge"], "state": q.get("state", ""), "exp": now()+600}
    boxes = "".join(f'<label><input type=checkbox name=s value="{s}" {"checked" if (s in req or s == SCOPES[0]) and s != SCOPES[2] else ""}> '
                    f'{html.escape(SCOPE_LABEL[s.split(":")[1]])}</label>' for s in SCOPES)
    body = f'<p><b>{cl["name"].replace("<","")}</b> wants access to your {html.escape(APP)}.</p>{boxes}<button id=go>Approve with passkey</button>'
    js = f"""document.getElementById('go').onclick=async()=>{{try{{
const o=await post('webauthn/auth/options',{{txn:{json.dumps(txn)}}});
o.challenge=u2b(o.challenge);(o.allowCredentials||[]).forEach(a=>a.id=u2b(a.id));
const cr=await navigator.credentials.get({{publicKey:o}});
const j={{id:cr.id,rawId:b2u(cr.rawId),type:cr.type,response:{{authenticatorData:b2u(cr.response.authenticatorData),clientDataJSON:b2u(cr.response.clientDataJSON),signature:b2u(cr.response.signature),userHandle:cr.response.userHandle?b2u(cr.response.userHandle):null}},clientExtensionResults:{{}}}};
const s=[...document.querySelectorAll('input[name=s]:checked')].map(x=>x.value);
const r=await post('webauthn/auth/verify',{{txn:{json.dumps(txn)},credential:j,scopes:s}});location=r.redirect}}catch(e){{m(e.message)}}}}"""
    return page("Approve access", body, js)

def _creds(c): return c.execute("SELECT * FROM credentials").fetchall()

@app.post("/webauthn/auth/options")
async def auth_options(request: Request):
    t = (await request.json()).get("txn"); p = PENDING.get(t)
    if not p or p["exp"] < now(): return err("invalid_request", "expired")
    opts = generate_authentication_options(rp_id=RP_ID, user_verification=UserVerificationRequirement.REQUIRED,
        allow_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(r["id"])) for r in _creds(db())])
    CHALLENGES[t] = opts.challenge
    return JSONResponse(json.loads(options_to_json(opts)))

@app.post("/webauthn/auth/verify")
async def auth_verify(request: Request):
    b = await request.json(); t = b.get("txn"); p = PENDING.get(t); ch = CHALLENGES.pop(t, None)
    if not p or not ch or p["exp"] < now(): return err("invalid_request", "expired")
    c = db(); cred = c.execute("SELECT * FROM credentials WHERE id=?", (b["credential"].get("id", ""),)).fetchone()
    if not cred: return err("access_denied", "unknown passkey", 403)
    try:
        v = verify_authentication_response(credential=json.dumps(b["credential"]), expected_challenge=ch, expected_rp_id=RP_ID,
            expected_origin=ORIGINS, credential_public_key=base64url_to_bytes(cred["public_key"]),
            credential_current_sign_count=cred["sign_count"], require_user_verification=True)
    except Exception: return err("access_denied", "passkey check failed", 403)
    PENDING.pop(t, None)
    c.execute("UPDATE credentials SET sign_count=? WHERE id=?", (v.new_sign_count, cred["id"]))
    scope = " ".join(s for s in b.get("scopes", []) if s in SCOPES)
    if not scope: return err("access_denied", "no scope selected", 403)
    code = secrets.token_urlsafe(32)
    c.execute("INSERT INTO codes(hash,client_id,redirect_uri,challenge,scope,expires) VALUES(?,?,?,?,?,?)",
              (h(code), p["client_id"], p["redirect_uri"], p["challenge"], scope, now()+CODE_TTL)); c.commit()
    ru = p["redirect_uri"]
    return {"redirect": ru + ("&" if "?" in ru else "?") + urlencode({"code": code, "state": p["state"], "iss": ISSUER})}

# ---------- token / revoke ----------
def _issue(c, client_id, scope, family):
    a, r = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    c.execute("INSERT INTO tokens(hash,kind,client_id,scope,expires,family,created) VALUES(?,?,?,?,?,?,?)", (h(a), "access", client_id, scope, now()+ACCESS_TTL, family, now()))
    c.execute("INSERT INTO tokens(hash,kind,client_id,scope,expires,family,created) VALUES(?,?,?,?,?,?,?)", (h(r), "refresh", client_id, scope, now()+REFRESH_TTL, family, now()))
    c.commit()
    return {"access_token": a, "token_type": "Bearer", "expires_in": ACCESS_TTL, "refresh_token": r, "scope": scope}

@app.post("/token")
async def token(request: Request):
    f = await request.form(); c = db(); gt = f.get("grant_type")
    if gt == "authorization_code":
        code = f.get("code", ""); row = c.execute("SELECT * FROM codes WHERE hash=?", (h(code),)).fetchone()
        if not row: return err("invalid_grant", "bad code")
        if row["used"]:
            c.execute("UPDATE tokens SET revoked=1 WHERE family=?", (h(code),)); c.commit(); return err("invalid_grant", "code reused")
        c.execute("UPDATE codes SET used=1 WHERE hash=?", (h(code),)); c.commit()
        ver = f.get("code_verifier", "")
        ok = (row["expires"] >= now() and row["client_id"] == f.get("client_id") and row["redirect_uri"] == f.get("redirect_uri")
              and b64u(hashlib.sha256(ver.encode()).digest()) == row["challenge"] and 43 <= len(ver) <= 128)
        if not ok: return err("invalid_grant", "verification failed")
        return _issue(c, row["client_id"], row["scope"], h(code))
    if gt == "refresh_token":
        row = c.execute("SELECT * FROM tokens WHERE hash=? AND kind='refresh'", (h(f.get("refresh_token", "")),)).fetchone()
        if not row or row["client_id"] != f.get("client_id"): return err("invalid_grant", "bad refresh token")
        if row["revoked"] or row["used"]:
            c.execute("UPDATE tokens SET revoked=1 WHERE family=?", (row["family"],)); c.commit(); return err("invalid_grant", "refresh token reuse")
        if row["expires"] < now(): return err("invalid_grant", "expired")
        c.execute("UPDATE tokens SET used=1 WHERE hash=?", (row["hash"],)); c.commit()
        return _issue(c, row["client_id"], row["scope"], row["family"])
    return err("unsupported_grant_type", gt or "")

@app.post("/revoke")
async def revoke(request: Request):
    f = await request.form(); c = db(); row = c.execute("SELECT family FROM tokens WHERE hash=?", (h(f.get("token", "")),)).fetchone()
    if row: c.execute("UPDATE tokens SET revoked=1 WHERE family=?", (row["family"],)); c.commit()
    return Response(status_code=200)

# ---------- passkey enrollment (needs one-time code made with `autograph gateway enroll` on the server) ----------
def _enroll_ok(c, code):
    r = c.execute("SELECT * FROM enroll WHERE hash=?", (h(code or ""),)).fetchone()
    return r if r and r["expires"] >= now() and r["attempts"] < 5 else None

@app.get("/enroll")
def enroll_page(code: str = ""):
    if not _enroll_ok(db(), code): return HTMLResponse("Invalid or expired code.", status_code=403)
    js = f"""document.getElementById('go').onclick=async()=>{{try{{
const o=await post('webauthn/reg/options',{{code:{json.dumps(code)}}});
o.challenge=u2b(o.challenge);o.user.id=u2b(o.user.id);(o.excludeCredentials||[]).forEach(a=>a.id=u2b(a.id));
const cr=await navigator.credentials.create({{publicKey:o}});
const j={{id:cr.id,rawId:b2u(cr.rawId),type:cr.type,response:{{attestationObject:b2u(cr.response.attestationObject),clientDataJSON:b2u(cr.response.clientDataJSON),transports:cr.response.getTransports?cr.response.getTransports():[]}},clientExtensionResults:{{}}}};
await post('webauthn/reg/verify',{{code:{json.dumps(code)},credential:j}});document.body.innerHTML='<h2>Passkey saved. You can close this page.</h2>'}}catch(e){{m(e.message)}}}}"""
    return page("Enroll passkey", f"<p>Create a passkey for your {html.escape(APP)}.</p><button id=go>Create passkey</button>", js)

@app.post("/webauthn/reg/options")
async def reg_options(request: Request):
    code = (await request.json()).get("code"); c = db(); r = _enroll_ok(c, code)
    if not r: return err("access_denied", "bad code", 403)
    uid = meta(c, "user_id") or b64u(secrets.token_bytes(32)); set_meta(c, "user_id", uid)
    opts = generate_registration_options(rp_id=RP_ID, rp_name=APP, user_id=base64url_to_bytes(uid), user_name=os.environ.get("AUTOGRAPH_PASSKEY_USER", "owner"),
        authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.REQUIRED, user_verification=UserVerificationRequirement.REQUIRED),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(x["id"])) for x in _creds(c)])
    CHALLENGES["reg:" + h(code)] = opts.challenge
    return JSONResponse(json.loads(options_to_json(opts)))

@app.post("/webauthn/reg/verify")
async def reg_verify(request: Request):
    b = await request.json(); code = b.get("code"); c = db(); r = _enroll_ok(c, code); ch = CHALLENGES.pop("reg:" + h(code or ""), None)
    if not r or not ch: return err("access_denied", "bad code", 403)
    c.execute("UPDATE enroll SET attempts=attempts+1 WHERE hash=?", (r["hash"],)); c.commit()
    try:
        v = verify_registration_response(credential=json.dumps(b["credential"]), expected_challenge=ch, expected_rp_id=RP_ID,
                                         expected_origin=ORIGINS, require_user_verification=True)
    except Exception: return err("access_denied", "registration failed", 403)
    c.execute("INSERT OR REPLACE INTO credentials VALUES(?,?,?,?,?)", (bytes_to_base64url(v.credential_id), bytes_to_base64url(v.credential_public_key), v.sign_count, now(), "passkey"))
    c.execute("DELETE FROM enroll WHERE hash=?", (r["hash"],)); c.commit()
    return {"ok": True}

# ---------- protected MCP proxy ----------
def _unauth(scope=None, status=401):
    e = 'Bearer resource_metadata="%s/.well-known/oauth-protected-resource"' % ISSUER
    if status == 403: e += ', error="insufficient_scope", scope="%s"' % scope
    return Response(status_code=status, headers={"WWW-Authenticate": e})

async def _proxy(request: Request):
    m = re.match(r"(?i)bearer (\S+)$", request.headers.get("authorization", ""))
    row = db().execute("SELECT * FROM tokens WHERE hash=? AND kind='access'", (h(m.group(1)),)).fetchone() if m else None
    if not row or row["revoked"] or row["expires"] < now(): return _unauth()
    scopes = row["scope"].split()
    if SCOPES[0] not in scopes: return _unauth(SCOPES[0], 403)
    allowed = " ".join(["read"] + [n for n, s in (("write", SCOPES[1]), ("run", SCOPES[2])) if s in scopes])
    hdr = {k: v for k, v in request.headers.items() if k.lower() in ("content-type", "accept", "mcp-session-id", "mcp-protocol-version", "last-event-id")}
    cl_row = db().execute("SELECT name FROM clients WHERE client_id=?", (row["client_id"],)).fetchone()
    # set here only; whatever a client sent under these names is never forwarded (only the names above pass)
    hdr["X-Autograph-Scope"] = allowed
    hdr["X-Autograph-Client"] = re.sub(r"[^\w .@()+-]", "", cl_row["name"] if cl_row else row["client_id"])[:80] or "client"
    hdr["X-Autograph-Token-Id"] = token_id(row["family"])
    cl = httpx.AsyncClient(timeout=httpx.Timeout(60, read=None))
    up = await cl.send(cl.build_request(request.method, HUB + "/mcp", headers=hdr, content=await request.body()), stream=True)
    need = up.headers.get("x-autograph-needs") if up.status_code == 403 else None
    if need in ("write", "run"):
        await up.aclose(); await cl.aclose(); return _unauth(SCOPES[1] if need == "write" else SCOPES[2], 403)
    keep = {k: v for k, v in up.headers.items() if k.lower() in ("content-type", "mcp-session-id", "cache-control")}
    async def close(): await up.aclose(); await cl.aclose()
    return StreamingResponse(up.aiter_raw(), status_code=up.status_code, headers=keep, background=BackgroundTask(close))

@app.api_route("/mcp", methods=["GET", "POST", "DELETE"])
async def mcp(request: Request): return await _proxy(request)

app.add_middleware(StripPrefix)
