#!/usr/bin/env bash
# Commit the price history, if this run changed it.
set -euo pipefail
git add data
if git diff --cached --quiet; then
  echo "No new prices."
  exit 0
fi
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git commit -m "Update prices"
git pull --rebase origin main
git push origin HEAD:main
