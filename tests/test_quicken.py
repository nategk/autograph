"""quicken: reader, probe, backup archive and hub tools, on a made-up Quicken-shaped database (no real data).
Schema shape follows Quicken 9.x for Mac (Core Data SQLite); names and numbers here are invented."""
import datetime as dt
import hashlib
import json
import os
import sqlite3
import zipfile
from pathlib import Path

import pytest

from autograph.connectors.quicken import backups, probe as qprobe
from autograph.connectors.quicken.locate import snapshot
from autograph.connectors.quicken.reader import QuickenReader

E = 978307200


def ts(day):
    return dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc).timestamp() - E


def build(data_path: Path):
    data_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(data_path)
    con.executescript("""
    CREATE TABLE Z_PRIMARYKEY (Z_ENT INTEGER PRIMARY KEY, Z_NAME VARCHAR, Z_SUPER INTEGER, Z_MAX INTEGER);
    CREATE TABLE Z_METADATA (Z_VERSION INTEGER PRIMARY KEY, Z_UUID VARCHAR, Z_PLIST BLOB);
    CREATE TABLE ZACCOUNT (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZNAME VARCHAR, ZTYPENAME VARCHAR,
      ZCURRENCY VARCHAR, ZACTIVE INTEGER, ZCLOSED INTEGER, ZDELETIONCOUNT INTEGER);
    CREATE TABLE ZUSERPAYEE (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZNAME VARCHAR, ZDELETIONCOUNT INTEGER);
    CREATE TABLE ZTAG (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZNAME VARCHAR, ZPARENTCATEGORY INTEGER,
      ZHIDDEN INTEGER, ZUSERMODIFIEDTIMESTAMP TIMESTAMP, ZDELETIONCOUNT INTEGER);
    CREATE TABLE ZTRANSACTION (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZACCOUNT INTEGER, ZUSERPAYEE INTEGER,
      ZPOSTEDDATE TIMESTAMP, ZENTEREDDATE TIMESTAMP, ZAMOUNT DECIMAL, ZNOTE VARCHAR, ZMODIFICATIONTIMESTAMP TIMESTAMP,
      ZDELETIONCOUNT INTEGER);
    CREATE TABLE ZCASHFLOWTRANSACTIONENTRY (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZPARENT INTEGER,
      ZCATEGORYTAG INTEGER, ZAMOUNT DECIMAL, ZNOTE VARCHAR, ZSEQUENCENUMBER INTEGER, ZMODIFICATIONTIMESTAMP TIMESTAMP,
      ZDELETIONCOUNT INTEGER);
    CREATE TABLE Z_16USERTAGS (Z_16CASHFLOWTRANSACTIONENTRIES INTEGER, Z_77USERTAGS INTEGER,
      PRIMARY KEY (Z_16CASHFLOWTRANSACTIONENTRIES, Z_77USERTAGS));
    """)
    c = con.cursor()
    c.executemany("INSERT INTO Z_PRIMARYKEY VALUES (?,?,0,0)", [
        (1, "Account"), (16, "CashFlowTransactionEntry"), (20, "CashFlowTransaction"),
        (21, "InvestmentTransaction"), (30, "CategoryTag"), (77, "UserTag"), (40, "UserPayee")])
    c.execute("INSERT INTO Z_METADATA VALUES (1, 'x', NULL)")
    c.executemany("INSERT INTO ZACCOUNT VALUES (?,1,1,?,?,'USD',1,?,0)", [
        (1, "Test Checking", "Checking", 0), (2, "Test Card", "CreditCard", 0), (3, "Old Savings", "Savings", 1)])
    c.executemany("INSERT INTO ZUSERPAYEE VALUES (?,40,1,?,0)", [(1, "Corner Grocer"), (2, "Example Utility"), (3, "Acme Payroll")])
    c.executemany("INSERT INTO ZTAG VALUES (?,?,1,?,?,0,0,0)", [
        (1, 30, "Food", None), (2, 30, "Groceries", 1), (3, 30, "Bills", None), (4, 30, "Utilities", 3),
        (5, 30, "Income", None), (6, 77, "household", None), (7, 77, "reimbursable", None)])
    c.executemany("INSERT INTO ZTRANSACTION VALUES (?,20,1,?,?,?,?,?,?,0,?)", [
        (1, 1, 1, ts("2026-11-03"), ts("2026-11-03"), -54.20, "weekly shop", 0),
        (2, 1, 2, ts("2026-11-10"), ts("2026-11-10"), -88.00, None, 0),
        (3, 1, 3, ts("2026-11-15"), ts("2026-11-15"), 2500.00, "Nov pay", 0),
        (4, 2, 1, ts("2026-11-20"), ts("2026-11-20"), -30.00, "split shop", 0),
        (5, 1, 1, ts("2026-11-21"), ts("2026-11-21"), -999.00, "deleted one", 1)])
    c.executemany("INSERT INTO ZCASHFLOWTRANSACTIONENTRY VALUES (?,16,1,?,?,?,?,?,0,0)", [
        (1, 1, 2, -54.20, None, 0), (2, 2, 4, -88.00, None, 0), (3, 3, 5, 2500.00, None, 0),
        (4, 4, 2, -20.00, "food part", 0), (5, 4, 3, -10.00, "bills part", 1), (6, 5, 2, -999.00, None, 0)])
    c.executemany("INSERT INTO Z_16USERTAGS VALUES (?,?)", [(1, 6), (4, 6), (4, 7)])
    con.commit(); con.close()


