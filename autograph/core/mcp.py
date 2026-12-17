"""The tool-provider contract shared by connectors and the hub (Model Context Protocol tools).

A connector that serves tools to AI apps names a module in its connector.toml (`tools = "tools"`). That module has:
  TOOLS     a list of MCP tool definitions: name, title, description, inputSchema, annotations
  HANDLERS  a dict: tool name -> function(arguments: dict) -> any JSON value
annotations.readOnlyHint decides the permission a call needs: true needs read, anything else needs write. The hub
enforces it, so a connector never sees tokens or scopes. Arguments are checked against the schema's properties first.
Standard library only, Python 3.9 compatible."""
import json


def schema(properties, required=()):
    o = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        o["required"] = list(required)     # an empty "required" list is rejected by some strict clients, so it is omitted
    return o


def annotations(title, read_only=True, destructive=False, idempotent=None):
    return {"title": title, "readOnlyHint": read_only, "destructiveHint": destructive,
            "idempotentHint": read_only if idempotent is None else idempotent, "openWorldHint": False}


def tool(name, title, description, properties, required=(), read_only=True, destructive=False):
    return {"name": name, "title": title, "description": description, "inputSchema": schema(properties, required),
            "annotations": annotations(title, read_only, destructive)}


def is_read_only(definition):
    return (definition.get("annotations") or {}).get("readOnlyHint") is True


def text_result(value, error=False):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}], "isError": error}


def call(definition, handler, arguments):
    """Run one tool call and return an MCP tools/call result. Errors come back as isError results, never exceptions."""
    try:
        args = dict(arguments or {})
        allowed = (definition.get("inputSchema") or {}).get("properties") or {}
        bad = [k for k in args if k not in allowed]
        if bad:
            raise ValueError(f"unknown argument(s): {bad}")
        return text_result(handler(args))
    except Exception as e:
        return text_result(f"{type(e).__name__}: {str(e)[:300]}", error=True)
