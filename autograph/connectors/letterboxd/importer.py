#!/usr/bin/env python3
"""Build notes + tabular data from a Letterboxd export folder (no LLM). Idempotent; rewrites its own outputs only."""
from autograph.core import settings
import csv, re, os, sys, datetime, statistics, collections
from autograph.core import notes as common
SRC = os.environ.get("AUTOGRAPH_LETTERBOXD_DIR") or os.path.join(settings.SHARE, "letterboxd"); EX = SRC + "/export"
ROOT = settings.ROOT
TODAY = datetime.date.today().isoformat()
def slug(t, y): return "lb-" + re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-") + f"-{y}"
def rows(f):
    p = f"{EX}/{f}.csv"
    return list(csv.DictReader(open(p, encoding="utf-8"))) if os.path.exists(p) else []
def parse_txt(f):
    out = []
    p = f"{SRC}/{f}"
    if os.path.exists(p):
        for l in open(p, encoding="utf-8"):
            m = re.match(r"^(.*) \((\d{4})\)\s*$", l.strip())
            if m: out.append((m.group(1), m.group(2)))
    return out
films = {}
def f(t, y):
    k = (t, y)
    films.setdefault(k, dict(id=slug(t, y), title=t, year=y, watched=0, rating="", rated_on="", logged_on="", rewatch="", reviewed=0, on_watchlist=0, uri=""))
    return films[k]
for r in rows("watched"): x = f(r["Name"], r["Year"]); x.update(watched=1, logged_on=r["Date"], uri=r["Letterboxd URI"])
for t, y in parse_txt("watched.txt"): f(t, y)["watched"] = 1   # daily-refreshed list may be newer than the export
for r in rows("ratings"): x = f(r["Name"], r["Year"]); x.update(watched=1, rating=r["Rating"], rated_on=r["Date"], uri=x["uri"] or r["Letterboxd URI"])
for r in rows("diary"):
    x = f(r["Name"], r["Year"]); x["watched"] = 1
    if r.get("Rewatch"): x["rewatch"] = "yes"
reviews = [r for r in rows("reviews") if r.get("Review", "").strip()]
for r in reviews: f(r["Name"], r["Year"])["reviewed"] = 1
watchlist = {(r["Name"], r["Year"]): r for r in rows("watchlist")}
for t, y in parse_txt("watchlist.txt"): watchlist.setdefault((t, y), {"Date": "", "Letterboxd URI": ""})
for k, r in watchlist.items():
    if k in films and films[k]["watched"]: continue
    f(*k)["on_watchlist"] = 1; films[k]["uri"] = films[k]["uri"] or r.get("Letterboxd URI", "")
D = f"{ROOT}/data/letterboxd"; os.makedirs(D, exist_ok=True)
with open(f"{D}/films.csv", "w", newline="", encoding="utf-8") as fh:
    w = csv.writer(fh); w.writerow(["id", "title", "year", "watched", "rating", "rated_on", "logged_on", "rewatch", "reviewed", "on_watchlist", "letterboxd_uri"])
    for x in sorted(films.values(), key=lambda x: (x["title"].lower(), x["year"])): w.writerow([x["id"], x["title"], x["year"], x["watched"], x["rating"], x["rated_on"], x["logged_on"], x["rewatch"], x["reviewed"], x["on_watchlist"], x["uri"]])
with open(f"{D}/watchlist.csv", "w", newline="", encoding="utf-8") as fh:
    w = csv.writer(fh); w.writerow(["id", "title", "year", "added_on", "letterboxd_uri"])
    for (t, y), r in sorted(watchlist.items(), key=lambda kv: kv[0][0].lower()): w.writerow([slug(t, y), t, y, r.get("Date", ""), r.get("Letterboxd URI", "")])
# ---- stats
W = [x for x in films.values() if x["watched"]]; R = [x for x in W if x["rating"]]
rv = [float(x["rating"]) for x in R]
dec = lambda y: f"{int(y)//10*10}s"
bydec = collections.Counter(dec(x["year"]) for x in W if x["year"].isdigit())
decr = collections.defaultdict(list)
for x in R:
    if x["year"].isdigit(): decr[dec(x["year"])].append(float(x["rating"]))
dist = collections.Counter(rv)
byuri = {x["uri"]: x for x in films.values() if x["uri"]}
prof = rows("profile"); favs = []
if prof:
    for u in re.split(r",\s*", prof[0].get("Favorite Films", "")):
        if u in byuri: favs.append(byuri[u])
