"""The real launcher (deploy/linux/agents/autograph-agent-launch), run unprivileged for tests: ownership changes are
chmod only, the job user is the current user, free memory comes from FAKE_MEM_FILE, and the agent runs as a plain
child process with RLIMIT_AS as its memory cap instead of a systemd unit. Everything else is the launcher's own code."""
import importlib.machinery, importlib.util, os, re, resource, signal, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
path = os.path.join(REPO, "deploy", "linux", "agents", "autograph-agent-launch")
loader = importlib.machinery.SourceFileLoader("launcher", path)
L = importlib.util.module_from_spec(importlib.util.spec_from_loader("launcher", loader)); loader.exec_module(L)
if os.environ.get("FAKE_MEMORY_LIMITS"):
    L.memory_limits_on = lambda: True


def size(text):
    n, unit = re.fullmatch(r"(\d+)([KMG]?)", text).groups()
    return int(n) * {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3}[unit]


class Fake(L.Launcher):
    def own(self, path, who, mode):
        os.chmod(path, mode & 0o777 | 0o700)

    def as_job_user(self, argv, cwd):
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=60)

    def free_mb(self):
        return int(open(os.environ["FAKE_MEM_FILE"]).read())

    def other_agents_mb(self):
        return 42

    def run_unit(self, job, p, argv):
        cap = size(self.cfg["memory_max"])
        token = open(p.env).read().split("=", 1)[1].strip()
        def pre():
            os.setsid(); resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
        with open(p.task) as i, open(p.events, "ab") as o, open(p.stderr, "ab") as e:
            proc = subprocess.Popen(argv, cwd=p.work, stdin=i, stdout=o, stderr=e, preexec_fn=pre,
                                    env={"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "AUTOGRAPH_JOB_TOKEN": token})
        L.emit({"event": "started", "unit": self.unit_name(job)})
        deadline, result = time.time() + job["timeout_min"] * int(self.cfg["seconds_per_minute"]), None
        while proc.poll() is None:
            time.sleep(0.05)
            if self.cancelled or time.time() > deadline:
                result = None if self.cancelled else "timeout"
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(2)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL); proc.wait()
        if result is None:
            if "MemoryError" in open(p.stderr).read():
                result = "oom-kill"
            else:
                result = "success" if proc.returncode == 0 else ("signal" if proc.returncode < 0 else "exit-code")
        return result, proc.returncode, 50 * 1024 * 1024


if __name__ == "__main__":
    sys.exit(L.main(sys.argv, Fake(L.load_config(os.environ["FAKE_LAUNCH_CONFIG"]))))