def bundle(root):
    b = Path(root) / "Test Finances.quicken"; build(b / "data"); return b


def backup(root, name="Test Finances 2026-12-01.quickenbackup"):
    b = bundle(Path(root) / "src")
    out = Path(root) / name
    with zipfile.ZipFile(out, "w") as z:
        for p in b.rglob("*"):
            z.write(p, p.relative_to(b.parent))
    return out


def sha(p):
    h = hashlib.sha256()
    for f in (sorted(p.rglob("*")) if p.is_dir() else [p]):
        if f.is_file():
            h.update(f.read_bytes())
    return h.hexdigest()


def reader(src, tmp_path):
    return QuickenReader(snapshot(src, tmp_path / "work"))


def test_probe_readable_and_names_stay_out(tmp_path):
    for src in (bundle(tmp_path / "a"), backup(tmp_path / "b")):
        r = qprobe.probe(str(src))
        assert r["verdict"] == "readable", r
        assert r["row_counts"]["ZACCOUNT"] == 3 and r["usertag_table"] == "Z_16USERTAGS" and r["integrity"] == "ok"
        assert "Test Checking" not in json.dumps(r)


def test_probe_encrypted_and_stub(tmp_path):
    locked = tmp_path / "Locked.quicken"; locked.mkdir(); (locked / "data").write_bytes(os.urandom(8192))
    assert qprobe.probe(str(locked))["verdict"] == "encrypted_or_not_sqlite"
    stub = tmp_path / "Stub.quicken"; stub.mkdir()
    con = sqlite3.connect(stub / "data"); con.execute("CREATE TABLE ZSTUB (x)"); con.commit(); con.close()
    assert qprobe.probe(str(stub))["verdict"].startswith("sqlite_stub")


def test_source_never_changes(tmp_path):
    b = bundle(tmp_path / "a"); before = sha(b)
    r = reader(b, tmp_path); r.accounts(); r.transactions(); r.close(); qprobe.probe(str(b))
    assert sha(b) == before


