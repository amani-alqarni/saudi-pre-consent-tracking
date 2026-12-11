#!/bin/bash
# Completes the crawl: re-visits failed / abnormally slow visits, finishes all remaining
# sites with 3 parallel browsers, re-visits banners where no button was found, then analyses.
# Keep the Mac plugged in with the lid open. Safe to stop (Ctrl+C) and run again.
set -e
cd "$(dirname "$0")"
source .venv/bin/activate
caffeinate -dims python crawl.py --retry-failed --retry-slow --workers 3
caffeinate -dims python crawl.py --retry-nobutton --workers 3
python analyze.py
open output/results/summary.md
