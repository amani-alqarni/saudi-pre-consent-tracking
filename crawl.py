"""
crawl.py - visits each site three times in a fresh, empty browser profile:

  none   : load the page and do nothing (pre-consent behaviour)
  reject : load, find the cookie banner's reject button, click it, keep observing
  accept : load, find the accept button, click it, keep observing

Every network request and every cookie is stored in output/crawl.db (SQLite).
The crawl can be stopped at any time (Ctrl+C) and resumed: finished visits are skipped.

Usage:
  python crawl.py --limit 30          pilot (first 30 sites)
  python crawl.py                     all sites in data/sites.csv
  python crawl.py --sites test_sites.csv --limit 1
"""
import argparse, asyncio, csv, os, socket, sqlite3, sys, time
from urllib.parse import urlparse

from playwright.async_api import async_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
MODES = ["none", "reject", "accept"]

REJECT_WORDS = [
    "رفض الكل", "رفض الجميع", "رفض جميع", "رفض ملفات", "رفض الكوكيز", "رفض", "أرفض", "ارفض",
    "عدم الموافقة", "غير موافق", "لا أوافق", "لا اوافق",
    "الضرورية فقط", "الضرورية فقط", "الأساسية فقط", "ملفات الارتباط الضرورية فقط",
    "reject all", "reject", "decline all", "decline", "deny", "refuse", "disagree",
    "necessary only", "only necessary", "essential only", "only essential",
    "use necessary cookies only", "accept necessary only", "continue without accepting",
]
AVOID = {
    "reject": ["قبول الكل", "accept all", "إعدادات", "settings", "تخصيص", "customi", "manage", "إدارة"],
    "accept": ["إلغاء", "الغاء", "عدم", "غير", "رفض", "لا ", "cancel", "withdraw", "reject", "decline",
               "only", "فقط", "necessary", "essential", "الضرورية", "إعدادات", "settings",
               "تخصيص", "customi", "manage", "إدارة"],
    "none": [],
}
ACCEPT_WORDS = [
    "قبول الكل", "قبول الجميع", "قبول جميع", "قبول", "أقبل", "اقبل", "موافق", "أوافق", "اوافق",
    "الموافقة", "السماح بالكل", "السماح للكل", "حسناً", "حسنا", "فهمت",
    "accept all", "accept all cookies", "accept cookies", "accept", "allow all", "allow cookies",
    "allow", "agree", "i agree", "i accept", "got it", "ok", "okay", "yes",
    "الاستمرار", "الاستمرار في التصفح", "متابعة", "continue", "continue to browse",
]
BANNER_WORDS = ["cookie", "كوكيز", "ملفات تعريف الارتباط", "ملفات الارتباط", "الكوكيز", "consent", "gdpr", "pdpl"]

