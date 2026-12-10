import asyncio
import logging
import math
import os
import re
import shutil
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

import aiohttp
from aiohttp import web
import yt_dlp
from dotenv import load_dotenv
from pyrogram import Client, filters, idle
from pyrogram.errors import FloodWait
from pyrogram.types import Message
from TeraboxDL import TeraboxDL

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("URLUploaderBot")

API_ID = int(os.getenv("API_ID", "12475131") or "0")
API_HASH = os.getenv("API_HASH", "719171e38be5a1f500613837b79c536f").strip()
BOT_TOKEN = os.getenv("BOT_TOKEN", "9213906919:AAGAHIGbikRj3mRYOT-RASA9dINTyPtccvg").strip()
TERABOX_COOKIE = os.getenv("TERABOX_COOKIE", "").strip()
OWNER_ID = int(os.getenv("OWNER_ID", "0") or "0")
PORT = int(os.getenv("PORT", "8000") or "8000")

DOWNLOAD_ROOT = Path("downloads")
DOWNLOAD_ROOT.mkdir(parents=True, exist_ok=True)

MAX_TELEGRAM_SIZE = 2000 * 1024 * 1024  # ~2 GB Telegram Bot upload limit

COMMON_BROWSER_UA = (
    "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/155.0.0.0 Mobile Safari/537.36"
)

TERABOX_DOMAINS = (
    "terabox.com",
    "teraboxapp.com",
    "1024terabox.com",
    "terabox.app",
    "teraboxurl.com",
    "teraboxlink.com",
    "terasharelink.com",
    "freeterabox.com",
    "mirrobox.com",
    "nephobox.com",
    "4funbox.com",
    "momerybox.com",
    "tibibox.com",
)

VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v"}
URL_REGEX = re.compile(r"https?://[^\s<>\"']+")

if not (API_ID and API_HASH and BOT_TOKEN):
    raise RuntimeError(
        "Missing API_ID, API_HASH, or BOT_TOKEN. Set them in .env or hosting environment variables."
    )

app = Client(
    "url_uploader_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
)


def human_size(num_bytes: float) -> str:
    if num_bytes <= 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB", "TB")
    i = int(math.floor(math.log(num_bytes, 1024)))
    p = math.pow(1024, i)
    return f"{num_bytes / p:.2f} {units[i]}"


def make_bar(pct: float, width: int = 12) -> str:
    filled = max(0, min(width, int(round(width * pct / 100))))
    return "█" * filled + "░" * (width - filled)


def is_authorized(user_id: int) -> bool:
    return OWNER_ID == 0 or user_id == OWNER_ID


