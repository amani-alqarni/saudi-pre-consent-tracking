"""
robustness.py - re-classifies the stored requests with a second tracker list (EasyPrivacy)
and compares the result with the Disconnect-based classification used in the paper.

Usage:  python robustness.py              (downloads EasyPrivacy into data/ if missing)
Output: output/results/robustness.md
"""
import collections, os, sqlite3, ssl, sys, urllib.request

import adblock
import analyze as A

HERE = os.path.dirname(os.path.abspath(__file__))
EP_PATH = os.path.join(HERE, "data", "easyprivacy.txt")
EP_URL = "https://easylist.to/easylist/easyprivacy.txt"
MIN_REQ = 3  # same exclusion rule as analyze.py

# Playwright resource types -> adblock request types
RTYPE = {"xhr": "xmlhttprequest", "fetch": "xmlhttprequest", "eventsource": "xmlhttprequest",
         "websocket": "websocket", "texttrack": "media", "manifest": "other"}


def get_easyprivacy():
    if not os.path.exists(EP_PATH):
        try:
            import certifi
            ctx = ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            ctx = ssl.create_default_context()
        req = urllib.request.Request(EP_URL, headers={"User-Agent": "Mozilla/5.0 (research)"})
        with urllib.request.urlopen(req, timeout=120, context=ctx) as r, open(EP_PATH, "wb") as f:
            f.write(r.read())
    with open(EP_PATH, encoding="utf-8", errors="ignore") as f:
        text = f.read()
    version = next((l.split(":", 1)[1].strip() for l in text.splitlines()[:30]
                    if l.lower().startswith("! version")), "unknown")
    return text, version


def kappa(a, b, c, d):
    """Cohen's kappa for a 2x2 table: a=both, b=only1, c=only2, d=neither."""
    n = a + b + c + d
    po = (a + d) / n
    pe = ((a + b) * (a + c) + (c + d) * (b + d)) / (n * n)
    return (po - pe) / (1 - pe) if pe < 1 else 1.0


def main():
    text, version = get_easyprivacy()
    fs = adblock.FilterSet()
    fs.add_filter_list(text)
    engine = adblock.Engine(filter_set=fs, optimize=True)
    dmap = A.load_disconnect()
    db = sqlite3.connect(os.path.join(HERE, "output", "crawl.db"))

    res = collections.defaultdict(dict)
    for vid, site, mode, ok, clicked, start_url, final_url in db.execute(
            "SELECT id, site, mode, ok, clicked, start_url, final_url FROM visits"):
        srd = A.reg_domain(site.split("//")[-1].split("/")[0])
        owner = A.tracker_of(srd, dmap)
        owner = owner[0] if owner else None
        source = final_url or start_url or f"https://{site}/"
        phase = "reload" if mode != "none" else None
        n, ep, dc = 0, set(), set()
        for url, host, rtype, ph in db.execute(
                "SELECT url, host, rtype, phase FROM requests WHERE visit_id=?", (vid,)):
            n += 1
            if phase and ph != phase:
                continue
            if not host or A.reg_domain(host) == srd:
                continue
            try:
                if engine.check_network_urls(url, source, RTYPE.get(rtype, rtype or "other")).matched:
                    ep.add(A.reg_domain(host))
            except Exception:
                pass
            t = A.tracker_of(host, dmap)
            if t and t[0] != owner:
                dc.add(t[0])
        res[site][mode] = dict(ok=ok, n=n, clicked=clicked, ep=ep, dc=dc)

    use = [s for s, d in res.items() if d.get("none", {}).get("ok") and d["none"]["n"] > MIN_REQ]
    N = len(use)
    a = sum(bool(res[s]["none"]["ep"]) and bool(res[s]["none"]["dc"]) for s in use)
    b = sum(bool(res[s]["none"]["dc"]) and not res[s]["none"]["ep"] for s in use)
    c = sum(bool(res[s]["none"]["ep"]) and not res[s]["none"]["dc"] for s in use)
    d = N - a - b - c
    ep_pre = a + c
    union_pre = a + b + c
    rej = [s for s in use if res[s].get("reject", {}).get("clicked")]
    ep_rej = sum(bool(res[s]["reject"]["ep"]) for s in rej)
    acc = [s for s in use if res[s].get("accept", {}).get("clicked")]
    ep_acc = sum(bool(res[s]["accept"]["ep"]) for s in acc)

    lines = [
        "# Robustness check: EasyPrivacy vs Disconnect", "",
        f"- EasyPrivacy version: {version}",
        f"- Analysed sites: {N}",
        f"- Tracking before interaction, EasyPrivacy: {A.fmt(ep_pre, N)}",
        f"- Tracking before interaction, Disconnect: {A.fmt(a + b, N)}",
        f"- Tracking before interaction, either list: {A.fmt(union_pre, N)}",
        f"- Site-level agreement: both {a}, Disconnect only {b}, EasyPrivacy only {c}, neither {d}; "
        f"Cohen's kappa = {kappa(a, b, c, d):.2f}",
        f"- Tracking after Reject (EasyPrivacy): {A.fmt(ep_rej, len(rej))}",
        f"- Tracking after Accept (EasyPrivacy): {A.fmt(ep_acc, len(acc))}",
    ]
    os.makedirs(os.path.join(HERE, "output", "results"), exist_ok=True)
    with open(os.path.join(HERE, "output", "results", "robustness.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    sys.exit(main())
