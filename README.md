# Telegram All-in-One URL Uploader Bot (with TeraBox APIs)

A lightweight Telegram bot that downloads from **TeraBox**, **1,000+ video platforms** (`yt-dlp`), and **direct HTTP/HTTPS file links**, then uploads files up to **2 GB** directly to Telegram with live progress updates. Includes a built-in HTTP health server (`/` and `/health`) so it works out-of-the-box on **Render, Koyeb, Railway, Docker, and VPS**.

## TeraBox Resolution Order
1. **`iteraplay.in`** (cookieless API)
2. **`sechno.com`** (cookieless API fallback)
3. **`TeraboxDL`** (optional `TERABOX_COOKIE` fallback if both APIs fail)

## Environment Variables
Set these in `.env` (local) or in your cloud hosting dashboard (**never hardcode them in `bot.py`**):
- `API_ID` — From [my.telegram.org](https://my.telegram.org)
- `API_HASH` — From [my.telegram.org](https://my.telegram.org)
- `BOT_TOKEN` — From `@BotFather`
- `TERABOX_COOKIE` *(optional)* — Fallback cookie (`lang=en; ndus=...;`)
- `OWNER_ID` *(optional)* — Your Telegram numeric user ID (`0` = allow everyone)
- `PORT` *(optional)* — Health server port (default `8000`; Render/Koyeb set this automatically)

## Deploy on Render / Koyeb / Railway (Docker)
1. Push all files from this folder to your GitHub repo (do **not** commit `.env` or `.pyc` files).
2. Create a new **Web Service** (Docker runtime) connected to your repo.
3. Add `API_ID`, `API_HASH`, and `BOT_TOKEN` in **Environment Variables**.
4. Deploy — the built-in health server on `$PORT` keeps the container healthy.

## Run Locally / VPS / Termux

```bash
# 1. Install FFmpeg (Ubuntu/Debian)
sudo apt update && sudo apt install -y ffmpeg python3-pip

# (For Termux on Android: pkg install ffmpeg python)

# 2. Install Python dependencies
pip install -r requirements.txt

# 3. Configure environment variables
cp .env.example .env
# Edit .env with your API_ID, API_HASH, BOT_TOKEN

# 4. Run the bot
python3 bot.py
```

## Bot Commands
- `/start` or `/help` — Show supported links and commands.
- `/setcookie lang=...; ndus=...;` — Optional: update TeraBox fallback cookie live.
- Send any URL directly to download and upload it to Telegram.
