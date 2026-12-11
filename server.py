import asyncio
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlparse

import aiohttp
from aiohttp import web
import yt_dlp
from dotenv import load_dotenv
from pyrogram import Client
from TeraboxDL import TeraboxDL

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("UniversalDownloaderServer")

PORT = int(os.getenv("PORT", "8000") or "8000")
API_ID = int(os.getenv("API_ID", "0") or "0")
API_HASH = os.getenv("API_HASH", "").strip()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
DEFAULT_CHAT_ID = int(os.getenv("TG_CHANNEL_ID", "-1003714162710") or "-1003714162710")
TERABOX_COOKIE = os.getenv("TERABOX_COOKIE", "").strip()
FROXT_API = os.getenv(
    "FROXT_TERABOX_API",
    "https://young-rice-df5d.nitinyadav798900.workers.dev/terabox_download?url=",
).strip()

MAX_TELEGRAM_SIZE = 2000 * 1024 * 1024  # 2 GB Pyrogram limit
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v"}
CHUNK_SIZE = 1024 * 1024  # 1 MB fast streaming chunks

COMMON_BROWSER_UA = (
    "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/155.0.0.0 Mobile Safari/537.36"
)

INDEX_FILE = Path(__file__).parent / "index.html"
tg_client: Client | None = None
http_session: aiohttp.ClientSession | None = None


def cors_headers() -> dict[str, str]:
    return {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Range, Authorization",
    }


def sanitize_filename(name: str, fallback: str = "download.mp4") -> str:
    clean = re.sub(r'[\\/:*?"<>|]+', "_", (name or "").strip())
    return clean or fallback


def get_session() -> aiohttp.ClientSession:
    global http_session
    if http_session is None or http_session.closed:
        connector = aiohttp.TCPConnector(limit=64, ttl_dns_cache=300)
        http_session = aiohttp.ClientSession(connector=connector)
    return http_session