def is_terabox_url(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return any(host == d or host.endswith("." + d) for d in TERABOX_DOMAINS)


class ProgressTracker:
    def __init__(self, message: Message, action: str, loop: asyncio.AbstractEventLoop):
        self.message = message
        self.action = action
        self.loop = loop
        self.start_time = time.time()
        self.last_update = 0.0
        self.last_text = ""

    def update_sync(self, current: int, total: int):
        now = time.time()
        if now - self.last_update < 4.0 and current < total:
            return
        self.last_update = now
        asyncio.run_coroutine_threadsafe(self.update_async(current, total), self.loop)

    async def update_async(self, current: int, total: int):
        now = time.time()
        if now - self.last_update < 4.0 and current < total:
            return
        self.last_update = now

        elapsed = max(now - self.start_time, 0.1)
        speed = current / elapsed
        pct = (current / total * 100) if total > 0 else 0.0
        eta = (total - current) / speed if (total > 0 and speed > 0) else 0

        text = (
            f"**{self.action}**\n"
            f"`[{make_bar(pct)}] {pct:.1f}%`\n"
            f"**Size:** {human_size(current)} / {human_size(total) if total else '?'}\n"
            f"**Speed:** {human_size(speed)}/s | **ETA:** {int(eta)}s"
        )
        if text == self.last_text:
            return
        self.last_text = text
        try:
            await self.message.edit_text(text)
        except FloodWait as e:
            await asyncio.sleep(e.value)
        except Exception:
            pass


async def is_direct_file_url(url: str) -> tuple[bool, str | None]:
    headers = {"User-Agent": COMMON_BROWSER_UA}
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            async with session.head(url, allow_redirects=True) as resp:
                ctype = resp.headers.get("Content-Type", "").lower()
                cdisp = resp.headers.get("Content-Disposition", "")
                filename = None
                if "filename=" in cdisp:
                    match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', cdisp)
                    if match:
                        filename = unquote(match.group(1).strip())
                if not filename:
                    path_name = Path(unquote(urlparse(str(resp.url)).path)).name
                    if "." in path_name:
                        filename = path_name
                if ctype and "text/html" not in ctype and "application/xhtml" not in ctype:
                    return True, filename
    except Exception:
        pass
    return False, None


async def download_direct(
    url: str,
    dest_dir: Path,
    tracker: ProgressTracker,
    suggested_name: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> Path:
    headers = {"User-Agent": COMMON_BROWSER_UA}
    if extra_headers:
        headers.update(extra_headers)
    timeout = aiohttp.ClientTimeout(total=3600)
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url, allow_redirects=True) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("Content-Length", "0") or "0")
            if total > MAX_TELEGRAM_SIZE:
                raise ValueError(f"File is {human_size(total)}, which exceeds Telegram's 2 GB bot limit.")

            filename = suggested_name
            if not filename:
                cdisp = resp.headers.get("Content-Disposition", "")
                if "filename=" in cdisp:
                    match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', cdisp)
                    if match:
                        filename = unquote(match.group(1).strip())
            if not filename:
                filename = Path(unquote(urlparse(str(resp.url)).path)).name or "downloaded_file"
            filename = re.sub(r'[\\/*?:"<>|]', "_", filename)
            out_path = dest_dir / filename

            downloaded = 0
            with open(out_path, "wb") as f:
                async for chunk in resp.content.iter_chunked(1024 * 512):
                    f.write(chunk)
                    downloaded += len(chunk)
                    await tracker.update_async(downloaded, total)
            return out_path


# ---------------- TeraBox API Providers (Cookieless) ----------------
async def fetch_terabox_iteraplay(url: str) -> dict | None:
    headers = {
        "host": "iteraplay.in",
        "sec-ch-ua": '"Brave";v="155", "Chromium";v="155", "Not(A:Brand";v="24"',
        "sec-ch-ua-platform": '"Android"',
        "sec-ch-ua-mobile": "?1",
        "user-agent": COMMON_BROWSER_UA,
        "accept": "application/json, text/plain, */*",
        "content-type": "application/json",
        "origin": "https://iteraplay.in",
        "referer": "https://iteraplay.in/",
        "accept-language": "en-GB,en;q=0.7",
    }
    timeout = aiohttp.ClientTimeout(total=30)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                "https://iteraplay.in/api/videos/import",
                json={"url": url},
                headers=headers,
            ) as resp:
                if resp.status != 200:
                    logger.warning("[iteraplay] status %s", resp.status)
                    return None
                data = await resp.json()
                if not data.get("success") or not data.get("videos"):
                    return None
                v = data["videos"][0]
                fast = v.get("fast_stream_url") or {}
                stream_url = v.get("stream_url")
                if not stream_url and isinstance(fast, dict) and fast:
                    stream_url = next(iter(fast.values()))
                if not stream_url or str(stream_url).startswith("/"):
                    return None
                title = v.get("title") or "terabox_video.mp4"
                if "." not in Path(title).name:
                    title += ".mp4"
                return {
                    "provider": "iteraplay",
                    "title": title,
                    "size": int(v.get("size") or 0),
                    "download_url": stream_url,
                }
    except Exception as e:
        logger.warning("[iteraplay] error: %s", e)
        return None


async def fetch_terabox_sechno(url: str) -> dict | None:
    headers = {
        "host": "sechno.com",
        "user-agent": COMMON_BROWSER_UA,
        "sec-ch-ua": '"Brave";v="155", "Chromium";v="155", "Not(A:Brand";v="24"',
        "sec-ch-ua-platform": '"Android"',
        "sec-ch-ua-mobile": "?1",
        "content-type": "application/json",
        "accept": "*/*",
        "origin": "https://sechno.com",
        "referer": "https://sechno.com/tools/terabox-downloader",
        "accept-language": "en-GB,en;q=0.5",
    }
    timeout = aiohttp.ClientTimeout(total=30)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                "https://sechno.com/api/terabox",
                json={"url": url},
                headers=headers,
            ) as resp:
                if resp.status != 200:
                    logger.warning("[sechno] status %s", resp.status)
                    return None
                data = await resp.json()
                if not data.get("success") or not data.get("files"):
                    return None
                f = data["files"][0]
                dl_url = f.get("downloadUrl") or f.get("streamUrl")
                if not dl_url or str(dl_url).startswith("/"):
                    return None
                title = data.get("title") or f.get("filename") or "terabox_file.mp4"
                if "." not in Path(title).name:
                    title += ".mp4"
                return {
                    "provider": "sechno",
                    "title": title,
                    "size": int(f.get("size") or 0),
                    "download_url": dl_url,
                }
    except Exception as e:
        logger.warning("[sechno] error: %s", e)
        return None


