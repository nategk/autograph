"""The tool-provider contract shared by connectors and the hub (Model Context Protocol tools).

A connector that serves tools to AI apps names a module in its connector.toml (`tools = "tools"`). That module has:
  TOOLS     a list of MCP tool definitions: name, title, description, inputSchema, annotations
  HANDLERS  a dict: tool name -> function(arguments: dict) -> any JSON value
annotations.readOnlyHint decides the permission a call needs: true needs read, anything else needs write. A tool can
instead declare that it needs the run permission (`tool(..., needs="run")`, kept in the definition's _meta): only apps
granted autograph:run see it or may call it. The hub enforces all of this, so a connector never sees tokens or scopes.

A tool that sets `context=True` is called as handler(arguments, context), where context says who is calling:
  {"client": the app's registered name, "token_id": a stable id for the app's grant, "scope": ["read", "write", ...]}
The gateway sets those headers and drops any a client sent. Arguments are checked against the schema's properties first.

A connector can also name a guard module (`guard = "guard"`): rules the hub applies to some callers' tool calls,
whichever service the tool belongs to. It has:
  claims(context) -> bool                          True when this guard governs this caller
  before(name, arguments, context, need) -> None | result    None lets the call through; a tools/call result answers instead
  after(name, arguments, context, need, ok)       told whether a call it let through succeeded
`need` is the permission the call needs (read, write or run). For a claimed caller the hub fails closed: a guard that
raises, or a batch of tool calls, gets an error. call_service() lets a connector replay a call on an MCP service.
Standard library only, Python 3.9 compatible."""
import json, urllib.request

NEEDS = "autograph/needs"          # _meta key: the permission a tool needs beyond read/write ("run")
CONTEXT = "autograph/context"      # _meta key: the handler takes (arguments, context)


def schema(properties, required=()):
    o = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        o["required"] = list(required)     # an empty "required" list is rejected by some strict clients, so it is omitted
    return o


def annotations(title, read_only=True, destructive=False, idempotent=None):
    return {"title": title, "readOnlyHint": read_only, "destructiveHint": destructive,
            "idempotentHint": read_only if idempotent is None else idempotent, "openWorldHint": False}


def tool(name, title, description, properties, required=(), read_only=True, destructive=False, needs=None, context=False):
    d = {"name": name, "title": title, "description": description, "inputSchema": schema(properties, required),
         "annotations": annotations(title, read_only, destructive)}
    if needs not in (None, "run"):
        raise ValueError(f"needs must be None or 'run', not {needs!r}")
    meta = {k: v for k, v in ((NEEDS, needs), (CONTEXT, True if context else None)) if v}
    if meta:
        d["_meta"] = meta
    return d


def is_read_only(definition):
    return (definition.get("annotations") or {}).get("readOnlyHint") is True


def permission(definition):
    """The one permission a call to this tool needs: "run" when declared, else "read" or "write"."""
    if (definition.get("_meta") or {}).get(NEEDS) == "run":
        return "run"
    return "read" if is_read_only(definition) else "write"


def text_result(value, error=False):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}], "isError": error}


def call(definition, handler, arguments, context=None):
    """Run one tool call and return an MCP tools/call result. Errors come back as isError results, never exceptions."""
    try:
        args = dict(arguments or {})
        allowed = (definition.get("inputSchema") or {}).get("properties") or {}
        bad = [k for k in args if k not in allowed]
        if bad:
            raise ValueError(f"unknown argument(s): {bad}")
        if (definition.get("_meta") or {}).get(CONTEXT):
            return text_result(handler(args, dict(context or {})))
        return text_result(handler(args))
    except Exception as e:
        return text_result(f"{type(e).__name__}: {str(e)[:300]}", error=True)


def result_of(body, ctype=""):
    """The JSON-RPC result (or error) object in an MCP response body, JSON or SSE; None when there is none."""
    try:
        text = body.decode("utf-8") if isinstance(body, bytes) else body
        if "text/event-stream" in (ctype or "") or text.lstrip().startswith(("event:", "data:")):
            objs = [json.loads(ln[5:].strip()) for ln in text.splitlines() if ln.startswith("data:") and ln[5:].strip()]
        else:
            objs = [json.loads(text)]
        for o in reversed(objs):
            if isinstance(o, dict) and ("result" in o or "error" in o):
                return o
    except (ValueError, UnicodeDecodeError):
        pass
    return None


def succeeded(body, ctype=""):
    o = result_of(body, ctype)
    return bool(o) and "result" in o and not (o.get("result") or {}).get("isError")


def call_service(url, name, arguments, timeout=60):
    """One tools/call on a streamable-HTTP MCP service (initialize, then the call). Returns the tools/call result."""
    hdr = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}

    def post(payload, extra=None):
        req = urllib.request.Request(url, json.dumps(payload).encode("utf-8"), dict(hdr, **(extra or {})), method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.headers, r.read()

    h, body = post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "autograph", "version": "1"}}})
    sid = {"mcp-session-id": h["mcp-session-id"]} if h.get("mcp-session-id") else {}
    post({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
    h, body = post({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": name, "arguments": arguments}}, sid)
    o = result_of(body, h.get("content-type", ""))
    if not o:
        raise RuntimeError(f"no answer from {url} for {name}")
    if "error" in o:
        raise RuntimeError(f"{name}: {o['error'].get('message', o['error'])}")
    return o["result"]
