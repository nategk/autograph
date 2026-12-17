#!/usr/bin/env python3
"""Google Contacts -> Autograph (Google is the source of truth).  Reads Google, updates the canonical structured file data/contacts/contacts.jsonl,
then regenerates the people/contacts/<name>--<id>.md notes FROM those records. Each note's `## Context` section is human/AI-owned and never overwritten.
Contacts deleted in Google leave the mirror and their note moves to archive/contacts-deleted/<date>/ (context kept). Incremental via the People API sync token
(automatic full re-read if the token expired). Writes TO Google go through write.py, never through here. Everything in a contact is kept; vault-class
values (card/account numbers, passwords, codes) are removed by the universal vault filter (autograph/core/vault.py), which gates the notes and the data file alike.
  autograph run google-contacts [--full] [--dry-run]     Exit 0 and do nothing until the Google sign-in with contacts access exists."""
from autograph.core import settings
import os, sys, subprocess, urllib.error
HERE = os.path.dirname(os.path.abspath(__file__))
from autograph.connectors.google import auth as G
from . import store as S
BASE = "https://people.googleapis.com/v1"; DRY = "--dry-run" in sys.argv; FULL = "--full" in sys.argv

def groups_map():
    try: return {g["resourceName"]: g.get("formattedName") or g.get("name", "") for g in G.pages(f"{BASE}/contactGroups", {"pageSize": 200}, "contactGroups")}
    except urllib.error.HTTPError: return {}

def main():
    try: G.require("contacts")
    except G.NotReady as e: print("contacts: waiting -", e); return 0
    state = S.load_state(); recs = S.load(); gmap = groups_map()
    params = {"personFields": S.FIELDS, "pageSize": 1000, "requestSyncToken": "true", "sources": "READ_SOURCE_TYPE_CONTACT"}
    full_run = FULL or not state["sync_token"] or not recs
    if not full_run: params["syncToken"] = state["sync_token"]
    try: people = list(G.pages(f"{BASE}/people/me/connections", params, "connections"))
    except urllib.error.HTTPError as e:
        if e.code in (400, 410) and not full_run: params.pop("syncToken"); full_run = True; people = list(G.pages(f"{BASE}/people/me/connections", params, "connections"))   # sync token expired (7 days)
        else: raise
    token = G.pages.sync_token; seen = set(); written = deleted = 0
    for p in people:
        rid = p.get("resourceName", ""); seen.add(rid)
        if p.get("metadata", {}).get("deleted"):
            if recs.pop(rid, None) is not None or rid in state["files"]:
                if S.archive_note(state["files"].pop(rid, None), DRY): deleted += 1
            continue
        recs[rid] = S.normalize(p, gmap)
    if full_run:                                                 # a full read is authoritative: anything we hold that Google no longer lists was deleted
        gone = [r for r in list(recs) if r not in seen]
        if recs and (not people or len(gone) > max(10, len(recs) // 5)):
            print(f"contacts: REFUSING to archive {len(gone)} of {len(recs)} contacts after a full read of {len(people)} (looks like a bad read); nothing archived"); gone = []
        for rid in gone:
            recs.pop(rid, None)
            if S.archive_note(state["files"].pop(rid, None), DRY): deleted += 1
    for rid, r in recs.items():
        if rid in seen or full_run or rid not in state["files"]:
            fn = S.note_name(r, state); state["files"][rid] = fn
            if S.write_note(r, fn, DRY): written += 1
    if not DRY:
        S.save(recs); state["sync_token"] = token or state["sync_token"]; S.save_state(state)
        if written: subprocess.run(settings.command("vault", "scrub", "--apply", "--changed"), capture_output=True)   # the universal gate (also runs every minute and before every commit)
    print(f"contacts: {len(people)} {'read (full)' if full_run else 'changed'}, {written} notes written, {deleted} archived, {len(recs)} contacts in data/contacts/contacts.jsonl")
    return 0
if __name__ == "__main__": sys.exit(main())
