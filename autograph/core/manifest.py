"""Find and read connector manifests (connector.toml). Each connector is one package under autograph/connectors/, either
<vendor>/<product>/ or, for a single-product vendor, <vendor>/. Python 3.9 compatible (no tomllib needed)."""
import os, re

PACKAGE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONNECTORS = os.path.join(PACKAGE, "connectors")
REQUIRED = ("name", "title", "type", "runs_on", "access", "brings_in", "status")
RUNS_ON = ("pi", "mac")
ACCESS = ("read", "read-write")
STATUS = ("stable", "needs-external", "planned")


def load(path):
    """Read a connector.toml. Uses tomllib on Python 3.11+, and a small reader for the flat format on older Macs."""
    try:
        import tomllib  # novm (guarded: older Macs use the reader below)
    except ImportError:
        tomllib = None
    if tomllib:
        with open(path, "rb") as f:
            return tomllib.load(f)
    out, cur = {}, None
    for line in open(path, encoding="utf-8"):
        line = "" if line.lstrip().startswith("#") else line.split(" #", 1)[0].strip()
        if not line:
            continue
        m = re.match(r"^\[(\w+)\]$", line)
        if m:
            cur = out.setdefault(m.group(1), {})
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip()
        v = re.findall(r'"([^"]*)"', v) if v.startswith("[") else v.strip('"')
        (cur if cur is not None else out)[k] = v
    return out


class Connector:
    def __init__(self, folder, manifest):
        self.folder = folder
        self.manifest = manifest
        self.id = manifest.get("name", "")
        rel = os.path.relpath(folder, PACKAGE).replace(os.sep, ".")
        self.package = "autograph." + rel                           # e.g. autograph.connectors.apple.notes
        self.vendor = os.path.relpath(folder, CONNECTORS).split(os.sep)[0]

    def get(self, key, default=None):
        return self.manifest.get(key, default)

    def module(self, script=None):
        """Dotted module for the main script, or for a named [scripts] entry."""
        name = (self.get("scripts") or {}).get(script) if script else self.get("main")
        return f"{self.package}.{name}" if name else None

    def tools_module(self):
        t = self.get("tools")
        return f"{self.package}.{t}" if t else None


def connectors():
    """Every connector, sorted by type then id."""
    found = []
    for dirpath, dirnames, filenames in os.walk(CONNECTORS):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(("_", ".")))
        if "connector.toml" in filenames:
            found.append(Connector(dirpath, load(os.path.join(dirpath, "connector.toml"))))
    return sorted(found, key=lambda s: (s.get("type", ""), s.id))


def find(connector_id):
    return next((s for s in connectors() if s.id == connector_id), None)


def problems(s):
    """What is wrong with one manifest, as a list of sentences (empty when it is valid)."""
    out = [f"missing {k}" for k in REQUIRED if not s.get(k)]
    folder = os.path.relpath(s.folder, CONNECTORS).replace(os.sep, "-").replace("_", "-")
    if s.id and s.id != folder:
        out.append(f"name {s.id!r} should match its folder ({folder!r}): <vendor>-<product>")
    for key, allowed in (("runs_on", RUNS_ON), ("access", ACCESS), ("status", STATUS)):
        if s.get(key) and s.get(key) not in allowed:
            out.append(f"{key} must be one of {', '.join(allowed)}")
    for mod in [s.get("main"), s.get("tools")] + list((s.get("scripts") or {}).values()):
        if mod and not os.path.isfile(os.path.join(s.folder, mod.replace(".", os.sep) + ".py")):
            out.append(f"module {mod!r} not found in {os.path.relpath(s.folder, PACKAGE)}")
    return out
