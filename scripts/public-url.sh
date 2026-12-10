#!/usr/bin/env bash
# Print the public URL of a running Cloudflare quick tunnel (read from cloudflared's local
# metrics page, which listens on one of ports 20241 to 20245).
for port in 20241 20242 20243 20244 20245; do
  host="$(curl -fs "http://127.0.0.1:$port/quicktunnel" 2>/dev/null | sed -n 's/.*"hostname":"\([^"]*\)".*/\1/p')"
  if [ -n "$host" ]; then
    echo "Public dashboard: https://$host/buyers"
    echo "Public deal pages: https://$host/deals"
    exit 0
  fi
done
echo "No Cloudflare quick tunnel is running. Start one with: bash scripts/share.sh"
exit 1
