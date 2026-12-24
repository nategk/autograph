"""Reading what each agent wrote: a progress line while it runs, and its final answer.

Claude Code (`claude -p --output-format stream-json --verbose`): one JSON event per line; the answer is the last
"result" event. Codex (`codex exec --json -o out/final.md`): one JSON event per line; the answer is out/final.md.
The launcher builds the command lines (deploy/linux/agents/autograph-agent-launch); this side only reads."""
import json, os

PROGRESS_MAX = 200


def events(path, tail_bytes=2 * 1024 * 1024):
    """The JSON events at the end of an events.jsonl (non-JSON lines are skipped)."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - tail_bytes))
            raw = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    out = []
    for line in raw.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            out.append(e)
    return out


def _short(text):
    text = " ".join(str(text).split())
    return text if len(text) <= PROGRESS_MAX else text[:PROGRESS_MAX - 1] + "…"


def claude_progress(evs):
    for e in reversed(evs):
        if e.get("type") == "assistant":
            for part in reversed((e.get("message") or {}).get("content") or []):
                if part.get("type") == "text" and part.get("text", "").strip():
                    return _short(part["text"])
                if part.get("type") == "tool_use":
                    return _short(f"using {part.get('name', 'a tool')}")
        if e.get("type") == "result":
            return "finished"
    return ""


def claude_answer(evs, _folder):
    for e in reversed(evs):
        if e.get("type") == "result":
            return {"answer": e.get("result") or "", "agent_error": bool(e.get("is_error")), "turns": e.get("num_turns"),
                    "duration_s": round((e.get("duration_ms") or 0) / 1000, 1) or None}
    return {"answer": "", "agent_error": True, "turns": None, "duration_s": None}


def codex_progress(evs):
    for e in reversed(evs):
        item = e.get("item") or {}
        if item.get("type") in ("agent_message", "reasoning") and item.get("text"):
            return _short(item["text"])
        if item.get("type") == "command_execution":
            return _short(f"running {item.get('command', 'a command')}")
        if e.get("type") == "turn.completed":
            return "finished"
    return ""


def codex_answer(evs, folder):
    path = os.path.join(folder, "out", "final.md")
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        text = ""
    if not text:
        for e in reversed(evs):
            item = e.get("item") or {}
            if item.get("type") == "agent_message" and item.get("text"):
                text = item["text"]; break
    failed = any(e.get("type") in ("turn.failed", "error") for e in evs)
    return {"answer": text, "agent_error": failed or not text, "turns": sum(1 for e in evs if e.get("type") == "turn.completed") or None,
            "duration_s": None}


ADAPTERS = {"claude": (claude_progress, claude_answer), "codex": (codex_progress, codex_answer)}


def progress(agent, folder):
    return ADAPTERS[agent][0](events(os.path.join(folder, "events.jsonl")))


def answer(agent, folder):
    return ADAPTERS[agent][1](events(os.path.join(folder, "events.jsonl")), folder)
