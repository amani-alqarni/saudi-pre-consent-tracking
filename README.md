# Saudi pre-consent tracking measurement

Code and aggregated results for a network-level measurement of third-party tracking on the 500 highest-ranked `.sa` domains, before and after consent choices.

Author: Amani Alqarni, Department of Computer Science, College of Engineering and Computer Science, Jazan University, Jazan, Saudi Arabia (aalqarni@jazanu.edu.sa, ORCID 0000-0003-3143-3215).

The accompanying paper has been submitted to *Computers & Security* (December 2026). Please cite it, rather than this repository, once it is published.

## What the crawler does

Each site is visited three times, each time in a new browser context with no stored cookies:

| Mode | Steps |
|---|---|
| `none` | Load the homepage, wait 4 s for a banner, observe 10 s. No interaction. |
| `reject` | Load, find a visible consent banner and its reject control, click it, wait 3 s, reload, observe 10 s. |
| `accept` | As `reject`, with the accept control. |

All network requests and cookies are stored in a SQLite database. For `reject` and `accept`, the analysis counts only requests made after the reload.

Third-party hosts are matched against the [Disconnect tracking protection list](https://github.com/disconnectme/disconnect-tracking-protection) (Content and ConsentManagers categories excluded). Tracking companies are mapped to the country of their parent company's headquarters in `companies_hq.csv`, with a source for each manually added entry.

## Data collection used in the paper

| Item | Value |
|---|---|
| Site list | Tranco list `382KL` (retrieved 10 Dec 2026), top 500 of 586 `.sa` domains in the top 1M |
| Disconnect list | downloaded 10 Dec 2026 |
| Vantage point | residential connection, Jazan, Saudi Arabia |
| Crawl period | 10–11 Dec 2026 |
| Browser | headless Chromium via Playwright, locale `ar-SA`, time zone `Asia/Riyadh`, 1366×900 |

`data/sites.csv` is the exact site list. `data/meta.json` records the list version and download times.

## Headline results (435 analysed sites)

| Measure | Result |
|---|---|
| Tracker request before any interaction | 77.7% (338/435) |
| Tracker cookie before any interaction | 41.1% (179/435) |
| Consent banner shown | 36.6% (159/435) |
| Reject option on first layer | 24.8% (108/435) |
| Tracking after Reject and reload | 63.1% (65/103) |
| All tracking stopped after Reject (paired sites that tracked) | 8.6% (6/70) |
| Tracking before interaction, EasyPrivacy list (robustness check) | 80.7% (351/435) |

Sites returning error or bot-block pages (3 or fewer requests) are excluded from all denominators; see `results/summary.md`.

## Running it

Requires Python 3.10+ (macOS or Linux).

```bash
bash setup.sh            # creates .venv, installs requirements and Chromium
bash run_pilot.sh        # prepares data (if missing), crawls 30 sites, analyses
bash run_full.sh         # crawls all sites in data/sites.csv
bash finalize.sh         # re-visits banners where no button was found, then analyses
```

`crawl.py` options: `--limit N`, `--workers N` (parallel browsers, default 3), `--retry-failed`, `--retry-slow`, `--retry-nobutton`. The crawl can be stopped and resumed; it pauses while the internet connection is down.

To check the banner logic without touching real sites, serve `test/` locally (`python -m http.server 8769` inside `test/`) and run `python crawl.py --sites test/test_sites.csv`.

## What is and is not published

Published: code, the site list, the company-to-country mapping, and aggregated results in `results/` (summary, tables and the three figures used in the paper).

Not published: per-site results, raw request logs and screenshots. Per-site results name individual organisations; screenshots contain third-party images and advertising. Researchers who need the raw database for replication can contact the author.

## Ethics

The crawler visits public homepages only, does not log in or submit forms, and interacts only with consent banners. No personal data is collected and no human participants are involved.

## License

MIT (see `LICENSE`).
