# Telegram All-in-One URL Uploader Bot (with TeraBox APIs)

A lightweight Telegram bot that downloads from **TeraBox**, **1,000+ video platforms** (`yt-dlp`), and **direct HTTP/HTTPS file links**, then uploads files up to **2 GB** directly to Telegram with live progress updates.

## TeraBox Resolution Order
1. **`iteraplay.in`** (cookieless API)
2. **`sechno.com`** (cookieless API fallback)
3. **`TeraboxDL`** (optional `TERABOX_COOKIE` fallback if both APIs fail)

## Prerequisites
1. **Telegram API Credentials:** Get `API_ID` and `API_HASH` from [my.telegram.org](https://my.telegram.org).
2. **Bot Token:** Create a bot via `@BotFather` on Telegram and copy the `BOT_TOKEN`.
3. **FFmpeg:** Required for merging video/audio streams from `yt-dlp` and `.m3u8` streams.
4. **TeraBox Cookie (Optional Fallback):** Only needed if `iteraplay` and `sechno` both fail. Copy `lang` and `ndus` cookies from `terabox.com` and format as `lang=en; ndus=YOUR_NDUS_VALUE;`.

## Quick Setup (VPS / Local / Termux)

```bash
# 1. Install FFmpeg (Ubuntu/Debian)
sudo apt update && sudo apt install -y ffmpeg python3-pip

# (For Termux on Android: pkg install ffmpeg python)

# 2. Install Python dependencies
pip install -r requirements.txt

# 3. Configure environment variables
cp .env.example .env
# Edit .env with your API_ID, API_HASH, BOT_TOKEN, and optional TERABOX_COOKIE / OWNER_ID

# 4. Run the bot
python3 bot.py
```

## Run with Docker

```bash
docker build -t url-uploader-bot .
docker run -d --env-file .env --name url-uploader url-uploader-bot
```

## Bot Commands
- `/start` or `/help` — Show supported links and commands.
- `/setcookie lang=...; ndus=...;` — Optional: update TeraBox fallback cookie live.
- Send any URL directly to download and upload it to Telegram.
