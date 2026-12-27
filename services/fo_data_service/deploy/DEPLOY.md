# Free Cloud Hosting Guide — Artha F&O Bot

This guide shifts the autonomous F&O bot off your laptop onto an always-on Linux VM for **₹0/month** so it captures full `09:15–15:30 IST` sessions (25–26 bars/day) and runs daily EOD reconciliation + ML retraining at `15:35 IST`.

---

## Step 1: Create Your Free VM (Oracle Cloud Always Free — Recommended)

1. Sign up at [Oracle Cloud Free Tier](https://www.oracle.com/cloud/free/) and choose **Mumbai** or **Hyderabad** as your home region (lowest latency to Angel One / NSE).
2. Create a **Compute Instance**:
   * **Image:** Ubuntu **24.04 Minimal** or **22.04** (Canonical Ubuntu).
   * **Shape:** `VM.Standard.A1.Flex` (Always Free ARM) — **2 OCPUs, 12 GB RAM** (or **1 OCPU, 6 GB RAM**; fallback if ARM is out of capacity: `VM.Standard.E2.1.Micro`, 1 GB RAM — the setup script adds 2 GB swap automatically).
   * **Boot Volume:** Default 47–50 GB Always Free storage.
   * **SSH Key:** Download the private key (e.g., `oracle-artha.key`) and save it somewhere safe on your laptop.
3. Note the instance's **Public IP** (e.g., `129.154.xx.xx`).

> **Fallback if Oracle rejects signup:** Create a **Google Cloud Always Free `e2-micro`** VM (Ubuntu 24.04, 30 GB disk, US region `us-central1`/`us-west1`/`us-east1`). The exact same script works unchanged.

---

## Step 2: Clone Your Repo on the VM

SSH into the VM from PowerShell on your laptop:

```powershell
ssh -i "C:\path\to\oracle-artha.key" ubuntu@YOUR_VM_PUBLIC_IP
```

Inside the VM:

```bash
git clone https://github.com/billecentral94-cyber/ai-assistant.git ~/artha-ai-copilot
```

*(If the repo is private, use a read/write GitHub Deploy Key or Personal Access Token.)*

---

## Step 3: Upload Your Local Data, Models & Secrets from Laptop

Run these in **PowerShell on your laptop** (do **not** commit `.env` or `fo_data.db` to Git):

```powershell
$KEY = "C:\path\to\oracle-artha.key"
$VM  = "ubuntu@YOUR_VM_PUBLIC_IP"
$SVC = "c:\Users\bille\OneDrive\Documents\Desktop\artha-ai-copilot\services\fo_data_service"

# 1. Secrets (.env)
scp -i $KEY "$SVC\.env" "${VM}:~/artha-ai-copilot/services/fo_data_service/.env"

# 2. Existing 392 MB SQLite database (40 days of history)
scp -i $KEY "$SVC\fo_data.db" "${VM}:~/artha-ai-copilot/services/fo_data_service/fo_data.db"

# 3. Persisted trading state & adaptive parameters
scp -i $KEY "$SVC\live_trading_state.json" "$SVC\equity_trading_state.json" "$SVC\daily_records.json" "${VM}:~/artha-ai-copilot/services/fo_data_service/"
scp -i $KEY "$SVC\config\adaptive_parameters.json" "${VM}:~/artha-ai-copilot/services/fo_data_service/config/"

# 4. Trained ML regime models
scp -i $KEY -r "$SVC\ml\saved_models" "${VM}:~/artha-ai-copilot/services/fo_data_service/ml/"
```

---

## Step 4: Run One-Shot Setup on the VM

Back inside your SSH session on the VM:

```bash
bash ~/artha-ai-copilot/services/fo_data_service/deploy/setup_vps.sh
```

What this script does automatically:
1. Sets VM timezone to `Asia/Kolkata`.
2. Installs `libgomp1` (required by LightGBM on Linux), Python, `git`, and build tools.
3. Adds a **2 GB swapfile** automatically if RAM < 3 GB (prevents OOM during ML retraining).
4. Creates `.venv` and installs all dependencies from `requirements.txt` via `uv`.
5. Verifies all ML imports and loads your saved models.
6. Installs, enables, and starts the `artha-fo-bot` **systemd** service (auto-restarts on crash or VM reboot).

---

## Step 5: Stop Running the Bot on Your Laptop

Once the cloud service shows `active (running)`, **do not run the bot on your laptop at the same time** (avoid duplicate trades/pushes/Angel One sessions).

Check status and live logs anytime:

```bash
sudo systemctl status artha-fo-bot
sudo journalctl -u artha-fo-bot -f
```

Useful commands:
* Restart after pulling updates: `cd ~/artha-ai-copilot && git pull && sudo systemctl restart artha-fo-bot`
* Stop temporarily: `sudo systemctl stop artha-fo-bot`
* Manual ML retrain check: `cd ~/artha-ai-copilot/services/fo_data_service && .venv/bin/python -m ml.model_trainer`

---

## Optional: Keep Vercel Widget Auto-Syncing (`git push`)

The bot pushes updated JSON state files (`live_trading_state.json`, `equity_trading_state.json`, `daily_records.json`, `adaptive_parameters.json`) to GitHub so your Vercel widget updates automatically.

On the VM, generate a GitHub deploy key and add it in GitHub → Repo Settings → **Deploy keys** (check **Allow write access**):

```bash
ssh-keygen -t ed25519 -C "artha-vps" -f ~/.ssh/id_ed25519 -N ""
cat ~/.ssh/id_ed25519.pub
git config --global user.name "Artha Bot"
git config --global user.email "bot@artha.local"
```

Then switch the remote to SSH:

```bash
cd ~/artha-ai-copilot
git remote set-url origin git@github.com:billecentral94-cyber/ai-assistant.git
```

*(Even without this, `ntfy` mobile push alerts and all trading/data collection still work 100%.)*
