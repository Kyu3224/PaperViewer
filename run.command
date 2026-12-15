#!/bin/bash
# Double-clickable launcher for PaperLibrary (runs from source, no build needed).
# In Finder: double-click this file. The first launch scans your PDFs.
cd "$(dirname "$0")"
if [ ! -d ".venv" ]; then
    echo "Creating virtual environment…"
    python3 -m venv .venv
    ./.venv/bin/python -m pip install --quiet --upgrade pip
    ./.venv/bin/python -m pip install --quiet PyMuPDF certifi
fi
exec ./.venv/bin/python -m paperlib
