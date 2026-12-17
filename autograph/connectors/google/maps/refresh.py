#!/usr/bin/env python3
"""Refresh the owner's Google Maps saved lists into Autograph (weekly, no LLM, read-only toward Google).

  data/places/lists.json            which lists to read (add one with --add-list)
  data/places/overrides/<slug>.tsv  hand/inferred values Google's list view does not show: neighborhood, neighborhood_source, category (where Google
                                    shows none), address. Looked up by place name; never overwritten by a refresh.
  data/places/<slug>.csv            full rows, one per place (list,name,category,group,neighborhood,neighborhood_source,address,note,rating,reviews,status)
  places/<slug>.md                  one note per list, grouped, closed places flagged
  places/google-maps-lists.md       index note: lists, counts, last read, field meanings, how to use
  places/changes.md                 places added / removed / closed-or-reopened per run

Usage (run with a Python that has Playwright installed):
  autograph run google-maps [--only SLUG] [--dry-run] [--raw-dir DIR]      --raw-dir reads DIR/<slug>.json instead of the web (tests / reuse of a read)
  autograph run google-maps --add-list "Name" URL [--slug S] [--city C] [--owner O]
Safety: a degraded read (far fewer places than last time, or an error) never overwrites the previous data; it is logged in changes.md."""
from autograph.core import settings
import os, sys, re, csv, json, argparse, datetime, collections, io
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = settings.ROOT
CFG = f"{ROOT}/data/places/lists.json"; OVR_DIR = f"{ROOT}/data/places/overrides"; DATA = f"{ROOT}/data/places"; NOTES = f"{ROOT}/places"
COLS = ["list", "name", "category", "group", "neighborhood", "neighborhood_source", "address", "note", "rating", "reviews", "status"]
GROUPS = ["Restaurants", "Bars and wine", "Cafes and bakeries", "Culture, film and music", "Shops", "Wellness, gym and grooming", "Parks and outdoors", "Personal", "Hotels", "Areas and towns", "Other", "Closed/unknown"]
COORD = re.compile(r"^-?\d{1,3}\.\d+,\s*-?\d{1,3}\.\d+$")
TODAY = datetime.date.today().isoformat()

# ---------- category -> group (deterministic, no LLM) ----------
def group_for(category, status):
    c = (category or "").lower()
    if not c: return "Closed/unknown" if status else "Other"
    has = lambda *ws: any(re.search(w, c) for w in ws)
    if has(r"saved address", r"dropped pin", r"apartment"): return "Personal"
    if c in ("area", "town", "city", "neighborhood", "village", "county", "region", "suburb"): return "Areas and towns"
    if has(r"hotel", r"resort$", r"\bmotel\b", r"\blodge\b", r"bed & breakfast", r"\binn$"): return "Hotels"
    if has(r"sauna", r"\bgym\b", r"fitness", r"barber", r"\bsalon\b", r"\bspa\b", r"wellness", r"health resort", r"tennis", r"yoga", r"pilates", r"massage"): return "Wellness, gym and grooming"
    if has(r"museum", r"theat(er|re)", r"cinema", r"movie", r"gallery", r"jazz club", r"live music", r"piano bar", r"library", r"comedy", r"cabaret", r"exhibit", r"historical", r"landmark", r"concert", r"performing arts", r"music venue", r"art center", r"amphitheat"): return "Culture, film and music"
    if has(r"restaurant", r"diner", r"bistro", r"brasserie", r"steak ?house", r"pizza", r"\bdeli\b", r"food court", r"izakaya", r"taqueria", r"cafeteria", r"buffet", r"sandwich", r"barbecue", r"hamburger", r"noodle", r"\bgrill\b$", r"sushi", r"ramen", r"takeout", r"fast food"): return "Restaurants"
    if has(r"cafe", r"coffee", r"bakery", r"pastry", r"bagel", r"tea house", r"dessert", r"ice cream", r"juice", r"donut", r"custard", r"confection", r"candy", r"chocolate"): return "Cafes and bakeries"
    if has(r"\bbar\b", r"\bpub\b", r"brewery", r"beer garden", r"tavern", r"wine", r"liquor", r"cocktail", r"lounge", r"gastropub", r"distillery", r"winery", r"saloon", r"\bbar & grill"): return "Bars and wine"
    if has(r"\bpark\b", r"garden", r"trail", r"hiking", r"beach", r"preserve", r"woods", r"forest", r"campground", r"\bpier\b", r"\bzoo\b", r"skatepark", r"road", r"parking lot", r"cycling", r"nature", r"lake", r"canyon", r"playground", r"recreation", r"outdoor"): return "Parks and outdoors"
    if has(r"store", r"shop", r"market", r"mall", r"cleaners", r"grocery", r"bicycle", r"boutique", r"clothing", r"antique", r"jewel", r"stationery", r"florist", r"hardware", r"bookshop", r"surf", r"repair"): return "Shops"
    return "Other"

