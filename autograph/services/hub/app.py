"""Autograph hub: the one MCP endpoint behind the gateway. It listens on loopback only and does three things:

  1. Serves the tools that connectors declare (`tools = "tools"` in a connector.toml; contract in autograph/core/mcp.py).
  2. Passes every other MCP call to Basic Memory (the notes service), and adds the connector tools to its tools/list.
  3. Authorizes each tool call. The gateway has already checked the token and tells the hub what it allows in the
     X-Autograph-Scope header ("read", "read write", plus "run" when granted). Read-only tools need read; anything else
     needs write; tools that declare it need run (and are left out of tools/list for apps without it). When a permission
     is missing the hub answers 403 with X-Autograph-Needs: <it>, and the gateway turns that into an OAuth step-up.
     The gateway also sends X-Autograph-Client (the app's registered name) and X-Autograph-Token-Id (a stable id for
     the app's grant); tools that ask for context get them (autograph/core/mcp.py).
  4. Applies connector guards (`guard = "guard"` in a connector.toml): for callers a guard claims (job tokens), every
     tool call goes through the guard's before() and after(), whichever service serves the tool. It fails closed.

The hub knows nothing about sign-in, tokens or OAuth; the gateway knows nothing about tools. Settings:
  AUTOGRAPH_NOTES_URL        Basic Memory's MCP base URL (loopback)          default http://127.0.0.1:8765
  AUTOGRAPH_NOTES_READ_TOOLS extra Basic Memory tool names that only read     comma separated
Run: autograph hub serve   (uvicorn on 127.0.0.1:9101 by default; AUTOGRAPH_HUB_HOST / AUTOGRAPH_HUB_PORT)"""
import asyncio, importlib, json, logging, os, re, sys, time
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask
from autograph.core import manifest, mcp

NOTES = os.environ.get("AUTOGRAPH_NOTES_URL", "http://127.0.0.1:8765").rstrip("/")
NOTES_READ = {"bm_context", "bm_find", "bm_list", "bm_man", "bm_schema_validate", "bm_schema_infer", "bm_schema_diff",
              "bm_project_list", "bm_recent", "bm_search", "bm_read"} | {
              t.strip() for t in os.environ.get("AUTOGRAPH_NOTES_READ_TOOLS", "").split(",") if t.strip()}
PASS_REQ = ("content-type", "accept", "mcp-session-id", "mcp-protocol-version", "last-event-id")
PASS_RESP = ("content-type", "mcp-session-id", "cache-control")

logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
log = logging.getLogger("autograph-hub")


def load_providers(connectors=None):
    """name -> (definition, handler, connector id) for every connector tool. A provider that fails to load is skipped
    and logged, so one missing index never takes the notes tools down with it."""
    tools = {}
    for s in (manifest.connectors() if connectors is None else connectors):
        mod = s.tools_module()
        if not mod:
            continue
        try:
            m = importlib.import_module(mod)
            for d in m.TOOLS:
                if d["name"] in tools or d["name"] in NOTES_READ:
                    raise ValueError(f"tool name {d['name']!r} is already taken")
                tools[d["name"]] = (d, m.HANDLERS[d["name"]], s.id)
        except Exception as e:
            log.warning("hub: skipped tools from %s (%s: %s)", s.id, type(e).__name__, str(e)[:200])
    return tools


TOOLS = load_providers()


def load_guards(connectors=None):
    """Guard modules from connector manifests. Unlike tools, a guard that fails to load stops the hub: rules that
    silently vanish would let a job do what they forbid."""
    out = []
    for s in (manifest.connectors() if connectors is None else connectors):
        mod = s.guard_module()
        if mod:
            out.append(importlib.import_module(mod))
    return out


GUARDS = load_guards()


def guard_for(ctx):
    for g in GUARDS:
        if g.claims(ctx):
            return g
    return None


def read_only(name):
    if name in TOOLS:
        return mcp.is_read_only(TOOLS[name][0])
    return name in NOTES_READ


def permission(name):
    """read, write or run: what a call to this tool needs. Unknown tools (passed to the notes service) need write."""
    if name in TOOLS:
        return mcp.permission(TOOLS[name][0])
    return "read" if name in NOTES_READ else "write"


def missing(messages, allowed):
    """The first permission these messages need that the token does not have, or None."""
    for m in messages:
        if isinstance(m, dict) and m.get("method") == "tools/call":
            need = permission((m.get("params") or {}).get("name"))
            if need not in allowed:
                return need
    return None


def needs_write(messages):
    return missing(messages, {"read", "run"}) == "write"


def _add_tools(obj, allowed=("read", "write", "run")):
    if isinstance(obj, list):
        return any([_add_tools(x, allowed) for x in obj])
    tools = (obj.get("result") or {}).get("tools") if isinstance(obj, dict) else None
    if not isinstance(tools, list):
        return False
    have = {t.get("name") for t in tools}
    new = [d for d, _h, _s in TOOLS.values() if d["name"] not in have and (mcp.permission(d) != "run" or "run" in allowed)]
    tools.extend(new)
    return bool(new)


