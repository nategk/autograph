"""The layer rules, enforced. Imports only point down:

    cli -> services | scheduler | sync -> transport -> core
    cli -> connectors -> core

  core        imports nothing else from autograph
  transport   imports core only: the one place that knows transfer methods (rclone, rsync, ssh) and other machines
  connectors  import core, their own package and their vendor's shared code (connectors/<vendor>/*.py), never another
              vendor and never transport: a connector reads and writes local folders, and the setup moves them
  services    import core only; the hub reaches connectors through their manifests, the gateway knows nothing of tools
  scheduler   imports core and transport;  sync imports core and transport
"""
import ast, os, re
from conftest import REPO
from autograph.core import manifest

PKG = os.path.join(REPO, "autograph")


def modules():
    for root, dirs, files in os.walk(PKG):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in files:
            if f.endswith(".py"):
                path = os.path.join(root, f)
                rel = os.path.relpath(path, REPO)[:-3].replace(os.sep, ".")
                yield (rel[:-9] if rel.endswith(".__init__") else rel), path, f == "__init__.py"


def imports(name, path, is_pkg):
    tree = ast.parse(open(path, encoding="utf-8").read())
    package = name if is_pkg else name.rsplit(".", 1)[0]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield a.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")[: len(package.split(".")) - node.level + 1]
                mod = ".".join(base + ([node.module] if node.module else []))
            else:
                mod = node.module or ""
            yield mod
            for a in node.names:        # `from autograph.core import settings` is a module import too
                yield f"{mod}.{a.name}"


def layer(mod):
    parts = mod.split(".")
    return parts[1] if len(parts) > 1 and parts[0] == "autograph" else None


def test_imports_point_down():
    bad = []
    for name, path, is_pkg in modules():
        me = layer(name)
        for imp in imports(name, path, is_pkg):
            if not imp.startswith("autograph.") or layer(imp) in (None, "core", "__init__", "__main__"):
                continue
            them = layer(imp)
            if me == "cli":
                continue
            if me == "core":
                bad.append((name, imp))
            elif me == "connectors":
                mine, theirs = name.split("."), imp.split(".")
                if them != "connectors" or len(theirs) < 3 or theirs[2] != mine[2]:
                    bad.append((name, imp))                        # another vendor, or a service, the scheduler or sync
            elif me == "services":
                if them != "services" or imp.split(".")[2] != name.split(".")[2]:
                    bad.append((name, imp))                        # services never import connectors or each other
            elif me in ("scheduler", "sync") and them not in (me, "transport"):
                bad.append((name, imp))
            elif me == "transport" and them != me:
                bad.append((name, imp))
    assert bad == []


METHODS = re.compile(r"""["'](rclone|rsync|ssh|scp|sftp)["']|AUTOGRAPH_PI_|PI_HOST|/proc/meminfo|sched_setaffinity""")


def test_only_transport_knows_methods_and_machines():
    """No connector, service or core module calls a transfer program or assumes a particular machine."""
    bad = []
    for name, path, _ in modules():
        if layer(name) in ("transport", "cli"):
            continue
        for i, line in enumerate(open(path, encoding="utf-8"), 1):
            if METHODS.search(line):
                bad.append(f"{name}:{i}: {line.strip()[:80]}")
    assert bad == []


def test_manifests_name_a_platform_not_a_machine():
    for s in manifest.connectors():
        assert s.get("platform") in manifest.PLATFORM, s.id
        assert "runs_on" not in s.manifest, s.id
        assert not re.search(r"\bPi\b|deploy/mac\b|AUTOGRAPH_PI", s.get("requires", "")), s.id


def test_no_import_path_hacks():
    hacks = [name for name, path, _ in modules()
             if re.search(r"sys\.path\.(insert|append)|sys\.path\[:0\]", open(path, encoding="utf-8").read())
             and not name.startswith("autograph.core.settings")]
    assert hacks == []


def test_the_hub_and_gateway_do_not_overlap():
    gw = open(os.path.join(PKG, "services", "gateway", "app.py"), encoding="utf-8").read()
    hub = open(os.path.join(PKG, "services", "hub", "app.py"), encoding="utf-8").read()
    assert "readOnlyHint" not in gw and "TOOLS" not in gw          # the gateway knows nothing about tools
    assert "webauthn" not in hub and "Bearer" not in hub          # the hub knows nothing about sign-in


def test_manifests_have_a_type_and_unique_writes():
    owners = {}
    for s in manifest.connectors():
        assert s.get("type"), s.id
        for w in s.get("writes", []):
            w = w.rstrip("/") + "/"
            clash = [o for o in owners if w.startswith(o) or o.startswith(w)]
            assert not clash, f"{s.id} writes {w}, which {owners.get(clash[0]) if clash else ''} already owns"
            owners[w] = s.id


def test_connector_ids_follow_their_folders():
    for s in manifest.connectors():
        assert s.id == s.package.split(".", 2)[2].replace(".", "-").replace("_", "-")
        assert s.id.startswith(s.vendor)


def test_mac_code_parses_as_python_3_9():
    mac = ["core", "cli.py", "sync", "scheduler", "transport"] + [os.path.join("connectors", *s.package.split(".")[2:]) for s in manifest.connectors() if s.get("platform") == "macos"]
    for rel in mac:
        target = os.path.join(PKG, rel)
        files = [target] if target.endswith(".py") else [os.path.join(r, f) for r, _, fs in os.walk(target) for f in fs if f.endswith(".py")]
        for f in files:
            ast.parse(open(f, encoding="utf-8").read(), filename=f, feature_version=(3, 9))