def norm_status(s):
    s = (s or "").strip()
    return s if s in ("Permanently closed", "Temporarily closed", "Place no longer exists") else s

def looks_region(b): return bool(re.search(r",|\b\d{5}\b", b or ""))

def load_overrides(slug):
    out = {}; p = f"{OVR_DIR}/{slug}.tsv"
    if os.path.exists(p):
        for r in csv.DictReader(open(p, encoding="utf-8"), delimiter="\t"):
            if r.get("name"): out[r["name"]] = {k: (v or "") for k, v in r.items() if k}
    return out

def to_row(list_name, it, ovr, prev):
    name = it["name"]; status = norm_status(it["status"]); blocks = it["blocks"]; o = ovr.get(name, {})
    category = address = ""; rating, reviews = it["rating"], it["reviews"]
    if COORD.match(name): category, address = "Dropped pin", name
    elif blocks and name[:1].isdigit() and looks_region(blocks[0]): category, address = "Saved address", f"{name}, {blocks[0]}"     # a street address, even if Maps shows a rating for it
    elif rating is None and blocks:
        if name[:1].isdigit() and looks_region(blocks[0]): category, address = "Saved address", f"{name}, {blocks[0]}"
        elif len(blocks) >= 2 or (looks_region(blocks[0]) and not name[:1].isdigit()): category, address = "Area", ", ".join(blocks)
        else: category = blocks[0]
    elif blocks: category = blocks[0]
    if o.get("category") in ("Area", "Saved address", "Dropped pin"): category = o["category"]; address = address or ", ".join(blocks)   # curated kinds win over how Maps words them
    if category == "Area" and o.get("category") and o["category"] != "Area": category, address = o["category"], ""     # Maps showed only a locality for a normal business
    category = category or o.get("category", ""); address = address or o.get("address", "")
    pv = prev.get(name)                                   # a read can miss details Maps hasn't loaded: never lose what we already knew
    if pv:
        if rating is None and pv.get("rating"): rating, reviews = float(pv["rating"]), int(pv["reviews"] or 0) or None
        if not category and pv.get("category") and not status: category = pv["category"]
    return {"list": list_name, "name": name, "category": category, "group": group_for(category, status), "neighborhood": o.get("neighborhood", ""),
            "neighborhood_source": o.get("neighborhood_source", "") if o.get("neighborhood") else "", "address": address, "note": it["note"],
            "rating": "" if rating is None else rating, "reviews": "" if reviews is None else reviews, "status": status}

def read_csv(path):
    if not os.path.exists(path): return []
    return list(csv.DictReader(open(path, encoding="utf-8", newline="")))
def write_csv(path, rows):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS); w.writeheader(); w.writerows(rows)
    os.replace(tmp, path)
def key(r): return (r["name"], r.get("address", ""))

