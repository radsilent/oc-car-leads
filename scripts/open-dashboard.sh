#!/usr/bin/env bash
# Open the local dashboard in the desktop browser (Windows browser when run inside WSL).
url="${1:-http://localhost:8000/buyers}"
if grep -qi microsoft /proc/version 2>/dev/null && command -v cmd.exe >/dev/null 2>&1; then
  cmd.exe /c start "" "$url" >/dev/null 2>&1
elif command -v xdg-open >/dev/null 2>&1; then
  xdg-open "$url" >/dev/null 2>&1 &
else
  echo "Open $url in your browser."
fi
