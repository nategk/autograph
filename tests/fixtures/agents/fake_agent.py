"""A stand-in for Claude Code and Codex in tests. argv[1] says which; the task (on stdin) says what to do:
SLEEP n, HANG, ALLOC mb, FAIL, WRITE (out/report.txt), COMMIT (a commit in each repo under work/), BRANCH name
(a new branch in each repo). It answers with what it
could see: the input files, the repos in work/, whether it got a job token, and whether its flags looked right."""
import json, os, subprocess, sys, time

kind, argv = sys.argv[1], sys.argv[2:]
task = sys.stdin.read()
root = os.path.dirname(os.getcwd())
emit = lambda o: (sys.stdout.write(json.dumps(o) + "\n"), sys.stdout.flush())

if kind == "claude":
    flags_ok = argv[:1] == ["-p"] and "dontAsk" in argv and "--strict-mcp-config" in argv and task not in argv
    emit({"type": "system", "subtype": "init"})
    emit({"type": "assistant", "message": {"content": [{"type": "text", "text": "working on it"}]}})
else:
    flags_ok = argv[:2] == ["-a", "never"] and "exec" in argv and "--ephemeral" in argv and argv[-1] == "-"
    emit({"type": "thread.started"})
    emit({"type": "item.completed", "item": {"type": "agent_message", "text": "working on it"}})

words = task.split()
for i, w in enumerate(words):
    if w == "SLEEP":
        time.sleep(float(words[i + 1]))
    elif w == "HANG":
        time.sleep(3600)
    elif w == "ALLOC":
        blob = bytearray(int(words[i + 1]) * 1024 * 1024)
    elif w == "FAIL":
        print("failing on purpose", file=sys.stderr); sys.exit(3)
    elif w == "WRITE":
        open(os.path.join(root, "out", "report.txt"), "w").write("report body\n")
    elif w == "BRANCH":
        for r in os.listdir("."):
            if os.path.isdir(os.path.join(r, ".git")):
                subprocess.run(["git", "-C", r, "checkout", "-qb", words[i + 1]], check=True)
    elif w == "COMMIT":
        for r in os.listdir("."):
            if os.path.isdir(os.path.join(r, ".git")):
                open(os.path.join(r, "new.txt"), "a").write(f"new {i}\n")
                g = ["git", "-C", r, "-c", "user.email=job@example.test", "-c", "user.name=job"]
                subprocess.run(g + ["add", "new.txt"], check=True); subprocess.run(g + ["commit", "-qm", "job commit"], check=True)

answer = json.dumps({"inputs": sorted(os.listdir(os.path.join(root, "in"))), "work": sorted(os.listdir(".")),
                     "token": bool(os.environ.get("AUTOGRAPH_JOB_TOKEN")), "flags_ok": flags_ok})
print("fake agent done", file=sys.stderr)
if kind == "claude":
    emit({"type": "result", "subtype": "success", "result": answer, "is_error": False, "num_turns": 1, "duration_ms": 1200})
else:
    out = argv[argv.index("-o") + 1]
    open(out, "w").write(answer)
    emit({"type": "turn.completed", "usage": {}})