# ---------- notes ----------
def fmt_line(r):
    bits = [r["category"] or "no category shown"]
    if r["neighborhood"]: bits.append(r["neighborhood"] + ("*" if r["neighborhood_source"] == "inferred" else ""))
    if r["rating"] != "": bits.append(f"★{r['rating']}" + (f" ({int(r['reviews']):,})" if r["reviews"] != "" else ""))
    if r["address"] and r["group"] in ("Personal", "Areas and towns"): bits.append(r["address"])
    if r["note"]: bits.append("“" + r["note"].replace("\n", " ↵ ") + "”")
    if r["status"]: bits.append("⚠ " + r["status"].upper())
    return f"- **{r['name']}** — " + " · ".join(bits)

def list_note(cfg, rows, meta):
    by = collections.defaultdict(list)
    for r in rows: by[r["group"]].append(r)
    closed = [r for r in rows if r["status"]]
    counts = ", ".join(f"{g} {len(by[g])}" for g in GROUPS if by[g])
    hc, rd = meta.get("header_count"), len(rows)
    gap = f" Google's header says {hc}; {hc - rd} not displayed by Google's list view (cannot be identified from the public page)." if hc and hc > rd else ""
    head = (f"---\ntitle: \"Google Maps list: {cfg['name']}\"\ntype: reference\ntags:\n- places\n- google-maps\n- {cfg.get('city', 'places').lower().replace(' ', '-')}\n"
            f"summary: \"{cfg['name']}: {rd} saved Google Maps places ({cfg.get('city', '')}), with category, neighborhood, {settings.OWNER_S} notes, ratings and closure flags; read {meta['read']}.\"\n"
            f"source: \"Google Maps public list {cfg['url']} (read {meta['read']} by autograph run google-maps)\"\nupdated: {meta['read']}\npermalink: {settings.PROJECT}/places/{cfg['slug']}\n---\n")
    body = (f"{settings.OWNER_S} Google Maps list **{cfg['name']}** ({cfg.get('owner_text', '')}) holds **{rd} places** as of {meta['read']}.{gap} It represents their taste for {cfg.get('city', 'this area')}: use it for recommendations and as a pool of places they already like. "
            f"Group counts: {counts}.\n\n")
    if closed: body += f"**Closed or flagged ({len(closed)}):** " + "; ".join(f"{r['name']} ({r['status'].lower()})" for r in closed) + ". Closed places are kept for history; do not recommend them.\n\n"
    body += (f"Line format: **name** — category · neighborhood (`*` = inferred, check before relying on it) · ★rating (reviews) · “{settings.OWNER_S} note verbatim, ↵ = line break” · ⚠ status. "
             f"Full fields (list, group, neighborhood_source, address): `data/places/{cfg['slug']}.csv`. Index: [[google-maps-lists]].\n")
    for g in GROUPS:
        if by[g]:
            body += f"\n## {g} ({len(by[g])})\n" + "\n".join(fmt_line(r) for r in by[g]) + "\n"
    return head + body

