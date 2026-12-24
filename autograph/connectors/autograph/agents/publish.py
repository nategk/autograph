"""What the worker does, as the owner, with the commits an edit job left in its clone (work/<repo>).

  a branch other than the default one   pushed as a new branch pi-run/<job>/<branch> (never over an existing one, never
                                        forced), with a draft PR against the default branch
  the default branch (main)             not pushed: held as a major step with the exact commit, for the owner's yes

The job never pushes: its clone has no credentials and its commands no network. The worker fetches the job's commits
into a scratch bare repo it owns (the job's clone is only read), and pushes from there to the live repo's own remote,
with the owner's usual git login. Settings:
  AUTOGRAPH_AGENTS_GH   the GitHub CLI used for draft PRs     default: gh ("off": push branches, open no PRs)"""
import os, re, shutil, subprocess

from . import store

BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
MAX_BRANCHES = 10
PREFIX = "pi-run/"


def _git(*args, cwd=None, check=True, timeout=300):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout,
                       env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    if check and r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-300:] or f"git {args[0]} failed")
    return r.stdout.strip() if r.returncode == 0 else None


def _clone_git(clone, *args):
    """git on the job's clone (owned by the job user), read only."""
    return _git("-c", f"safe.directory={clone}", "-C", clone, *args, check=False)


