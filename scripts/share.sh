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
  # Restart the app if it ever stops, so scraping (every 2 hours) and searches keep running.
  nohup bash -c 'while true; do uv run leads serve --host 127.0.0.1 --port 8000; echo "restarting in 15s"; sleep 15; done' > data/serve.log 2>&1 &
  for _ in $(seq 1 30); do curl -fs http://127.0.0.1:8000/healthz >/dev/null 2>&1 && break; sleep 1; done
fi

bash "$(dirname "$0")/open-dashboard.sh" || true

echo "Opening the tunnel. Look for the https://...trycloudflare.com line below."
echo "Keep this window open; closing it takes the URL down (the dashboard keeps running)."
# Two free, account-free tunnel services. Cloudflare first; when it rate-limits new quick
# tunnels (HTTP 429), fall back to localhost.run over SSH. Each keeps running until closed.
while true; do
  echo "Trying Cloudflare quick tunnel..."
  cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8000 || true
  if command -v ssh >/dev/null 2>&1; then
    echo "Trying localhost.run (look for the https://....lhr.life line)..."
    ssh -o StrictHostKeyChecking=accept-new -o ServerAliveInterval=30 -o ExitOnForwardFailure=yes \
      -R 80:127.0.0.1:8000 nokey@localhost.run || true
  fi
  echo "Tunnel closed or failed. Retrying in 60 seconds (Ctrl+C to stop)."
  sleep 60
done
