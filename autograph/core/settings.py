"""Shared settings for every Autograph component. Everything comes from environment variables, so one install
can serve any data folder. Nothing here is personal: set these in your shell, systemd unit or launchd plist.

  AUTOGRAPH_DIR       the data folder (a git repo of Markdown notes)            default ~/autograph
  AUTOGRAPH_OWNER     the person the notes are about, used in generated text    default "The owner"
  AUTOGRAPH_PROJECT   Basic Memory project name, used in note permalinks        default "autograph"
  AUTOGRAPH_TZ        IANA time zone for calendars and dates                    default "UTC"
  AUTOGRAPH_STATE     job state, locks and logs (outside the data folder)       default ~/.local/state/autograph
  AUTOGRAPH_SHARE     local databases and queues (outside the data folder)      default ~/.local/share/autograph
  AUTOGRAPH_CONFIG    credentials and per-connector config files                 default ~/.config/autograph
  AUTOGRAPH_INBOX     drop folder for manual exports                            default ~/autograph-inbox

Mac jobs that hand files to the server also read:
  AUTOGRAPH_PI_HOST   ssh destination of the server, e.g. you@server.tailnet   (no default; required for upload)
  AUTOGRAPH_PI_DIR    the data folder on the server, relative to its home       default "autograph"
  AUTOGRAPH_PI_CMD    the autograph command on the server                       default "autograph"

Values can also live in ~/.config/autograph/env (KEY=VALUE lines, # comments). The environment wins over the file.
That file is what cron, systemd and ssh sessions see when no shell profile is loaded.
"""
import os

def _load_env_file():
    p = os.path.join(os.path.expanduser(os.environ.get("AUTOGRAPH_CONFIG") or "~/.config/autograph"), "env")
    try: lines = open(p, encoding="utf-8").read().splitlines()
    except OSError: return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line: continue
        k, v = line.split("=", 1); k = k.strip(); v = v.strip().strip('"').strip("'")
        if k.startswith(("AUTOGRAPH_", "GOOGLE_", "SPOTIFY_", "GCAL_")) and k not in os.environ: os.environ[k] = v
_load_env_file()

def _path(name, default):
    return os.path.realpath(os.path.expanduser(os.environ.get(name) or default))

ROOT = _path("AUTOGRAPH_DIR", "~/autograph")
OWNER = os.environ.get("AUTOGRAPH_OWNER") or "The owner"
OWNER_S = OWNER + ("'" if OWNER.endswith("s") else "'s")       # possessive: "The owner's", "Sam's"
PROJECT = os.environ.get("AUTOGRAPH_PROJECT") or "autograph"
TZ = os.environ.get("AUTOGRAPH_TZ") or "UTC"
STATE = _path("AUTOGRAPH_STATE", "~/.local/state/autograph")
SHARE = _path("AUTOGRAPH_SHARE", "~/.local/share/autograph")
CONFIG = _path("AUTOGRAPH_CONFIG", "~/.config/autograph")
INBOX = _path("AUTOGRAPH_INBOX", "~/autograph-inbox")
CORE = os.path.dirname(os.path.abspath(__file__))
PACKAGE = os.path.dirname(CORE)
CODE = os.path.dirname(PACKAGE)   # the folder that holds the autograph package (a checkout or site-packages)
PI_HOST = os.environ.get("AUTOGRAPH_PI_HOST") or ""
PI_DIR = (os.environ.get("AUTOGRAPH_PI_DIR") or "autograph").strip("/")
PI_CMD = os.environ.get("AUTOGRAPH_PI_CMD") or "autograph"
ICLOUD_FOLDER = os.environ.get("AUTOGRAPH_ICLOUD_FOLDER") or "Autograph"   # the mirror folder in iCloud Drive > Documents
KEYCHAIN_PREFIX = os.environ.get("AUTOGRAPH_KEYCHAIN_PREFIX") or "Autograph"

# Run another autograph command in a fresh process. -I keeps the working folder (often the data folder, which apps can
# write to) and PYTHON* variables off the import path; the code folder is added explicitly instead.
BOOT = "import sys; sys.path.insert(0, sys.argv.pop(1)); from autograph.cli import main; sys.exit(main(sys.argv[1:]))"
def command(*args):
    """argv for `autograph ARGS...` run with this same Python, installed or straight from a checkout."""
    import sys
    return [sys.executable, "-I", "-c", BOOT, CODE, *args]

def permalink(path):
    """Basic Memory permalink for a note path inside the data folder, e.g. permalink("places/changes")."""
    return f"{PROJECT}/{path.strip('/')}"
