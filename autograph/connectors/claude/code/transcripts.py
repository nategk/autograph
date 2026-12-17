#!/usr/bin/env python3
"""Claude Code transcripts (~/.claude/projects/*/*.jsonl) -> archive/claude-code/<project>/<date>-<sid8>.md
Text only (user + assistant text, tool names), tool output dropped. No LLM. Idempotent."""
from autograph.core import settings
import json, os, re, sys, time, glob, datetime
SRC = os.path.expanduser("~/.claude/projects"); ROOT = settings.ROOT
OUT = f"{ROOT}/archive/claude-code"; MIN_AGE = 1800
SR = re.compile(r"<system-reminder>[\s\S]*?</system-reminder>|<task-notification>[\s\S]*?</task-notification>|<local-command-[a-z-]+>[\s\S]*?</local-command-[a-z-]+>")
HOME_KEY = os.path.expanduser("~").replace("/", "-")   # Claude Code names project folders after their path, e.g. -home-you-projects
def proj(d): return "home" if d == HOME_KEY else d[len(HOME_KEY) + 1:] if d.startswith(HOME_KEY + "-") else d.strip("-")
def text_of(content, role):
    if isinstance(content, str): return SR.sub("", content).strip()
    parts = []
    for b in content or []:
        t = b.get("type")
        if t == "text": parts.append(SR.sub("", b.get("text", "")).strip())
        elif t == "tool_use" and role == "assistant":
            i = b.get("input") or {}; hint = i.get("description") or i.get("file_path") or i.get("pattern") or i.get("query") or i.get("url") or ""
            parts.append(f"_[tool: {b.get('name')}{' — ' + str(hint)[:100] if hint else ''}]_")
    return "\n".join(p for p in parts if p).strip()
def convert(path):
    sid = os.path.basename(path)[:-6]; msgs = []; first = last = None
    for line in open(path, encoding="utf-8", errors="replace"):
        try: d = json.loads(line)
        except Exception: continue
        if d.get("type") not in ("user", "assistant") or d.get("isSidechain") or d.get("isMeta"): continue
        m = d.get("message") or {}; txt = text_of(m.get("content"), d["type"])
        if not txt: continue
        ts = d.get("timestamp", ""); first = first or ts; last = ts or last
        msgs.append(("User" if d["type"] == "user" else "Claude", ts, txt))
    return sid, msgs, first, last
os.makedirs(OUT, exist_ok=True); report = []; n = 0
for d in sorted(os.listdir(SRC)):
    for path in sorted(glob.glob(f"{SRC}/{d}/*.jsonl")):
        if time.time() - os.path.getmtime(path) < MIN_AGE: continue
        sid, msgs, first, last = convert(path)
        if not msgs: continue
        date = (first or "")[:10] or "unknown"; dest = f"{OUT}/{proj(d)}/{date}-{sid[:8]}.md"
        if os.path.exists(dest) and os.path.getmtime(dest) >= os.path.getmtime(path): continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        title = re.sub(r"\s+", " ", next((t for r, _, t in msgs if r == "User"), "session"))[:80]
        body = "\n\n".join(f"**{r}** ({ts[11:16]}):\n{t}" for r, ts, t in msgs)
        counts = {}
        title = title.replace('"', "'")
        fm = f'---\nid: cc-{sid}\ntitle: "Claude Code session {date}: {title}"\ntype: log\ntags: [claude-code, archive]\nsummary: "Raw Claude Code session ({len(msgs)} messages) started {date}; first prompt: {title[:60]}"\nsource: ~/.claude/projects/{d}/{sid}.jsonl\nstarted: {first}\nended: {last}\nschema_version: 1\n---\n# {title}\n\n'
        open(dest, "w", encoding="utf-8").write(fm + body + "\n"); n += 1
        if counts: report.append((os.path.relpath(dest, ROOT), counts))
if report:
    old = open(f"{OUT}/_redactions.md").read() if os.path.exists(f"{OUT}/_redactions.md") else ""
    rows = "\n".join(f"- `{p}`: " + ", ".join(f"{k} x{v}" for k, v in c.items()) for p, c in report)
    open(f"{OUT}/_redactions.md", "w").write("---\ntitle: Claude Code redactions\ntype: log\nsummary: Where secrets were redacted from imported transcripts (counts only, no values). Rotate anything real.\n---\n" + (old.split("---\n", 2)[2] if old.startswith("---") else "") + rows + "\n")
print(f"converted {n} sessions, {len(report)} with redactions")