# JavaScript run inside every frame: marks the best matching clickable element.
FIND_JS = r"""
([words, banner, avoid]) => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const visible = el => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none' && st.opacity !== '0'; };
  const deepAll = (root, sel) => {          // querySelectorAll that also enters open shadow roots
    const out = [...root.querySelectorAll(sel)];
    for (const el of root.querySelectorAll('*')) if (el.shadowRoot) out.push(...deepAll(el.shadowRoot, sel));
    return out; };
  const textOf = el => el.shadowRoot ? (el.innerText + ' ' + (el.shadowRoot.textContent || '')) : el.innerText;
  const hasWord = el => { const t = norm(textOf(el)); return banner.some(w => t.includes(w)); };
  // A consent banner = a visible overlay (fixed/sticky/dialog) whose text mentions cookies/consent.
  // Inside a small iframe (typical CMP), the whole frame counts as the banner.
  let containers = [];
  const inFrame = window !== window.top;
  const bodyText = norm(document.body ? document.body.innerText : '');
  if (inFrame && bodyText.length < 5000 && banner.some(w => bodyText.includes(w))) {
    containers = [document.body];
  } else {
    for (const el of deepAll(document.body, '*')) {
      const st = getComputedStyle(el);
      const overlay = st.position === 'fixed' || st.position === 'sticky' ||
        el.getAttribute('role') === 'dialog' || el.getAttribute('aria-modal') === 'true';
      if (overlay && visible(el) && hasWord(el)) containers.push(el);
    }
  }
  if (!containers.length) return {found: false, text: null, banner: false};
  const sel = 'button, a, [role=button], input[type=button], input[type=submit], div[onclick], span[onclick]';
  const els = [];
  for (const c of containers) els.push(...deepAll(c.shadowRoot || c, sel), ...(c.shadowRoot ? deepAll(c, sel) : []));
  for (const w of words) {            // words are ordered from most to least specific
    for (const el of els) {
      const t = norm(el.innerText || el.value || el.getAttribute('aria-label'));
      if (!t || t.length > 40) continue;
      if (avoid.some(a => t.includes(a))) continue;
      const exactOnly = ['متابعة', 'الاستمرار', 'continue', 'ok', 'okay', 'yes'].includes(w);
      const hit = t === w || (!exactOnly && (w.length > 3 ? t.includes(w) : t.startsWith(w + ' ')));
      if (hit && visible(el)) {
        el.setAttribute('data-ptk', '1');
        return {found: true, text: t, banner: true};
      }
    }
  }
  return {found: false, text: null, banner: true};
}
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS visits(
  id INTEGER PRIMARY KEY, site TEXT, rank INTEGER, sector TEXT, mode TEXT,
  start_url TEXT, final_url TEXT, ok INTEGER, error TEXT,
  banner_seen INTEGER, button_found INTEGER, clicked INTEGER, button_text TEXT,
  t_start REAL, t_click REAL, t_end REAL, UNIQUE(site, mode));
CREATE TABLE IF NOT EXISTS requests(
  visit_id INTEGER, ts REAL, url TEXT, host TEXT, rtype TEXT, method TEXT, phase TEXT);
CREATE TABLE IF NOT EXISTS cookies(
  visit_id INTEGER, name TEXT, domain TEXT, expires REAL, secure INTEGER,
  http_only INTEGER, same_site TEXT);
CREATE INDEX IF NOT EXISTS ix_req ON requests(visit_id);
CREATE INDEX IF NOT EXISTS ix_ck ON cookies(visit_id);
"""


def online():
    for host in ("www.google.com", "www.cloudflare.com"):
        try:
            socket.create_connection((host, 443), timeout=5).close()
            return True
        except OSError:
            pass
    return False


async def wait_online():
    """Pause the crawl while the internet is down, so no visit is wasted."""
    if online():
        return
    print("No internet connection - waiting (the crawl continues automatically) ...", flush=True)
    while not online():
        await asyncio.sleep(20)
    print("Internet is back - continuing.", flush=True)


def load_sites(path, start, limit):
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    rows = rows[start:]
    return rows[:limit] if limit else rows


async def find_and_click(page, words, state, avoid):
    """Look for the button in the main frame and all iframes (CMPs often use iframes)."""
    banner = False
    for frame in page.frames:
        try:
            res = await asyncio.wait_for(frame.evaluate(FIND_JS, [words, BANNER_WORDS, avoid]), 15)
        except Exception:
            continue
        banner = banner or res.get("banner", False)
        if res.get("found"):
            state["phase"] = "post"   # requests fired by the click itself count as post-click
            state["t_click"] = time.time()
            try:
                await frame.locator('[data-ptk="1"]').first.click(timeout=4000)
                return banner, True, True, res["text"]
            except Exception:
                state["phase"] = "pre"
                return banner, True, False, res["text"]
    return banner, False, False, None


