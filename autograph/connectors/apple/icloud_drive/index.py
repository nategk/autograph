#!/usr/bin/python3
"""Read-only iCloud Drive documents -> private, resumable SQLite full-text index.

The catalog (AUTOGRAPH_ICLOUD_DB) lists the files; --source says where to read them, and is all this connector knows
about how it reaches them:
  a folder              iCloud Drive's own folder on a Mac, a mounted drive, or any local copy
  http+unix://SOCKET    files served over a private socket, as `autograph transfer serve` provides for rclone
Typical commands (the setup's jobs.toml or service unit picks one; the method lives in _meta/locations.toml):
  autograph run apple-icloud-drive index --source "$HOME/Library/Mobile Documents/com~apple~CloudDocs"   (catalog paths are relative to this iCloud Drive root)
  autograph transfer serve @icloud-drive -- autograph run apple-icloud-drive index --source {}
Resource limits belong to the service that runs it (see deploy/linux/autograph-icloud-index.service);
AUTOGRAPH_ICLOUD_INDEX_MEMORY (MiB) optionally caps this process's address space."""
from autograph.core import settings
import concurrent.futures as cf
import contextlib
import datetime as dt
import email.utils
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import resource
import shutil
import socket
import sqlite3
import sys
import tempfile
import time
from urllib.parse import quote

HERE=Path(__file__).resolve().parent
from .extract import extract,chunks,FORMATS,M
from autograph.core import vault as vault_filter

HOME=Path.home()
STATE=Path(settings.SHARE)/'files'
CAT=Path(os.environ.get('AUTOGRAPH_ICLOUD_DB') or Path(settings.SHARE)/'icloud-index'/'icloud.db')
from .paths import MIRROR,MIRROR_PATH,NOT_MIRROR   # the Autograph mirror folder in iCloud Drive is never indexed
DB=STATE/'index.db'
REV=1
SCHEMA="""
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;
PRAGMA cache_size=-16384;
PRAGMA mmap_size=0;
PRAGMA busy_timeout=8000;
PRAGMA temp_store=FILE;
CREATE TABLE IF NOT EXISTS bodies(
 id INTEGER PRIMARY KEY,sha TEXT UNIQUE NOT NULL, chars INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS docs(
 path TEXT PRIMARY KEY, size INTEGER NOT NULL, modified TEXT NOT NULL, ext TEXT NOT NULL,
 priority INTEGER NOT NULL, rev INTEGER NOT NULL, body INTEGER REFERENCES bodies,
 status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER DEFAULT 0,
 retry INTEGER DEFAULT 0, reason TEXT, checked INTEGER);
CREATE INDEX IF NOT EXISTS docbody ON docs(body);
CREATE INDEX IF NOT EXISTS docqueue ON docs(status,priority,retry);
CREATE TABLE IF NOT EXISTS parts(
 id INTEGER PRIMARY KEY, body INTEGER NOT NULL REFERENCES bodies ON DELETE CASCADE,
 pos INTEGER NOT NULL, text TEXT NOT NULL, UNIQUE(body,pos));
CREATE VIRTUAL TABLE IF NOT EXISTS content_fts USING fts5(text,content='parts',content_rowid='id',tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS part_add AFTER INSERT ON parts BEGIN
 INSERT INTO content_fts(rowid,text) VALUES(new.id,new.text); END;
CREATE TRIGGER IF NOT EXISTS part_del AFTER DELETE ON parts BEGIN
 INSERT INTO content_fts(content_fts,rowid,text) VALUES('delete',old.id,old.text); END;
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY,v TEXT);
"""
def now(): return dt.datetime.now().isoformat(timespec='seconds')
def connect(db):
    c=sqlite3.connect(db,timeout=10)
    c.row_factory=sqlite3.Row
    c.executescript(SCHEMA)
    return c

