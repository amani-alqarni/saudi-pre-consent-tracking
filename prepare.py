"""
prepare.py - builds the input data for the crawl.

1. Downloads the latest Tranco top-1M list and keeps the highest-ranked .sa sites.
2. Downloads the Disconnect tracker list (services.json).
3. Downloads the free DB-IP country database (IP -> country) for analysis.

Usage:  python prepare.py            (default: top 500 .sa sites)
        python prepare.py --n 1000
"""
import argparse, csv, datetime as dt, gzip, io, json, os, ssl, sys, urllib.request, zipfile

try:  # python.org builds on macOS ship without root certificates; use certifi's bundle
    import certifi
    SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    SSL_CTX = ssl.create_default_context()

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
UA = {"User-Agent": "Mozilla/5.0 (research crawler; Jazan University)"}

SECTORS = [  # second-level Saudi suffixes -> sector label
    (".gov.sa", "government"), (".edu.sa", "education"), (".med.sa", "health"),
    (".com.sa", "commercial"), (".org.sa", "non-profit"), (".net.sa", "network"),
    (".sch.sa", "education"),
]


def sector_of(domain: str) -> str:
    for suffix, label in SECTORS:
        if domain.endswith(suffix):
            return label
    return "other-.sa"


def fetch(url: str, timeout=120) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
        return r.read()


def get_tranco(n: int, meta: dict):
    print("[1/3] Downloading Tranco list ...")
    try:
        list_id = fetch("https://tranco-list.eu/top-1m-id", 60).decode().strip()
    except Exception:
        list_id = "unknown"
    raw = fetch("https://tranco-list.eu/top-1m.csv.zip", 300)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        text = z.read(z.namelist()[0]).decode()
    rows = []
    for line in text.splitlines():
        rank, dom = line.split(",", 1)
        dom = dom.strip().lower()
        if dom.endswith(".sa"):
            rows.append((int(rank), dom))
    total_sa = len(rows)
    rows = rows[:n]
    with open(os.path.join(DATA, "sites.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["tranco_rank", "domain", "sector"])
        for rank, dom in rows:
            w.writerow([rank, dom, sector_of(dom)])
    meta.update(tranco_list_id=list_id, tranco_sa_total=total_sa, sites_selected=len(rows))
    print(f"      Tranco list {list_id}: {total_sa} .sa domains, kept top {len(rows)}")


def get_disconnect(meta: dict):
    print("[2/3] Downloading Disconnect tracker list ...")
    url = ("https://raw.githubusercontent.com/disconnectme/"
           "disconnect-tracking-protection/master/services.json")
    raw = fetch(url)
    json.loads(raw)  # validate
    with open(os.path.join(DATA, "disconnect_services.json"), "wb") as f:
        f.write(raw)
    meta["disconnect_downloaded"] = dt.datetime.utcnow().isoformat() + "Z"


def get_dbip(meta: dict):
    print("[3/3] Downloading DB-IP country database ...")
    today = dt.date.today()
    months = [today, (today.replace(day=1) - dt.timedelta(days=1))]
    for m in months:
        url = f"https://download.db-ip.com/free/dbip-country-lite-{m:%Y-%m}.mmdb.gz"
        try:
            raw = gzip.decompress(fetch(url, 300))
            with open(os.path.join(DATA, "dbip-country.mmdb"), "wb") as f:
                f.write(raw)
            meta["dbip_version"] = f"{m:%Y-%m}"
            print(f"      DB-IP {m:%Y-%m} OK")
            return
        except Exception as e:
            print(f"      {url} failed: {e}")
    print("      WARNING: no DB-IP database; country analysis will be skipped.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=500, help="number of .sa sites to keep")
    a = ap.parse_args()
    os.makedirs(DATA, exist_ok=True)
    meta = {"prepared_at": dt.datetime.utcnow().isoformat() + "Z"}
    get_tranco(a.n, meta)
    get_disconnect(meta)
    get_dbip(meta)
    with open(os.path.join(DATA, "meta.json"), "w") as f:
        json.dump(meta, f, indent=2)
    print("Done. Data saved in ./data")


if __name__ == "__main__":
    sys.exit(main())