def default_branch(src):
    head = _git("-C", src, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", check=False)
    if head and "/" in head:
        return head.split("/", 1)[1]
    return _git("-C", src, "symbolic-ref", "--short", "HEAD", check=False) or "main"


def remote_url(src):
    return _git("-C", src, "config", "--get", "remote.origin.url")      # as written (git still applies insteadOf on push)


def github_slug(url):
    m = re.match(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?$", url or "")
    return m.group(1) if m else None


def new_branches(clone):
    """{branch: (tip commit, [one-line commits])} for each local branch with commits the original repo doesn't have."""
    out = {}
    refs = _clone_git(clone, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads") or ""
    for line in refs.splitlines()[:50]:
        b, sha = line.rsplit(" ", 1)
        log = _clone_git(clone, "log", "--oneline", "--no-decorate", b, "--not", "--remotes") or ""
        if log:
            out[b] = (sha, log.splitlines()[:50])
    return out


def scratch(jid):
    d = os.path.join(store.HOME, "pushes", jid + ".git")
    if not os.path.isdir(d):
        os.makedirs(os.path.dirname(d), mode=0o700, exist_ok=True)
        _git("init", "--quiet", "--bare", d)
    return d


def _fetch(bare, clone, sha):
    _git("-c", f"safe.directory={clone}", "-c", f"safe.directory={clone}/.git", "-C", bare, "fetch", "--quiet", "--no-tags",
         clone, f"+{sha}:refs/heads/x-{sha[:12]}")


def gh_cmd():
    g = os.environ.get("AUTOGRAPH_AGENTS_GH", "gh")
    return None if g == "off" else g.split()


def open_pr(slug, branch, base, title, body):
    gh = gh_cmd()
    if not gh or not slug:
        return None, "no draft PR (" + ("PRs are off" if not gh else "the remote is not on GitHub") + ")"
    r = subprocess.run(gh + ["pr", "create", "--repo", slug, "--draft", "--head", branch, "--base", base, "--title", title,
                             "--body", body], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        return None, "draft PR failed: " + (r.stderr or r.stdout).strip()[-200:]
    return r.stdout.strip().splitlines()[-1], ""


def publish(c, job, folder, src):
    """Push the job's new branches and open draft PRs; hold commits on the default branch. Returns what was pushed."""
    clone = os.path.join(folder, "work", job["repo"])
    if not os.path.isdir(os.path.join(clone, ".git")):
        return []
    base, url = default_branch(src), remote_url(src)
    found = new_branches(clone)
    pushed = []
    for b, (sha, commits) in list(found.items())[:MAX_BRANCHES]:
        if not BRANCH.fullmatch(b) or ".." in b or b.endswith((".lock", "/")):
            pushed.append({"branch": b, "skipped": "branch name not allowed"}); continue
        if b in (base, "main", "master"):
            store.hold(c, job["id"], "push", f"push {len(commits)} commit{'s' * (len(commits) != 1)} to {base} of {job['repo']} "
                       f"(up to {sha[:12]}: {commits[0][8:][:80]})",
                       {"repo": job["repo"], "branch": b, "target": base, "commit": sha, "commits": commits})
            continue
        target = f"{PREFIX}{job['id']}/{b}"
        bare = scratch(job["id"])
        try:
            _fetch(bare, clone, sha)
            _git("-C", bare, "push", "--quiet", url, f"{sha}:refs/heads/{target}")
        except (RuntimeError, subprocess.SubprocessError) as e:
            pushed.append({"branch": target, "commit": sha, "error": str(e)}); continue
        item = {"branch": target, "commit": sha, "commits": commits, "remote": url}
        title = f"Pi run {job['id']}: " + (job["task"].strip().splitlines() or ["job"])[0][:80]
        body = (f"Draft from a {job['agent']} job on the Pi, asked by {job.get('client') or '?'}.\n\nTask:\n\n"
                + "\n".join("> " + l for l in job["task"].strip().splitlines()[:30]) + "\n\nCommits:\n\n"
                + "\n".join("- " + l for l in commits))
        item["pr"], why = open_pr(github_slug(url), target, base, title, body)
        if why:
            item["pr_note"] = why
        pushed.append(item)
    shutil.rmtree(os.path.join(store.HOME, "pushes", job["id"] + ".git"), ignore_errors=True)
    return pushed


def push_default(job, folder, src, step):
    """Run an approved push to the default branch: only the exact commit shown, only as a fast-forward."""
    d = step["detail"]
    clone = os.path.join(folder, "work", d["repo"])
    now = _clone_git(clone, "rev-parse", "--verify", d["branch"] + "^{commit}")
    if now != d["commit"]:
        raise RuntimeError(f"{d['branch']} in the job's copy is no longer {d['commit'][:12]}; nothing was pushed")
    bare = scratch(job["id"])
    try:
        _fetch(bare, clone, d["commit"])
        _git("-C", bare, "push", "--quiet", remote_url(src), f"{d['commit']}:refs/heads/{d['target']}")
    finally:
        shutil.rmtree(bare, ignore_errors=True)
    return f"pushed {d['commit'][:12]} to {d['target']}"


def check_default(folder, step):
    d = step["detail"]
    now = _clone_git(os.path.join(folder, "work", d["repo"]), "rev-parse", "--verify", d["branch"] + "^{commit}")
    if now != d["commit"]:
        raise RuntimeError(f"step {step['n']}: {d['branch']} changed since the proposal ({d['commit'][:12]} shown, "
                           f"{(now or 'gone')[:12]} now)")


def unpublish(item):
    """Delete a branch the worker pushed for a job (and close its draft PR). Returns a plain line."""
    if not item.get("branch", "").startswith(PREFIX) or "remote" not in item:
        return None
    note = ""
    if item.get("pr") and gh_cmd():
        r = subprocess.run(gh_cmd() + ["pr", "close", item["pr"]], capture_output=True, text=True, timeout=120)
        note = "" if r.returncode == 0 else f" (PR not closed: {(r.stderr or '').strip()[-120:]})"
    r = subprocess.run(["git", "push", "--quiet", item["remote"], "--delete", item["branch"]], capture_output=True, text=True,
                       timeout=300, env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    if r.returncode != 0:
        return f"could not delete {item['branch']}: {(r.stderr or '').strip()[-160:]}{note}"
    return f"deleted {item['branch']}" + (" and closed its draft PR" if item.get("pr") and not note else note)
