"""Read ONE public Google Maps saved list (placelists share link) with headless Chromium. Read-only: no sign-in, no clicks that change anything.
Returns {header, header_count, items:[{name, rating, reviews, category, status, note, extra}], rendered, complete}.
Run with a Python that has Playwright, and a Chromium build (AUTOGRAPH_CHROMIUM, default /usr/bin/chromium)."""
from autograph.core import settings
import os, re, time, json
from playwright.sync_api import sync_playwright
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/154.0 Safari/537.36"
JS_ITEMS = """() => [...document.querySelectorAll('button.SMP2wb')].map(bt => {
  const box = bt.closest('.m6QErb.XiKgde') || bt.parentElement;
  const name = (bt.querySelector('.fontHeadlineSmall') || {}).innerText || '';
  const rate = bt.querySelector('[role=img][aria-label*=star]');
  const blocks = [...bt.querySelectorAll('.IIrLbb')].filter(b => !b.querySelector('[role=img]')).map(b => b.innerText.trim()).filter(Boolean);
  const status = [...bt.querySelectorAll('.eXlrNe')].map(e => e.innerText.trim()).filter(Boolean);
  const noteEl = box.querySelector('.CBCByb .u5DVOd, .u5DVOd');
  return {name: name.trim(), rate: rate ? rate.getAttribute('aria-label') : '', blocks, status, note: noteEl ? noteEl.innerText : ''};
})"""
JS_SCROLL = """() => { const bs = document.querySelectorAll('button.SMP2wb'); if (!bs.length) return 0; let e = bs[bs.length-1];
  while (e && !(e.scrollHeight > e.clientHeight + 20 && !['visible','hidden'].includes(getComputedStyle(e).overflowY))) e = e.parentElement;
  if (e) e.scrollTop = e.scrollHeight; else window.scrollTo(0, document.body.scrollHeight); return bs.length; }"""
JS_HEADER = """() => { const t = [...document.querySelectorAll('div')].map(d => d.innerText || '').filter(s => /\\d+\\s+places?/.test(s) && s.length < 160).sort((a,b)=>a.length-b.length)[0]; return t || ''; }"""
JS_CONT = "let e = document.querySelector('button.SMP2wb'); while (e && !(e.scrollHeight > e.clientHeight + 20 && !['visible','hidden'].includes(getComputedStyle(e).overflowY))) e = e.parentElement;"
JS_TOP = "() => {" + JS_CONT + " if (e) e.scrollTop = 0; }"
JS_STEP = "() => {" + JS_CONT + " if (!e) return false; const before = e.scrollTop; e.scrollTop = before + Math.max(300, e.clientHeight * 0.6); return e.scrollTop > before; }"
def merge(old, new):
    """keep the richest value seen for each field across passes"""
    out = dict(old)
    for k in ("rate", "note"):
        if not out.get(k) and new.get(k): out[k] = new[k]
    for k in ("blocks", "status"):
        if len(new.get(k) or []) > len(out.get(k) or []): out[k] = new[k]
    if not out.get("name") and new.get("name"): out["name"] = new["name"]
    return out
def parse_rating(label):
    m = re.match(r"([\d.]+) stars? ([\d,]+) Reviews?", label or "")
    return (float(m.group(1)), int(m.group(2).replace(",", ""))) if m else (None, None)
def read_list(url, max_scrolls=400, tries=3):
    last = None
    for attempt in range(1, tries + 1):
        with sync_playwright() as p:
            b = p.chromium.launch(executable_path=os.environ.get("AUTOGRAPH_CHROMIUM", "/usr/bin/chromium"), headless=True, args=["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"])
            try:
                pg = b.new_context(viewport={"width": 1280, "height": 1600}, locale="en-US", user_agent=UA).new_page()
                pg.goto(url, wait_until="domcontentloaded", timeout=90000); pg.wait_for_selector("button.SMP2wb", timeout=90000); time.sleep(3)
                prev, stable = -1, 0
                for i in range(max_scrolls):
                    n = pg.evaluate(JS_SCROLL); time.sleep(1.1)
                    n2 = pg.evaluate("()=>document.querySelectorAll('button.SMP2wb').length")
                    stable = stable + 1 if n2 == prev else 0; prev = n2
                    if stable >= (5 + 2 * (attempt - 1)): break
                header = pg.evaluate(JS_HEADER)
                # Maps fills in each place's rating/category only once it has been on screen: walk the list top to bottom and merge what each pass sees
                raw = pg.evaluate(JS_ITEMS); pg.evaluate(JS_TOP); time.sleep(1.5)
                for step in range(400):
                    cur = pg.evaluate(JS_ITEMS)
                    for i, r in enumerate(cur):
                        if i < len(raw): raw[i] = merge(raw[i], r)
                    if not pg.evaluate(JS_STEP): break
                    time.sleep(0.9)
                time.sleep(1.5); cur = pg.evaluate(JS_ITEMS)
                for i, r in enumerate(cur):
                    if i < len(raw): raw[i] = merge(raw[i], r)
            finally: b.close()
        m = re.search(r"([\d,]+)\s+places?", header); hc = int(m.group(1).replace(",", "")) if m else None
        title = header.split("\n")[0] if header else ""
        items = []
        for r in raw:
            rating, reviews = parse_rating(r["rate"])
            blocks = r["blocks"]; status = r["status"][0] if r["status"] else ""
            rest = [x for x in blocks if x != status and not x.startswith(status or "\0")] if status else blocks
            items.append({"name": r["name"], "rating": rating, "reviews": reviews, "status": status, "blocks": rest, "note": r["note"].strip()})
        last = {"header": header.replace("\n", " | "), "title": title, "header_count": hc, "rendered": len(items), "items": items, "attempt": attempt}
        if hc is not None and len(items) >= hc: last["complete"] = True; return last
    last["complete"] = (last["header_count"] is not None and last["rendered"] >= last["header_count"]); return last
if __name__ == "__main__":
    import sys; r = read_list(sys.argv[1]); json.dump(r, open(sys.argv[2], "w"), ensure_ascii=False, indent=0); print(r["title"], r["header_count"], r["rendered"], r["complete"], "attempt", r["attempt"])
