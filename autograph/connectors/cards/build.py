"""`autograph run cards`: rebuild the card store from Quicken, the mail indexes and the Statements folder.

Writes AUTOGRAPH_SHARE/cards/cards.db (mode 600) and nothing else: no notes, nothing in the data folder, no network.
Card and account numbers are never stored: statements and emails are matched to a card through the digits at the end
of its Quicken account name, held in memory for the run only."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

from autograph.core import settings

from . import catalog as C
from . import sources as S

STORE = Path(settings.SHARE) / "cards" / "cards.db"
NUDGE_DAYS = {"monthly": 10, "quarterly": 21, "half-year": 31, "calendar-year": 45, "card-year": 45}
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}
PAYMENT = re.compile(r"\b(payment|autopay|transfer)\b", re.I)


def _num(s: str) -> int:
    return int(s.replace(",", ""))


def _ymd(m, d, y) -> dt.date | None:
    y = int(y)
    try:
        return dt.date(y + 2000 if y < 100 else y, int(m), int(d))
    except ValueError:
        return None


def is_transfer(t: dict) -> bool:
    return bool(t.get("target")) or (t.get("category") or "") in ("Transfer", "Credit Card Payment") \
        or bool(PAYMENT.search(t.get("payee") or ""))


# ---------------------------------------------------------------- benefits
def credit_uses(cat: C.Catalog, txns: dict, emails: list, today: dt.date) -> list[dict]:
    """Every credit posting found, from Quicken first and Amex 'You've earned' emails for what Quicken lacks yet."""
    uses = []
    by_card = {}
    for cr in cat.credits:
        by_card.setdefault(cr.card, []).append(cr)
    for cid, rows in txns.items():
        for t in rows:
            if t["amount"] <= 0 or is_transfer(t):
                continue
            cr = next((c for c in by_card.get(cid, []) if c.match and c.match.search(t["text"])), None)
            if cr:
                p = C.period(cr, t["date"])
                uses.append({"credit": cr.key, "period": p[0] if p else None, "date": t["date"].isoformat(),
                             "amount": t["amount"], "source": "quicken"})
    have = {(u["credit"], u["period"]) for u in uses}
    for m in emails:
        if not re.search(r"earned an? .*credit", m["subject"], re.I):
            continue
        card = next((c for c in cat.cards.values() if c.email_text and c.email_text.search(m["body"])), None)
        if card is None:
            continue
        cr = next((c for c in by_card.get(card.id, []) if c.email and c.email.search(m["subject"] + " " + m["body"][:600])), None)
        if cr is None:
            continue
        p = C.period(cr, m["date"])
        if p and (cr.key, p[0]) not in have:
            amt = re.search(r"earned an? \$([\d,]+(?:\.\d\d)?)", m["body"])
            uses.append({"credit": cr.key, "period": p[0], "date": m["date"].isoformat(),
                         "amount": float(amt.group(1).replace(",", "")) if amt else None, "source": "email (not in Quicken yet)"})
            have.add((cr.key, p[0]))
    return uses


def benefits(cat: C.Catalog, uses: list, today: dt.date) -> list[dict]:
    out = []
    for cr in cat.credits:
        p = C.period(cr, today)
        row = {"card": cat.cards[cr.card].product, "card_id": cr.card, "credit": cr.name, "resets": cr.resets,
               "amount": cr.amount_for(today), "visible_on_statement": cr.visible, "enrolled": cr.enrolled,
               "nudge": cr.nudge}
        mine = [u for u in uses if u["credit"] == cr.key]
        row["used_this_year"] = round(sum(u["amount"] or 0 for u in mine if u["date"][:4] == str(today.year)), 2)
        row["history"] = [{"period": u["period"], "date": u["date"], "amount": u["amount"], "source": u["source"]}
                          for u in sorted(mine, key=lambda u: u["date"]) if u["date"][:4] >= str(today.year - 1)]
        if p:
            used = sum(u["amount"] or cr.amount_for(today) for u in mine if u["period"] == p[0])
            row.update(period=p[0], period_ends=p[2].isoformat(), days_left=(p[2] - today).days,
                       used=round(used, 2), left=round(max(cr.amount_for(today) - used, 0), 2) if cr.amount else None)
            if not cr.visible:
                row["note"] = "Not on statements (an in-app balance or subscription): check the app."
            if cr.resets == "card-year" and not cr.card_year_start:
                row["note"] = "Card anniversary not set in the catalog: counted as the calendar year."
        else:
            rm = cat.cards[cr.card].renewal_month
            row["note"] = (f"Issued at card renewal ({dt.date(2000, rm, 1):%B})." if rm else
                           "Issued at card renewal; renewal month not set in the catalog.")
        out.append(row)
    return out


