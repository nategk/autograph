import re
def keep_permalink(dest, text):
    """Basic Memory writes `permalink:` into note frontmatter; preserve it when a script regenerates the file."""
    try: cur = open(dest, encoding="utf-8").read()
    except OSError: return text
    m = re.match(r"^---\n([\s\S]*?)\n---", cur); p = re.search(r"(?m)^permalink:.*$", m.group(1)) if m else None
    if not p or re.search(r"(?m)^permalink:", text.split("\n---", 1)[0]): return text
    return text.replace("\n---\n", "\n" + p.group(0) + "\n---\n", 1)
