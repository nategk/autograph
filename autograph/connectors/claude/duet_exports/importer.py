"""Claude Duet notes and exports (.md, .txt, .json or a zip of them) -> archive/duet/. Drop them in $AUTOGRAPH_INBOX/duet/."""
import os, re, json, hashlib
from autograph.core.chats import OUT, slug, iso, write_conv, import_inbox
def do_duet(files):
    rows = []
    for name, data in files.items():
        b = os.path.basename(name); stem = os.path.splitext(b)[0]
        if b.endswith(".json"):
            try: j = json.loads(data)
            except Exception: continue
            items = j if isinstance(j, list) else [j]
            for i, c in enumerate(items):
                msgs = [(str(m.get("role") or m.get("sender") or m.get("author") or "?"), iso(m.get("created_at") or m.get("timestamp") or ""), str(m.get("text") or m.get("content") or "")) for m in (c.get("messages") or c.get("chat_messages") or [])] if isinstance(c, dict) else []
                r = write_conv("duet", str(c.get("id") or c.get("uuid") or f"{stem}-{i}") if isinstance(c, dict) else f"{stem}-{i}", (c or {}).get("title") or (c or {}).get("name") or stem, iso((c or {}).get("created_at")), iso((c or {}).get("updated_at")), msgs)
                if r: rows.append(r)
        elif b.endswith((".md", ".txt")):
            r = write_conv("duet", hashlib.sha1(data).hexdigest(), stem, "", "", [("Note", "", data.decode("utf-8", "replace"))])
            if r: rows.append(r)
    return rows
if __name__ == "__main__": import_inbox("duet", do_duet)