def sync(c,cat=CAT,minimum=10000):
    with contextlib.closing(sqlite3.connect(cat.as_uri()+'?mode=ro',uri=True,timeout=20)) as src:
        src.execute('PRAGMA cache_size=-8192')
        marks=','.join('?' for _ in FORMATS)
        rows=src.execute(f"""SELECT path,size,mod_time,extension FROM files f
            WHERE is_dir=0 AND {NOT_MIRROR} AND extension IN ({marks})""",FORMATS).fetchall()
    if len(rows)<minimum or len(rows)<c.execute('SELECT count(*)*.75 FROM docs').fetchone()[0]:
        raise RuntimeError('incomplete catalog')
    with c:
        c.execute('CREATE TEMP TABLE IF NOT EXISTS listed(path TEXT PRIMARY KEY)')
        c.execute('DELETE FROM listed')
        c.executemany('INSERT INTO listed VALUES(?)',((r[0],) for r in rows))
        c.execute('DELETE FROM docs WHERE NOT EXISTS(SELECT 1 FROM listed WHERE listed.path=docs.path)')
        for path,size,modified,ext in rows:
            low=path.lower()
            prio=(5 if '/node_modules/' in low else
                  4 if ext=='pdf' and size<100000 and ('icon' in low or 'glyph' in low) else
                  3 if size>=10000000 else 2 if low.startswith(('documents/work:design/','documents/src/','documents/creations/')) else
                  1 if size>1000000 else 0)
            c.execute("""INSERT INTO docs(path,size,modified,ext,priority,rev,status) VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(path) DO UPDATE SET size=excluded.size,modified=excluded.modified,
                ext=excluded.ext,priority=excluded.priority,rev=excluded.rev,body=NULL,
                status=excluded.status,attempts=0,retry=0,reason=NULL,checked=NULL
                WHERE docs.size!=excluded.size OR docs.modified!=excluded.modified OR docs.rev!=excluded.rev""",
                (path,size,modified or '',ext,prio,REV,'pending' if size else 'empty_file'))
        c.execute('DELETE FROM bodies WHERE NOT EXISTS(SELECT 1 FROM docs WHERE docs.body=bodies.id)')
        c.execute("INSERT OR REPLACE INTO meta VALUES('catalog',?)",(now(),))

def report(c,phase):
    counts=dict(c.execute('SELECT status,count(*) FROM docs GROUP BY status'))
    d=dict(phase=phase,updated=now(),catalog=c.execute("SELECT v FROM meta WHERE k='catalog'").fetchone()[0],
           candidates=sum(counts.values()),**counts,db_bytes=DB.stat().st_size)
    out=STATE/'progress.tmp'
    out.write_text(json.dumps(d,indent=2)+'\n')
    out.replace(STATE/'progress.json')
    print(json.dumps(d),flush=True)

class Skip(Exception): pass

class Source:
    """Where the document bytes come from: a local folder, or an HTTP server on a Unix socket."""
    def __init__(self,spec):
        self.spec=spec
        self.socket=spec[len('http+unix://'):] if spec.startswith('http+unix://') else None
        self.root=None if self.socket else Path(os.path.expanduser(spec))
        if not self.alive(): raise RuntimeError('source unavailable: '+spec)
    def alive(self):
        return Path(self.socket).exists() if self.socket else self.root.is_dir()

def _same_mtime(row,stamp):
    return int(stamp)==int(dt.datetime.fromisoformat(row['modified']).timestamp())

def fetch(row,src,tmp=STATE):
    path=row['path']
    if any(x in ('','.','..') for x in path.split('/')) or path.startswith(MIRROR_PATH+'/'):
        raise Skip('invalid-path')
    size=row['size']
    if not row['modified']: raise Skip('missing-mtime')
    digest=hashlib.sha256()
    file=tempfile.TemporaryFile(dir=tmp)
    try:
        if src.socket is None:
            p=src.root/path
            if not p.is_file() or p.is_symlink(): raise Skip('missing')
            before=p.stat()
            if before.st_size!=size: raise Skip('size-mismatch')
            if not _same_mtime(row,before.st_mtime): raise Skip('mtime-mismatch')
            with open(p,'rb') as f:
                while data:=f.read(256*1024):
                    file.write(data); digest.update(data)
                    if file.tell()>size: raise Skip('excess-bytes')
            after=p.stat()
            if file.tell()!=size: raise Skip('short-read')
            if (after.st_size,after.st_mtime)!=(before.st_size,before.st_mtime): raise Skip('changed-while-reading')
            file.seek(0)
            return file,digest.hexdigest()
        for method in ('GET','HEAD'):
            # Expire the server's one-second directory listing before checking again.
            if method=='HEAD': time.sleep(1.15)
            conn=http.client.HTTPConnection('localhost',timeout=100)
            conn.sock=socket.socket(socket.AF_UNIX)
            conn.sock.settimeout(100)
            try:
                conn.sock.connect(src.socket)
                conn.request(method,'/'+quote(path,safe='/'),headers={'Connection':'close'})
                with conn.getresponse() as res:
                    if res.status!=200: raise Skip('http-'+str(res.status))
                    if res.getheader('Content-Length')!=str(size): raise Skip('size-mismatch')
                    stamp=res.getheader('Last-Modified')
                    if not stamp: raise Skip('missing-mtime')
                    if not _same_mtime(row,email.utils.parsedate_to_datetime(stamp).timestamp()):
                        raise Skip('mtime-mismatch')
                    if method=='GET':
                        while data:=res.read(256*1024):
                            file.write(data); digest.update(data)
                            if file.tell()>size: raise Skip('excess-bytes')
                        if file.tell()!=size: raise Skip('short-read')
            finally: conn.close()
        file.seek(0)
        return file,digest.hexdigest()
    except BaseException:
        file.close()
        raise

