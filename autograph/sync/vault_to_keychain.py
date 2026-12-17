#!/usr/bin/env python3
"""Mac job: the server's vault queue -> Apple Keychain. Run it supervised, with --dry-run first.

What it does (python3 stdlib + the macOS `security` tool):
  1. Unlocks your login keychain (Touch ID / password prompt: this is the authentication step).
  2. Reads the waiting items from this Mac's own queue and from the server's over ssh (values travel over the encrypted ssh/Tailscale
     link, never through git, GitHub or iCloud).
  3. For each item: CHECKS Keychain first (service "<AUTOGRAPH_KEYCHAIN_PREFIX>: <label>"). If it is already there, it is left alone ("exists").
     If not, it is saved ("saved"). Anything it cannot save cleanly (error, odd label) is reported back as "held" with a reason,
     so it appears in _meta/vault-triage.md for you to triage. Nothing is ever overwritten or deleted in Keychain.
  4. Reports the outcome per item to the queue it came from, which erases the value for saved/exists items.
Usage: autograph sync keychain [--pi you@server] [--dry-run]   (server default: AUTOGRAPH_PI_HOST; without one only this Mac's queue)
KNOWN LIMIT: the `security` tool writes to the local LOGIN keychain. Items made this way do not sync through iCloud Keychain / the Passwords app on the iPhone.
Syncing them through iCloud Keychain would need a small Swift helper (SecItemAdd with kSecAttrSynchronizable), not built yet."""
from autograph.core import settings
import sys, os, json, shlex, subprocess, datetime
PI = settings.PI_HOST; DRY = "--dry-run" in sys.argv
if "--pi" in sys.argv: PI = sys.argv[sys.argv.index("--pi") + 1]
def sh(*a, inp=None): return subprocess.run(list(a), capture_output=True, text=True, input=inp)
def queues():
    """Every vault queue to drain: this Mac's own (its git sync runs the same filter) and the server's, over ssh."""
    yield "this Mac", lambda *args: sh(*settings.command("vault", *args))
    if PI: yield PI, lambda *args: sh("ssh", "-o", "BatchMode=yes", PI, " ".join([settings.PI_CMD, "vault"] + [shlex.quote(a) for a in args]))
def drain(where, vault):
    r = vault("export-pending")
    if r.returncode: print(f"{where}: could not read the queue ({r.stderr.strip()[:200]})."); return
    items = [json.loads(l) for l in r.stdout.splitlines() if l.strip()]
    print(f"{where}: {len(items)} item(s) waiting.")
    saved, exists, held = [], [], []
    for it in items:
        service = f"{settings.KEYCHAIN_PREFIX}: {it['label']}"; account = it["kind"]
        found = sh("security", "find-generic-password", "-s", service, "-a", account)          # check first
        if found.returncode == 0: exists.append(it["id"]); print(f"  already in Keychain: {service}"); continue
        if DRY: print(f"  would save: {service} ({account})"); continue
        comment = f"From Autograph ({', '.join(it.get('sources', [])[:2])}); saved {datetime.date.today().isoformat()}; ref {it['id'][:6]}"
        add = sh("security", "add-generic-password", "-s", service, "-a", account, "-w", it["value"], "-j", comment)
        if add.returncode == 0: saved.append(it["id"]); print(f"  saved: {service}")
        else: held.append((it["id"], add.stderr.strip()[:120] or "security add failed")); print(f"  HELD: {service} ({held[-1][1]})")
    if DRY: return
    for ids, status in ((saved, "saved"), (exists, "exists")):
        if ids: vault("ack", *ids, "--status", status)
    for i, why in held: vault("ack", i, "--status", "held", "--reason", why.replace("'", ""))
    print(f"{where}: {len(saved)} saved, {len(exists)} already there, {len(held)} held for triage (see _meta/vault-triage.md)")
def main():
    if sys.platform != "darwin": sys.exit("This job only runs on the Mac.")
    kc = os.path.expanduser("~/Library/Keychains/login.keychain-db")
    if not DRY:
        print("Unlocking the login keychain (enter your Mac password if asked)...")
        if subprocess.run(["security", "unlock-keychain", kc]).returncode: sys.exit("Keychain not unlocked; nothing saved.")
    for where, vault in queues(): drain(where, vault)
if __name__ == "__main__": main()
