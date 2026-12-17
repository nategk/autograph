"""Read-only queries over a snapshot of a Quicken for Mac database."""
from __future__ import annotations

import datetime as dt
import re
import sqlite3
from decimal import Decimal
from pathlib import Path

from .schema import CORE_DATA_EPOCH, Schema, discover, live_clause

_SELECT_ONLY = re.compile(r"^\s*(with|select)\b", re.I)
_FORBIDDEN = re.compile(r"\b(insert|update|delete|drop|alter|create|replace|attach|detach|pragma|vacuum|reindex)\b", re.I)


def to_date(ts) -> str | None:
    if ts is None:
        return None
    return dt.datetime.fromtimestamp(float(ts) + CORE_DATA_EPOCH, dt.timezone.utc).date().isoformat()


def from_date(day: str) -> float:
    d = dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc)
    return d.timestamp() - CORE_DATA_EPOCH


def money(v) -> str | None:
    return None if v is None else str(Decimal(str(v)).quantize(Decimal("0.01")))


class QuickenReader:
    """Opens a *copy* of the data file read-only (immutable), never the live file."""

    def __init__(self, data_path: str | Path):
        p = Path(data_path).resolve()
        uri = f"file:{p}?mode=ro&immutable=1"
        self.con = sqlite3.connect(uri, uri=True, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA query_only = ON")
        self.schema: Schema = discover(self.con)
        if "ZACCOUNT" not in self.schema.tables:
            raise RuntimeError("not a readable Quicken database (no ZACCOUNT table); it may be encrypted")

    def close(self):
        self.con.close()

    # -- lookups -------------------------------------------------------------
    def _category_paths(self) -> dict[int, str]:
        rows = {r["Z_PK"]: r for r in self.con.execute("SELECT Z_PK, ZNAME, ZPARENTCATEGORY FROM ZTAG")} \
            if self.schema.has("ZTAG", "ZPARENTCATEGORY") else \
            {r["Z_PK"]: r for r in self.con.execute("SELECT Z_PK, ZNAME, NULL AS ZPARENTCATEGORY FROM ZTAG")}
        out: dict[int, str] = {}
        for pk in rows:
            parts, cur, seen = [], pk, set()
            while cur is not None and cur in rows and cur not in seen:
                seen.add(cur)
                parts.append(rows[cur]["ZNAME"] or "?")
                cur = rows[cur]["ZPARENTCATEGORY"]
            out[pk] = ":".join(reversed(parts))
        return out

    # -- public API ----------------------------------------------------------
    def accounts(self, include_closed: bool = False) -> list[dict]:
        s = self.schema
        cols = ["a.Z_PK AS id", "a.ZNAME AS name"]
        for c, alias in (("ZTYPENAME", "type"), ("ZCURRENCY", "currency"), ("ZCLOSED", "closed"), ("ZACTIVE", "active")):
            cols.append(f"a.{c} AS {alias}" if s.has("ZACCOUNT", c) else f"NULL AS {alias}")
        where = [live_clause(s, "ZACCOUNT", "a")]
        if not include_closed and s.has("ZACCOUNT", "ZCLOSED"):
            where.append("COALESCE(a.ZCLOSED,0)=0")
        bal = ("(SELECT ROUND(SUM(t.ZAMOUNT),2) FROM ZTRANSACTION t WHERE t.ZACCOUNT=a.Z_PK AND "
               + live_clause(s, "ZTRANSACTION", "t") + ") AS balance")
        sql = f"SELECT {', '.join(cols)}, {bal} FROM ZACCOUNT a WHERE {' AND '.join(where)} ORDER BY a.ZNAME"
        out = []
        for r in self.con.execute(sql):
            d = dict(r)
            d["balance"] = money(d["balance"])
            d["closed"] = bool(d["closed"]) if d["closed"] is not None else None
            d.pop("active", None)
            out.append(d)
        return out

    def categories(self) -> list[dict]:
        s = self.schema
        ent = s.ent("CategoryTag")
        paths = self._category_paths()
        where = [live_clause(s, "ZTAG", "g")]
        if ent is not None:
            where.append(f"g.Z_ENT={ent}")
        hidden = "g.ZHIDDEN" if s.has("ZTAG", "ZHIDDEN") else "0"
        sql = f"SELECT g.Z_PK AS id, {hidden} AS hidden FROM ZTAG g WHERE {' AND '.join(where)}"
        return sorted(({"id": r["id"], "path": paths.get(r["id"]), "hidden": bool(r["hidden"])}
                       for r in self.con.execute(sql)), key=lambda d: d["path"] or "")

    def tags(self) -> list[dict]:
        ent = self.schema.ent("UserTag")
        if ent is None:
            return []
        sql = f"SELECT Z_PK AS id, ZNAME AS name FROM ZTAG g WHERE Z_ENT={ent} AND {live_clause(self.schema, 'ZTAG', 'g')} ORDER BY ZNAME"
        return [dict(r) for r in self.con.execute(sql)]

    def transactions(self, start: str | None = None, end: str | None = None, account: str | None = None,
                     payee: str | None = None, category: str | None = None, text: str | None = None,
                     limit: int = 200) -> list[dict]:
        """Cash-flow transactions with their splits. Dates are YYYY-MM-DD, end inclusive."""
        s = self.schema
        paths = self._category_paths()
        where = [live_clause(s, "ZTRANSACTION", "t")]
        args: list = []
        ent = s.ent("CashFlowTransaction")
        if ent is not None:
            where.append("t.Z_ENT=?"); args.append(ent)
        if start:
            where.append("t.ZPOSTEDDATE >= ?"); args.append(from_date(start))
        if end:
            where.append("t.ZPOSTEDDATE < ?"); args.append(from_date(end) + 86400)
        if account:
            where.append("a.ZNAME LIKE ?"); args.append(f"%{account}%")
        if payee:
            where.append("p.ZNAME LIKE ?"); args.append(f"%{payee}%")
        if text:
            where.append("(t.ZNOTE LIKE ? OR p.ZNAME LIKE ?)"); args += [f"%{text}%"] * 2
        sql = (
            "SELECT t.Z_PK AS id, t.ZPOSTEDDATE AS posted, t.ZAMOUNT AS amount, "
            + ("t.ZNOTE" if s.has("ZTRANSACTION", "ZNOTE") else "NULL") + " AS memo, "
            "a.ZNAME AS account, p.ZNAME AS payee, p.Z_PK AS payee_id "
            "FROM ZTRANSACTION t LEFT JOIN ZACCOUNT a ON a.Z_PK=t.ZACCOUNT "
            "LEFT JOIN ZUSERPAYEE p ON p.Z_PK=t.ZUSERPAYEE "
            f"WHERE {' AND '.join(where)} ORDER BY t.ZPOSTEDDATE DESC, t.Z_PK DESC"
        )
        txns = []
        for r in self.con.execute(sql, args):
            d = dict(r)
            d["date"] = to_date(d.pop("posted"))
            d["amount"] = money(d["amount"])
            d["splits"] = self._splits(d["id"], paths)
            if category and not any(category.lower() in (sp["category"] or "").lower() for sp in d["splits"]):
                continue
            txns.append(d)
            if len(txns) >= limit:
                break
        return txns

    def _splits(self, txn_id: int, paths: dict[int, str]) -> list[dict]:
        s = self.schema
        note = "e.ZNOTE" if s.has("ZCASHFLOWTRANSACTIONENTRY", "ZNOTE") else "NULL"
        seq = "e.ZSEQUENCENUMBER" if s.has("ZCASHFLOWTRANSACTIONENTRY", "ZSEQUENCENUMBER") else "e.Z_PK"
        rows = self.con.execute(
            f"SELECT e.Z_PK AS id, e.ZCATEGORYTAG AS cat, e.ZAMOUNT AS amount, {note} AS memo "
            f"FROM ZCASHFLOWTRANSACTIONENTRY e WHERE e.ZPARENT=? AND {live_clause(s, 'ZCASHFLOWTRANSACTIONENTRY', 'e')} "
            f"ORDER BY {seq}", (txn_id,)).fetchall()
        out = []
        for r in rows:
            out.append({"id": r["id"], "category": paths.get(r["cat"]) if r["cat"] else None,
                        "amount": money(r["amount"]), "memo": r["memo"], "tags": self._tags_for(r["id"])})
        return out

    def _tags_for(self, entry_id: int) -> list[str]:
        s = self.schema
        if not s.usertag_table:
            return []
        q = (f'SELECT g.ZNAME FROM "{s.usertag_table}" j JOIN ZTAG g ON g.Z_PK=j."{s.usertag_tag_col}" '
             f'WHERE j."{s.usertag_entry_col}"=? ORDER BY g.ZNAME')
        return [r[0] for r in self.con.execute(q, (entry_id,))]

    def payees(self, query: str = "", limit: int = 50) -> list[dict]:
        s = self.schema
        sql = ("SELECT p.Z_PK AS id, p.ZNAME AS name, "
               f"(SELECT COUNT(*) FROM ZTRANSACTION t WHERE t.ZUSERPAYEE=p.Z_PK AND {live_clause(s, 'ZTRANSACTION', 't')}) AS uses "
               f"FROM ZUSERPAYEE p WHERE p.ZNAME LIKE ? AND {live_clause(s, 'ZUSERPAYEE', 'p')} ORDER BY uses DESC, p.ZNAME LIMIT ?")
        return [dict(r) for r in self.con.execute(sql, (f"%{query}%", limit))]

    def spending_by_category(self, start: str, end: str) -> list[dict]:
        """Sum of split amounts per category for cash-flow transactions in [start, end]."""
        s = self.schema
        paths = self._category_paths()
        where = [live_clause(s, "ZTRANSACTION", "t"), live_clause(s, "ZCASHFLOWTRANSACTIONENTRY", "e"),
                 "t.ZPOSTEDDATE >= ?", "t.ZPOSTEDDATE < ?"]
        args: list = [from_date(start), from_date(end) + 86400]
        ent = s.ent("CashFlowTransaction")
        if ent is not None:
            where.append("t.Z_ENT=?"); args.append(ent)
        sql = ("SELECT e.ZCATEGORYTAG AS cat, ROUND(SUM(e.ZAMOUNT),2) AS total, COUNT(*) AS n "
               "FROM ZCASHFLOWTRANSACTIONENTRY e JOIN ZTRANSACTION t ON t.Z_PK=e.ZPARENT "
               f"WHERE {' AND '.join(where)} GROUP BY e.ZCATEGORYTAG ORDER BY total")
        return [{"category": paths.get(r["cat"]) if r["cat"] else "(uncategorized)",
                 "total": money(r["total"]), "count": r["n"]} for r in self.con.execute(sql, args)]

    def select(self, sql: str, limit: int = 500) -> list[dict]:
        """Ad-hoc SELECT on the snapshot. The connection is immutable and query_only anyway."""
        if not _SELECT_ONLY.match(sql) or _FORBIDDEN.search(sql) or ";" in sql.strip().rstrip(";"):
            raise ValueError("only a single SELECT statement is allowed")
        cur = self.con.execute(sql)
        return [dict(r) for r in cur.fetchmany(limit)]