# ---------------------------------------------------------------- statements
CLOSING = [
    re.compile(r"Opening/Closing Date[\s\S]{0,80}?\d{2}/\d{2}/\d{2,4}\s*-\s*(\d{2})/(\d{2})/(\d{2,4})"),
    re.compile(r"(?<!Opening/)Closing Date\s+(\d{2})/(\d{2})/(\d{2,4})"),
    re.compile(r"Statement Closing Date:?\s*(\d{2})/(\d{2})/(\d{2,4})", re.I),
]
ISSUER = re.compile(r"American Express|\bAmex\b|Sapphire|Delta SkyMiles|Chase Card|chase\.com/cardhelp", re.I)
FILE_DATE = re.compile(r"(?<!\d)(20\d{2})[-_ ]?(0[1-9]|1[0-2])(?:[-_ ]?([0-3]\d))?(?!\d)")


def identify(f: dict, cat: C.Catalog, digits: dict) -> str | None:
    """Which card a statement belongs to: the product named near the top (most specific pattern first), else the
    account-ending digits read off the Quicken account names."""
    head = f["text"][:3000]
    first = head[:300]
    order = sorted(cat.cards.values(), key=lambda c: -len(c.statement_text.pattern) if c.statement_text else 0)
    for c in order:
        if c.statement_text and c.statement_text.search(first):
            return c.id
    for c in order:
        if c.statement_text and c.statement_text.search(head):
            return c.id
    hay = f["path"] + "\n" + head
    for cid, ds in digits.items():
        for d in ds:
            if re.search(rf"(?<!\d){d}(?!\d)", hay):
                return cid
    return None


def statement_month(f: dict) -> tuple[str | None, str]:
    for rx in CLOSING:
        m = rx.search(f["text"][:6000])
        if m:
            d = _ymd(*m.groups())
            if d:
                return f"{d.year}-{d.month:02d}", "closing date"
    m = FILE_DATE.search(Path(f["path"]).name) or FILE_DATE.search(f["path"])
    if m:
        return f"{m.group(1)}-{m.group(2)}", "file name"
    return None, ""


def statements(cat: C.Catalog, files: list, emails: list, digits: dict, today: dt.date) -> dict:
    last_due = dt.date(today.year, today.month, 1) - dt.timedelta(days=1)       # statements for last month are due on the 1st
    expected = C.months(cat.start, last_due)
    have: dict = {cid: {} for cid in cat.cards}
    unmatched = []
    for f in files:
        if f["ext"] != "pdf":
            continue
        month, how = statement_month(f)
        if not month or month < cat.start:
            continue
        cid = identify(f, cat, digits)
        if cid is None:
            if not ISSUER.search(f["path"] + "\n" + f["text"][:400]):
                continue                                          # a bank, brokerage or tax file: not tracked here
            unmatched.append({"file": f["path"], "month": month,
                              "why": "text not extracted yet" if f["status"] != "indexed" else "card not recognised"})
            continue
        have[cid].setdefault(month, []).append({"file": f["path"], "month_from": how})
    ready: dict = {cid: {} for cid in cat.cards}
    for m in emails:
        s = re.search(r"Your (\w+) (\d{4}) statement is ready", m["subject"], re.I)
        if not s or s.group(1).lower() not in MONTHS:
            continue
        month = f"{s.group(2)}-{MONTHS[s.group(1).lower()]:02d}"
        e = re.search(r"Account ending:?\s*(\d{4,5})", m["body"])
        cid = next((c for c, ds in digits.items() if e and e.group(1) in ds), None)
        if cid:
            ready[cid].setdefault(month, m["date"].isoformat())
    out = {"tracking_from": cat.start, "expected_through": expected[-1] if expected else None, "cards": [],
           "unmatched_files": unmatched}
    for cid, card in cat.cards.items():
        missing = [mo for mo in expected if mo not in have[cid]]
        out["cards"].append({
            "card": card.product, "card_id": cid,
            "in_folder": sorted(have[cid]), "latest_in_folder": max(have[cid]) if have[cid] else None,
            "missing": missing,
            "missing_but_issued": [mo for mo in missing if mo in ready[cid]],
            "issued_not_yet_due": sorted(mo for mo in ready[cid] if mo > (expected[-1] if expected else "")),
            "files": {mo: [x["file"] for x in v] for mo, v in sorted(have[cid].items())},
        })
    return out