def index_note(cfgs, metas):
    rows = "\n".join(f"| [[{c['slug']}]] ({c['name']}) | {c.get('owner_text', '')} | {metas[c['slug']]['rendered']} | {metas[c['slug']].get('header_count') or ''} | {metas[c['slug']]['read']} | {c['url']} |" for c in cfgs if c["slug"] in metas)
    total = sum(m["rendered"] for m in metas.values())
    return f"""---
title: Google Maps saved places (index)
type: index
tags:
- places
- google-maps
summary: {settings.OWNER_S} Google Maps saved lists: where each note is, counts, last read, field meanings and how to use them for recommendations.
source: autograph run google-maps (weekly read of the public share links)
updated: {TODAY}
permalink: {settings.PROJECT}/places/google-maps-lists
---
{settings.OWNER_S} saved Google Maps places live in Autograph as one note per list ({total} places across {len(metas)} lists). They represent their taste and interests: use them for place recommendations (what kind of places they save, where, and their own notes), and prefer open places. Refreshed weekly from the lists' public share links; Google Maps stays the source of truth, change places there, not in these notes.

| Note | List owner | Places read | Google header | Last read | Source |
|---|---|---:|---:|---|---|
{rows}

- Full rows (searchable, one file per list): `data/places/<slug>.csv`. Recent additions, removals and closures: [[changes]]. Older read-only Google Sheet mirror (not updated by this process): see [[saved-places]].
- **Fields:** list; name (dropped pins show coordinates); category (Google's, a few filled by hand where Google shows none); group (Restaurants, Bars and wine, Cafes and bakeries, Culture, film and music, Shops, Wellness, gym and grooming, Parks and outdoors, Personal, Hotels, Areas and towns, Other, Closed/unknown); neighborhood (Google's list view does not show it, so it is stated in the list/note/address (`list`) or an inference (`inferred`, marked `*`, check before relying on it; blank = unknown); address (only for saved addresses, pins and areas); note ({settings.OWNER_S} own, verbatim); rating and reviews (Google, at read time); status (Permanently closed / Temporarily closed / Place no longer exists, blank = open).
- Closed places are flagged ⚠ and grouped under Closed/unknown when Google shows no category; do not recommend them. The flag is what Google shows for the *saved listing*: a place that moved, rebranded or reopened under a new listing can still show closed here, so check Maps before telling {settings.OWNER} a place is gone.
- **Counts:** Google's list header can be a place or two higher than what its list view shows; the difference is reported in each note.
- **Sensitive:** the Personal group holds saved home addresses and pins ({settings.OWNER_S} own and a few others). Do not repeat them outside the conversation that needs them.
- **Refresh:** weekly (Saturday 06:15, Pi cron, low priority). Neighborhoods and hand-filled categories come from `data/places/overrides/<slug>.tsv` and are never overwritten; new places have a blank neighborhood until someone adds one there.
- **Add a list:** `autograph run google-maps --add-list "Name" "<share link>" --city "<City>"` then run the script once (or wait for the weekly run). The share link is the `https://www.google.com/maps/placelists/list/...` URL (Share > anyone with the link).
"""

def changes_note(entries):
    head = (f"---\ntitle: Google Maps places changes\ntype: log\ntags:\n- places\nsummary: Places added to or removed from {settings.OWNER_S} Google Maps lists, and closures, by weekly read.\n"
            f"updated: {TODAY}\npermalink: {settings.PROJECT}/places/changes\n---\nNewest first. Added/removed are by place name; Google renames show as one removed and one added.\n")
    return head + "\n" + "\n".join(entries[:60]) + "\n"

