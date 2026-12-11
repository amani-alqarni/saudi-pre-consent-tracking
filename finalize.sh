#!/bin/bash
# Last step: re-visits banners with no button found and clicks the current rules reject, then analyses.
set -e
cd "$(dirname "$0")"
source .venv/bin/activate
caffeinate -dims python crawl.py --retry-nobutton --workers 3
python analyze.py
open output/results/summary.md