# ---------------------------------------------------------------- points
def points(cat: C.Catalog, files: list, emails: list, digits: dict) -> list[dict]:
    readings = []
    for f in files:
        if f["ext"] != "pdf" or not f["text"]:
            continue
        t = f["text"]
        m = re.search(r"Membership Rewards®?\s*Points\s*Available and Pending as of\s*(\d{2})/(\d{2})/(\d{2,4})\s*([\d,]+)", t)
        if m:
            readings.append({"program": "Membership Rewards", "value": _num(m.group(4)),
                             "as_of": (_ymd(*m.groups()[:3]) or dt.date.min).isoformat(), "source": f"statement {f['path']}"})
        if "ULTIMATE REWARDS" in t.upper():
            ur = _ultimate_rewards(t)
            month, _ = statement_month(f)
            if ur is not None:
                readings.append({"program": "Ultimate Rewards", "value": ur, "as_of": f"{month}-28" if month else "",
                                 "source": f"statement {f['path']}"})
    for m in emails:
        head = m["body"][:2500]
        if "delta" in m["from"]:
            mi = re.search(r"(?<![\d$])(\d{1,3}(?:,\d{3})+|\d{4,7})\s*(?:SkyMiles\s*)?(?:miles|mi)\b", head, re.I)
            if mi:
                readings.append({"program": "SkyMiles", "value": _num(mi.group(1)), "as_of": m["date"].isoformat(),
                                 "source": f"Delta email: {m['subject'][:80]}"})
            lv = re.search(r"\b(Silver|Gold|Platinum|Diamond)\s+Medallion", head)
            if lv:
                readings.append({"program": "Medallion level", "value": lv.group(1), "as_of": m["date"].isoformat(),
                                 "source": f"Delta email: {m['subject'][:80]}"})
        elif "hilton" in m["from"]:
            hp = re.search(r"(?i)(?:points? balance|total points|you have)[:\s]*([\d,]{3,})|([\d,]{3,})\s*(?:Hilton Honors\s*)?points? (?:balance|available)", head)
            if hp:
                readings.append({"program": "Hilton Honors", "value": _num(hp.group(1) or hp.group(2)),
                                 "as_of": m["date"].isoformat(), "source": f"Hilton email: {m['subject'][:80]}"})
    return readings


def _ultimate_rewards(t: str) -> int | None:
    """Chase prints the rewards labels ("Previous points balance", "+ 3 Points per $1 ...", "- Points redeemed ...")
    and, a little further on, a column with one number per label. Pair them up and add with each label's sign. The
    total is returned only when it is also printed on the statement, as a check."""
    lab = re.search(r"Total points available for\s*redemption\s*([\d,]+)", t)
    if lab:
        return _num(lab.group(1))
    i = t.find("Previous points balance")
    if i < 0:
        return None
    lines = [x.strip() for x in t[i:i + 1500].splitlines() if x.strip()]
    signs = [1]
    for x in lines[1:]:
        if x[:1] in "+-" and not re.fullmatch(r"[+-]?\$?[\d,.]+", x):
            signs.append(-1 if x[0] == "-" else 1)
        else:
            break
    for k in range(len(signs), len(lines) - len(signs) + 1):
        run = lines[k:k + len(signs)]
        if all(re.fullmatch(r"[\d,]+", x) for x in run) and max(_num(x) for x in run) > 31:   # not calendar days
            total = sum(sg * _num(x) for sg, x in zip(signs, run))
            if total > 0 and re.search(rf"(?<![\d,]){total:,}(?![\d,])", t[i:]):
                return total
    return None