def lst(xs): return "\n".join(f"- {x['title']} ({x['year']}) {x['rating']}★" if x["rating"] else f"- {x['title']} ({x['year']})" for x in xs)
top5 = sorted([x for x in R if float(x["rating"]) == 5], key=lambda x: x["title"])
top45 = sorted([x for x in R if float(x["rating"]) == 4.5], key=lambda x: x["title"])
low = sorted([x for x in R if float(x["rating"]) <= 2], key=lambda x: (float(x["rating"]), x["title"]))
P = f"{ROOT}/projects/letterboxd"; os.makedirs(P, exist_ok=True)
def write(path, text): open(path, "w", encoding="utf-8").write(common.keep_permalink(path, text))
def note(name, title, summary, body, typ="note"):
    write(f"{P}/{name}", f"---\ntitle: {title}\ntype: {typ}\ntags: [letterboxd, film]\nsummary: {summary}\nsource: Letterboxd official export + daily scrape, built by autograph run letterboxd\nupdated: {TODAY}\nschema_version: 1\n---\n{body}\n")
avg = f"{statistics.mean(rv):.2f}" if rv else "n/a"
note("taste-profile.md", "Letterboxd taste profile", f"{settings.OWNER_S} film taste in numbers: counts, rating distribution, favourites, decades, top and bottom rated.",
f"""{settings.OWNER} has watched **{len(W)}** films and rated **{len(R)}** (mean **{avg}★**); **{len(watchlist)}** on the watchlist.

## Favourites (profile)
{lst(favs) or '- (none resolved)'}

## Rating distribution
{chr(10).join(f"- {k}★: {dist[k]}" for k in sorted(dist, reverse=True))}

## Release decade (watched / mean rating)
{chr(10).join(f"- {d}: {bydec[d]} films" + (f", mean {statistics.mean(decr[d]):.2f}★ (n={len(decr[d])})" if len(decr[d]) >= 5 else "") for d in sorted(bydec))}

## 5★ ({len(top5)})
{lst(top5)}

## 4.5★ ({len(top45)})
{lst(top45)}

## 2★ and below ({len(low)})
{lst(low)}

Full data: `data/letterboxd/films.csv`. Genres/directors are not in the export.""")
note("reviews.md", "Letterboxd reviews", f"{settings.OWNER_S} written Letterboxd reviews and notes, newest first.",
"\n\n".join(f"**{r['Name']} ({r['Year']})** {r.get('Rating','')}★ — {r['Date']}\n{r['Review'].strip()}" for r in sorted(reviews, key=lambda r: r["Date"], reverse=True)) or "(none)")
wd = collections.Counter(dec(y) for (t, y) in watchlist if y.isdigit())
note("watchlist.md", "Letterboxd watchlist", "Summary of the film watchlist; full list is in data/letterboxd/watchlist.csv.",
f"**{len(watchlist)}** films on the watchlist. By decade: " + ", ".join(f"{d} {wd[d]}" for d in sorted(wd)) + ".\n\nFull list with Letterboxd links: `data/letterboxd/watchlist.csv` (columns id,title,year,added_on,letterboxd_uri). Search it for a title rather than reading it all.")
note("how-it-refreshes.md", "How the Letterboxd data refreshes", "Where the Letterboxd data comes from and how it is kept current.",
"""- Source of truth: Letterboxd. Read-only copy of the account export on the server in the folder set by AUTOGRAPH_LETTERBOXD_DIR.
- Daily 04:23: `refresh.sh` re-scrapes public watched/watchlist pages (titles only). Ratings/reviews/diary come **only** from the official export (last: 2026-12-06), so new ratings appear after a fresh export (Letterboxd > Settings > Data > Export).
- Daily 04:50: `autograph run letterboxd` rebuilds these notes and `data/letterboxd/*.csv`; the git-sync timer pushes them.
- Writing to Letterboxd (adding to the watchlist, logging) is not part of this source.""", "guide")
write(f"{P}/_index.md", f"""---
title: Letterboxd index
type: index
summary: Film watching history, ratings, taste profile and watchlist.
updated: {TODAY}
---
- [[taste-profile]] — what films {settings.OWNER} likes: favourites, 5★ list, rating distribution, decades
- [[reviews]] — {settings.OWNER_S} written reviews, newest first
- [[watchlist]] — watchlist size and breakdown; full list in `data/letterboxd/watchlist.csv`
- [[how-it-refreshes]] — data sources, refresh schedule, what is not covered
- [[letterboxd-pi-project]] — how the Pi's ~/letterboxd folder, cron and Chromium write helper are set up
- [[letterboxd-ratings-reviews-todo]] — planned: daily cron that also pulls ratings and reviews
- Data: `data/letterboxd/films.csv` (all films, ratings, dates), `data/letterboxd/watchlist.csv`
""")
print(f"watched={len(W)} rated={len(R)} watchlist={len(watchlist)} reviews={len(reviews)} favs={len(favs)}")
