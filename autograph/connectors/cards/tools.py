"""MCP tools for card benefits, points, the Medallion estimate, statements and nudges. Read-only, over the store that
`autograph run cards` builds in AUTOGRAPH_SHARE/cards/cards.db; the hub serves them behind the read permission."""
from __future__ import annotations

import json

from autograph.core import mcp, settings

from . import build
from . import sources as S

AS_OF = (" Built daily from the newest Quicken copy, the local mail indexes and the Statements folder; `as_of` says "
         "how fresh each source is. Credits post days after the purchase, so a recent one may not show yet.")
CARD = {"type": "string", "description": "Part of a card name, e.g. Platinum, Reserve, Sapphire. Default: every card."}


def _snap(*keys):
    if not build.STORE.is_file():
        raise RuntimeError("The card store has not been built yet (autograph run cards).")
    con = S.ro(str(build.STORE))
    try:
        rows = dict(con.execute("SELECT k, v FROM snapshot").fetchall())
        built = con.execute("SELECT MAX(built) FROM snapshot").fetchone()[0]
    finally:
        con.close()
    out = {"built": built, "as_of": json.loads(rows.get("as_of", "{}"))}
    for k in keys:
        out[k] = json.loads(rows.get(k, "null"))
    return out


def _cards(rows, card, key="card"):
    if not card:
        return rows
    c = card.lower()
    return [r for r in rows if c in (r.get(key) or "").lower() or c in (r.get("card_id") or "")]


def benefits(a):
    s = _snap("benefits")
    rows = _cards(s.pop("benefits"), a.get("card"))
    if not a.get("include_history"):
        for r in rows:
            r.pop("history", None)
    if not a.get("include_skipped"):
        rows = [r for r in rows if r["enrolled"] and r["nudge"]]
    s["credits"] = rows
    return s


def points(a):
    s = _snap("points")
    return s


def mqd(a):
    return _snap("mqd")


def statements(a):
    s = _snap("statements")
    st = s["statements"]
    st["cards"] = _cards(st["cards"], a.get("card"))
    if not a.get("include_files"):
        for c in st["cards"]:
            c.pop("files", None)
    return s


def nudges(a):
    return _snap("nudges")


TOOLS = [
    mcp.tool("cards_benefits", "Card credits used and left",
             f"{settings.OWNER_S} credit card benefits: for each credit, the current reset period, what was used, "
             "what is left and when it resets." + AS_OF,
             {"card": CARD, "include_history": {"type": "boolean", "description": "Every posting since last year."},
              "include_skipped": {"type": "boolean", "description": "Also credits marked not enrolled or skipped."}}),
    mcp.tool("cards_points", "Points and miles balances",
             "Latest Membership Rewards, Ultimate Rewards, SkyMiles, Hilton Honors and Medallion readings, each with "
             "the date and the statement or email it came from." + AS_OF, {}),
    mcp.tool("cards_mqd", "Medallion MQD estimate",
             "Estimated Medallion Qualifying Dollars this year toward the status target: headstart, card spend and "
             "Delta charges, with what is left." + AS_OF, {}),
    mcp.tool("cards_statements", "Statement tracker",
             "Which monthly card statements are in the Statements folder since tracking began, which months are "
             "missing (oldest first), and which the issuer has already sent." + AS_OF,
             {"card": CARD, "include_files": {"type": "boolean", "description": "List the file for each month."}}),
    mcp.tool("cards_nudges", "Card nudges",
             "Short lines for the morning brief: credits about to reset unused, and last month's statements not yet in "
             "the folder." + AS_OF, {}),
]

HANDLERS = {"cards_benefits": benefits, "cards_points": points, "cards_mqd": mqd,
            "cards_statements": statements, "cards_nudges": nudges}