def latest_points(readings: list, history: list, today: dt.date) -> list[dict]:
    out = {}
    for r in sorted(readings + history, key=lambda r: r["as_of"]):
        out[r["program"]] = dict(r)
    for r in out.values():
        try:
            r["stale"] = (today - dt.date.fromisoformat(r["as_of"][:10])).days > 62
        except ValueError:
            r["stale"] = True
    return list(out.values())


# ---------------------------------------------------------------- MQD
DELTA_FARE = re.compile(r"DELTA AIR", re.I)


def mqd(cat: C.Catalog, txns: dict, today: dt.date) -> dict:
    cfg = cat.mqd
    year = int(cfg.get("year") or today.year)
    conf = cfg.get("confirmed") or {}
    since = dt.date.fromisoformat(conf["date"]) + dt.timedelta(days=1) if conf.get("date") else dt.date(year, 1, 1)
    spend, flights = {}, 0.0
    for cid, rows in txns.items():
        net = 0.0
        for t in rows:
            if t["date"].year != year or t["date"] < since or is_transfer(t):
                continue
            credit = any(c.card == cid and c.match and c.match.search(t["text"]) for c in cat.credits)
            if not credit:
                net -= t["amount"]
            if DELTA_FARE.search(t["text"]):
                flights -= t["amount"]
        rate = cat.cards[cid].mqd_per_dollar
        if rate:
            spend[cat.cards[cid].product] = {"net_spend": round(net, 2), "mqd": round(net * rate)}
    card_mqd = sum(v["mqd"] for v in spend.values())
    base = float(conf.get("value")) if conf.get("value") is not None else float(cfg.get("headstart") or 0)
    est = round(base + card_mqd + max(flights, 0))
    target = int(cfg.get("target") or 15000)
    return {"year": year, "for_status_year": year + 1, "target": target, "estimate": est,
            "left_to_target": max(target - est, 0),
            "parts": {("confirmed in the Delta app " + conf["date"]) if conf.get("date") else "MQD Headstart": base,
                      "card spend": card_mqd, "Delta charges on these cards (fares incl. taxes, approximate)": round(max(flights, 0))},
            "spend_by_card": spend, "counted_since": since.isoformat(),
            "note": "Estimate. Flight MQDs use Delta charges on the cards (taxes included, Chase Travel bookings "
                    "missed) until Delta receipts reach the Gmail index. Confirm against the Delta app and set "
                    "[mqd] confirmed in the catalog."}


# ---------------------------------------------------------------- nudges
def nudges(bens: list, stm: dict, today: dt.date) -> list[str]:
    """Credits about to reset with money left, one line each. Credits not used at all this year, and in-app credits the
    statements can't show, are folded into one line each so the brief stays short."""
    out, idle, app = [], [], []
    for b in bens:
        if not b.get("period") or not b["nudge"] or not b["enrolled"] or not b["amount"]:
            continue
        if not (b["left"] and b["days_left"] <= NUDGE_DAYS.get(b["resets"], 0)):
            continue
        ends = dt.date.fromisoformat(b["period_ends"])
        if not b["visible_on_statement"]:
            app.append(f"{b['credit']} ({b['card']}, {_money(b['left'])})")
            continue
        if b["used_this_year"] == 0 and b["resets"] != "card-year":
            idle.append(f"{b['credit']} {_money(b['left'])} ({b['card']})")
            continue
        part = "" if b["left"] == b["amount"] else f" of {_money(b['amount'])}"
        out.append(f"{_money(b['left'])}{part} {b['credit']} credit unused on {b['card']}, resets {ends:%b} {ends.day}")
    if app:
        out.append("Check the apps before they reset: " + ", ".join(app))
    if idle:
        out.append(f"Not used at all in {today.year} (set nudge = false in the catalog to hide): " + ", ".join(idle))
    last = stm.get("expected_through")
    due = [c["card"] for c in stm["cards"] if last in c["missing"]]
    if due:
        out.append(f"Statements for {dt.date.fromisoformat(last + '-01'):%B %Y} not in the Statements folder yet: {', '.join(due)}")
    return out


