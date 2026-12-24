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
Standard library only, Python 3.9 compatible."""
import json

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