def download_terabox_cookie_sync(url: str, dest_dir: Path, cookie: str, tracker: ProgressTracker) -> Path:
    if not cookie:
        raise ValueError("Cookieless TeraBox APIs failed and TERABOX_COOKIE is not set.")
    terabox = TeraboxDL(cookie)
    info = terabox.get_file_info(url)
    if "error" in info:
        raise RuntimeError(f"TeraBox cookie error: {info['error']}")

    size_bytes = int(info.get("sizebytes", 0) or 0)
    if size_bytes > MAX_TELEGRAM_SIZE:
        raise ValueError(f"TeraBox file is {human_size(size_bytes)}, exceeding Telegram's 2 GB limit.")

    def _cb(downloaded: int, total_size: int, _pct: float):
        tracker.update_sync(downloaded, total_size or size_bytes)

    result = terabox.download(info, save_path=str(dest_dir), callback=_cb)
    if "error" in result:
        raise RuntimeError(f"TeraBox download failed: {result['error']}")
    return Path(result["file_path"])


async def download_terabox_auto(
    url: str, dest_dir: Path, tracker: ProgressTracker, status_msg: Message
) -> Path:
    for provider_fn in (fetch_terabox_iteraplay, fetch_terabox_sechno):
        info = await provider_fn(url)
        if not info:
            continue
        if info["size"] > MAX_TELEGRAM_SIZE:
            raise ValueError(
                f"TeraBox file is {human_size(info['size'])}, exceeding Telegram's 2 GB limit."
            )
        dl_url = info["download_url"]
        await status_msg.edit_text(
            f"Downloading via **{info['provider']}**: `{info['title']}`..."
        )
        try:
            if ".m3u8" in dl_url.lower():
                return await asyncio.to_thread(download_ytdlp_sync, dl_url, dest_dir, tracker)
            return await download_direct(
                dl_url,
                dest_dir,
                tracker,
                suggested_name=info["title"],
                extra_headers={"Referer": "https://www.terabox.com/"},
            )
        except Exception as e:
            logger.warning("Download via %s failed: %s", info["provider"], e)

    await status_msg.edit_text("APIs failed, trying TeraBox cookie fallback...")
    return await asyncio.to_thread(
        download_terabox_cookie_sync, url, dest_dir, TERABOX_COOKIE, tracker
    )


