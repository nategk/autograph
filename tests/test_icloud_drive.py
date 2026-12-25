"""apple-icloud-drive: extraction, the text index and its tools, on synthetic files (no credentials, no live iCloud).
The catalog schema is a minimal stand-in (tests/fixtures/icloud-catalog.sql); AUTOGRAPH_ICLOUD_SCHEMA tests against a real one."""
import hashlib, io, os, sqlite3, tempfile, zipfile
from pathlib import Path
from unittest.mock import patch
import pytest
from autograph.connectors.apple.icloud_drive import index as worker, tools as ft
from autograph.connectors.apple.icloud_drive.extract import extract

SCHEMA = Path(os.environ.get('AUTOGRAPH_ICLOUD_SCHEMA') or Path(__file__).parent / 'fixtures' / 'icloud-catalog.sql')


def office(ext,name,content):
    b=io.BytesIO()
    with zipfile.ZipFile(b,'w') as out:
        out.writestr(name,content)
        out.writestr('docProps/core.xml','<author>Do not store</author>')
    return ''.join(extract(b,ext,None)).strip()


def test_office_and_rtf_extraction():
    assert office('docx','word/document.xml','<p xmlns="w"><r><t>Dit</t></r><r><t>to</t></r></p>')=='Ditto'
    assert office('pptx','ppt/slides/slide1.xml','<p xmlns="a"><r><t>Design</t></r></p>')=='Design'
    assert office('xlsx','xl/worksheets/sheet1.xml','<row xmlns="s"><c t="inlineStr"><is><t>Title</t></is></c><c><v>8</v></c></row>')=='Title\t8'
    assert ''.join(extract(io.BytesIO(br"{\rtf1\ansi{\fonttbl{test}}Hello\par World}"),'rtf',None))=='Hello\nWorld'


def test_index_and_tools():
    with tempfile.TemporaryDirectory() as tmp:
        cat=ft.CAT=Path(tmp)/'names.db'
        db=ft.DB=Path(tmp)/'index.db'
        names=sqlite3.connect(cat)
        names.executescript(SCHEMA.read_text())
        data=('Example property\npassword: FakeTesting1234\n'+('sample paragraph\n'*4800)+'unique palm terrace').encode()
        for top in ['Guide','Second',worker.MIRROR,'Other']:
            n='notes.txt' if top!='Other' else 'photo.jpg'
            names.execute("INSERT INTO files VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                 ('Documents/'+top+'/'+n,n,'Documents/'+top,top,0,len(data),n.split('.')[-1],'text/plain','2026-01-01T00:00:00Z','a','a','Documents'))
        names.commit()
        def write(c,row,s):
            worker.save(c,row,io.BytesIO(s),hashlib.sha256(s).hexdigest(),tmp)
        c=worker.connect(db)
        worker.sync(c,cat,1)
        rows=c.execute('SELECT * FROM docs ORDER BY path').fetchall()
        assert len(rows)==2
        with patch.object(worker,'chunks',side_effect=RuntimeError('interrupted')):
            try: write(c,rows[0],data)
            except RuntimeError: pass
            else: raise AssertionError()
        assert c.execute('select count(*) from bodies').fetchone()[0]==0
        worker.fail(c,rows[0],worker.Skip('size-mismatch'))
        assert ft.status({})['retry_reasons']=={'size-mismatch':1}
        write(c,rows[0],data)
        c.close()
        c=worker.connect(db)
        worker.sync(c,cat,1)
        assert ft.status({})['counts']=={'indexed':1,'pending':1}
        write(c,rows[1],data)
        assert ft.status({})['distinct_texts']==1
        assert ft.search({'query':'FakeTesting1234'})['results']==[]
        out=ft.search({'query':'"palm terrace"','scope':'text'})
        assert len(out['results'])==2
        for item in out['results']:
            assert item['offset']>0
            assert 'palm terrace' in ft.read({'path':item['path'],'offset':item['offset']})['text']
        assert len(ft.search({'query':'palm','folder':'Guide'})['results'])==1
        assert len(ft.search({'query':'photo'})['results'])==1
        assert len(ft.search({'query':'notes','scope':'path'})['results'])==2
        assert len(ft.search({'query':'note*'})['results'])==2
        assert ft.read({'path':'Other/photo.jpg'})['status']=='catalog_only'
        try: ft.read({'path':'../not_a_document'})
        except ValueError: pass
        else: raise AssertionError()
        names.execute("UPDATE files SET mod_time='2026-01-02T00:00:00Z' WHERE top_level='Guide'")
        names.commit()
        assert len(ft.search({'query':'palm'})['results'])==1
        assert ft.read({'path':'Guide/notes.txt'})['status']=='catalog_only'   # Documents-relative paths still work
        assert ft.read({'path':'Documents/Guide/notes.txt'})['status']=='catalog_only'
        worker.sync(c,cat,1)
        write(c,rows[0],b'Replacement search result')
        names.execute("DELETE FROM files WHERE top_level='Second'");names.commit()
        try: worker.sync(c,cat,1)
        except RuntimeError as err: assert str(err)=='incomplete catalog'
        else: raise AssertionError('mass deletion should stop the sync')
        names.execute("INSERT INTO files SELECT 'Documents/Added/new.txt', 'new.txt','Documents/Added','Added',is_dir,size,extension,mime_type,mod_time,first_seen,last_seen,root FROM files WHERE top_level='Guide'")
        names.commit()
        worker.sync(c,cat,1)
        assert ft.status({})['distinct_texts']==1
        assert len(ft.search({'query':'replacement'})['results'])==1
        assert len(ft.search({'query':'palm'})['results'])==0
        c.execute("INSERT INTO content_fts(content_fts,rank) VALUES('integrity-check',1)")
        assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'



def test_fetch_from_a_local_folder():
    import datetime, os
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "docs"; (root / "Guide").mkdir(parents=True)
        f = root / "Guide" / "notes.txt"; f.write_bytes(b"hello palm")
        stamp = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc).timestamp(); os.utime(f, (stamp, stamp))
        src = worker.Source(str(root))
        row = {"path": "Guide/notes.txt", "size": 10, "modified": "2026-01-01T00:00:00+00:00"}
        out, digest = worker.fetch(row, src, tmp)
        assert out.read() == b"hello palm" and digest == hashlib.sha256(b"hello palm").hexdigest()
        for bad, reason in (({"size": 11}, "size-mismatch"), ({"modified": "2026-01-02T00:00:00+00:00"}, "mtime-mismatch"), ({"path": "../x"}, "invalid-path")):
            try: worker.fetch(dict(row, **bad), src, tmp)
            except worker.Skip as e: assert str(e) == reason
            else: raise AssertionError(reason)
        try: worker.Source(str(root / "missing"))
        except RuntimeError: pass
        else: raise AssertionError()