async def _fetch_froxt(url: str) -> dict | None:
    if not FROXT_API:
        return None
    endpoint = (
        f"{FROXT_API}{url}"
        if ("?url=" in FROXT_API or "&url=" in FROXT_API)
        else f"{FROXT_API.rstrip('/')}/terabox_download?url={url}"
    )
    try:
        async with get_session().get(endpoint, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            first_file = (
                data["files"][0]
                if isinstance(data.get("files"), list) and data["files"]
                else (
                    data["videos"][0]
                    if isinstance(data.get("videos"), list) and data["videos"]
                    else None
                )
            )
            fast_map = data.get("fast_stream_url") or (first_file or {}).get("fast_stream_url") or {}
            hls_map = data.get("hls_url") or (first_file or {}).get("hls_url") or {}
            first_fast = next((v for v in fast_map.values() if v), "") if isinstance(fast_map, dict) else ""
            first_hls = next((v for v in hls_map.values() if v), "") if isinstance(hls_map, dict) else ""
            dl = (
                data.get("download_url")
                or data.get("download_link")
                or data.get("stream_url")
                or (first_file or {}).get("downloadUrl")
                or (first_file or {}).get("stream_url")
                or (first_file or {}).get("streamUrl")
                or first_fast
                or first_hls
            )
            if dl and not str(dl).startswith("/"):
                title = (
                    data.get("title")
                    or data.get("file_name")
                    or (first_file or {}).get("filename")
                    or (first_file or {}).get("title")
                    or "terabox_video.mp4"
                )
                return {
                    "success": True,
                    "provider": data.get("provider", "worker"),
                    "title": title,
                    "size": int(data.get("size") or data.get("sizebytes") or (first_file or {}).get("size") or 0),
                    "download_url": dl,
                    "stream_url": data.get("stream_url") or first_hls or dl,
                }
    except Exception as e:
        logger.warning("Froxt/Worker API failed: %s", e)
    return None


async def _fetch_iteraplay(url: str) -> dict | None:
    headers = {
        "user-agent": COMMON_BROWSER_UA,
        "content-type": "application/json",
        "origin": "https://iteraplay.in",
        "referer": "https://iteraplay.in/",
    }
    try:
        async with get_session().post(
            "https://iteraplay.in/api/videos/import",
            json={"url": url},
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            if data.get("success") and data.get("videos"):
                v = data["videos"][0]
                fast = v.get("fast_stream_url") or {}
                dl = v.get("stream_url") or (next(iter(fast.values()), "") if isinstance(fast, dict) else "")
                if dl and not str(dl).startswith("/"):
                    return {
                        "success": True,
                        "provider": "iteraplay",
                        "title": v.get("title") or "terabox_video.mp4",
                        "size": int(v.get("size") or 0),
                        "download_url": dl,
                        "stream_url": dl,
                    }
    except Exception as e:
        logger.warning("iteraplay failed: %s", e)
    return None


async def _fetch_sechno(url: str) -> dict | None:
    headers = {
        "user-agent": COMMON_BROWSER_UA,
        "content-type": "application/json",
        "origin": "https://sechno.com",
        "referer": "https://sechno.com/tools/terabox-downloader",
    }
    try:
        async with get_session().post(
            "https://sechno.com/api/terabox",
            json={"url": url},
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            if data.get("success") and data.get("files"):
                f = data["files"][0]
                dl = f.get("downloadUrl") or f.get("streamUrl")
                if dl and not str(dl).startswith("/"):
                    return {
                        "success": True,
                        "provider": "sechno",
                        "title": data.get("title") or f.get("filename") or "terabox_file.mp4",
                        "size": int(f.get("size") or 0),
                        "download_url": dl,
                        "stream_url": f.get("streamUrl") or dl,
                    }
    except Exception as e:
        logger.warning("sechno failed: %s", e)
    return None


async def resolve_terabox(url: str) -> dict | None:
    # Race all cookieless providers concurrently — fastest valid response wins!
    tasks = [
        asyncio.create_task(_fetch_froxt(url)),
        asyncio.create_task(_fetch_iteraplay(url)),
        asyncio.create_task(_fetch_sechno(url)),
    ]
    pending = set(tasks)
    winner = None
    while pending:
        done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            res = t.result()
            if res and res.get("download_url"):
                winner = res
                break
        if winner:
            for p in pending:
                p.cancel()
            return winner

    if TERABOX_COOKIE:
        try:
            def _cookie_resolve():
                tb = TeraboxDL(TERABOX_COOKIE)
                return tb.get_file_info(url)
            info = await asyncio.to_thread(_cookie_resolve)
            if "error" not in info and info.get("download_link"):
                return {
                    "success": True,
                    "provider": "terabox-cookie",
                    "title": info.get("file_name") or "terabox_file.mp4",
                    "size": int(info.get("sizebytes") or 0),
                    "download_url": info["download_link"],
                    "stream_url": info["download_link"],
                }
        except Exception as e:
            logger.warning("TeraboxDL cookie fallback failed: %s", e)

    return None


def ytdlp_download_sync(url: str, dest_dir: Path) -> Path:
    ydl_opts = {
        "outtmpl": str(dest_dir / "%(title).120B.%(ext)s"),
        "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "merge_output_format": "mp4",
        "max_filesize": MAX_TELEGRAM_SIZE,
        "concurrent_fragment_downloads": 8,
        "retries": 3,
        "fragment_retries": 3,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        filename = Path(ydl.prepare_filename(info))
        if not filename.exists():
            mp4 = filename.with_suffix(".mp4")
            if mp4.exists():
                return mp4
            files = list(dest_dir.iterdir())
            if files:
                return max(files, key=lambda p: p.stat().st_size)
        return filename


async def download_to_disk(url: str, dest_dir: Path, suggested_name: str = "") -> Path:
    fwd_headers = {
        "User-Agent": COMMON_BROWSER_UA,
        "Referer": "https://www.terabox.com/" if "terabox" in url.lower() else url,
    }
    timeout = aiohttp.ClientTimeout(total=3600)
    async with get_session().get(url, headers=fwd_headers, allow_redirects=True, timeout=timeout) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("Content-Length") or 0)
        if total > MAX_TELEGRAM_SIZE:
            raise ValueError("File exceeds Telegram 2 GB limit.")
        fallback = Path(unquote(urlparse(str(resp.url)).path)).name or "video.mp4"
        fname = sanitize_filename(suggested_name, fallback)
        out_path = dest_dir / fname
        downloaded = 0
        with open(out_path, "wb") as f:
            async for chunk in resp.content.iter_chunked(CHUNK_SIZE):
                downloaded += len(chunk)
                if downloaded > MAX_TELEGRAM_SIZE:
                    raise ValueError("File exceeds Telegram 2 GB limit.")
                f.write(chunk)
        return out_path


async def handle_index(_request: web.Request) -> web.Response:
    if INDEX_FILE.exists():
        return web.Response(text=INDEX_FILE.read_text(encoding="utf-8"), content_type="text/html")
    return web.Response(text="index.html not found", status=404)


async def handle_health(_request: web.Request) -> web.Response:
    return web.json_response({"status": "ok", "service": "universal-downloader"}, headers=cors_headers())


async def handle_options(_request: web.Request) -> web.Response:
    return web.Response(status=204, headers=cors_headers())


async def handle_resolve(request: web.Request) -> web.Response:
    url = request.query.get("url", "").strip()
    if not url:
        return web.json_response({"success": False, "message": "Missing url parameter"}, status=400, headers=cors_headers())
    result = await resolve_terabox(url)
    if result:
        return web.json_response(result, headers=cors_headers())
    return web.json_response({"success": False, "message": "All TeraBox providers failed"}, status=502, headers=cors_headers())


async def handle_proxy(request: web.Request) -> web.StreamResponse:
    url = request.query.get("url", "").strip()
    if not url.startswith(("http://", "https://")):
        return web.json_response({"success": False, "message": "Invalid url"}, status=400, headers=cors_headers())

    fwd_headers = {
        "User-Agent": COMMON_BROWSER_UA,
        "Referer": "https://www.terabox.com/" if "terabox" in url.lower() else url,
    }
    if "Range" in request.headers:
        fwd_headers["Range"] = request.headers["Range"]

    timeout = aiohttp.ClientTimeout(total=3600)
    async with get_session().get(url, headers=fwd_headers, allow_redirects=True, timeout=timeout) as upstream:
        resp_headers = dict(cors_headers())
        for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges", "ETag", "Last-Modified"):
            if h in upstream.headers:
                resp_headers[h] = upstream.headers[h]
        response = web.StreamResponse(status=upstream.status, headers=resp_headers)
        await response.prepare(request)
        async for chunk in upstream.content.iter_chunked(256 * 1024):
            await response.write(chunk)
        await response.write_eof()
        return response


async def handle_download(request: web.Request) -> web.StreamResponse:
    url = request.query.get("url", "").strip()
    name = sanitize_filename(request.query.get("name", ""), "")
    kind = request.query.get("type", "").lower()

    if not url.startswith(("http://", "https://")):
        return web.json_response({"success": False, "message": "Invalid url"}, status=400, headers=cors_headers())

    is_stream = kind in ("m3u8", "mpd") or ".m3u8" in url.lower() or ".mpd" in url.lower()
    if is_stream:
        tmp_dir = Path(tempfile.mkdtemp(prefix="uld_"))
        try:
            out_file = await asyncio.to_thread(ytdlp_download_sync, url, tmp_dir)
            dl_name = name or out_file.name
            if not dl_name.lower().endswith((".mp4", ".mkv", ".ts", ".m4a")):
                dl_name += out_file.suffix or ".mp4"
            headers = dict(cors_headers())
            headers["Content-Disposition"] = f'attachment; filename="{dl_name}"'
            headers["Content-Length"] = str(out_file.stat().st_size)
            headers["Content-Type"] = "video/mp4"
            response = web.StreamResponse(status=200, headers=headers)
            await response.prepare(request)
            with open(out_file, "rb") as f:
                while chunk := f.read(CHUNK_SIZE):
                    await response.write(chunk)
            await response.write_eof()
            return response
        except Exception as e:
            logger.exception("Stream download failed")
            return web.json_response({"success": False, "message": str(e)}, status=502, headers=cors_headers())
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    fwd_headers = {
        "User-Agent": COMMON_BROWSER_UA,
        "Referer": "https://www.terabox.com/",
    }
    timeout = aiohttp.ClientTimeout(total=3600)
    async with get_session().get(url, headers=fwd_headers, allow_redirects=True, timeout=timeout) as upstream:
        if upstream.status >= 400:
            return web.json_response(
                {"success": False, "message": f"Upstream returned HTTP {upstream.status}"},
                status=502,
                headers=cors_headers(),
            )
        fallback_name = Path(unquote(urlparse(str(upstream.url)).path)).name or "download.mp4"
        dl_name = sanitize_filename(name, fallback_name)
        headers = dict(cors_headers())
        headers["Content-Type"] = upstream.headers.get("Content-Type", "application/octet-stream")
        headers["Content-Disposition"] = f'attachment; filename="{dl_name}"'
        if "Content-Length" in upstream.headers:
            headers["Content-Length"] = upstream.headers["Content-Length"]
        response = web.StreamResponse(status=200, headers=headers)
        await response.prepare(request)
        async for chunk in upstream.content.iter_chunked(CHUNK_SIZE):
            await response.write(chunk)
        await response.write_eof()
        return response


async def handle_telegram_send(request: web.Request) -> web.Response:
    global tg_client
    if not tg_client:
        return web.json_response(
            {"success": False, "message": "Set API_ID, API_HASH, and BOT_TOKEN in server environment variables for 2 GB uploads."},
            status=400,
            headers=cors_headers(),
        )
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"success": False, "message": "Invalid JSON body"}, status=400, headers=cors_headers())

    url = (body.get("url") or "").strip()
    chat_id = int(body.get("chat_id") or DEFAULT_CHAT_ID)
    title = sanitize_filename(body.get("title") or "", "video.mp4")
    kind = (body.get("type") or "").lower()

    if not url.startswith(("http://", "https://")):
        return web.json_response({"success": False, "message": "Invalid file url"}, status=400, headers=cors_headers())

    tmp_dir = Path(tempfile.mkdtemp(prefix="tg_up_"))
    try:
        is_stream = kind in ("m3u8", "mpd") or ".m3u8" in url.lower() or ".mpd" in url.lower()
        if is_stream:
            file_path = await asyncio.to_thread(ytdlp_download_sync, url, tmp_dir)
        else:
            file_path = await download_to_disk(url, tmp_dir, title)

        size = file_path.stat().st_size
        if size > MAX_TELEGRAM_SIZE:
            raise ValueError("File exceeds Telegram's 2 GB limit.")

        caption = f"**{file_path.name}**"
        if file_path.suffix.lower() in VIDEO_EXTS:
            sent = await tg_client.send_video(chat_id=chat_id, video=str(file_path), caption=caption, supports_streaming=True)
        else:
            sent = await tg_client.send_document(chat_id=chat_id, document=str(file_path), caption=caption)

        return web.json_response({"success": True, "message_id": sent.id}, headers=cors_headers())
    except Exception as e:
        logger.exception("2GB Telegram upload failed")
        return web.json_response({"success": False, "message": str(e)}, status=502, headers=cors_headers())
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


async def on_startup(_app: web.Application):
    global tg_client
    get_session()
    if API_ID and API_HASH and BOT_TOKEN:
        tg_client = Client("server_uploader", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)
        await tg_client.start()
        logger.info("Pyrogram MTProto client started (2 GB Telegram uploads enabled).")
    else:
        logger.warning("API_ID / API_HASH / BOT_TOKEN not set; 2 GB /api/telegram_send disabled.")


async def on_cleanup(_app: web.Application):
    global http_session
    if tg_client:
        await tg_client.stop()
    if http_session and not http_session.closed:
        await http_session.close()


def create_app() -> web.Application:
    app = web.Application()
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    app.router.add_get("/", handle_index)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/api/resolve", handle_resolve)
    app.router.add_get("/api/proxy", handle_proxy)
    app.router.add_get("/api/download", handle_download)
    app.router.add_post("/api/telegram_send", handle_telegram_send)
    app.router.add_route("OPTIONS", "/{tail:.*}", handle_options)
    return app


if __name__ == "__main__":
    logger.info("Starting Universal Downloader Server on 0.0.0.0:%s", PORT)
    web.run_app(create_app(), host="0.0.0.0", port=PORT)