def parse_changes(path):
    if not os.path.exists(path): return []
    t = open(path, encoding="utf-8").read().split("Google renames show as one removed and one added.\n", 1)[-1].strip()
    return [e.rstrip() for e in re.split(r"(?m)^(?=## )", t) if e.strip()]

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--only"); ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--raw-dir")
    ap.add_argument("--add-list", nargs=2, metavar=("NAME", "URL")); ap.add_argument("--slug"); ap.add_argument("--city", default=""); ap.add_argument("--owner", default="")
    a = ap.parse_args()
    cfgs = json.load(open(CFG, encoding="utf-8")) if os.path.exists(CFG) else []
    if a.add_list:
        name, url = a.add_list; slug = a.slug or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        if any(c["slug"] == slug for c in cfgs): sys.exit(f"slug {slug} already exists")
        cfgs.append({"slug": slug, "name": name, "url": url, "city": a.city, "owner_text": a.owner}); json.dump(cfgs, open(CFG, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
        print(f"added {slug}; optional neighborhoods go in data/places/overrides/{slug}.tsv; run the script to read it"); return 0
    os.makedirs(DATA, exist_ok=True); os.makedirs(NOTES, exist_ok=True)
    metas, events, failures = {}, [], []
    for c in cfgs:
        if a.only and c["slug"] != a.only: continue
        slug = c["slug"]; csvp = f"{DATA}/{slug}.csv"; prev_rows = read_csv(csvp); prev = {r["name"]: r for r in prev_rows}
        try:
            if a.raw_dir: res = json.load(open(f"{a.raw_dir}/{slug}.json", encoding="utf-8"))
            else:
                from . import scrape as places_scrape; res = places_scrape.read_list(c["url"])
        except Exception as e:
            failures.append(f"{c['name']}: read failed ({type(e).__name__}: {str(e)[:120]}); previous data kept"); continue
        n = len(res["items"]); prev_n = len(prev_rows)
        if n == 0 or (prev_n and n < 0.9 * prev_n):
            failures.append(f"{c['name']}: degraded read ({n} places vs {prev_n} last time; Google header {res.get('header_count')}); previous data kept"); continue
        ovr = load_overrides(slug); rows = [to_row(c["name"], it, ovr, prev) for it in res["items"]]
        hc = res.get("header_count"); short = (hc - n) if hc and hc > n else 0
        if short > max(3, int(0.02 * hc)): failures.append(f"{c['name']}: incomplete read ({n} of {hc}); data written but check")
        pk = {key(r): r for r in prev_rows}; nk = {key(r): r for r in rows}
        added = [r["name"] for k, r in nk.items() if k not in pk]; removed = [r["name"] for k, r in pk.items() if k not in nk]
        flips = [f"{r['name']}: {pk[k]['status'] or 'open'} -> {r['status'] or 'open'}" for k, r in nk.items() if k in pk and pk[k]["status"] != r["status"]]
        if prev_rows and (added or removed or flips):
            ev = f"## {TODAY} · {c['name']}\n"
            if added: ev += f"- Added ({len(added)}): " + "; ".join(added) + "\n"
            if removed: ev += f"- Removed ({len(removed)}): " + "; ".join(removed) + "\n"
            if flips: ev += f"- Status changed ({len(flips)}): " + "; ".join(flips) + "\n"
            events.append(ev)
        elif not prev_rows: events.append(f"## {TODAY} · {c['name']}\n- Baseline read: {n} places (Google header {hc}).\n")
        metas[slug] = {"rendered": n, "header_count": hc, "read": TODAY}
        if a.dry_run: print(f"[dry-run] {c['name']}: {n} places (header {hc}); +{len(added)} -{len(removed)} status changes {len(flips)}"); continue
        write_csv(csvp, rows); open(f"{NOTES}/{slug}.md", "w", encoding="utf-8").write(list_note(c, rows, {"read": TODAY, "header_count": hc}))
    if a.dry_run: [print("!", f) for f in failures]; return 0
    # metas for lists not read this run: take from their CSV/notes so the index stays complete
    for c in cfgs:
        if c["slug"] not in metas and os.path.exists(f"{DATA}/{c['slug']}.csv"):
            m = re.search(r"updated: (\d{4}-\d{2}-\d{2})", open(f"{NOTES}/{c['slug']}.md", encoding="utf-8").read()) if os.path.exists(f"{NOTES}/{c['slug']}.md") else None
            metas[c["slug"]] = {"rendered": len(read_csv(f"{DATA}/{c['slug']}.csv")), "header_count": None, "read": m.group(1) if m else "unknown"}
    if metas: open(f"{NOTES}/google-maps-lists.md", "w", encoding="utf-8").write(index_note(cfgs, metas))
    chp = f"{NOTES}/changes.md"; old = parse_changes(chp)
    for f in failures: events.append(f"## {TODAY} · refresh problem\n- {f}\n")
    if events or not os.path.exists(chp): open(chp, "w", encoding="utf-8").write(changes_note(events + old))
    print(f"{datetime.datetime.now().isoformat(timespec='seconds')} places refresh: {sum(m['rendered'] for m in metas.values())} places in {len(metas)} lists; events {len(events)}; problems {len(failures)}")
    return 1 if failures else 0

if __name__ == "__main__":
    sys.exit(main())
