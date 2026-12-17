"""Run an `autograph` command on this machine or another one. The other machine's own settings (its data folder,
its env file) apply there. AUTOGRAPH_REMOTE_COMMAND names the command on the other side (default: autograph)."""
import os
import shlex

from autograph.core import settings

from .copy import SSH_OPTS
from .location import parse


def autograph_argv(location, *args):
    loc = parse(location) if isinstance(location, str) else location
    if loc.kind == "local":
        return settings.command(*args)
    if loc.kind == "ssh":
        remote = os.environ.get("AUTOGRAPH_REMOTE_COMMAND") or "autograph"
        return ["ssh", *SSH_OPTS, loc.target, " ".join(shlex.quote(a) for a in [*shlex.split(remote), *args])]
    raise ValueError(f"{loc}: commands run only here or over ssh")
