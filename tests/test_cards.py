"""cards: catalog periods, credit matching, statement tracking, points parsing and the hub tools, on invented data."""
import datetime as dt
import json
import sqlite3
import zipfile
from pathlib import Path

import pytest

from autograph.connectors.cards import build as B
from autograph.connectors.cards import catalog as C
from autograph.connectors.cards import sources as S

E = 978307200

CATALOG = """
[sources]
statements_prefix = "Money/Statements/"
mail_dbs = ["{mail}"]
files_db = "{files}"
quicken_backups = "{backups}"

[tracking]
start = "2026-01"

[mqd]
year = 2026
target = 15000
headstart = 2500

[card.plat]
product = "Example Platinum"
program = "Membership Rewards"
quicken = '^Example Platinum'
statement_text = 'Platinum Card®'
email_text = 'Platinum Card®'

[card.air]
product = "Example Airline Card"
quicken = '^Example Air'
statement_text = 'Airline Reserve'
email_text = 'Airline Reserve'
mqd_per_dollar = 0.10

[[credit]]
card = "plat"
name = "Dining"
amount = 100
resets = "quarterly"
match = 'DINING CREDIT'

[[credit]]
card = "plat"
name = "Streaming"
amount = 25
resets = "monthly"
match = 'STREAMING CREDIT'

[[credit]]
card = "plat"
name = "Ride cash"
amount = 15
amount_by_month = {{ 12 = 35 }}
resets = "monthly"
visible = false

[[credit]]
card = "air"
name = "Rideshare"
amount = 10
resets = "monthly"
match = 'RIDESHARE CREDIT'
email = 'Rideshare'
"""


def ts(day):
    return dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc).timestamp() - E


def quicken(path: Path):
    con = sqlite3.connect(path)
    con.executescript("""
    CREATE TABLE ZACCOUNT (Z_PK INTEGER PRIMARY KEY, ZNAME VARCHAR, ZDELETIONCOUNT INTEGER);
    CREATE TABLE ZUSERPAYEE (Z_PK INTEGER PRIMARY KEY, ZNAME VARCHAR);
    CREATE TABLE ZTAG (Z_PK INTEGER PRIMARY KEY, ZNAME VARCHAR);
    CREATE TABLE ZFITRANSACTION (Z_PK INTEGER PRIMARY KEY, ZSTATEMENTPAYEENAME VARCHAR, ZCCPAYEENAME VARCHAR);
    CREATE TABLE ZTRANSACTION (Z_PK INTEGER PRIMARY KEY, ZACCOUNT INTEGER, ZUSERPAYEE INTEGER, ZFITRANSACTION INTEGER,
      ZPOSTEDDATE TIMESTAMP, ZAMOUNT DECIMAL, ZNOTE VARCHAR, ZTARGETACCOUNT INTEGER, ZDELETIONCOUNT INTEGER);
    CREATE TABLE ZCASHFLOWTRANSACTIONENTRY (Z_PK INTEGER PRIMARY KEY, ZPARENT INTEGER, ZCATEGORYTAG INTEGER);
    INSERT INTO ZACCOUNT VALUES (1,'Example Platinum 12345',0),(2,'Example Air 67890',0),(3,'Checking',0);
    INSERT INTO ZTAG VALUES (1,'Transfer'),(2,'Dining');
    """)
    rows = [  # account, statement description, date, amount, category
        (1, "DINING CREDIT", "2026-11-05", 100, 2), (1, "STREAMING CREDIT", "2026-12-03", 25, 2),
        (1, "RESTAURANT", "2026-11-04", -120, 2), (1, "PAYMENT THANK YOU", "2026-12-01", 500, 1),
        (2, "DELTA AIR LINES", "2026-03-01", -1000, 2), (2, "GROCER", "2026-04-01", -2000, 2),
        (2, "RIDESHARE CREDIT", "2026-11-09", 10, 2),
    ]
    for i, (acct, desc, day, amt, cat) in enumerate(rows, 1):
        con.execute("INSERT INTO ZFITRANSACTION VALUES (?,?,?)", (i, desc, desc))
        con.execute("INSERT INTO ZTRANSACTION VALUES (?,?,NULL,?,?,?,NULL,NULL,0)", (i, acct, i, ts(day), amt))
        con.execute("INSERT INTO ZCASHFLOWTRANSACTIONENTRY VALUES (?,?,?)", (i, i, cat))
    con.commit()
    con.close()


