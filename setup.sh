#!/bin/bash
# One-time setup: creates an isolated Python environment inside this folder.
# Nothing is installed system-wide; deleting the folder removes everything.
set -e
cd "$(dirname "$0")"
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip -q
pip install -r requirements.txt -q
python -m playwright install chromium
echo "Setup done."
