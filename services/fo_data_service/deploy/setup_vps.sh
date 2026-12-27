#!/usr/bin/env bash
set -euo pipefail

# One-shot setup script for Ubuntu VPS (Oracle Cloud Always Free / GCP e2-micro / any Ubuntu 22.04/24.04 VM)
# Usage: bash setup_vps.sh [REPO_DIR]

REPO_DIR="${1:-$HOME/artha-ai-copilot}"
SVC_DIR="$REPO_DIR/services/fo_data_service"
SERVICE_NAME="artha-fo-bot"
RUN_USER="${SUDO_USER:-$USER}"

echo "=== Artha F&O Bot - Linux VPS Setup ==="
echo "Repo directory : $REPO_DIR"
echo "Service dir    : $SVC_DIR"
echo "Run user       : $RUN_USER"

if [ ! -d "$SVC_DIR" ]; then
    echo "ERROR: $SVC_DIR not found. Clone the repo to $REPO_DIR first."
    exit 1
fi

echo "[1/6] Setting timezone to Asia/Kolkata..."
sudo timedatectl set-timezone Asia/Kolkata || true

echo "[2/6] Installing system packages (libgomp1 required by LightGBM)..."
sudo apt-get update -y
sudo apt-get install -y --no-install-recommends \
    git curl ca-certificates build-essential libgomp1 python3 python3-venv python3-dev

echo "[3/6] Checking RAM and configuring 2 GB swap if needed..."
TOTAL_RAM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
echo "Detected RAM: ${TOTAL_RAM_MB} MB"
if [ "$TOTAL_RAM_MB" -lt 3072 ] && [ ! -f /swapfile ]; then
    echo "Creating 2 GB swapfile for safe ML retraining headroom..."
    sudo fallocate -l 2G /swapfile || sudo dd if=/dev/zero of=/swapfile bs=1M count=2048
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile
    sudo swapon /swapfile
    echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
else
    echo "Swap not required or already configured."
fi

echo "[4/6] Installing uv and Python dependencies..."
if ! command -v uv >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
fi

cd "$SVC_DIR"
if [ ! -d ".venv" ]; then
    uv venv --python 3.12 .venv
fi
uv pip install --python .venv/bin/python -r requirements.txt

echo "[5/6] Verifying imports and ML model loading..."
.venv/bin/python -c "
import lightgbm, sklearn, pandas, numpy, joblib, sqlalchemy, requests, pyotp, pytz, dateutil
from ml.inference_engine import MLInferenceEngine
eng = MLInferenceEngine()
print('Loaded ML models:', list(eng.models.keys()))
print('Runtime check PASSED.')
"

if [ ! -f "$SVC_DIR/.env" ]; then
    echo "WARNING: $SVC_DIR/.env is missing! Upload your .env before starting the service."
fi
if [ ! -f "$SVC_DIR/fo_data.db" ]; then
    echo "WARNING: $SVC_DIR/fo_data.db is missing! Upload your DB if you want to keep prior history."
fi

echo "[6/6] Installing systemd service ($SERVICE_NAME)..."
TMP_UNIT="$(mktemp)"
sed \
    -e "s|User=ubuntu|User=$RUN_USER|g" \
    -e "s|/home/ubuntu/artha-ai-copilot|$REPO_DIR|g" \
    "$SVC_DIR/deploy/artha-fo-bot.service" > "$TMP_UNIT"

sudo cp "$TMP_UNIT" "/etc/systemd/system/${SERVICE_NAME}.service"
rm -f "$TMP_UNIT"
sudo systemctl daemon-reload
sudo systemctl enable "$SERVICE_NAME"

if [ -f "$SVC_DIR/.env" ]; then
    sudo systemctl restart "$SERVICE_NAME"
    sleep 3
    sudo systemctl --no-pager status "$SERVICE_NAME" || true
    echo ""
    echo "Live logs: sudo journalctl -u $SERVICE_NAME -f"
else
    echo "Service installed & enabled, NOT started yet because .env is missing."
    echo "Once .env and fo_data.db are uploaded, run: sudo systemctl start $SERVICE_NAME"
fi
