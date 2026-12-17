"""Runtime discovery of the parts of Quicken's Core Data schema that move between files.

Z_ENT numbers and the user-tag join table name differ per database, so look them up.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

CORE_DATA_EPOCH = 978307200  # 2001-01-01 UTC in Unix seconds


@dataclass
class Schema:
    tables: set[str]
    columns: dict[str, set[str]]
    entities: dict[str, int]
    usertag_table: str | None = None
    usertag_entry_col: str | None = None
    usertag_tag_col: str | None = None
    notes: list[str] = field(default_factory=list)

    def ent(self, name: str) -> int | None:
        return self.entities.get(name)

    def has(self, table: str, col: str) -> bool:
        return col in self.columns.get(table, set())


REQUIRED = {
    "ZACCOUNT": {"Z_PK", "ZNAME"},
    "ZTRANSACTION": {"Z_PK", "Z_ENT", "ZACCOUNT", "ZPOSTEDDATE", "ZAMOUNT"},
    "ZCASHFLOWTRANSACTIONENTRY": {"Z_PK", "ZPARENT", "ZCATEGORYTAG", "ZAMOUNT"},
    "ZTAG": {"Z_PK", "Z_ENT", "ZNAME"},
    "ZUSERPAYEE": {"Z_PK", "ZNAME"},
}


def discover(con: sqlite3.Connection) -> Schema:
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    columns = {t: {r[1] for r in con.execute(f'PRAGMA table_info("{t}")')} for t in tables}
    entities: dict[str, int] = {}
    if "Z_PRIMARYKEY" in tables:
        entities = {n: e for e, n in con.execute("SELECT Z_ENT, Z_NAME FROM Z_PRIMARYKEY")}
    s = Schema(tables=tables, columns=columns, entities=entities)

    for t in sorted(tables):
        if t.startswith("Z_") and t.endswith("USERTAGS"):
            cols = columns[t]
            entry = next((c for c in cols if c.endswith("CASHFLOWTRANSACTIONENTRIES")), None)
            tag = next((c for c in cols if c.endswith("USERTAGS")), None)
            if entry and tag:
                s.usertag_table, s.usertag_entry_col, s.usertag_tag_col = t, entry, tag
                break

    for t, need in REQUIRED.items():
        missing = need - columns.get(t, set())
        if t not in tables:
            s.notes.append(f"missing table {t}")
        elif missing:
            s.notes.append(f"{t} missing columns {sorted(missing)}")
    if s.usertag_table is None:
        s.notes.append("no user-tag join table found; tags unavailable")
    return s


def live_clause(schema: Schema, table: str, alias: str) -> str:
    """Core Data soft deletes: ZDELETIONCOUNT > 0 marks a tombstone on some files."""
    return f"COALESCE({alias}.ZDELETIONCOUNT, 0) = 0" if schema.has(table, "ZDELETIONCOUNT") else "1=1"