async def visit(browser, db, site, mode, args):
    domain = site["domain"]
    ctx = await browser.new_context(
        locale="ar-SA", timezone_id="Asia/Riyadh", viewport={"width": 1366, "height": 900},
        user_agent=("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
        ignore_https_errors=True)
    page = await ctx.new_page()
    reqs, state = [], {"phase": "pre"}

    def on_req(r):
        try:
            reqs.append((time.time(), r.url, urlparse(r.url).hostname or "",
                         r.resource_type, r.method, state["phase"]))
        except Exception:
            pass
    ctx.on("request", on_req)

    rec = dict(site=domain, rank=int(site.get("tranco_rank") or 0), sector=site.get("sector", ""),
               mode=mode, start_url=None, final_url=None, ok=0, error=None, banner_seen=0,
               button_found=0, clicked=0, button_text=None, t_start=time.time(),
               t_click=None, t_end=None)
    urls = ([domain] if domain.startswith(("http://", "https://", "file://"))
            else [f"https://{domain}", f"https://www.{domain}", f"http://{domain}"])
    for u in urls:
        try:
            await page.goto(u, wait_until="domcontentloaded", timeout=args.timeout * 1000)
            rec.update(start_url=u, ok=1, error=None)
            try:
                await page.wait_for_load_state("load", timeout=15000)
            except Exception:
                pass
            break
        except Exception as e:
            rec["error"] = str(e).splitlines()[0][:300]
    if rec["ok"]:
        await page.wait_for_timeout(args.banner_wait * 1000)
        if mode == "none":
            await page.wait_for_timeout(args.wait * 1000)
            banner, *_ = await find_and_click_probe(page)
            rec["banner_seen"] = int(banner)
        else:
            words = REJECT_WORDS if mode == "reject" else ACCEPT_WORDS
            for attempt in range(4):
                banner, found, clicked, text = await find_and_click(page, words, state, AVOID[mode])
                if found or not banner:
                    break
                await page.wait_for_timeout(2000)
            rec.update(banner_seen=int(banner), button_found=int(found), clicked=int(clicked),
                       button_text=text)
            if clicked:
                rec["t_click"] = state["t_click"]
                await page.wait_for_timeout(3000)
                # Reload so the site applies the stored choice; everything loaded now is
                # attributable to the consent decision (standard post-consent measurement).
                state["phase"] = "reload"
                try:
                    await page.reload(wait_until="load", timeout=args.timeout * 1000)
                except Exception:
                    pass
            await page.wait_for_timeout(args.wait * 1000)
        try:
            shots = os.path.join(os.path.dirname(args.db), "shots")
            os.makedirs(shots, exist_ok=True)
            safe = domain.replace("/", "_").replace(":", "_")
            await page.screenshot(path=os.path.join(shots, f"{safe}_{mode}.jpg"), type="jpeg", quality=45, timeout=15000)
        except Exception:
            pass
        try:
            rec["final_url"] = page.url
        except Exception:
            pass
    rec["t_end"] = time.time()
    try:
        cookies = await ctx.cookies()
    except Exception:
        cookies = []
    await ctx.close()

    cur = db.execute(
        "INSERT OR REPLACE INTO visits(site,rank,sector,mode,start_url,final_url,ok,error,"
        "banner_seen,button_found,clicked,button_text,t_start,t_click,t_end) "
        "VALUES(:site,:rank,:sector,:mode,:start_url,:final_url,:ok,:error,:banner_seen,"
        ":button_found,:clicked,:button_text,:t_start,:t_click,:t_end)", rec)
    vid = cur.lastrowid
    db.executemany("INSERT INTO requests VALUES(?,?,?,?,?,?,?)", [(vid, *r) for r in reqs])
    db.executemany("INSERT INTO cookies VALUES(?,?,?,?,?,?,?)",
                   [(vid, c.get("name"), c.get("domain"), c.get("expires"), int(c.get("secure", 0)),
                     int(c.get("httpOnly", 0)), c.get("sameSite")) for c in cookies])
    db.commit()
    return rec


async def find_and_click_probe(page):
    """Banner detection only (no click), used in the 'none' mode."""
    banner = False
    for frame in page.frames:
        try:
            res = await asyncio.wait_for(frame.evaluate(FIND_JS, [[], BANNER_WORDS, []]), 15)
            banner = banner or res.get("banner", False)
        except Exception:
            continue
    return banner, False, False, None


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sites", default=os.path.join(HERE, "data", "sites.csv"))
    ap.add_argument("--db", default=os.path.join(HERE, "output", "crawl.db"))
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--limit", type=int, default=0, help="0 = all sites")
    ap.add_argument("--wait", type=int, default=10, help="seconds observed after load/click")
    ap.add_argument("--banner-wait", type=int, default=4, help="seconds for the banner to appear")
    ap.add_argument("--workers", type=int, default=3, help="parallel browsers")
    ap.add_argument("--retry-slow", action="store_true",
                    help="visit again visits that took abnormally long (e.g. the Mac slept)")
    ap.add_argument("--retry-nobutton", action="store_true",
                    help="visit again reject/accept visits where a banner was seen but no button found")
    ap.add_argument("--retry-failed", action="store_true",
                    help="visit again the site/mode pairs that failed or crashed")
    ap.add_argument("--timeout", type=int, default=45, help="page load timeout (s)")
    args = ap.parse_args()

    os.makedirs(os.path.dirname(args.db), exist_ok=True)
    db = sqlite3.connect(args.db)
    db.executescript(SCHEMA)
    if args.retry_slow:
        bad = db.execute("SELECT id FROM visits WHERE t_end - t_start > 240").fetchall()
        for (vid,) in bad:
            db.execute("DELETE FROM requests WHERE visit_id=?", (vid,))
            db.execute("DELETE FROM cookies WHERE visit_id=?", (vid,))
            db.execute("DELETE FROM visits WHERE id=?", (vid,))
        db.commit()
        print(f"Re-visiting {len(bad)} visits that took abnormally long.")
    if args.retry_nobutton:
        bad = db.execute("SELECT id FROM visits WHERE mode!='none' AND banner_seen=1 AND button_found=0").fetchall()
        for vid, mode, text in db.execute("SELECT id, mode, button_text FROM visits WHERE clicked=1").fetchall():
            if text and (any(a in text for a in AVOID[mode]) or
                         (mode == "accept" and text.startswith(("متابعة ", "continue ")) and text != "continue to browse")):
                bad.append((vid,))
        for (vid,) in bad:
            db.execute("DELETE FROM requests WHERE visit_id=?", (vid,))
            db.execute("DELETE FROM cookies WHERE visit_id=?", (vid,))
            db.execute("DELETE FROM visits WHERE id=?", (vid,))
        db.commit()
        print(f"Re-visiting {len(bad)} banner visits where no button was found.")
    if args.retry_failed:
        bad = db.execute("SELECT id FROM visits WHERE ok=0").fetchall()
        for (vid,) in bad:
            db.execute("DELETE FROM requests WHERE visit_id=?", (vid,))
            db.execute("DELETE FROM cookies WHERE visit_id=?", (vid,))
            db.execute("DELETE FROM visits WHERE id=?", (vid,))
        db.commit()
        print(f"Retrying {len(bad)} failed visits.")
    done = {(s, m) for s, m in db.execute("SELECT site, mode FROM visits")}
    sites = load_sites(args.sites, args.start, args.limit)
    todo = [(s, m) for s in sites for m in MODES if (s["domain"], m) not in done]
    print(f"{len(sites)} sites, {len(todo)} visits to do ({len(done)} already done).")

    queue = asyncio.Queue()
    for item in todo:
        queue.put_nowait(item)
    total, counter, t0 = len(todo), [0], time.time()

    async def worker(p):
        browser = await p.chromium.launch(headless=True)
        while True:
            try:
                site, mode = queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            await wait_online()
            try:
                rec = await asyncio.wait_for(visit(browser, db, site, mode, args),
                                             timeout=args.timeout * 3 + args.wait + 60)
                status = "ok" if rec["ok"] else "FAIL"
                if not rec["ok"] and not online():
                    for (vid,) in db.execute("SELECT id FROM visits WHERE site=? AND mode=?",
                                             (site["domain"], mode)).fetchall():
                        db.execute("DELETE FROM requests WHERE visit_id=?", (vid,))
                        db.execute("DELETE FROM cookies WHERE visit_id=?", (vid,))
                        db.execute("DELETE FROM visits WHERE id=?", (vid,))
                    db.commit()
                    queue.put_nowait((site, mode))
                    status = "OFFLINE (will retry)"
                extra = f" clicked='{rec['button_text']}'" if rec["clicked"] else ""
            except Exception as e:
                status, extra = "ERROR", f" {str(e)[:80]}"
                db.execute("INSERT OR REPLACE INTO visits(site,rank,sector,mode,ok,error,t_start,t_end) "
                           "VALUES(?,?,?,?,0,?,?,?)", (site["domain"], int(site.get("tranco_rank") or 0),
                           site.get("sector", ""), mode, ("visit timeout/crash: " + (str(e) or type(e).__name__))[:300],
                           time.time(), time.time()))
                db.commit()
                try:  # restart the browser if it crashed
                    await browser.close()
                except Exception:
                    pass
                browser = await p.chromium.launch(headless=True)
            counter[0] += 1
            i = counter[0]
            eta = (time.time() - t0) / i * max(queue.qsize(), 0) / 60
            print(f"[{i}/{total}] {site['domain']:<35} {mode:<6} {status}{extra}  (~{eta:.0f} min left)",
                  flush=True)
        await browser.close()

    async with async_playwright() as p:
        await asyncio.gather(*(worker(p) for _ in range(max(1, args.workers))))
    db.close()
    print("Crawl finished. Now run: python analyze.py")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to resume.")
        sys.exit(0)
