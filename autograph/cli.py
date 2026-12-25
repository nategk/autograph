"""autograph: one command for every part of the framework.

  autograph connectors [--check]           list connectors by type, with the platform they need and their access label
  autograph run CONNECTOR [SCRIPT] [ARGS...]  run a connector (its main module, or a named script from its connector.toml)
  autograph status [--watch] [--json]      what is running now: services, indexing progress, jobs that need attention
  autograph jobs tick|list|run|check|sources   the scheduler (cron or launchd calls `autograph jobs tick` once a minute)
  autograph vault scrub|status|triage|...  the vault filter
  autograph index                          rebuild every folder's _index.md
  autograph files find|ls|mv|cp|rename|mkdir|put|trash|apply|undo|history|doctor   organise iCloud Drive (index first)
  autograph sync git|mirror|keychain       git sync, two-way Markdown mirror (e.g. iCloud Drive), Apple Keychain bridge
  autograph transfer copy|serve|locations  move files between named locations (_meta/locations.toml)
  autograph gateway serve|enroll|status    the internet-facing passkey OAuth gateway (needs the [server] extra)
  autograph gateway job-token mint|revoke  a short-lived token for one job run by the agents worker on this machine
  autograph agents list|show|cancel|doctor  jobs for Claude Code / Codex on this machine (connector autograph-agents)
  autograph hub serve                      the MCP hub on loopback: notes tools plus connector tools (needs [server])
  autograph config                         show the settings in effect (never prints secrets; none are kept here)

Settings come from AUTOGRAPH_* environment variables or ~/.config/autograph/env. See docs/configuration.md.
Every subcommand runs a module of this package in-process, so the import path stays exactly what started this command."""
import os, runpy, sys

PKG = os.path.dirname(os.path.abspath(__file__))


def _module(name, args, prog=None):
    """Run a package module as __main__ with ARGS; its exit status becomes ours."""
    sys.argv = [prog or name] + list(args)
    try:
        runpy.run_module(name, run_name="__main__", alter_sys=True)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else (0 if e.code is None else (print(e.code, file=sys.stderr) or 1))
    return 0


def cmd_connectors(args):
    from autograph.core import manifest
    rows = [(s.get("type", "?"), s.id, s.get("platform", "?"), s.get("access", "?"), s.get("status", "?"), s.get("brings_in", "")) for s in manifest.connectors()]
    if "--check" in args:
        bad = [(s.id or s.folder, p) for s in manifest.connectors() for p in manifest.problems(s)]
        for sid, p in bad:
            print(f"{sid}: {p}")
        print("connectors: OK" if not bad else f"connectors: {len(bad)} problem(s)")
        return 1 if bad else 0
    w = max([len("CONNECTOR")] + [len(r[1]) for r in rows])
    print(f"{'TYPE':9}  {'CONNECTOR':{w}}  PLATFORM  ACCESS      STATUS          BRINGS IN")
    for t, n, on, acc, st, b in rows:
        print(f"{t:9}  {n:{w}}  {on:8}  {acc:10}  {st:14}  {b}")
    return 0


def cmd_run(args):
    from autograph.core import manifest
    if not args:
        sys.exit("usage: autograph run CONNECTOR [SCRIPT] [ARGS...]   (see `autograph connectors`)")
    s = manifest.find(args[0])
    if not s:
        sys.exit(f"autograph: unknown connector {args[0]!r}; see `autograph connectors`")
    rest = args[1:]
    if rest and rest[0] in (s.get("scripts") or {}):
        mod, rest = s.module(rest[0]), rest[1:]
    else:
        mod = s.module()
    if not mod:
        sys.exit(f"autograph: {s.id} has no runnable module yet ({s.get('requires', '')})")
    return _module(mod, rest, prog=f"autograph run {s.id}")


def _serve(app, host_var, port_var, host, port):
    try:
        import uvicorn
    except ImportError:
        sys.exit('autograph: install the server extra first: pip install "autograph[server]"')
    uvicorn.run(app, host=os.environ.get(host_var, host), port=int(os.environ.get(port_var, port)), proxy_headers=False)
    return 0


def cmd_gateway(args):
    if args[:1] == ["serve"]:
        return _serve("autograph.services.gateway.app:app", "AUTOGRAPH_GATEWAY_HOST", "AUTOGRAPH_GATEWAY_PORT", "127.0.0.1", "9100")
    if args[:1] in (["enroll"], ["status"], ["revoke-client"], ["revoke-all"], ["remove-credential"], ["job-token"]):
        return _module("autograph.services.gateway.admin", args, prog="autograph gateway")
    sys.exit("usage: autograph gateway serve | enroll | status | revoke-client ID | revoke-all | remove-credential ID | job-token mint|revoke JOB")


def cmd_hub(args):
    if args[:1] == ["serve"]:
        return _serve("autograph.services.hub.app:app", "AUTOGRAPH_HUB_HOST", "AUTOGRAPH_HUB_PORT", "127.0.0.1", "9101")
    sys.exit("usage: autograph hub serve")


def cmd_sync(args):
    what, rest = args[:1], args[1:]
    if what == ["git"]:
        from autograph.core import settings
        env = dict(os.environ, AUTOGRAPH_PYTHON=sys.executable, AUTOGRAPH_CODE=settings.CODE, AUTOGRAPH_BOOT=settings.BOOT)
        os.execve("/bin/bash", ["/bin/bash", os.path.join(PKG, "sync", "git-sync.sh")] + rest, env)
    if what == ["mirror"]:
        return _module("autograph.sync.mirror", rest, prog="autograph sync mirror")
    if what == ["keychain"]:
        return _module("autograph.sync.vault_to_keychain", rest, prog="autograph sync keychain")
    sys.exit("usage: autograph sync git|mirror|keychain")


def cmd_config(_):
    from autograph.core import settings
    for k in ("ROOT", "OWNER", "PROJECT", "TZ", "STATE", "SHARE", "CONFIG", "INBOX", "HOST", "LOCATIONS", "ICLOUD_FOLDER", "KEYCHAIN_PREFIX", "CODE"):
        print(f"{k:16} {getattr(settings, k, '')}")
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__); return 0
    if argv[0] in ("-V", "--version"):
        from autograph import __version__; print(__version__); return 0
    c, rest = argv[0], argv[1:]
    simple = {"jobs": "autograph.scheduler.runner", "vault": "autograph.core.vault", "index": "autograph.core.indexes",
              "agents": "autograph.connectors.autograph.agents.cli",
              "files": "autograph.connectors.apple.icloud_drive.files_cli",
              "status": "autograph.connectors.autograph.status.status"}
    if c in simple:
        return _module(simple[c], rest, prog=f"autograph {c}")
    if c == "transfer":
        from autograph.transport.command import main as transfer
        return transfer(rest)
    handlers = {"connectors": cmd_connectors, "run": cmd_run, "gateway": cmd_gateway, "hub": cmd_hub, "sync": cmd_sync, "config": cmd_config}
    if c in handlers:
        return handlers[c](rest)
    print(__doc__); return 2


if __name__ == "__main__":
    sys.exit(main())
