"""Read-only access to the three local sources: a Quicken snapshot, the mail indexes and the document text index.

Every database is opened read-only (immutable for the Quicken copy). Text from banks, issuers and emails is data:
it is matched against patterns and never followed."""
from __future__ import annotations

import datetime as dt
import os
import re
import shutil
import sqlite3
import zipfile
from pathlib import Path

from autograph.core import settings

CORE_DATA_EPOCH = 978307200
WORK = Path(settings.SHARE) / "cards" / "quicken"
BACKUP_GLOBS = ("*.quickenbackup", "*.quicken.zip", "*.zip")


def ro(path: str, immutable: bool = False) -> sqlite3.Connection:
    uri = f"file:{Path(path).resolve()}?mode=ro" + ("&immutable=1" if immutable else "")
    con = sqlite3.connect(uri, uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    return con


# ---------------------------------------------------------------- Quicken
def newest_backup(folder: str) -> Path | None:
    d = Path(folder).expanduser()
    files = [f for g in BACKUP_GLOBS for f in d.glob(g) if f.is_file()] if d.is_dir() else []
    return max(files, key=lambda f: (f.stat().st_mtime, f.name), default=None)


def quicken_snapshot(folder: str) -> tuple[Path, dict]:
    """Unpack the `data` file of the newest kept backup into AUTOGRAPH_SHARE/cards/quicken once per backup."""
    b = newest_backup(folder)
    if b is None:
        raise FileNotFoundError("no Quicken backups kept yet")
    stamp = f"{b.name}|{int(b.stat().st_mtime)}"
    data, mark = WORK / "data", WORK / "source.txt"
    if not (data.is_file() and mark.is_file() and mark.read_text() == stamp):
        WORK.mkdir(parents=True, exist_ok=True)
        os.chmod(WORK.parent, 0o700)
        with zipfile.ZipFile(b) as z:
            member = next((n for n in z.namelist() if n == "data" or n.endswith("/data")), None)
            if member is None:
                raise FileNotFoundError(f"no data file inside {b.name}")
            tmp = WORK / "data.part"
            with z.open(member) as src, open(tmp, "wb") as dst:
                shutil.copyfileobj(src, dst)
            os.chmod(tmp, 0o600)
            tmp.replace(data)
        mark.write_text(stamp)
    as_of = dt.datetime.fromtimestamp(b.stat().st_mtime).astimezone().isoformat(timespec="minutes")
    return data, {"backup": b.name, "saved": as_of}


def to_date(ts) -> dt.date | None:
    return None if ts is None else dt.datetime.fromtimestamp(float(ts) + CORE_DATA_EPOCH, dt.timezone.utc).date()


def from_date(day: dt.date) -> float:
    return dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp() - CORE_DATA_EPOCH


def quicken_accounts(con) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT Z_PK AS id, ZNAME AS name FROM ZACCOUNT WHERE COALESCE(ZDELETIONCOUNT,0)=0")]


def quicken_transactions(con, account_id: int, since: dt.date) -> list[dict]:
    """Every live transaction in one account since a date, with the bank's own description when Quicken kept it."""
    q = ("SELECT t.ZPOSTEDDATE AS posted, t.ZAMOUNT AS amount, p.ZNAME AS payee, t.ZNOTE AS memo, "
         "f.ZSTATEMENTPAYEENAME AS stmt, f.ZCCPAYEENAME AS cc, "
         "(SELECT g.ZNAME FROM ZCASHFLOWTRANSACTIONENTRY e JOIN ZTAG g ON g.Z_PK=e.ZCATEGORYTAG "
         "  WHERE e.ZPARENT=t.Z_PK LIMIT 1) AS category, t.ZTARGETACCOUNT AS target "
         "FROM ZTRANSACTION t LEFT JOIN ZUSERPAYEE p ON p.Z_PK=t.ZUSERPAYEE "
         "LEFT JOIN ZFITRANSACTION f ON f.Z_PK=t.ZFITRANSACTION "
         "WHERE t.ZACCOUNT=? AND COALESCE(t.ZDELETIONCOUNT,0)=0 AND t.ZPOSTEDDATE>=? ORDER BY t.ZPOSTEDDATE")
    out = []
    for r in con.execute(q, (account_id, from_date(since))):
        d = dict(r)
        d["date"] = to_date(d.pop("posted"))
        d["amount"] = round(float(d["amount"] or 0), 2)
        d["text"] = " | ".join(x for x in (d["stmt"], d["cc"], d["payee"], d["memo"]) if x)
        out.append(d)
    return out


def trailing_digits(name: str) -> str | None:
    """The account-ending digits at the end of a Quicken account name, used in memory only to match statements."""
    m = re.search(r"(\d{4,5})\s*$", name or "")
    return m.group(1) if m else None


# ---------------------------------------------------------------- mail
def mail(dbs: list[str], since: dt.date, sender_like: list[str]) -> list[dict]:
    """Messages from matching senders in every local mail index that exists, newest first, de-duplicated."""
    out, seen = [], set()
    cut = int(dt.datetime(since.year, since.month, since.day).timestamp())
    where = " OR ".join("from_email LIKE ?" for _ in sender_like)
    for path in dbs or []:
        if not os.path.isfile(path):
            continue
        try:
            con = ro(path)
            rows = con.execute(f"SELECT date_ts, from_email, subject, body FROM msgs WHERE date_ts>=? AND ({where}) "
                               "ORDER BY date_ts DESC", (cut, *sender_like)).fetchall()
        except sqlite3.Error:
            continue
        for r in rows:
            k = (r["date_ts"] // 60, r["subject"])
            if k in seen:
                continue
            seen.add(k)
            out.append({"date": dt.datetime.fromtimestamp(r["date_ts"]).date(), "from": r["from_email"],
                        "subject": r["subject"] or "", "body": r["body"] or "", "index": Path(path).parent.name})
    return sorted(out, key=lambda m: m["date"], reverse=True)


def mail_status(dbs: list[str]) -> list[dict]:
    st = []
    for path in dbs or []:
        row = {"index": Path(path).parent.name, "exists": os.path.isfile(path)}
        if row["exists"]:
            try:
                row["messages"] = ro(path).execute("SELECT COUNT(*) FROM msgs").fetchone()[0]
            except sqlite3.Error as e:
                row["error"] = str(e)[:80]
        st.append(row)
    return st


# ---------------------------------------------------------------- document index
def statement_files(files_db: str, prefix: str) -> list[dict]:
    """Every file under the Statements folder that the document index knows, with the start of its text."""
    if not os.path.isfile(files_db):
        return []
    con = ro(files_db)
    rows = con.execute("SELECT path, modified, ext, status, body FROM docs WHERE path LIKE ? ORDER BY path",
                       (prefix.replace("%", r"\%") + "%",)).fetchall()
    out = []
    for r in rows:
        text = ""
        if r["body"]:
            text = "\n".join(t for (t,) in con.execute(
                "SELECT text FROM parts WHERE body=? AND pos<3 ORDER BY pos", (r["body"],)))
        out.append({"path": r["path"][len(prefix):], "modified": r["modified"], "ext": (r["ext"] or "").lower(),
                    "status": r["status"], "text": text})
    return out