def _money(v: float) -> str:
    return f"${v:,.2f}".replace(".00", "")


# ---------------------------------------------------------------- store
def save(snapshot: dict, readings: list):
    STORE.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(STORE.parent, 0o700)
    con = sqlite3.connect(STORE)
    try:
        os.chmod(STORE, 0o600)
        con.executescript("CREATE TABLE IF NOT EXISTS snapshot(k TEXT PRIMARY KEY, v TEXT, built TEXT);"
                          "CREATE TABLE IF NOT EXISTS points(program TEXT, value TEXT, as_of TEXT, source TEXT, "
                          "UNIQUE(program, as_of, source));")
        built = dt.datetime.now().astimezone().isoformat(timespec="minutes")
        for k, v in snapshot.items():
            con.execute("INSERT OR REPLACE INTO snapshot VALUES(?,?,?)", (k, json.dumps(v, default=str), built))
        for r in readings:
            con.execute("INSERT OR IGNORE INTO points VALUES(?,?,?,?)", (r["program"], str(r["value"]), r["as_of"], r["source"]))
        con.commit()
    finally:
        con.close()


def history() -> list[dict]:
    if not STORE.is_file():
        return []
    con = S.ro(str(STORE))
    try:
        return [{"program": p, "value": int(v) if v.isdigit() else v, "as_of": a, "source": s}
                for p, v, a, s in con.execute("SELECT program, value, as_of, source FROM points")]
    except sqlite3.Error:
        return []


def run(today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    cat = C.load()
    src = cat.sources
    data, q_as_of = S.quicken_snapshot(src.get("quicken_backups") or os.path.join(settings.SHARE, "quicken", "backups"))
    con = S.ro(str(data), immutable=True)
    accts = S.quicken_accounts(con)
    since = dt.date(min(int(cat.start[:4]), today.year) - 1, 1, 1)
    txns, digits, latest = {}, {}, {}
    for cid, card in cat.cards.items():
        mine = [a for a in accts if card.quicken and card.quicken.search(a["name"] or "")]
        if not mine:
            continue
        txns[cid] = [t for a in mine for t in S.quicken_transactions(con, a["id"], since)]
        digits[cid] = {d for a in mine for d in [S.trailing_digits(a["name"])] if d}
        latest[card.product] = max((t["date"] for t in txns[cid]), default=None)
    con.close()
    emails = S.mail(src.get("mail_dbs") or [], since, ["%americanexpress%", "%chase.com%", "%delta.com%", "%hilton%"])
    files = S.statement_files(src.get("files_db") or "", src.get("statements_prefix") or "")
    uses = credit_uses(cat, txns, emails, today)
    bens = benefits(cat, uses, today)
    stm = statements(cat, files, emails, digits, today)
    readings = points(cat, files, emails, digits)
    pts = latest_points(readings, history(), today)
    snap = {
        "as_of": {"built": today.isoformat(), "quicken": q_as_of,
                  "quicken_latest_transaction": {k: v.isoformat() if v else None for k, v in latest.items()},
                  "mail_indexes": S.mail_status(src.get("mail_dbs") or []),
                  "statement_files_seen": len(files)},
        "cards_missing_in_quicken": [c.product for cid, c in cat.cards.items() if cid not in txns],
        "benefits": bens, "statements": stm, "points": pts, "mqd": mqd(cat, txns, today),
        "dates": cat.dates,
    }
    snap["nudges"] = nudges(bens, stm, today)
    save(snap, readings)
    return snap


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    today = dt.date.fromisoformat(args[args.index("--today") + 1]) if "--today" in args else None
    snap = run(today)
    miss = sum(len(c["missing"]) for c in snap["statements"]["cards"])
    print(f"cards: {len(snap['benefits'])} credits, {len(snap['nudges'])} nudges, {miss} statement months missing, "
          f"{len(snap['points'])} points readings; Quicken backup {snap['as_of']['quicken']['saved']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
