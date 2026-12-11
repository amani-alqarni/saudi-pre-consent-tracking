"""
analyze.py - turns output/crawl.db into tables, figures and a summary.

Outputs (output/results/):
  summary.md                 main numbers in plain text
  table_modes.csv            tracking under none / reject / accept, with Wilson 95% CIs
  table_sectors.csv          pre-consent tracking by sector + chi-square test
  table_companies.csv        tracker companies contacted before consent
  table_countries.csv        destination countries of tracker hosts before consent
  per_site.csv               one row per site (for checking / appendix)
  fig1_modes.png ... fig4_countries.png

Usage: python analyze.py
"""
import csv, json, math, os, socket, sqlite3, sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

import tldextract

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
OUT = os.path.join(HERE, "output", "results")
EXCLUDE_CATS = {"Content", "ConsentManagers"}  # embedded content / consent tools are not tracking
CAT_PRIORITY = ["Advertising", "Analytics", "Social", "FingerprintingInvasive",
                "FingerprintingGeneral", "Cryptomining", "Email", "Anti-fraud"]
_extract = tldextract.TLDExtract(cache_dir=os.path.join(DATA, "tld_cache"))


def reg_domain(host):
    host = (host or "").lstrip(".").lower()
    e = _extract(host)
    return f"{e.domain}.{e.suffix}" if e.suffix else host


def wilson(k, n, z=1.96):
    if n == 0:
        return (float("nan"),) * 3
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return p, max(0, c - h), min(1, c + h)


def fmt(k, n):
    p, lo, hi = wilson(k, n)
    return f"{k}/{n} ({100*p:.1f}%, 95% CI {100*lo:.1f}-{100*hi:.1f})" if n else "n/a"


def load_disconnect():
    path = os.path.join(DATA, "disconnect_services.json")
    out = {}
    with open(path, encoding="utf-8") as f:
        cats = json.load(f)["categories"]
    for cat, entries in cats.items():
        if cat in EXCLUDE_CATS:
            continue
        for entry in entries:
            for company, sites in entry.items():
                for _home, doms in sites.items():
                    if not isinstance(doms, list):
                        continue
                    for d in doms:
                        d = d.lower()
                        old = out.get(d)
                        rank = CAT_PRIORITY.index(cat) if cat in CAT_PRIORITY else 99
                        if old is None or rank < old[2]:
                            out[d] = (company, cat, rank)
    excl = set()
    for cat in EXCLUDE_CATS:   # a domain listed as content/consent anywhere is not counted
        for entry in cats.get(cat, []):
            for company, sites in entry.items():
                for _home, doms in sites.items():
                    if isinstance(doms, list):
                        excl.update(d.lower() for d in doms)
    return {d: v[:2] for d, v in out.items() if d not in excl}


def load_hq():
    """Company -> country of the parent company's headquarters (companies_hq.csv)."""
    path = os.path.join(HERE, "companies_hq.csv")
    if not os.path.exists(path):
        return {}
    with open(path, newline="", encoding="utf-8") as f:
        return {r["company"]: r["hq_country"] for r in csv.DictReader(f)}


def tracker_of(host, dmap):
    """Match host or any parent domain against the Disconnect list."""
    parts = (host or "").lower().split(".")
    for i in range(len(parts) - 1):
        hit = dmap.get(".".join(parts[i:]))
        if hit:
            return hit
    return None


def resolve_countries(hosts):
    mmdb = os.path.join(DATA, "dbip-country.mmdb")
    if not os.path.exists(mmdb):
        return {}
    import maxminddb
    reader = maxminddb.open_database(mmdb)

    def one(h):
        try:
            ip = socket.getaddrinfo(h, 443, proto=socket.IPPROTO_TCP)[0][4][0]
            rec = reader.get(ip) or {}
            return h, rec.get("country", {}).get("iso_code", "??")
        except Exception:
            return h, "??"
    socket.setdefaulttimeout(5)
    with ThreadPoolExecutor(32) as ex:
        return dict(ex.map(one, sorted(hosts)))


def chi_square(table):
    try:
        from scipy.stats import chi2_contingency
        chi2, p, dof, _ = chi2_contingency(table)
        return chi2, p, dof
    except Exception:
        return None


