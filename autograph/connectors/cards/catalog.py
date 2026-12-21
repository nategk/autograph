"""The card catalog (AUTOGRAPH_CONFIG/cards/catalog.toml) and the reset periods its credits run on.

The catalog names cards by product and never holds a card or account number."""
from __future__ import annotations

import datetime as dt
import os
import re
from dataclasses import dataclass, field

from autograph.core import settings, toml

PATH = os.path.join(settings.CONFIG, "cards", "catalog.toml")
RESETS = ("monthly", "quarterly", "half-year", "calendar-year", "card-year", "card-renewal")


@dataclass
class Card:
    id: str
    product: str
    issuer: str = ""
    program: str = ""
    quicken: re.Pattern | None = None
    statement_text: re.Pattern | None = None
    email_text: re.Pattern | None = None
    mqd_per_dollar: float = 0.0
    renewal_month: int | None = None


@dataclass
class Credit:
    card: str
    name: str
    amount: float
    resets: str
    match: re.Pattern | None = None
    email: re.Pattern | None = None
    visible: bool = True
    enrolled: bool = True
    nudge: bool = True
    amount_by_month: dict = field(default_factory=dict)
    card_year_start: int | None = None

    @property
    def key(self) -> str:
        return f"{self.card}:{self.name}"

    def amount_for(self, day: dt.date) -> float:
        return float(self.amount_by_month.get(str(day.month), self.amount_by_month.get(day.month, self.amount)))


@dataclass
class Catalog:
    cards: dict
    credits: list
    sources: dict
    start: str
    mqd: dict
    dates: dict


def _rx(v):
    return re.compile(v, re.I) if v else None


def load(path: str | None = None) -> Catalog:
    path = path or PATH
    if not os.path.isfile(path):
        raise FileNotFoundError(f"no card catalog at {path} (copy examples/cards-catalog.toml there)")
    d = toml.load(path)
    cards = {}
    for cid, c in (d.get("card") or {}).items():
        cards[cid] = Card(cid, c.get("product", cid), c.get("issuer", ""), c.get("program", ""), _rx(c.get("quicken")),
                          _rx(c.get("statement_text")), _rx(c.get("email_text")), float(c.get("mqd_per_dollar") or 0),
                          c.get("renewal_month"))
    credits = []
    for c in d.get("credit") or []:
        if c.get("card") not in cards:
            raise ValueError(f"credit {c.get('name')!r} names an unknown card {c.get('card')!r}")
        if c.get("resets") not in RESETS:
            raise ValueError(f"credit {c.get('name')!r}: resets must be one of {', '.join(RESETS)}")
        credits.append(Credit(c["card"], c["name"], float(c.get("amount") or 0), c["resets"], _rx(c.get("match")),
                              _rx(c.get("email")), bool(c.get("visible", True)), bool(c.get("enrolled", True)),
                              bool(c.get("nudge", True)), dict(c.get("amount_by_month") or {}), c.get("card_year_start")))
    src = {k: (os.path.expanduser(v) if isinstance(v, str) and v.startswith("~") else
               [os.path.expanduser(x) for x in v] if isinstance(v, list) else v)
           for k, v in (d.get("sources") or {}).items()}
    return Catalog(cards, credits, src, (d.get("tracking") or {}).get("start", "2026-01"), d.get("mqd") or {},
                   d.get("dates") or {})


# ---------------------------------------------------------------- periods
def period(credit: Credit, day: dt.date) -> tuple[str, dt.date, dt.date] | None:
    """(label, first day, last day) of the reset period that holds `day`; None for credits tied to a renewal."""
    y, m = day.year, day.month
    r = credit.resets
    if r == "monthly":
        return f"{y}-{m:02d}", dt.date(y, m, 1), _month_end(y, m)
    if r == "quarterly":
        q = (m - 1) // 3
        return f"{y}-Q{q + 1}", dt.date(y, 3 * q + 1, 1), _month_end(y, 3 * q + 3)
    if r == "half-year":
        h = 0 if m <= 6 else 1
        return f"{y}-H{h + 1}", dt.date(y, 6 * h + 1, 1), _month_end(y, 6 * h + 6)
    if r == "calendar-year" or (r == "card-year" and not credit.card_year_start):
        return f"{y}", dt.date(y, 1, 1), dt.date(y, 12, 31)
    if r == "card-year":
        s = int(credit.card_year_start)
        sy = y if m >= s else y - 1
        end = dt.date(sy + 1, s, 1) - dt.timedelta(days=1)
        return f"{sy}-{s:02d} card year", dt.date(sy, s, 1), end
    return None


def _month_end(y: int, m: int) -> dt.date:
    return (dt.date(y + (m == 12), m % 12 + 1, 1)) - dt.timedelta(days=1)


def months(start: str, end_incl: dt.date) -> list[str]:
    y, m = map(int, start.split("-"))
    out = []
    while (y, m) <= (end_incl.year, end_incl.month):
        out.append(f"{y}-{m:02d}")
        y, m = (y + (m == 12), m % 12 + 1)
    return out
