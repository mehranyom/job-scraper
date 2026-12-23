#!/bin/bash
# One scheduled run: only postings from the last 2 hours, small LinkedIn pages,
# and a Mac notification when something new shows up.
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs
./.venv/bin/python scrape_jobs.py --hours-old 2 --linkedin-results 20 --notify >> logs/scrape.log 2>&1