def main():
    db_path = os.path.join(HERE, "output", "crawl.db")
    if not os.path.exists(db_path):
        sys.exit("output/crawl.db not found - run crawl.py first.")
    os.makedirs(OUT, exist_ok=True)
    dmap = load_disconnect()
    db = sqlite3.connect(db_path)
    visits = db.execute("SELECT id, site, sector, mode, ok, banner_seen, button_found, clicked "
                        "FROM visits").fetchall()

    per = defaultdict(dict)        # site -> mode -> info
    tracker_hosts_pre = set()
    for vid, site, sector, mode, ok, banner, found, clicked in visits:
        site_rd = reg_domain(site.split("//")[-1].split("/")[0])
        phase = "reload" if mode != "none" else None
        site_owner = tracker_of(site_rd, dmap)
        site_owner = site_owner[0] if site_owner else None
        q = "SELECT host, phase FROM requests WHERE visit_id=?"
        trackers, third = {}, set()
        for host, ph in db.execute(q, (vid,)):
            if phase and ph != phase:
                continue
            rd = reg_domain(host)
            if not host or rd == site_rd:
                continue
            third.add(rd)
            t = tracker_of(host, dmap)
            if t and t[0] != site_owner:     # same company as the site = first party
                trackers[host] = t
        ck = [(n, d) for n, d in db.execute("SELECT name, domain FROM cookies WHERE visit_id=?", (vid,))]
        tracker_cookies = [c for c in ck if tracker_of(c[1].lstrip("."), dmap)]
        per[site]["sector"] = "unrestricted .sa" if sector == "other-.sa" else sector
        nreq = db.execute("SELECT COUNT(*) FROM requests WHERE visit_id=?", (vid,)).fetchone()[0]
        per[site][mode] = dict(ok=ok, nreq=nreq, banner=banner, found=found, clicked=clicked,
                               trackers=trackers, third=third, cookies=len(ck),
                               tracker_cookies=len(tracker_cookies))
        if mode == "none" and ok:
            tracker_hosts_pre.update(trackers)

    # ---------- per-site table ----------
    with open(os.path.join(OUT, "per_site.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["site", "sector", "loaded", "banner", "pre_tracker_hosts", "pre_tracker_companies",
                     "pre_tracker_cookies", "reject_button", "reject_clicked", "post_reject_tracker_hosts",
                     "accept_clicked", "post_accept_tracker_hosts"])
        for s, d in per.items():
            n, r, a = d.get("none", {}), d.get("reject", {}), d.get("accept", {})
            w.writerow([s, d["sector"], n.get("ok"), n.get("banner"), len(n.get("trackers", {})),
                        len({c for c, _ in n.get("trackers", {}).values()}), n.get("tracker_cookies"),
                        r.get("found"), r.get("clicked"), len(r.get("trackers", {})),
                        a.get("clicked"), len(a.get("trackers", {}))])

    # A page that made 3 or fewer requests is an error or bot-block page (validated on screenshots),
    # not a usable homepage; such sites are reported separately and excluded from all denominators.
    MIN_REQ = 3
    reached = [s for s, d in per.items() if d.get("none", {}).get("ok")]
    loaded = [s for s in reached if per[s]["none"].get("nreq", 0) > MIN_REQ]
    blocked = [s for s in reached if s not in loaded]
    N = len(loaded)
    has = lambda s, m: bool(per[s].get(m, {}).get("trackers"))
    pre_k = sum(has(s, "none") for s in loaded)
    banner_k = sum(bool(per[s]["none"].get("banner")) for s in loaded)
    ck_k = sum(per[s]["none"].get("tracker_cookies", 0) > 0 for s in loaded)
    rej_sites = [s for s in loaded if per[s].get("reject", {}).get("clicked")]
    rej_k = sum(has(s, "reject") for s in rej_sites)
    acc_sites = [s for s in loaded if per[s].get("accept", {}).get("clicked")]
    acc_k = sum(has(s, "accept") for s in acc_sites)
    rej_avail = sum(bool(per[s].get("reject", {}).get("found")) for s in loaded)
    both = [s for s in loaded if per[s].get("reject", {}).get("clicked") and per[s].get("accept", {}).get("clicked")]
    same_k = sum(1 for s in both if per[s]["reject"]["trackers"] and
                 set(per[s]["reject"]["trackers"]) >= set(per[s]["accept"]["trackers"]))
    nob = [s for s in loaded if not per[s]["none"].get("banner")]
    nob_k = sum(has(s, "none") for s in nob)

    with open(os.path.join(OUT, "table_modes.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["measure", "k", "n", "pct", "ci_low", "ci_high"])
        for name, k, n in [("tracker request before any interaction", pre_k, N),
                           ("tracker cookie set before any interaction", ck_k, N),
                           ("cookie banner detected", banner_k, N),
                           ("reject button found", rej_avail, N),
                           ("tracker request after clicking reject", rej_k, len(rej_sites)),
                           ("tracker request after clicking accept", acc_k, len(acc_sites))]:
            p, lo, hi = wilson(k, n)
            w.writerow([name, k, n, round(100 * p, 1), round(100 * lo, 1), round(100 * hi, 1)])

    # ---------- sectors ----------
    sec = defaultdict(lambda: [0, 0])
    for s in loaded:
        sec[per[s]["sector"]][1] += 1
        sec[per[s]["sector"]][0] += has(s, "none")
    with open(os.path.join(OUT, "table_sectors.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["sector", "tracking_pre_consent", "sites", "pct", "ci_low", "ci_high"])
        for name, (k, n) in sorted(sec.items(), key=lambda x: -x[1][1]):
            p, lo, hi = wilson(k, n)
            w.writerow([name, k, n, round(100 * p, 1), round(100 * lo, 1), round(100 * hi, 1)])
    big = [(k, n - k) for name, (k, n) in sec.items() if n >= 10]
    chi = chi_square(big) if len(big) >= 2 else None

    # ---------- companies & countries ----------
    comp = Counter()
    for s in loaded:
        for c in {c for c, _ in per[s]["none"].get("trackers", {}).values()}:
            comp[c] += 1
    with open(os.path.join(OUT, "table_companies.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["company", "sites_pre_consent", "pct_of_loaded_sites"])
        for c, k in comp.most_common():
            w.writerow([c, k, round(100 * k / N, 1) if N else 0])

    catc = Counter()
    for s_ in loaded:
        for c in {cat for _c, cat in per[s_]["none"].get("trackers", {}).values()}:
            catc[c] += 1

    # Jurisdiction = HQ country of the company that owns the tracker (primary measure).
    hq = load_hq()
    juris = Counter(); foreign_k = 0; unmapped = set()
    for s in loaded:
        cs = set()
        for c, _cat in per[s]["none"].get("trackers", {}).values():
            cc = hq.get(c)
            if cc is None:
                unmapped.add(c); cc = "unmapped"
            cs.add(cc)
        for c in cs:
            juris[c] += 1
        if any(c not in ("SA", "unmapped") for c in cs):
            foreign_k += 1
    # Server location of endpoints (secondary; anycast CDNs make IP geolocation unreliable).
    # IP geolocation of anycast/CDN endpoints is unreliable; only computed on request (--ip).
    country_of = resolve_countries(tracker_hosts_pre) if "--ip" in sys.argv else {}
    ctry = Counter()
    for s in loaded:
        for c in {country_of.get(h, "??") for h in per[s]["none"].get("trackers", {})}:
            ctry[c] += 1
    with open(os.path.join(OUT, "table_countries.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["country", "sites_by_company_jurisdiction", "sites_by_server_ip_location"])
        for c in sorted(set(juris) | set(ctry), key=lambda c: -juris.get(c, 0)):
            w.writerow([c, juris.get(c, 0), ctry.get(c, 0)])
    with open(os.path.join(OUT, "unmapped_companies.txt"), "w") as f:
        f.write("\n".join(sorted(unmapped)))

    # ---------- figures ----------
    try:
        make_figures(N, pre_k, rej_k, len(rej_sites), acc_k, len(acc_sites), sec, comp, juris)
    except Exception as e:
        print("Figure error:", e)

    # ---------- summary ----------

    lines = [
        "# Crawl summary", "",
        f"- Sites attempted: {len(per)}; failed to load: {len(per) - len(reached)}; error/blocked page (<= {MIN_REQ} requests): {len(blocked)}; analysed: {N}",
        f"- Tracker request before any interaction: {fmt(pre_k, N)}",
        f"- Tracker cookie set before any interaction: {fmt(ck_k, N)}",
        f"- Cookie banner detected: {fmt(banner_k, N)}",
        f"- Reject button found: {fmt(rej_avail, N)}",
        f"- Tracking continues after clicking reject: {fmt(rej_k, len(rej_sites))}",
        f"- Tracking after clicking accept: {fmt(acc_k, len(acc_sites))}",
        f"- Reject has no effect (same trackers after reject as after accept): {fmt(same_k, len(both))}",
        f"- Tracking on sites with no cookie banner at all: {fmt(nob_k, len(nob))}",
        f"- Sites whose pre-consent trackers belong to companies headquartered outside Saudi Arabia: {fmt(foreign_k, N)}",
        "", "## Top tracker companies before consent",
    ] + [f"- {c}: {k} sites" for c, k in comp.most_common(10)] + [
        "", "## Tracker company jurisdiction (HQ country), pre-consent",
    ] + [f"- {c}: {k} sites" for c, k in juris.most_common(10)] + [
    ] + ([ "", "## Server IP location of tracker endpoints (secondary, CDN caveat)"] +
         [f"- {c}: {k} sites" for c, k in ctry.most_common(10)] if country_of else []) + [
        "", "## Pre-consent tracking by tracker category",
    ] + [f"- {c}: {k} sites" for c, k in catc.most_common()] + [
        "", "## Pre-consent tracking by sector",
    ] + [f"- {name}: {fmt(k, n)}" for name, (k, n) in sorted(sec.items(), key=lambda x: -x[1][1])]
    if chi:
        lines.append(f"- Chi-square (sectors with n>=10): chi2={chi[0]:.2f}, df={chi[2]}, p={chi[1]:.4f}")
    lines += ["", "## Load errors (first 15)"]
    errs = db.execute("SELECT site, error FROM visits WHERE mode='none' AND ok=0 LIMIT 15").fetchall()
    lines += [f"- {s}: {(e or '')[:120]}" for s, e in errs]
    with open(os.path.join(OUT, "summary.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines[:12]))
    print(f"\nAll results in {OUT}")


def make_figures(N, pre_k, rej_k, rej_n, acc_k, acc_n, sec, comp, ctry):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10})
    col = "#2F5D8C"

    def bar_ci(ax, labels, ks, ns):
        ps = [wilson(k, n) for k, n in zip(ks, ns)]
        y = [100 * p[0] if n else 0 for p, n in zip(ps, ns)]
        err = [[100 * (p[0] - p[1]) if n else 0 for p, n in zip(ps, ns)],
               [100 * (p[2] - p[0]) if n else 0 for p, n in zip(ps, ns)]]
        ax.bar(labels, y, color=col, yerr=err, capsize=4)
        ax.set_ylim(0, 100)
        ax.set_ylabel("% of sites (95% Wilson CI)")
        for i, (k, n) in enumerate(zip(ks, ns)):
            ax.text(i, 2, f"n={n}", ha="center", color="white", fontsize=8)

    fig, ax = plt.subplots(figsize=(5.5, 3.6))
    bar_ci(ax, ["No interaction", "After reject", "After accept"], [pre_k, rej_k, acc_k], [N, rej_n, acc_n])
    ax.set_title("Sites contacting known trackers")
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "fig1_modes.png"), dpi=300); plt.close(fig)

    items = sorted(sec.items(), key=lambda x: -x[1][1])
    fig, ax = plt.subplots(figsize=(6.5, 3.6))
    bar_ci(ax, [n for n, _ in items], [v[0] for _, v in items], [v[1] for _, v in items])
    ax.set_title("Pre-consent tracking by sector")
    plt.setp(ax.get_xticklabels(), rotation=25, ha="right")
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "fig2_sectors.png"), dpi=300); plt.close(fig)

    for name, counter, fname in [("Tracker companies contacted before consent", comp, "fig3_companies.png"),
                                 ("Jurisdiction of pre-consent tracker companies", ctry, "fig4_countries.png")]:
        top = counter.most_common(12)[::-1]
        fig, ax = plt.subplots(figsize=(6, 4))
        ax.barh([t[0] for t in top], [100 * t[1] / max(N, 1) for t in top], color=col)
        ax.set_xlabel("% of loaded sites"); ax.set_title(name)
        fig.tight_layout(); fig.savefig(os.path.join(OUT, fname), dpi=300); plt.close(fig)


if __name__ == "__main__":
    main()
