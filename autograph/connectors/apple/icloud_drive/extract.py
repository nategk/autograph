"""Local text extraction. Never read embedded objects, document properties, macros or links."""
from autograph.core import settings
import codecs
import io
import re
import subprocess
import tempfile
import zipfile
from lxml import etree

FORMATS = ('pdf','docx','xlsx','pptx','md','markdown','csv','txt','rtf')
M = 1024**2

def xml(z, part, tag):
    # Stream one paragraph/row at a time, releasing parsed siblings.
    with z.open(part) as src:
        for _, node in etree.iterparse(src, events=('end',), tag='{*}'+tag,
                resolve_entities=False, load_dtd=False, no_network=True, huge_tree=False):
            yield node
            node.clear()
            while node.getprevious() is not None:
                del node.getparent()[0]

def words(node):
    return ''.join(x.text or '' for x in node.iter('{*}t'))

def numbered(z, pattern):
    parts = [(int(m[1]),p) for p in z.namelist() if (m:=re.fullmatch(pattern,p))]
    return [p for _,p in sorted(parts)]

def office(f, ext):
    with zipfile.ZipFile(f) as z:
        if len(z.filelist)>30000 or sum(x.file_size for x in z.filelist if x.filename.endswith('.xml'))>768*M:
            raise ValueError('xml-size')
        if ext=='xlsx':
            strings = []
            if 'xl/sharedStrings.xml' in z.namelist():
                for item in xml(z,'xl/sharedStrings.xml','si'):
                    if len(strings)>=2000000: raise ValueError('shared-string-limit')
                    strings.append(words(item))
            sheets=numbered(z,r'xl/worksheets/sheet([0-9]+)\.xml')
            if not sheets: raise ValueError('missing-sheets')
            for part in sheets:
                for row in xml(z,part,'row'):
                    fields=[]
                    for cell in row.iter('{*}c'):
                        v=cell.findtext('{*}v','')
                        if cell.get('t')=='s' and v: v=strings[int(v)]
                        elif cell.get('t')=='inlineStr': v=words(cell)
                        fields.append(v)
                    yield '\t'.join(fields)+'\n'
            return
        if ext=='docx':
            parts=['word/document.xml']
            parts+=numbered(z,r'word/(?:header|footer)([0-9]+)\.xml')
            parts+=[p for p in ['word/footnotes.xml','word/endnotes.xml'] if p in z.namelist()]
        else:
            parts=numbered(z,r'ppt/slides/slide([0-9]+)\.xml')
            if not parts: raise ValueError('missing-slides')
        for part in parts:
            for node in xml(z,part,'p'):
                out=[]
                for item in node.iter():
                    if not isinstance(item.tag,str): continue
                    tag=etree.QName(item).localname
                    if tag=='t': out.append(item.text or '')
                    elif tag in ('tab','br','cr'): out.append(' ')
                yield ''.join(out)+'\n'

# Only the visible text of common RTF. Skip destinations containing pictures,
# object data, metadata and field instructions. Never invoke a document app.
TOKEN=re.compile(r"\\([A-Za-z]+)(-?\d+)? ?|\\'([0-9A-Fa-f]{2})|\\(.)|([{}])|([^\\{}\r\n]+)")
IGNORE=set('fonttbl colortbl stylesheet info pict object datastore listtable listoverridetable themedata filetbl fldinst xmlnstbl generator datafield docvar rsidtbl colorSchemeMapping'.split())
def rtf(f):
    s=f.read(8*M+1)
    if len(s)>8*M or not s.startswith(b'{\\rtf'): raise ValueError('rtf-format')
    stack=[]; hidden=False; uc=1; skip=0; enc='cp1252'
    for word,num,hx,esc,br,t in TOKEN.findall(s.decode('latin1')):
        if br=='{': stack.append((hidden,uc,enc))
        elif br=='}':
            if stack: hidden,uc,enc=stack.pop()
            skip=0
        elif esc=='*' or word in IGNORE: hidden=True
        elif hidden: continue
        elif word=='bin': raise ValueError('rtf-binary')
        elif word=='ansicpg' and num.isdigit():
            try: enc=codecs.lookup({'10000':'mac_roman','0':'cp1252'}.get(num,'cp'+num)).name
            except LookupError: enc='cp1252'
        elif word=='uc': uc=max(0,int(num))
        elif word=='u':
            yield chr(int(num)&65535)
            skip=uc
        elif word in ('line','par','row'): yield '\n'
        elif word in ('tab','cell'): yield '\t'
        elif not word:
            v=(bytes.fromhex(hx) if hx else (t or esc).encode('latin1')).decode(enc,'replace')
            yield v[skip:]
            skip=max(0,skip-len(v))

def plain(f):
    head=f.read(4096); f.seek(0)
    if head.startswith((codecs.BOM_UTF16_LE,codecs.BOM_UTF16_BE)): enc='utf-16'
    elif b'\x00' in head: raise ValueError('binary')
    else:
        try: codecs.getincrementaldecoder('utf-8')(errors='strict').decode(head); enc='utf-8-sig'
        except UnicodeDecodeError: enc='cp1252'
    decoder=codecs.getincrementaldecoder(enc)(errors='replace')
    while block:=f.read(65536): yield decoder.decode(block)
    yield decoder.decode(b'',True)

def extract(f,ext,tmp):
    f.seek(0)
    if ext=='pdf':
        with tempfile.TemporaryFile(dir=tmp) as out:
            p=subprocess.run(['/usr/bin/pdftotext','-enc','UTF-8','-','-'],stdin=f,
                 stdout=out,stderr=subprocess.DEVNULL,timeout=100)
            if p.returncode: raise ValueError('pdf-unreadable')
            out.seek(0)
            yield from plain(out)
    elif ext in ('docx','xlsx','pptx'): yield from office(f,ext)
    elif ext=='rtf': yield from rtf(f)
    elif ext in FORMATS: yield from plain(f)
    else: raise ValueError('unsupported')

def chunks(pieces,vault):
    # Redact before indexing. Keep originals in iCloud, never enqueue duplicate
    # credentials or write extracts into the data repo. Keep sections bounded.
    buf=io.StringIO()
    def clean(s):
        s=s.replace('\x00',' ').replace('\x0c','\n').encode('utf-8','replace').decode()
        out=[]; pos=0
        for x in vault.find(s):
            out.extend((s[pos:x['start']],'[REDACTED]'))
            pos=x['end']
        out.append(s[pos:])
        return ''.join(out)
    in_key=False
    for piece in pieces:
        buf.write(piece)
        if buf.tell()<65536: continue
        s=buf.getvalue(); buf=io.StringIO()
        while len(s)>=65536:
            end=max(s.rfind('\n',24576,49152),s.rfind(' ',24576,49152))+1 or 32768
            part,s=s[:end],s[end:]
            if in_key:
                m=re.search(r'-----END [A-Z ]*PRIVATE KEY-----',part)
                if not m: continue
                part=part[m.end():]; in_key=False
            if re.search(r'-----BEGIN [A-Z ]*PRIVATE KEY-----',part) and 'PRIVATE KEY-----' in part and '-----END ' not in part:
                in_key=True
            yield clean(part)
        buf.write(s)
    tail=buf.getvalue()
    if in_key:
        m=re.search(r'-----END [A-Z ]*PRIVATE KEY-----',tail)
        tail=tail[m.end():] if m else ''
    if tail: yield clean(tail)
