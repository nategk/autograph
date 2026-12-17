"""The gateway and the hub, in process, with a fake notes service. Needs the server extra (fastapi, httpx, webauthn)."""
import asyncio, importlib, json, sys
import pytest

pytest.importorskip("fastapi"); pytest.importorskip("httpx"); pytest.importorskip("webauthn")
import httpx
from autograph.core import mcp

REAL = httpx.AsyncClient     # the services' clients are patched below; tests always use the real one

NOTES_TOOLS = [{"name": "bm_read"}, {"name": "bm_write"}]


def notes_app():
    """Stands in for Basic Memory: answers tools/list (JSON or SSE) and echoes every other call."""
    from fastapi import FastAPI, Request
    from fastapi.responses import Response
    a = FastAPI()

    @a.post("/mcp")
    async def m(request: Request):
        j = await request.json()
        if j.get("method") == "tools/list":
            body = json.dumps({"jsonrpc": "2.0", "id": j["id"], "result": {"tools": list(NOTES_TOOLS)}})
            if "event-stream" in request.headers.get("accept", ""):
                return Response("event: message\ndata: " + body + "\n\n", media_type="text/event-stream")
            return Response(body, media_type="application/json")
        return Response(json.dumps({"jsonrpc": "2.0", "id": j["id"], "result": {"echo": j["params"]["name"]}}), media_type="application/json")
    return a


def client_for(asgi):
    return lambda **kw: REAL(transport=httpx.ASGITransport(app=asgi), base_url="http://loopback", **{k: v for k, v in kw.items() if k == "timeout"})


@pytest.fixture
def hub(monkeypatch):
    mod = importlib.import_module("autograph.services.hub.app")
    peek = mcp.tool("demo_peek", "Peek", "Reads.", {"q": {"type": "string"}})
    poke = mcp.tool("demo_poke", "Poke", "Writes.", {}, read_only=False)
    monkeypatch.setattr(mod, "TOOLS", {"demo_peek": (peek, lambda a: {"got": a.get("q")}, "demo"), "demo_poke": (poke, lambda a: "done", "demo")})
    monkeypatch.setattr(mod.httpx, "AsyncClient", client_for(notes_app()))
    monkeypatch.setattr(mod, "NOTES", "http://loopback")
    return mod


@pytest.fixture
def gateway(monkeypatch, tmp_path, hub):
    monkeypatch.setenv("AUTOGRAPH_AUTH_DB", str(tmp_path / "auth.db"))
    monkeypatch.setenv("AUTOGRAPH_ISSUER", "https://example.test/autograph")
    monkeypatch.setenv("AUTOGRAPH_RP_ID", "example.test")
    monkeypatch.setenv("AUTOGRAPH_ORIGINS", "https://example.test")
    for m in [m for m in sys.modules if m.startswith("autograph.services.gateway")]:
        del sys.modules[m]
    gw = importlib.import_module("autograph.services.gateway.app")
    monkeypatch.setattr(gw.httpx, "AsyncClient", client_for(hub.app))
    with gw.db() as c:
        for tok, scope in (("r", "autograph:read"), ("rw", "autograph:read autograph:write")):
            c.execute("INSERT INTO tokens(hash,kind,client_id,scope,expires,revoked,family,created) VALUES(?,?,?,?,?,?,?,?)",
                      (gw.h(tok), "access", "client", scope, gw.now() + 300, 0, "f", gw.now()))
    return gw


def call(asgi, path, payload, headers=None):
    async def go():
        async with REAL(transport=httpx.ASGITransport(app=asgi), base_url="https://example.test") as c:
            r = await c.post(path, json=payload, headers=headers or {})
            await r.aread()
            return r
    return asyncio.run(go())


def tools_call(name, args=None):
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args or {}}}


def test_hub_needs_the_scope_header(hub):
    assert call(hub.app, "/mcp", tools_call("demo_peek")).status_code == 403


def test_hub_serves_connector_tools_and_checks_arguments(hub):
    r = call(hub.app, "/mcp", tools_call("demo_peek", {"q": "x"}), {"X-Autograph-Scope": "read"})
    assert json.loads(r.json()["result"]["content"][0]["text"]) == {"got": "x"}
    r = call(hub.app, "/mcp", tools_call("demo_peek", {"nope": 1}), {"X-Autograph-Scope": "read"})
    assert r.json()["result"]["isError"]


@pytest.mark.parametrize("name", ["demo_poke", "bm_write", "anything_unknown"])
def test_hub_asks_for_write(hub, name):
    r = call(hub.app, "/mcp", tools_call(name), {"X-Autograph-Scope": "read"})
    assert r.status_code == 403 and r.headers["x-autograph-needs"] == "write"
    assert call(hub.app, "/mcp", tools_call(name), {"X-Autograph-Scope": "read write"}).status_code == 200


def test_hub_passes_note_reads_through(hub):
    assert call(hub.app, "/mcp", tools_call("bm_read"), {"X-Autograph-Scope": "read"}).json()["result"] == {"echo": "bm_read"}


@pytest.mark.parametrize("accept", ["application/json", "text/event-stream"])
def test_hub_merges_tools_list(hub, accept):
    r = call(hub.app, "/mcp", {"jsonrpc": "2.0", "id": 7, "method": "tools/list"}, {"X-Autograph-Scope": "read", "Accept": accept})
    text = r.text.split("data: ", 1)[-1] if "event-stream" in accept else r.text
    names = [t["name"] for t in json.loads(text)["result"]["tools"]]
    assert sorted(names) == ["bm_read", "bm_write", "demo_peek", "demo_poke"]


def test_hub_answers_server_discover(hub):
    r = call(hub.app, "/mcp", {"jsonrpc": "2.0", "id": 2, "method": "server/discover"}, {"X-Autograph-Scope": "read"})
    assert r.json()["error"]["code"] == -32601


def test_gateway_needs_a_token(gateway):
    r = call(gateway.app, "/autograph/mcp", tools_call("demo_peek"))
    assert r.status_code == 401 and "resource_metadata" in r.headers["www-authenticate"]


def test_gateway_forwards_read_and_steps_up_for_write(gateway):
    ok = call(gateway.app, "/autograph/mcp", tools_call("demo_peek", {"q": "y"}), {"Authorization": "Bearer r"})
    assert ok.status_code == 200 and "y" in ok.text
    up = call(gateway.app, "/autograph/mcp", tools_call("demo_poke"), {"Authorization": "Bearer r"})
    assert up.status_code == 403 and 'insufficient_scope' in up.headers["www-authenticate"] and "autograph:write" in up.headers["www-authenticate"]
    assert call(gateway.app, "/autograph/mcp", tools_call("demo_poke"), {"Authorization": "Bearer rw"}).status_code == 200


def test_gateway_drops_a_forged_scope_header(gateway):
    r = call(gateway.app, "/autograph/mcp", tools_call("demo_poke"), {"Authorization": "Bearer r", "X-Autograph-Scope": "read write"})
    assert r.status_code == 403