def merge_tools_list(body, ctype, allowed=("read", "write", "run")):
    """The notes service's tools/list answer with the connector tools added (JSON or SSE), or None to pass it through as is."""
    try:
        if "text/event-stream" in (ctype or ""):
            out, changed = [], False
            for ev in re.split(r"\r?\n\r?\n", body.decode("utf-8")):
                lines = []
                for ln in ev.split("\n"):
                    if ln.startswith("data:"):
                        try:
                            obj = json.loads(ln[5:].strip())
                        except Exception:
                            lines.append(ln); continue
                        if _add_tools(obj, allowed):
                            ln = "data: " + json.dumps(obj, ensure_ascii=False); changed = True
                    lines.append(ln)
                out.append("\n".join(lines))
            return "\n\n".join(out).encode("utf-8") if changed else None
        obj = json.loads(body)
        return json.dumps(obj, ensure_ascii=False).encode("utf-8") if _add_tools(obj, allowed) else None
    except Exception:
        return None


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.api_route("/mcp", methods=["GET", "POST", "DELETE"])
async def mcp_endpoint(request: Request):
    t0 = time.time(); body = await request.body(); label = request.method
    allowed = set((request.headers.get("x-autograph-scope") or "").split())
    if "read" not in allowed:
        return Response(status_code=403)               # only the gateway may call the hub, and it always sends the scope
    msgs = []
    if request.method == "POST" and body:
        try:
            j = json.loads(body); msgs = j if isinstance(j, list) else [j]
        except Exception:
            return Response(status_code=400)
    single = msgs[0] if len(msgs) == 1 and isinstance(msgs[0], dict) else None
    if single:
        label += " " + str(single.get("method", "?")) + (" " + str((single.get("params") or {}).get("name", "")) if single.get("method") == "tools/call" else "")
    resp = await _answer(request, body, msgs, single, allowed)
    log.info("mcp %s -> %s %s %dms", label, resp.status_code, resp.headers.get("content-type", "-"), int((time.time() - t0) * 1000))
    return resp


def context(request, allowed):
    return {"client": (request.headers.get("x-autograph-client") or "")[:80],
            "token_id": (request.headers.get("x-autograph-token-id") or "")[:64], "scope": sorted(allowed)}


async def _answer(request, body, msgs, single, allowed):
    need = missing(msgs, allowed)
    if need:
        return Response(status_code=403, headers={"X-Autograph-Needs": need})
    ctx = context(request, allowed)
    guard = guard_for(ctx) if GUARDS else None
    if guard and any(isinstance(m, dict) and m.get("method") == "tools/call" for m in msgs):
        if not single:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "send tool calls one at a time"}})
        return await _guarded(request, body, single, guard, ctx)
    if single and single.get("method") == "server/discover":
        # newer clients probe this first; Basic Memory answers HTTP 400, which they treat as fatal. "Method not found" lets them fall back to initialize.
        return JSONResponse({"jsonrpc": "2.0", "id": single.get("id"), "error": {"code": -32601, "message": "Method not found"}})
    if single and single.get("method") == "tools/call" and (single.get("params") or {}).get("name") in TOOLS:
        p = single["params"]; d, handler, _src = TOOLS[p["name"]]
        res = await asyncio.to_thread(mcp.call, d, handler, p.get("arguments"), context(request, allowed))
        return JSONResponse({"jsonrpc": "2.0", "id": single.get("id"), "result": res})
    hdr = {k: v for k, v in request.headers.items() if k.lower() in PASS_REQ}
    cl = httpx.AsyncClient(timeout=httpx.Timeout(60, read=None))
    if single and single.get("method") == "tools/list" and TOOLS:
        try:
            r = await cl.send(cl.build_request(request.method, NOTES + "/mcp", headers=hdr, content=body))
            merged = merge_tools_list(r.content, r.headers.get("content-type", ""), allowed) if r.status_code == 200 else None
            return Response(content=merged or r.content, status_code=r.status_code, headers={k: v for k, v in r.headers.items() if k.lower() in PASS_RESP})
        finally:
            await cl.aclose()
    up = await cl.send(cl.build_request(request.method, NOTES + "/mcp", headers=hdr, content=body), stream=True)
    async def close():
        await up.aclose(); await cl.aclose()
    return StreamingResponse(up.aiter_raw(), status_code=up.status_code, headers={k: v for k, v in up.headers.items() if k.lower() in PASS_RESP},
                             background=BackgroundTask(close))


async def _guarded(request, body, single, guard, ctx):
    """One tool call from a caller a guard claims: ask before(), run it (buffered, so the outcome is known), tell after()."""
    p = single.get("params") or {}
    name, args, need = p.get("name"), p.get("arguments") or {}, permission(p.get("name"))
    def reply(result):
        return JSONResponse({"jsonrpc": "2.0", "id": single.get("id"), "result": result})
    try:
        verdict = await asyncio.to_thread(guard.before, name, args, ctx, need)
    except Exception as e:
        log.warning("hub: guard refused %s (%s: %s)", name, type(e).__name__, str(e)[:200])
        return reply(mcp.text_result("refused: this call could not be checked", error=True))
    if verdict is not None:
        return reply(verdict)
    if name in TOOLS:
        d, handler, _src = TOOLS[name]
        res = await asyncio.to_thread(mcp.call, d, handler, args, ctx)
        ok = not res.get("isError")
        resp = reply(res)
    else:
        hdr = {k: v for k, v in request.headers.items() if k.lower() in PASS_REQ}
        async with httpx.AsyncClient(timeout=httpx.Timeout(60, read=300)) as cl:
            r = await cl.send(cl.build_request(request.method, NOTES + "/mcp", headers=hdr, content=body))
        ok = r.status_code == 200 and mcp.succeeded(r.content, r.headers.get("content-type", ""))
        resp = Response(content=r.content, status_code=r.status_code, headers={k: v for k, v in r.headers.items() if k.lower() in PASS_RESP})
    try:
        await asyncio.to_thread(guard.after, name, args, ctx, need, ok)
    except Exception as e:
        log.warning("hub: guard after %s failed (%s: %s)", name, type(e).__name__, str(e)[:200])
    return resp


@app.get("/health")
def health():
    return {"ok": True, "tools": sorted(TOOLS), "notes": NOTES}
