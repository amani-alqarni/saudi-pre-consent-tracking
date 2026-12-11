#!/bin/bash
# Pilot: prepares the site list, crawls the first 30 sites, analyses them (~20-30 min).
set -e
cd "$(dirname "$0")"
source .venv/bin/activate
[ -f data/sites.csv ] || python prepare.py --n 500
caffeinate -i python crawl.py --limit 30
python analyze.py
open output/results/summary.md
