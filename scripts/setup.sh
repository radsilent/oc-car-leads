#!/usr/bin/env bash
# One-step setup on Linux or WSL: clone a fork, install uv, install the app, first scrape.
# Usage: bash setup.sh <github-user> [target-dir] [upstream-user]
# With upstream-user, also pulls the latest commits from <upstream-user>/oc-car-leads.
set -euo pipefail

user="${1:?usage: bash setup.sh <github-user> [target-dir] [upstream-user]}"
dir="${2:-$HOME/car-leads}"
upstream="${3:-}"

if [ -d "$dir/.git" ]; then
  echo "Updating $dir"
  git -C "$dir" pull --ff-only
else
  git clone "https://github.com/$user/oc-car-leads.git" "$dir"
fi
cd "$dir"
if [ -n "$upstream" ]; then
  git pull --ff-only --no-edit "https://github.com/$upstream/oc-car-leads.git" main
fi

if ! command -v uv >/dev/null 2>&1 && [ ! -x "$HOME/.local/bin/uv" ]; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
export PATH="$HOME/.local/bin:$PATH"

[ -f .env ] || cp .env.example .env
uv sync --no-dev
uv run leads scrape

echo
echo "Done. Start the dashboard with:"
echo "  cd $dir && uv run leads serve"
echo "then open http://localhost:8000"
