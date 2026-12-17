"""One-way copy or move between two locations. Nothing is ever deleted at the destination; `move` only removes the
source files that arrived safely. Local to local is plain Python; rclone or rsync is used when either side needs it."""
import fnmatch
import os
import shlex
import shutil
import subprocess

from .location import parse

SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4"]


def plan(src, dst, move=False, ignore_existing=False, include=()):
    """The commands a copy would run, as argv lists ([] for local to local). Raises ValueError for unsupported pairs."""
    s, d = parse(src) if isinstance(src, str) else src, parse(dst) if isinstance(dst, str) else dst
    kinds = {s.kind, d.kind}
    if kinds == {"local"}:
        return []
    if "ssh" in kinds and "rclone" in kinds:
        raise ValueError("cannot copy between ssh: and rclone: directly; use an rclone sftp remote for that machine instead")
    if "rclone" in kinds:
        cmd = ["rclone", "move" if move else "copy", s.rclone, d.rclone, "--retries", "3"]
        if ignore_existing:
            cmd.append("--ignore-existing")
        for pat in include:
            cmd += ["--include", pat]
        return [cmd]
    if s.kind == "ssh" and d.kind == "ssh":
        raise ValueError("cannot copy between two ssh: machines; copy to this machine first")
    out = []
    if d.kind == "ssh":
        out.append(["ssh", *SSH_OPTS, d.target, "mkdir -p " + shlex.quote(d.path or ".")])
    cmd = ["rsync", "-a", "--partial-dir=.autograph-partial", "-e", "ssh " + " ".join(SSH_OPTS)]   # a half-sent file never has its real name
    if ignore_existing:
        cmd.append("--ignore-existing")
    if move:
        cmd.append("--remove-source-files")
    if include:
        cmd += ["--include=*/"] + [f"--include={p}" for p in include] + ["--exclude=*", "--prune-empty-dirs"]
    cmd += [s.rsync.rstrip("/") + "/", d.rsync]
    out.append(cmd)
    return out


def _local(src, dst, move, ignore_existing, include, log):
    if not os.path.isdir(src):
        raise FileNotFoundError(f"no such folder: {src}")
    n = 0
    for folder, dirs, files in os.walk(src):
        dirs[:] = sorted(x for x in dirs if not x.startswith("."))
        for f in sorted(files):
            if f.startswith(".") or (include and not any(fnmatch.fnmatch(f, p) for p in include)):
                continue
            a = os.path.join(folder, f)
            if os.path.islink(a):
                continue
            rel = os.path.relpath(a, src)
            b = os.path.join(dst, rel)
            sa = os.stat(a)
            same = os.path.exists(b) and os.path.getsize(b) == sa.st_size and int(os.path.getmtime(b)) == int(sa.st_mtime)
            if os.path.exists(b) and (ignore_existing or same):
                if move and same:
                    os.remove(a)
                continue
            os.makedirs(os.path.dirname(b), exist_ok=True)
            tmp = b + ".transfer-tmp"
            shutil.copy2(a, tmp)
            if os.path.getsize(tmp) != sa.st_size:
                os.remove(tmp)
                raise OSError(f"short copy: {rel}")
            os.replace(tmp, b)
            if move:
                os.remove(a)
            n += 1
            log(f"{'moved' if move else 'copied'} {rel}")
    return n


def copy(src, dst, move=False, ignore_existing=False, include=(), dry_run=False, log=print):
    """Copy (or move) the files in folder SRC into folder DST. Returns 0 on success, like a command."""
    s, d = parse(src), parse(dst)
    cmds = plan(s, d, move, ignore_existing, include)
    if not cmds:
        if dry_run:
            log(f"would {'move' if move else 'copy'} {s} -> {d}")
            return 0
        n = _local(s.path, d.path, move, ignore_existing, tuple(include), log)
        log(f"{n} file(s) {'moved' if move else 'copied'}")
        return 0
    if d.kind == "local" and not dry_run:
        os.makedirs(d.path, exist_ok=True)
    for cmd in cmds:
        if dry_run:
            log("would run: " + " ".join(shlex.quote(x) for x in cmd))
            continue
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL)
        if r.returncode:
            log(f"{cmd[0]} failed (exit {r.returncode})")
            return r.returncode
    return 0