def mail(path: Path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE msgs(id INTEGER PRIMARY KEY, date_ts INT, from_email TEXT, subject TEXT, body TEXT)")
    day = lambda d: int(dt.datetime.fromisoformat(d).timestamp())
    con.executemany("INSERT INTO msgs(date_ts, from_email, subject, body) VALUES (?,?,?,?)", [
        (day("2026-12-15"), "alerts@issuer.americanexpress.com", "You've earned a Rideshare statement credit!",
         "Account ending: 67890 You've earned a $10.00 Rideshare statement credit after using your enrolled Airline Reserve Card"),
        (day("2026-11-09"), "alerts@issuer.americanexpress.com", "Your November 2026 statement is ready",
         "Account ending: 12345 Your November statement is ready"),
        (day("2026-12-02"), "news@t.delta.com", "Your trip", "Gold Medallion  98,765 miles  Hello"),
    ])
    con.commit()
    con.close()


def files(path: Path):
    con = sqlite3.connect(path)
    con.executescript("""CREATE TABLE docs(path TEXT PRIMARY KEY, modified TEXT, ext TEXT, status TEXT, body INTEGER);
                         CREATE TABLE parts(id INTEGER PRIMARY KEY, body INTEGER, pos INTEGER, text TEXT);""")
    docs = [
        ("Money/Statements/2026/Issuer/2026-10-08.pdf", "Platinum Card®\nClosing Date 10/08/26\nMembership Rewards® "
         "Points\nAvailable and Pending as of 09/30/26\n\n123,000\n"),
        ("Money/Statements/2026/Issuer/a.pdf", "Platinum Card®\nClosing Date 11/08/26\n"),
        ("Money/Statements/2026/Bank/stmt-2026-02.pdf", "Some bank\nOpening/Closing Date\n01/04/26 - 02/03/26\n"
         "ULTIMATE REWARDS®\nPrevious points balance\n+ 1 Point per $1\n- Points redeemed\n\n1,000\n500\n200\n\n1,300\n"),
        ("Money/Statements/2026/Brokerage/tax-2026-01.pdf", "Brokerage tax form"),
    ]
    for i, (p, text) in enumerate(docs, 1):
        con.execute("INSERT INTO docs VALUES (?,?,?,?,?)", (p, "2026-12-01", "pdf", "indexed", i))
        con.execute("INSERT INTO parts VALUES (?,?,0,?)", (i, i, text))
    con.commit()
    con.close()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    backups = tmp_path / "backups"
    backups.mkdir()
    data = tmp_path / "data"
    quicken(data)
    with zipfile.ZipFile(backups / "Example.quicken.zip", "w") as z:
        z.write(data, "Example.quicken/data")
    mail(tmp_path / "mail.db")
    files(tmp_path / "files.db")
    cat = tmp_path / "catalog.toml"
    cat.write_text(CATALOG.format(mail=tmp_path / "mail.db", files=tmp_path / "files.db", backups=backups))
    monkeypatch.setattr(C, "PATH", str(cat))
    monkeypatch.setattr(S, "WORK", tmp_path / "share" / "cards" / "quicken")
    monkeypatch.setattr(B, "STORE", tmp_path / "share" / "cards" / "cards.db")
    return tmp_path


def test_periods():
    cr = C.Credit("c", "x", 10, "quarterly")
    assert C.period(cr, dt.date(2026, 11, 5))[0] == "2026-Q4"
    cr.resets = "half-year"
    assert C.period(cr, dt.date(2026, 3, 1))[2] == dt.date(2026, 6, 30)
    cr.resets, cr.card_year_start = "card-year", 8
    assert C.period(cr, dt.date(2026, 3, 1))[1] == dt.date(2025, 8, 1)
    assert C.months("2026-11", dt.date(2027, 1, 31)) == ["2026-11", "2026-12", "2027-01"]


def test_build_and_tools(setup):
    snap = B.run(dt.date(2026, 12, 22))
    ben = {(b["card_id"], b["credit"]): b for b in snap["benefits"]}
    assert ben[("plat", "Dining")]["period"] == "2026-Q4" and ben[("plat", "Dining")]["left"] == 0
    assert ben[("plat", "Streaming")]["used"] == 25
    assert ben[("plat", "Ride cash")]["amount"] == 35                   # the December amount
    rid = ben[("air", "Rideshare")]
    assert rid["used"] == 10 and rid["history"][-1]["source"].startswith("email")   # December only seen in email
    st = {c["card_id"]: c for c in snap["statements"]["cards"]}
    assert st["plat"]["in_folder"] == ["2026-10", "2026-11"]
    assert "2026-01" in st["plat"]["missing"] and "2026-11" not in st["plat"]["missing"]
    assert snap["statements"]["unmatched_files"] == []                  # bank and tax files are not card statements
    pts = {p["program"]: p["value"] for p in snap["points"]}
    assert pts["Membership Rewards"] == 123000 and pts["Ultimate Rewards"] == 1300
    assert pts["SkyMiles"] == 98765 and pts["Medallion level"] == "Gold"
    m = snap["mqd"]
    assert m["spend_by_card"]["Example Airline Card"]["mqd"] == 300 and m["estimate"] == 2500 + 300 + 1000
    assert any("Streaming" not in n and "Ride cash" in n for n in snap["nudges"])
    assert any(n.startswith("Statements for November 2026") for n in snap["nudges"])
    from autograph.connectors.cards import tools
    out = tools.HANDLERS["cards_statements"]({"card": "platinum"})
    assert [c["card_id"] for c in out["statements"]["cards"]] == ["plat"] and "files" not in out["statements"]["cards"][0]
    assert tools.HANDLERS["cards_benefits"]({})["credits"][0]["credit"] == "Dining"
    assert oct(B.STORE.stat().st_mode & 0o777) == "0o600"
    json.dumps(tools.HANDLERS["cards_mqd"]({}))


def test_no_numbers_stored(setup):
    B.run(dt.date(2026, 12, 22))
    con = sqlite3.connect(B.STORE)
    dump = "\n".join(str(r) for t in ("snapshot", "points") for r in con.execute(f"SELECT * FROM {t}"))
    assert "12345" not in dump and "67890" not in dump
