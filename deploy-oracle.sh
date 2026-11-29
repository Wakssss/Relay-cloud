#!/usr/bin/env bash
set -euo pipefail

echo "=== 1/4 Installing Docker & unzip on Oracle Ubuntu ARM ==="
sudo apt-get update -y
sudo apt-get install -y ca-certificates curl unzip
if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER" || true
fi

echo "=== 2/4 Installing & connecting Tailscale (private 24/7 mesh) ==="
if ! command -v tailscale >/dev/null 2>&1; then
  curl -fsSL https://tailscale.com/install.sh | sh
fi
echo ">>> Sign into Tailscale with waxiieway@gmail.com if prompted:"
sudo tailscale up

TS_IP="$(tailscale ip -4 | head -n 1)"
echo ">>> Oracle Cloud Tailscale IP: ${TS_IP}"

echo "=== 3/4 Building & starting Relay Studio 24/7 Docker container ==="
mkdir -p relay-data
sudo docker compose up -d --build

echo "=== 4/4 Waiting for Relay Studio to come online ==="
sleep 4
PAIR_JSON="$(curl -fsS http://127.0.0.1:8767/api/mobile/pair || true)"
echo ""
echo "=========================================================="
echo "  RELAY STUDIO IS LIVE 24/7 ON ORACLE CLOUD ALWAYS FREE!"
echo "=========================================================="
echo "  Primary URL (Relay iOS):  http://${TS_IP}:8767"
echo "  Pairing JSON:             ${PAIR_JSON}"
echo "=========================================================="
