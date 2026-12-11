#!/bin/bash
# Full crawl of all sites in data/sites.csv (several hours). Keeps the Mac awake.
# Safe to stop with Ctrl+C and run again: it continues where it stopped.
set -e
cd "$(dirname "$0")"
source .venv/bin/activate
caffeinate -i python crawl.py
caffeinate -i python crawl.py --retry-failed
python analyze.py
open output/results/summary.md
