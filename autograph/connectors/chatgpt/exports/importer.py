"""ChatGPT data export (zip or conversations*.json) -> archive/chatgpt/. Drop exports in $AUTOGRAPH_INBOX/chatgpt/."""
import os, re, json, hashlib
from autograph.core.chats import OUT, slug, iso, write_conv, import_inbox
def gpt_text(content):
    if not isinstance(content, dict): return ""
    ct = content.get("content_type"); parts = content.get("parts") or []
    if ct in ("text", "multimodal_text"):
        out = []
        for p in parts:
            if isinstance(p, str): out.append(p)
            elif isinstance(p, dict) and p.get("content_type", "").startswith("image"): out.append("_[image omitted]_")
        return "\n".join(out).strip()
    if ct == "code": return "_[code interpreter input omitted]_"
    return ""
def do_chatgpt(files):
    rows = []
    for name, data in files.items():
        if not re.match(r"conversations.*\.json$", os.path.basename(name)): continue
        for c in json.loads(data):
            mp = c.get("mapping") or {}; node = c.get("current_node"); chain = []
            while node and node in mp: chain.append(mp[node]); node = mp[node].get("parent")
            msgs = []
            for n in reversed(chain):
                m = n.get("message")
                if not m or (m.get("metadata") or {}).get("is_visually_hidden_from_conversation"): continue
                role = (m.get("author") or {}).get("role")
                if role not in ("user", "assistant"): continue
                msgs.append(("User" if role == "user" else "ChatGPT", iso(m.get("create_time")), gpt_text(m.get("content"))))
            cid = c.get("conversation_id") or c.get("id") or hashlib.sha1(str(c.get("title")).encode()).hexdigest()
            r = write_conv("chatgpt", cid, c.get("title"), iso(c.get("create_time")), iso(c.get("update_time")), msgs)
            if r: rows.append(r)
    return rows
if __name__ == "__main__": import_inbox("chatgpt", do_chatgpt)
