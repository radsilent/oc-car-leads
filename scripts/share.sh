#!/usr/bin/env bash
# Run the dashboard and give it a free public https URL through a Cloudflare quick tunnel.
# No Cloudflare account needed. The URL changes every time this script starts.
# Usage (from the project folder): bash scripts/share.sh
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.local/bin:$PATH"
mkdir -p data

[ -f .env ] || cp .env.example .env

# A public URL must not be an open door: make sure a dashboard password is set.
if ! grep -qE '^DASHBOARD_PASSWORD=.+' .env; then
  pw="$(head -c 18 /dev/urandom | base64 | tr -dc 'a-z0-9' | head -c 16)"
  sed -i '/^DASHBOARD_PASSWORD=/d' .env
  echo "DASHBOARD_PASSWORD=$pw" >> .env
  echo "Created a dashboard password in .env (DASHBOARD_PASSWORD). Any username works."
fi

if ! command -v cloudflared >/dev/null 2>&1; then
  echo "Installing cloudflared to ~/.local/bin"
  mkdir -p "$HOME/.local/bin"
  arch="$(uname -m)"; case "$arch" in x86_64) arch=amd64;; aarch64|arm64) arch=arm64;; esac
  curl -fsSL -o "$HOME/.local/bin/cloudflared" \
    "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$arch"
  chmod +x "$HOME/.local/bin/cloudflared"
fi

if ! curl -fs http://127.0.0.1:8000/healthz >/dev/null 2>&1; then
  echo "Starting the dashboard (log: data/serve.log)"
  nohup uv run leads serve --host 127.0.0.1 --port 8000 > data/serve.log 2>&1 &
  for _ in $(seq 1 30); do curl -fs http://127.0.0.1:8000/healthz >/dev/null 2>&1 && break; sleep 1; done
fi

bash "$(dirname "$0")/open-dashboard.sh" || true

echo "Opening the tunnel. Look for the https://...trycloudflare.com line below."
echo "Keep this window open; closing it takes the URL down (the dashboard keeps running)."
# Cloudflare rate-limits new quick tunnels (HTTP 429); wait and try again a few times.
for attempt in 1 2 3 4 5 6; do
  cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8000 && exit 0
  echo "Tunnel did not start (attempt $attempt of 6). Trying again in 2 minutes."
  sleep 120
done
echo "Could not open a public URL right now. The dashboard still works at http://localhost:8000"
exit 1
