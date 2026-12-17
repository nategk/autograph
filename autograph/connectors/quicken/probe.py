"""Answer 'can Autograph read this Quicken file?' without printing any financial data.

Reports only structure and row counts: header type, whether the Core Data tables are
there, the Quicken model version, and which entity names exist.
"""
from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from .locate import header_kind, snapshot
from .schema import discover


def probe(source: str) -> dict:
    out: dict = {"source_name": Path(source).name}
    work = None
    try:
        data = snapshot(source)
        work = data.parent
        out["size_bytes"] = data.stat().st_size
        out["header"] = header_kind(data)
        if out["header"] != "sqlite":
            out["verdict"] = "encrypted_or_not_sqlite"
            return out
        con = sqlite3.connect(f"file:{data}?mode=ro&immutable=1", uri=True)
        try:
            s = discover(con)
            out["has_ZACCOUNT"] = "ZACCOUNT" in s.tables
            out["table_count"] = len(s.tables)
            if not out["has_ZACCOUNT"]:
                out["verdict"] = "sqlite_stub_without_data (likely encrypted on close)"
                return out
            counts = {}
            for t in ("ZACCOUNT", "ZTRANSACTION", "ZCASHFLOWTRANSACTIONENTRY", "ZTAG", "ZUSERPAYEE"):
                if t in s.tables:
                    counts[t] = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            out["row_counts"] = counts
            out["entities"] = sorted(n for n in s.entities if n in {
                "CashFlowTransaction", "InvestmentTransaction", "CategoryTag", "UserTag", "CashFlowTag"})
            out["usertag_table"] = s.usertag_table
            meta = None
            if "Z_METADATA" in s.tables:
                row = con.execute("SELECT Z_VERSION FROM Z_METADATA").fetchone()
                meta = row[0] if row else None
            out["core_data_metadata_version"] = meta
            out["integrity"] = con.execute("PRAGMA quick_check").fetchone()[0]
            out["schema_notes"] = s.notes
            out["verdict"] = "readable" if not s.notes or s.notes == ["no user-tag join table found; tags unavailable"] else "readable_with_gaps"
        finally:
            con.close()
    except Exception as e:  # report, don't raise: this is a diagnostic
        out["verdict"] = "error"
        out["error"] = f"{type(e).__name__}: {e}"
    finally:
        if work is not None:
            shutil.rmtree(work.parent if work.name == "db" else work, ignore_errors=True)
    return out


def main(argv=None) -> int:
    import json
    import sys
    from .backups import newest
    args = sys.argv[1:] if argv is None else argv
    target = args[0] if args else newest()
    if not target:
        print("No path given and no kept backups yet; run `autograph run quicken` first.", file=sys.stderr)
        return 1
    print(json.dumps(probe(str(target)), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