def test_reader(tmp_path):
    r = reader(backup(tmp_path), tmp_path)
    accts = r.accounts()
    assert [a["name"] for a in accts] == ["Test Card", "Test Checking"]
    assert next(a for a in accts if a["name"] == "Test Checking")["balance"] == "2357.80"   # tombstone left out
    assert len(r.accounts(include_closed=True)) == 3
    assert {"Food:Groceries", "Bills:Utilities"} <= {c["path"] for c in r.categories()}
    assert [t["name"] for t in r.tags()] == ["household", "reimbursable"]
    t = r.transactions()
    assert len(t) == 4 and t[0]["date"] == "2026-11-20"
    assert [s["category"] for s in t[0]["splits"]] == ["Food:Groceries", "Bills"]
    assert t[0]["splits"][0]["tags"] == ["household", "reimbursable"]
    assert len(r.transactions(start="2026-11-10", end="2026-11-15")) == 2
    assert len(r.transactions(payee="grocer")) == 2 and len(r.transactions(category="utilities")) == 1
    assert len(r.transactions(account="card")) == 1 and len(r.transactions(text="pay")) == 1
    sp = {x["category"]: x["total"] for x in r.spending_by_category("2026-11-01", "2026-11-30")}
    assert sp["Food:Groceries"] == "-74.20" and sp["Bills:Utilities"] == "-88.00"
    assert r.payees("grocer")[0]["uses"] == 2
    assert r.select("SELECT COUNT(*) AS n FROM ZACCOUNT")[0]["n"] == 3
    for bad in ("DELETE FROM ZACCOUNT", "SELECT 1; DROP TABLE ZACCOUNT", "PRAGMA writable_schema=1"):
        with pytest.raises(ValueError):
            r.select(bad)


def test_archive_keeps_every_backup(tmp_path):
    src = tmp_path / "incoming"; src.mkdir()
    z = backup(tmp_path / "x"); z.rename(src / z.name)
    dest = tmp_path / "kept"
    assert backups.archive_new(str(src), dest) == [z.name]
    assert backups.archive_new(str(src), dest) == []
    (src / z.name).unlink()                      # Quicken prunes its own copy; ours stays
    assert backups.newest(dest).name == z.name


def test_tools(tmp_path, monkeypatch):
    from autograph.core import mcp
    from autograph.connectors.quicken import tools
    kept = tmp_path / "kept"; kept.mkdir()
    z = backup(tmp_path / "x"); z.rename(kept / z.name)
    monkeypatch.setattr(backups, "ARCHIVE", kept)
    monkeypatch.setattr(backups.newest, "__defaults__", (kept,))
    monkeypatch.setattr(tools, "CURRENT", tmp_path / "current")
    defs = {t["name"]: t for t in tools.TOOLS}
    assert set(defs) == set(tools.HANDLERS) and all(mcp.is_read_only(t) for t in defs.values())
    out = json.loads(mcp.call(defs["quicken_transactions"], tools.HANDLERS["quicken_transactions"], {"payee": "grocer"})["content"][0]["text"])
    assert out["as_of"]["backup"] == z.name and len(out["results"]) == 2
    bad = mcp.call(defs["quicken_spending"], tools.HANDLERS["quicken_spending"], {"since": "Nov", "until": "2026-11-30"})
    assert bad["isError"]
    sp = json.loads(mcp.call(defs["quicken_spending"], tools.HANDLERS["quicken_spending"], {"since": "2026-11-01", "until": "2026-11-30"})["content"][0]["text"])
    assert any(r["category"] == "Food:Groceries" for r in sp["results"])


def test_backups_read_only_local_folders(tmp_path, monkeypatch, capsys):
    kept = tmp_path / "kept"; kept.mkdir()
    monkeypatch.setattr(backups, "ARCHIVE", kept)
    monkeypatch.delenv("AUTOGRAPH_QUICKEN_BACKUPS", raising=False)
    assert backups.main() == 0                                   # a transfer filled the archive; nothing to copy here
    monkeypatch.setenv("AUTOGRAPH_QUICKEN_BACKUPS", "remote:Quicken")
    assert backups.main() == 1 and "autograph transfer" in capsys.readouterr().err
