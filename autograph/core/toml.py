"""Read TOML files on any Python Autograph supports. Python 3.11+ uses the standard library's tomllib. Older Pythons,
such as macOS's system Python 3.9, use a small reader for the subset Autograph's own files use: [table] and [a.b]
headers, and key = value lines whose value is a string, integer, float, true/false or a one-line list of those."""
import re

try:
    import tomllib as _tomllib  # novm (guarded: older Pythons use the reader below)
except ImportError:
    _tomllib = None

_KEY = r'(?:[A-Za-z0-9_-]+|"[^"]*")'


def _value(v):
    v = v.strip()
    if v.startswith("["):
        if not v.endswith("]"):
            raise ValueError("lists must fit on one line")
        inner = v[1:-1].strip()
        return [_value(x) for x in re.findall(r'"[^"]*"|\'[^\']*\'|[^,\s][^,]*', inner)] if inner else []
    if v[:1] in "\"'":
        q = v[0]
        if not v.endswith(q) or len(v) < 2:
            raise ValueError(f"unterminated string: {v}")
        s = v[1:-1]
        return s if q == "'" else re.sub(r'\\(["\\nt])', lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), s)
    if v in ("true", "false"):
        return v == "true"
    try:
        return int(v.replace("_", ""))
    except ValueError:
        return float(v)


def _strip_comment(line):
    out, q, esc = [], None, False
    for ch in line:
        if q:
            if esc:
                esc = False
            elif ch == "\\" and q == '"':
                esc = True
            elif ch == q:
                q = None
        elif ch in "\"'":
            q = ch
        elif ch == "#":
            break
        out.append(ch)
    return "".join(out).strip()


def loads(text):
    if _tomllib:
        return _tomllib.loads(text)
    out = {}
    cur = out
    for n, raw in enumerate(text.splitlines(), 1):
        line = _strip_comment(raw)
        if not line:
            continue
        m = re.match(r"^\[\s*(" + _KEY + r"(?:\s*\.\s*" + _KEY + r")*)\s*\]$", line)
        if m:
            cur = out
            for part in re.findall(_KEY, m.group(1)):
                cur = cur.setdefault(part.strip('"'), {})
            continue
        m = re.match(r"^(" + _KEY + r")\s*=\s*(.+)$", line)
        if not m:
            raise ValueError(f"line {n}: cannot read {raw.strip()!r}")
        cur[m.group(1).strip('"')] = _value(m.group(2))
    return out


def load(path):
    with open(path, "rb") as f:
        return loads(f.read().decode("utf-8"))