def save(c,row,f,digest,tmp=STATE):
    # The whole document and its FTS rows become visible in a single commit.
    with c:
        old=c.execute('SELECT id,chars FROM bodies WHERE sha=?',(digest,)).fetchone()
        if old:
            bid,total=old
        else:
            bid=c.execute('INSERT INTO bodies(sha,chars) VALUES(?,0)',(digest,)).lastrowid
            total=0
            for text in chunks(extract(f,row['ext'],tmp),vault_filter):
                if not text.strip(): continue
                if total+len(text)>128*M: break      # the beginning of a giant file is kept rather than nothing
                c.execute('INSERT INTO parts(body,pos,text) VALUES(?,?,?)',(bid,total,text))
                total+=len(text)
            c.execute('UPDATE bodies SET chars=? WHERE id=?',(total,bid))
        c.execute("""UPDATE docs SET status=?,body=?,reason=NULL,checked=unixepoch(),retry=0
                     WHERE path=?""",('indexed' if total else 'no_text',bid,row['path']))

def fail(c,row,exc):
    reason=str(exc) if isinstance(exc,Skip) else type(exc).__name__
    n=row['attempts']+1
    wait=[1800,7200,21600,86400,259200][min(n-1,4)]
    with c:
        c.execute("""UPDATE docs SET status='retry',reason=?,attempts=?,checked=unixepoch(),
                     retry=unixepoch()+? WHERE path=?""",(reason,n,wait,row['path']))

def work(c,src):
    pending=c.execute("""SELECT path,modified,size,ext,attempts,priority FROM docs
        WHERE status IN ('pending','retry') AND retry<=unixepoch()
        ORDER BY priority,modified DESC,path""").fetchall()
    # One bounded window, one SQLite writer, at most one Poppler process.
    idx=errors=done=0
    active={}
    updated=time.monotonic()
    start=updated
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        while active or idx<len(pending):
            if not src.alive(): raise RuntimeError('source went away')
            if shutil.disk_usage(STATE).free<8*1024**3: raise RuntimeError('disk reserve')
            if time.monotonic()-start>3*3600 and not active: break
            while len(active)<8 and idx<len(pending) and time.monotonic()-start<=3*3600:
                row=pending[idx]
                if active and (row['size']>32*M or any(r['size']>32*M for r in active.values())): break
                active[pool.submit(fetch,row,src)]=row
                idx+=1
            if not active: break
            finished,_=cf.wait(active,timeout=10,return_when=cf.FIRST_COMPLETED)
            for future in finished:
                row=active.pop(future)
                try:
                    f,digest=future.result()
                    with f: save(c,row,f,digest)
                    errors=0
                except (sqlite3.Error,MemoryError): raise
                except Exception as exc:
                    fail(c,row,exc)
                    errors+=1
                done+=1
                if errors>=16:
                    report(c,'backoff')
                    return 'backoff'
            if done==1 or time.monotonic()-updated>=45:
                report(c,'indexing'); updated=time.monotonic()
    return 'checkpoint' if idx<len(pending) else 'caught_up'

def main(argv=None):
    import argparse
    ap=argparse.ArgumentParser(prog='autograph run apple-icloud-drive index')
    ap.add_argument('--source',default=os.environ.get('AUTOGRAPH_ICLOUD_SOURCE'),
                    help='a folder, or http+unix://SOCKET (default AUTOGRAPH_ICLOUD_SOURCE)')
    a=ap.parse_args(argv)
    if not a.source: sys.exit('index: say where the documents are with --source or AUTOGRAPH_ICLOUD_SOURCE (see this module\'s docstring)')
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    cap=os.environ.get('AUTOGRAPH_ICLOUD_INDEX_MEMORY')
    if cap: resource.setrlimit(resource.RLIMIT_AS,(int(cap)*M,int(cap)*M))
    STATE.mkdir(mode=0o700,parents=True,exist_ok=True)
    lock=open(STATE/'worker.lock','a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    with contextlib.closing(connect(DB)) as c:
        sync(c)
        if not c.execute("SELECT 1 FROM docs WHERE status IN ('pending','retry') AND retry<=unixepoch() LIMIT 1").fetchone():
            report(c,'caught_up')
            return
        report(c,'starting')
        result=work(c,Source(a.source))
        report(c,result)
        if result=='checkpoint': sys.exit(75)

if __name__=='__main__':
    main()
