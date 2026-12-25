"""Serve a location as files a reader can open while a command runs. A local folder is passed through as its path;
an rclone location is served read-only over HTTP on a private Unix socket, passed as http+unix://SOCKET. The reader
(for example the iCloud Drive index) accepts either form and never needs to know which method is behind it."""
import contextlib
import os
import subprocess
import time

from .location import parse

RCLONE_SERVE = ["--read-only", "--vfs-cache-mode", "off", "--buffer-size", "128k",
                "--vfs-read-chunk-size", "8M", "--vfs-read-chunk-size-limit", "32M", "--vfs-read-chunk-streams", "0",
                "--retries", "2", "--low-level-retries", "3", "--timeout", "75s", "--log-level", "ERROR"]


@contextlib.contextmanager
def serve(location, socket_path, dir_cache="1s"):
    loc = parse(location) if isinstance(location, str) else location
    if loc.kind == "local":
        yield loc.path
        return
    if loc.kind != "rclone":
        raise ValueError(f"{loc}: serve works with a local folder or rclone:REMOTE:PATH")
    os.makedirs(os.path.dirname(socket_path), mode=0o700, exist_ok=True)
    if os.path.exists(socket_path):
        os.remove(socket_path)
    p = subprocess.Popen(["rclone", "serve", "http", loc.rclone, "--addr", "unix://" + socket_path, *RCLONE_SERVE, "--dir-cache-time", dir_cache],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    try:
        for _ in range(300):
            if p.poll() is not None:
                raise RuntimeError("rclone serve exited before it was ready")
            if os.path.exists(socket_path):
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("rclone serve did not start in 30 seconds")
        yield "http+unix://" + socket_path
    finally:
        p.terminate()
        try:
            p.wait(timeout=6)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        if os.path.exists(socket_path):
            os.remove(socket_path)


def run(location, argv, socket_path, dir_cache="1s"):
    """Run ARGV with every "{}" replaced by the served source. Returns its exit code."""
    with serve(location, socket_path, dir_cache) as source:
        return subprocess.run([source if a == "{}" else a for a in argv]).returncode