def download_ytdlp_sync(url: str, dest_dir: Path, tracker: ProgressTracker) -> Path:
    def _hook(d: dict):
        if d.get("status") == "downloading":
            downloaded = d.get("downloaded_bytes", 0) or 0
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            tracker.update_sync(downloaded, total)

    ydl_opts = {
        "outtmpl": str(dest_dir / "%(title).120B.%(ext)s"),
        "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "merge_output_format": "mp4",
        "max_filesize": MAX_TELEGRAM_SIZE,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": [_hook],
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        filename = ydl.prepare_filename(info)
        file_path = Path(filename)
        if not file_path.exists():
            mp4_path = file_path.with_suffix(".mp4")
            if mp4_path.exists():
                return mp4_path
            files = list(dest_dir.iterdir())
            if files:
                return max(files, key=lambda p: p.stat().st_size)
        return file_path


@app.on_message(filters.command(["start", "help"]))
async def start_cmd(_client: Client, message: Message):
    if not message.from_user or not is_authorized(message.from_user.id):
        return await message.reply_text("Access denied.")
    await message.reply_text(
        "**All-in-One URL Uploader Bot**\n\n"
        "Send any link and I will download and upload it to Telegram (up to 2 GB):\n"
        "• **TeraBox** (Auto: `iteraplay` → `sechno` → cookie fallback)\n"
        "• **Video Sites** (YouTube, Instagram, X/Twitter, Facebook, etc. via `yt-dlp`)\n"
        "• **Direct Links** (MP4, MKV, PDF, ZIP, APK, etc.)\n\n"
        "**Commands:**\n"
        "`/setcookie lang=...; ndus=...;` — Optional TeraBox fallback cookie"
    )


@app.on_message(filters.command("setcookie"))
async def setcookie_cmd(_client: Client, message: Message):
    global TERABOX_COOKIE
    if not message.from_user or not is_authorized(message.from_user.id):
        return await message.reply_text("Access denied.")
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or "ndus=" not in parts[1]:
        return await message.reply_text(
            "Usage:\n`/setcookie lang=en; ndus=YOUR_NDUS_VALUE;`"
        )
    TERABOX_COOKIE = parts[1].strip()
    await message.reply_text("TeraBox fallback cookie updated in memory for this session.")


@app.on_message(filters.text & ~filters.command(["start", "help", "setcookie"]))
async def handle_url(client: Client, message: Message):
    if not message.from_user or not is_authorized(message.from_user.id):
        return await message.reply_text("Access denied.")

    match = URL_REGEX.search(message.text or "")
    if not match:
        return await message.reply_text("Please send a valid `http://` or `https://` URL.")

    url = match.group(0)
    job_dir = DOWNLOAD_ROOT / f"{message.chat.id}_{message.id}_{int(time.time())}"
    job_dir.mkdir(parents=True, exist_ok=True)

    status_msg = await message.reply_text("Analyzing link...")
    loop = asyncio.get_running_loop()

    try:
        dl_tracker = ProgressTracker(status_msg, "Downloading...", loop)
        file_path: Path

        if is_terabox_url(url):
            await status_msg.edit_text("Fetching TeraBox file info...")
            file_path = await download_terabox_auto(url, job_dir, dl_tracker, status_msg)
        else:
            direct, suggested_name = await is_direct_file_url(url)
            if direct:
                file_path = await download_direct(url, job_dir, dl_tracker, suggested_name)
            else:
                try:
                    file_path = await asyncio.to_thread(download_ytdlp_sync, url, job_dir, dl_tracker)
                except Exception as ytdlp_err:
                    logger.info("yt-dlp failed (%s), falling back to direct download.", ytdlp_err)
                    file_path = await download_direct(url, job_dir, dl_tracker)

        if not file_path.exists():
            raise FileNotFoundError("Downloaded file was not found.")

        size = file_path.stat().st_size
        if size > MAX_TELEGRAM_SIZE:
            raise ValueError(f"File is {human_size(size)}, exceeding Telegram's 2 GB limit.")

        up_tracker = ProgressTracker(status_msg, "Uploading to Telegram...", loop)

        async def _tg_progress(current: int, total: int):
            await up_tracker.update_async(current, total)

        caption = f"**{file_path.name}**\nSize: `{human_size(size)}`"
        if file_path.suffix.lower() in VIDEO_EXTS:
            await client.send_video(
                chat_id=message.chat.id,
                video=str(file_path),
                caption=caption,
                supports_streaming=True,
                progress=_tg_progress,
                reply_to_message_id=message.id,
            )
        else:
            await client.send_document(
                chat_id=message.chat.id,
                document=str(file_path),
                caption=caption,
                progress=_tg_progress,
                reply_to_message_id=message.id,
            )

        await status_msg.delete()

    except Exception as exc:
        logger.exception("Failed processing URL %s", url)
        await status_msg.edit_text(f"**Error:** `{exc}`")
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)


# ---------------- Health Server for Render / Koyeb / Railway ----------------
async def health_handler(_request: web.Request) -> web.Response:
    return web.json_response({"status": "ok", "bot": "running"})


async def start_health_server() -> web.AppRunner:
    web_app = web.Application()
    web_app.router.add_get("/", health_handler)
    web_app.router.add_get("/health", health_handler)
    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info("Health server listening on 0.0.0.0:%s", PORT)
    return runner


async def main():
    runner = await start_health_server()
    await app.start()
    logger.info("URL Uploader Bot started.")
    try:
        await idle()
    finally:
        await app.stop()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
