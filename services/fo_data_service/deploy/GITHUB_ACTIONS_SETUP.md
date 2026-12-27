# Card-Free Cloud Setup — GitHub Actions + Neon Free Postgres

Zero credit card. Zero laptop needed. Zero server maintenance.
Your bot runs every 15 minutes during Indian market hours (`09:15–15:30 IST`, Mon–Fri), retrains ML models at EOD (`15:31–16:15 IST`), stores history in Neon Postgres (1 GB free forever), pushes `ntfy`/Telegram alerts, and updates your Vercel widget automatically.

---

## Step 1: Create Free Neon Postgres Database (No Credit Card, ~2 min)

1. Go to https://neon.tech and click **Sign up** (sign in with **GitHub** or **Google** — no card required).
2. Create a project (e.g., `artha-fo-bot`, region **Singapore** or nearest available).
3. Copy the **Connection String** (looks like `postgresql://neondb_owner:...@ep-xxx.neon.tech/neondb?sslmode=require`).

---

## Step 2: Migrate Your Existing Data Once (~2–4 min)

Run in **PowerShell** on your laptop:

```powershell
cd c:\Users\bille\OneDrive\Documents\Desktop\artha-ai-copilot\services\fo_data_service
$env:TARGET_DATABASE_URL = "PASTE_YOUR_NEON_CONNECTION_STRING_HERE"
.venv\Scripts\python.exe scripts\migrate_sqlite_to_postgres.py --option-days 14
```

This migrates **100%** of your `futures_snapshots` and `analytics_*` history (everything needed for ML retraining) plus the last 14 days of raw `option_chain_snapshots` — well inside Neon's 1 GB free limit.

---

## Step 3: Add GitHub Secrets (No Credit Card, ~2 min)

Open your GitHub repo → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**.
Add these secrets (copy exact values from your local `services/fo_data_service/.env`):

| Secret Name | Value |
| :--- | :--- |
| `DATABASE_URL` | Your Neon PostgreSQL connection string |
| `ANGELONE_CLIENT_ID` | From local `.env` |
| `ANGELONE_PIN` | From local `.env` |
| `ANGELONE_API_KEY` | From local `.env` |
| `ANGELONE_TOTP_SECRET` | From local `.env` |
| `NTFY_TOPIC` | From local `.env` (default: `artha_sentinel_bille94`) |
| `TELEGRAM_BOT_TOKEN` | Optional — from local `.env` |
| `TELEGRAM_CHAT_ID` | Optional — from local `.env` |

---

## Step 4: Test With One Click

1. Open your GitHub repo → **Actions** tab → **Artha F&O Autonomous Bot**.
2. Click **Run workflow** → set `force` = `true` → click **Run workflow**.
3. Wait ~45 seconds: you should see a green check, an `ntfy` push notification on your phone, and a new `telemetry: cloud cycle sync` commit updating your Vercel widget!

After that, **you don't need to keep your laptop on** — GitHub Actions runs automatically every 15 minutes Mon–Fri (`08:30–16:15 IST`).

> **Note:** GitHub Actions cron occasionally starts 1–5 minutes late. That is completely fine for 15-min data collection and paper trading. When you later switch to real money, move to a Mumbai VPS with a static IP.
