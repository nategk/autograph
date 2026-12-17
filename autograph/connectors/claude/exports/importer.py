"""claude.ai data export (zip or conversations.json / projects.json) -> archive/claude/. Drop exports in $AUTOGRAPH_INBOX/claude/."""
import os, re, json, hashlib
from autograph.core.chats import OUT, slug, iso, write_conv, import_inbox
SR = re.compile(r"<system-reminder>[\s\S]*?</system-reminder>")
def claude_text(m):
    parts = [b.get("text", "") for b in (m.get("content") or []) if isinstance(b, dict) and b.get("type") == "text"]
    t = "\n".join(p for p in parts if p).strip() or (m.get("text") or "")
    att = [a.get("file_name") for a in (m.get("attachments") or []) if a.get("file_name")] + [f.get("file_name") for f in (m.get("files") or []) if f.get("file_name")]
    return SR.sub("", t).strip() + (f"\n_[attachments omitted: {', '.join(att)}]_" if att else "")
def do_claude(files):
    rows = []
    for name, data in files.items():
        b = os.path.basename(name)
        if b == "conversations.json" or re.match(r"conversations.*\.json$", b):
            for c in json.loads(data):
                msgs = [("User" if m.get("sender") == "human" else "Claude", iso(m.get("created_at")), claude_text(m)) for m in c.get("chat_messages", [])]
                r = write_conv("claude", c.get("uuid", hashlib.sha1(json.dumps(c, sort_keys=True).encode()).hexdigest()), c.get("name"), iso(c.get("created_at")), iso(c.get("updated_at")), msgs)
                if r: rows.append(r)
        elif b == "projects.json":
            for p in json.loads(data):
                docs = "\n\n".join(f"### {d.get('filename', 'doc')}\n{d.get('content', '')}" for d in p.get("docs", []))
                t = f"# Claude project: {p.get('name')}\n\n**Description:** {p.get('description', '')}\n\n**Instructions:**\n{p.get('prompt_template', '')}\n\n## Knowledge docs\n{docs}"
                d = f"{OUT}/claude/projects"; os.makedirs(d, exist_ok=True)
                open(f"{d}/{slug(p.get('name'))}-{p.get('uuid', '')[:8]}.md", "w", encoding="utf-8").write(
                    f'---\nid: claude-project-{p.get("uuid", "")}\ntitle: "Claude project: {str(p.get("name")).replace(chr(34), chr(39))}"\ntype: log\ntags: [claude, archive, project]\nsummary: "Claude project instructions and knowledge docs"\nschema_version: 1\n---\n{t}\n')
    return rows
if __name__ == "__main__": import_inbox("claude", do_claude)
