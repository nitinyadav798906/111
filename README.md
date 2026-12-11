# Universal Link Downloader (HTML + 2 GB Telegram Uploader Server)

Downloads **MP4 / Direct Links**, **M3U8 (HLS)**, **MPD (DASH)**, and **TeraBox** links, and automatically uploads files up to **2 GB** to your Telegram channel (`-1003714162710`) using Pyrogram MTProto.

## Run Locally / VPS / Termux
```bash
sudo apt update && sudo apt install -y ffmpeg python3-pip
pip install -r requirements.txt
cp .env.example .env
# Fill API_ID, API_HASH, BOT_TOKEN in .env
python3 server.py
```
Open `http://localhost:8000` in your browser.

## Deploy Free on Render / Koyeb / Railway
1. Push this folder to a GitHub repo.
2. Create a **Web Service** (Docker runtime).
3. Add `API_ID`, `API_HASH`, `BOT_TOKEN`, and `TG_CHANNEL_ID=-1003714162710` in **Environment Variables**.
4. Deploy — `server.py` serves the HTML UI at `/` and uploads up to **2 GB** files straight to your Telegram channel.
