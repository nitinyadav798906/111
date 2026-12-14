import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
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
STREAMABLE_VIDEO_EXTS = {".mp4", ".mov", ".m4v"}
REMUX_VIDEO_EXTS = {".ts"}
BOT_API_LIMIT = 50 * 1024 * 1024
CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB ultra-fast streaming chunks

COMMON_BROWSER_UA = (
    "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/155.0.0.0 Mobile Safari/537.36"
)

INDEX_FILE = Path(__file__).parent / "index.html"
tg_client: Client | None = None
http_session: aiohttp.ClientSession | None = None
JOBS: dict[str, dict] = {}
RESOLVE_CACHE: dict[str, tuple[float, dict]] = {}


def cors_headers() -> dict[str, str]:
    return {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Range, Authorization",
    }


def sanitize_filename(name: str, fallback: str = "download.mp4") -> str:
    clean = re.sub(r'[\\/:*?"<>|]+', "_", (name or "").strip())
    return clean or fallback


def extract_cd_filename(headers) -> str:
    cd = headers.get("Content-Disposition") or headers.get("content-disposition") or ""
    m_utf = re.search(r"filename\*=UTF-8''([^;\r\n]+)", cd, re.IGNORECASE)
    if m_utf:
        return unquote(m_utf.group(1).strip().strip('"'))
    m_std = re.search(r'filename="?([^";\r\n]+)"?', cd, re.IGNORECASE)
    if m_std:
        return unquote(m_std.group(1).strip())
    return ""


def pick_best_filename(suggested: str, cd_name: str, url_name: str) -> str:
    generic = {"", "video.mp4", "video.mkv", "download", "download.mp4", "downloaded_file", "file", "fast_stream.mp4", "stream.mp4", "playlist.m3u8", "master.m3u8"}
    s_clean = (suggested or "").strip()
    if cd_name and (s_clean.lower() in generic or "." not in s_clean):
        return sanitize_filename(cd_name, "video.mkv")
    if s_clean and s_clean.lower() not in generic:
        # Preserve .mkv/.mp4 extension from cd_name or url_name if suggested lacks one
        if "." not in s_clean:
            ext = Path(cd_name or url_name).suffix
            if ext:
                s_clean += ext
        return sanitize_filename(s_clean, "video.mp4")
    return sanitize_filename(cd_name or url_name, "video.mp4")


def get_session() -> aiohttp.ClientSession:
    global http_session
    if http_session is None or http_session.closed:
        connector = aiohttp.TCPConnector(
            limit=400,
            limit_per_host=120,
            ttl_dns_cache=300,
            keepalive_timeout=60,
            enable_cleanup_closed=True,
        )
        http_session = aiohttp.ClientSession(connector=connector)
    return http_session



TERABOX_HOSTS = (
    "terabox.com", "teraboxapp.com", "1024terabox.com", "terabox.app",
    "teraboxurl.com", "teraboxlink.com", "terasharelink.com", "terasharefile.com",
    "teraboxshare.com", "teraboxsharefile.com", "freeterabox.com", "mirrobox.com",
    "nephobox.com", "4funbox.com", "momerybox.com", "tibibox.com", "1024tera.com", "terabox.fun", "teraboxapp.xyz", "terabox.xyz", "1024terabox.xyz", "terashare.xyz", "teraboxlink.xyz", "mirrobox.xyz",
)


def is_terabox_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if any(host == h or host.endswith("." + h) for h in TERABOX_HOSTS):
        return True
    return ("/s/" in url) and ("tera" in host or "box" in host)


def normalize_terabox_url(url: str) -> str:
    """Normalize mirror domains like terasharefile.com/s/... to 1024terabox.com/s/... for API compatibility."""
    m = re.search(r"/s/([A-Za-z0-9_-]+)", url)
    if m:
        return f"https://1024terabox.com/s/{m.group(1)}"
    return url



def extract_tb_qualities(primary_dl: str, *maps) -> list[dict]:
    items = []
    seen = set()
    if primary_dl and not str(primary_dl).startswith("/"):
        items.append({"label": "Original / Best", "url": primary_dl})
        seen.add(primary_dl)
    for mp in maps:
        if isinstance(mp, dict):
            for k, v in mp.items():
                if v and isinstance(v, str) and v.startswith("http") and v not in seen:
                    items.append({"label": str(k), "url": v})
                    seen.add(v)
    return items



def is_diskwala_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "diskwala.com" or host.endswith(".diskwala.com")


async def resolve_diskwala(url: str) -> dict | None:
    cached = RESOLVE_CACHE.get(url)
    if cached and (time.monotonic() - cached[0]) < 600:
        return cached[1]

    m_id = re.search(r"/(?:app|s|file)/([A-Za-z0-9_-]+)", url)
    file_id = m_id.group(1) if m_id else ""
    headers = {
        "User-Agent": COMMON_BROWSER_UA,
        "Referer": "https://www.diskwala.com/",
        "Origin": "https://www.diskwala.com",
    }

    async def _try_page_scrape() -> dict | None:
        try:
            async with get_session().get(url, headers=headers, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=12)) as resp:
                if resp.status != 200:
                    return None
                html_text = await resp.text(errors="ignore")
                title_m = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', html_text, re.I)
                vid_m = re.search(r'<meta[^>]+property=["\']og:video(?::url)?["\'][^>]+content=["\'](https?://[^"\']+)["\']', html_text, re.I)
                if not vid_m:
                    vid_m = re.search(r"(https?://[^\s\"'<>]+\.(?:mp4|m3u8|mkv)(?:\?[^\s\"'<>]*)?)", html_text, re.I)
                if vid_m:
                    dl = vid_m.group(1).replace("\\u002F", "/").replace("\\/", "/")
                    title = title_m.group(1).strip() if title_m else f"diskwala_{file_id or 'video'}.mp4"
                    return {
                        "success": True,
                        "provider": "diskwala-web",
                        "title": title,
                        "size": 0,
                        "download_url": dl,
                        "stream_url": dl,
                        "qualities": [{"label": "Original / Best", "url": dl}],
                    }
        except Exception as e:
            logger.warning("DiskWala page scrape failed: %s", e)
        return None

    async def _try_api() -> dict | None:
        if not file_id:
            return None
        endpoints = [
            ("GET", f"https://api.diskwala.com/api/v1/file/info?id={file_id}", None),
            ("GET", f"https://api.diskwala.com/api/file/{file_id}", None),
            ("POST", "https://api.diskwala.com/api/v1/file/info", {"id": file_id, "fileId": file_id}),
        ]
        for method, ep, payload in endpoints:
            try:
                req = get_session().post(ep, json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=8)) if method == "POST" else get_session().get(ep, headers=headers, timeout=aiohttp.ClientTimeout(total=8))
                async with req as resp:
                    if resp.status != 200:
                        continue
                    data = await resp.json(content_type=None)
                    d = data.get("data") if isinstance(data.get("data"), dict) else data
                    if isinstance(d, dict):
                        dl = d.get("download_url") or d.get("downloadUrl") or d.get("url") or d.get("stream_url") or d.get("streamUrl") or d.get("file_url")
                        if dl and str(dl).startswith("http"):
                            title = d.get("title") or d.get("name") or d.get("file_name") or f"diskwala_{file_id}.mp4"
                            return {
                                "success": True,
                                "provider": "diskwala-api",
                                "title": title,
                                "size": int(d.get("size") or 0),
                                "download_url": dl,
                                "stream_url": d.get("stream_url") or d.get("streamUrl") or dl,
                                "qualities": [{"label": "Original / Best", "url": dl}],
                            }
            except Exception:
                continue
        return None

    async def _try_ytdlp() -> dict | None:
        try:
            def _extract():
                with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True}) as ydl:
                    return ydl.extract_info(url, download=False)
            info = await asyncio.to_thread(_extract)
            if isinstance(info, dict) and info.get("url"):
                dl = info["url"]
                title = info.get("title") or f"diskwala_{file_id or 'video'}.mp4"
                return {
                    "success": True,
                    "provider": "diskwala-ytdlp",
                    "title": title,
                    "size": int(info.get("filesize") or info.get("filesize_approx") or 0),
                    "download_url": dl,
                    "stream_url": dl,
                    "qualities": [{"label": "Original / Best", "url": dl}],
                }
        except Exception as e:
            logger.warning("DiskWala yt-dlp failed: %s", e)
        return None

    tasks = [
        asyncio.create_task(_try_api()),
        asyncio.create_task(_try_page_scrape()),
        asyncio.create_task(_try_ytdlp()),
    ]
    pending = set(tasks)
    while pending:
        done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            res = t.result()
            if res and res.get("download_url"):
                for p in pending:
                    p.cancel()
                RESOLVE_CACHE[url] = (time.monotonic(), res)
                return res
    return None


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
                        "qualities": extract_tb_qualities(dl, {"Stream": f.get("streamUrl")}),
                    }
    except Exception as e:
        logger.warning("sechno failed: %s", e)
    return None


async def resolve_terabox(url: str) -> dict | None:
    url = normalize_terabox_url(url)
    cached = RESOLVE_CACHE.get(url)
    if cached and (time.monotonic() - cached[0]) < 600:
        return cached[1]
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
            RESOLVE_CACHE[url] = (time.monotonic(), winner)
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


def ytdlp_download_sync(url: str, dest_dir: Path, quality: str = "best") -> Path:
    q_num = re.sub(r"[^0-9]", "", str(quality or ""))
    fmt = (
        f"bestvideo[height<={q_num}][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<={q_num}]+bestaudio/best[height<={q_num}]/best"
        if q_num
        else "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best"
    )
    ydl_opts = {
        "outtmpl": str(dest_dir / "%(title).120B.%(ext)s"),
        "format": fmt,
        "merge_output_format": "mp4",
        "max_filesize": MAX_TELEGRAM_SIZE,
        "concurrent_fragment_downloads": 100,
        "retries": 5,
        "fragment_retries": 5,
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


async def download_to_disk(url: str, dest_dir: Path, suggested_name: str = "", job_id: str = "") -> Path:
    fwd_headers = {
        "User-Agent": COMMON_BROWSER_UA,
        "Referer": "https://www.terabox.com/" if "terabox" in url.lower() else url,
    }
    session = get_session()
    total = 0
    accept_ranges = False
    final_url = url
    head_cd_name = ""

    # Quick HEAD probe + 1-byte Range GET fallback (unlocks parallel download on CDNs that block HEAD)
    try:
        async with session.head(url, headers=fwd_headers, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=10)) as hresp:
            if hresp.status < 400:
                total = int(hresp.headers.get("Content-Length") or 0)
                accept_ranges = "bytes" in (hresp.headers.get("Accept-Ranges") or "").lower()
                final_url = str(hresp.url)
                head_cd_name = extract_cd_filename(hresp.headers)
    except Exception:
        pass

    if not accept_ranges or total <= 0:
        try:
            rprobe_hdrs = dict(fwd_headers)
            rprobe_hdrs["Range"] = "bytes=0-0"
            async with session.get(final_url, headers=rprobe_hdrs, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=10)) as rresp:
                final_url = str(rresp.url)
                head_cd_name = head_cd_name or extract_cd_filename(rresp.headers)
                if rresp.status == 206:
                    accept_ranges = True
                    cr = rresp.headers.get("Content-Range") or ""
                    m_cr = re.search(r"/(\d+)$", cr)
                    if m_cr:
                        total = int(m_cr.group(1))
                elif rresp.status < 400 and not total:
                    total = int(rresp.headers.get("Content-Length") or 0)
        except Exception:
            pass

    if total > MAX_TELEGRAM_SIZE:
        raise ValueError("File exceeds Telegram 2 GB limit.")

    # Use 10 parallel Range connections for files > 5 MB when server supports ranges
    if accept_ranges and total > 5 * 1024 * 1024:
        url_name = Path(unquote(urlparse(final_url).path)).name or ""
        fname = pick_best_filename(suggested_name, head_cd_name, url_name)
        out_path = dest_dir / fname
        with open(out_path, "wb") as f:
            f.truncate(total)

        parts = min(100, max(16, total // (2 * 1024 * 1024)))
        part_size = total // parts
        ranges = [
            (i * part_size, (total - 1) if i == parts - 1 else ((i + 1) * part_size - 1))
            for i in range(parts)
        ]
        done_bytes = 0
        t0 = time.monotonic()
        last_ui = 0.0

        async def _fetch_range(start: int, end: int):
            nonlocal done_bytes, last_ui
            r_headers = dict(fwd_headers)
            r_headers["Range"] = f"bytes={start}-{end}"
            for attempt in range(3):
                written_this_attempt = 0
                try:
                    async with session.get(final_url, headers=r_headers, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=3600)) as r:
                        r.raise_for_status()
                        offset = start
                        with open(out_path, "r+b") as fp:
                            async for chunk in r.content.iter_chunked(CHUNK_SIZE):
                                fp.seek(offset)
                                fp.write(chunk)
                                offset += len(chunk)
                                written_this_attempt += len(chunk)
                                done_bytes += len(chunk)
                                now = time.monotonic()
                                if job_id and (now - last_ui >= 0.8):
                                    last_ui = now
                                    elapsed = max(0.1, now - t0)
                                    speed_mb = (done_bytes / (1024 * 1024)) / elapsed
                                    pct = min(100.0, (done_bytes / total) * 100)
                                    JOBS[job_id]["stage"] = (
                                        f"Downloading ({parts}x): {done_bytes/(1024*1024):.1f}/{total/(1024*1024):.1f} MB "
                                        f"({pct:.0f}% • {speed_mb:.1f} MB/s)"
                                    )
                    return
                except Exception:
                    done_bytes = max(0, done_bytes - written_this_attempt)
                    if attempt == 2:
                        raise
                    await asyncio.sleep(0.5 * (attempt + 1))

        try:
            if job_id:
                JOBS[job_id]["stage"] = f"Starting {parts}x parallel download ({total/(1024*1024):.1f} MB)..."
            await asyncio.gather(*[_fetch_range(s, e) for s, e in ranges])
            return out_path
        except Exception as range_err:
            logger.warning("Parallel range download failed (%s), falling back to single stream", range_err)
            out_path.unlink(missing_ok=True)

    timeout = aiohttp.ClientTimeout(total=3600)
    async with session.get(url, headers=fwd_headers, allow_redirects=True, timeout=timeout) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("Content-Length") or 0)
        if total > MAX_TELEGRAM_SIZE:
            raise ValueError("File exceeds Telegram 2 GB limit.")
        cd_name = extract_cd_filename(resp.headers) or head_cd_name
        url_name = Path(unquote(urlparse(str(resp.url)).path)).name or ""
        fname = pick_best_filename(suggested_name, cd_name, url_name)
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


async def handle_ping(_request: web.Request) -> web.Response:
    return web.Response(text="ok", headers=cors_headers())


async def handle_health(_request: web.Request) -> web.Response:
    return web.json_response({"status": "ok", "service": "universal-downloader", "mtproto": bool(tg_client)}, headers=cors_headers())


@web.middleware
async def error_middleware(request: web.Request, handler):
    if request.method == "OPTIONS":
        return web.Response(status=204, headers=cors_headers())
    try:
        return await handler(request)
    except web.HTTPException as ex:
        return web.json_response({"success": False, "message": ex.reason}, status=ex.status, headers=cors_headers())
    except Exception as ex:
        logger.exception("Unhandled server error: %s", ex)
        return web.json_response({"success": False, "message": str(ex)}, status=500, headers=cors_headers())


async def handle_options(_request: web.Request) -> web.Response:
    return web.Response(status=204, headers=cors_headers())


async def handle_resolve(request: web.Request) -> web.Response:
    url = request.query.get("url", "").strip()
    if not url:
        return web.json_response({"success": False, "message": "Missing url parameter"}, status=400, headers=cors_headers())
    if is_diskwala_url(url):
        result = await resolve_diskwala(url)
        if result:
            return web.json_response(result, headers=cors_headers())
        return web.json_response({"success": False, "message": "DiskWala link could not be resolved (may be app-only or protected)."}, status=502, headers=cors_headers())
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
        async for chunk in upstream.content.iter_chunked(512 * 1024):
            await response.write(chunk)
        await response.write_eof()
        return response


async def handle_download(request: web.Request) -> web.StreamResponse:
    url = request.query.get("url", "").strip()
    name = sanitize_filename(request.query.get("name", ""), "")
    kind = request.query.get("type", "").lower()
    quality = request.query.get("quality", "best").strip()

    if not url.startswith(("http://", "https://")):
        return web.json_response({"success": False, "message": "Invalid url"}, status=400, headers=cors_headers())

    is_stream = kind in ("m3u8", "mpd") or ".m3u8" in url.lower() or ".mpd" in url.lower()
    if is_stream:
        tmp_dir = Path(tempfile.mkdtemp(prefix="uld_"))
        try:
            out_file = await asyncio.to_thread(ytdlp_download_sync, url, tmp_dir, quality)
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


async def remux_to_mp4(src_path: Path, target_title: str = "") -> Path:
    """Fast lossless remux (no re-encoding) to streamable MP4 with faststart & real title."""
    stem = Path(sanitize_filename(target_title, src_path.stem)).stem or src_path.stem
    mp4_path = src_path.with_name(f"{stem}.mp4")
    if src_path.suffix.lower() == ".mp4":
        if mp4_path != src_path:
            src_path.rename(mp4_path)
            return mp4_path
        return src_path
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-i", str(src_path), "-c", "copy", "-movflags", "+faststart", str(mp4_path),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=120)
        if proc.returncode == 0 and mp4_path.exists() and mp4_path.stat().st_size > 0:
            return mp4_path
    except Exception as e:
        logger.warning("Fast MP4 remux skipped for %s: %s", src_path.name, e)
    if mp4_path.exists():
        mp4_path.unlink(missing_ok=True)
    return src_path


async def extract_video_meta_and_thumb(video_path: Path) -> tuple[int, int, int, Path | None]:
    """Extract duration, width, height via ffprobe and a JPEG thumbnail via ffmpeg."""
    duration, width, height = 0, 0, 0
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(video_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=20)
        if proc.returncode == 0 and out:
            info = json.loads(out.decode("utf-8", errors="ignore"))
            fmt_dur = float((info.get("format") or {}).get("duration") or 0)
            for s in info.get("streams") or []:
                if s.get("codec_type") == "video":
                    width = int(s.get("width") or 0)
                    height = int(s.get("height") or 0)
                    if not fmt_dur and s.get("duration"):
                        fmt_dur = float(s["duration"])
                    break
            duration = max(0, int(round(fmt_dur)))
    except Exception as e:
        logger.warning("ffprobe failed for %s: %s", video_path.name, e)

    thumb_path = video_path.with_suffix(".thumb.jpg")
    seek_sec = min(2, max(0, duration // 4)) if duration > 0 else 1
    try:
        tproc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-ss", str(seek_sec), "-i", str(video_path),
            "-vframes", "1", "-vf", "scale=480:-1", "-q:v", "3", str(thumb_path),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(tproc.wait(), timeout=20)
        if tproc.returncode == 0 and thumb_path.exists() and thumb_path.stat().st_size > 0:
            return duration, width, height, thumb_path
    except Exception as e:
        logger.warning("Thumbnail generation failed for %s: %s", video_path.name, e)
    if thumb_path.exists():
        thumb_path.unlink(missing_ok=True)
    return duration, width, height, None



async def remux_to_mkv(src_path: Path, target_title: str = "") -> Path:
    """Lossless remux (-c copy) to .mkv while preserving the real file title."""
    stem = Path(sanitize_filename(target_title, src_path.stem)).stem or src_path.stem
    mkv_path = src_path.with_name(f"{stem}.mkv")
    if src_path.suffix.lower() == ".mkv":
        if mkv_path != src_path:
            src_path.rename(mkv_path)
            return mkv_path
        return src_path
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-i", str(src_path), "-c", "copy", str(mkv_path),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=120)
        if proc.returncode == 0 and mkv_path.exists() and mkv_path.stat().st_size > 0:
            return mkv_path
    except Exception as e:
        logger.warning("Fast MKV remux skipped for %s: %s", src_path.name, e)
    if mkv_path.exists():
        mkv_path.unlink(missing_ok=True)
    return src_path


async def bot_api_upload(bot_token: str, chat_id: int, file_path: Path, caption: str) -> int:
    """Fallback Bot API upload for files <= 50 MB when API_ID/API_HASH are not configured."""
    is_mp4 = file_path.suffix.lower() in STREAMABLE_VIDEO_EXTS
    method = "sendVideo" if is_mp4 else "sendDocument"
    field = "video" if is_mp4 else "document"
    form = aiohttp.FormData()
    form.add_field("chat_id", str(chat_id))
    form.add_field("caption", caption)
    if is_mp4:
        form.add_field("supports_streaming", "true")
    with open(file_path, "rb") as f:
        form.add_field(field, f, filename=file_path.name, content_type="application/octet-stream")
        async with get_session().post(
            f"https://api.telegram.org/bot{bot_token}/{method}",
            data=form,
            timeout=aiohttp.ClientTimeout(total=600),
        ) as resp:
            data = await resp.json()
            if not resp.ok or not data.get("ok"):
                raise ValueError(data.get("description") or f"Telegram Bot API HTTP {resp.status}")
            return int(data["result"]["message_id"])


async def _run_telegram_job(job_id: str, url: str, chat_id: int, title: str, kind: str, req_bot_token: str, output_format: str = "mp4", quality: str = "best"):
    tmp_dir = Path(tempfile.mkdtemp(prefix="tg_up_"))
    try:
        JOBS[job_id]["stage"] = "Resolving & starting 100x parallel download..."
        if kind == "diskwala" or is_diskwala_url(url):
            dw = await resolve_diskwala(url)
            if not dw or not dw.get("download_url"):
                raise ValueError("DiskWala link could not be resolved for Telegram upload.")
            url = dw["download_url"]
            if dw.get("title"):
                title = sanitize_filename(dw["title"], title)
        elif kind == "terabox" or is_terabox_url(url):
            tb = await resolve_terabox(url)
            if not tb or not tb.get("download_url"):
                raise ValueError("Could not resolve TeraBox link for Telegram upload.")
            url = tb["download_url"]
            if tb.get("title"):
                title = sanitize_filename(tb["title"], title)

        is_stream = kind in ("m3u8", "mpd") or ".m3u8" in url.lower() or ".mpd" in url.lower()
        if is_stream:
            file_path = await asyncio.to_thread(ytdlp_download_sync, url, tmp_dir, quality)
        else:
            file_path = await download_to_disk(url, tmp_dir, title, job_id=job_id)

        upload_path = file_path
        bad_names = ("video.mp4", "video.mkv", "download", "downloaded_file", "fast_stream.mp4", "stream.mp4")
        desired_title = title if title and title.lower() not in bad_names else file_path.name
        if output_format == "mkv" and file_path.suffix.lower() in (".mp4", ".mkv", ".ts", ".webm", ".mov", ".m4v", ".avi"):
            JOBS[job_id]["stage"] = "Preparing MKV with file title..."
            upload_path = await remux_to_mkv(file_path, desired_title)
        elif output_format == "mp4" and file_path.suffix.lower() in (".mp4", ".mkv", ".ts", ".webm", ".mov", ".m4v", ".avi"):
            JOBS[job_id]["stage"] = "Preparing streamable video + thumbnail..."
            upload_path = await remux_to_mp4(file_path, desired_title)

        size = upload_path.stat().st_size
        if size > MAX_TELEGRAM_SIZE:
            raise ValueError("File exceeds Telegram's 2 GB limit.")

        duration, width, height, thumb_path = (0, 0, 0, None)
        if upload_path.suffix.lower() in (".mp4", ".mkv", ".mov", ".m4v", ".webm", ".avi"):
            duration, width, height, thumb_path = await extract_video_meta_and_thumb(upload_path)

        JOBS[job_id]["stage"] = f"Uploading {upload_path.name} ({size / (1024*1024):.1f} MB) to Telegram..."
        caption = f"🎬 **{upload_path.name}**"
        if tg_client:
            try:
                if not getattr(tg_client, "is_connected", True):
                    await tg_client.connect()
            except Exception as conn_err:
                logger.warning("Pyrogram reconnect attempt failed: %s", conn_err)
            if upload_path.suffix.lower() in STREAMABLE_VIDEO_EXTS:
                try:
                    sent = await tg_client.send_video(
                        chat_id=chat_id,
                        video=str(upload_path),
                        thumb=str(thumb_path) if thumb_path else None,
                        duration=duration or 0,
                        width=width or 0,
                        height=height or 0,
                        file_name=upload_path.name,
                        caption=caption,
                        supports_streaming=True,
                    )
                except Exception as vid_err:
                    logger.warning("send_video failed (%s), falling back to send_document", vid_err)
                    sent = await tg_client.send_document(
                        chat_id=chat_id,
                        document=str(upload_path),
                        thumb=str(thumb_path) if thumb_path else None,
                        file_name=upload_path.name,
                        caption=caption,
                    )
            else:
                sent = await tg_client.send_document(
                    chat_id=chat_id,
                    document=str(upload_path),
                    thumb=str(thumb_path) if thumb_path else None,
                    file_name=upload_path.name,
                    caption=caption,
                )
            msg_id = sent.id
        else:
            if size > BOT_API_LIMIT:
                raise ValueError("File is over 50 MB. Add API_ID, API_HASH, and BOT_TOKEN in Render Environment Variables for 2 GB uploads.")
            msg_id = await bot_api_upload(req_bot_token, chat_id, upload_path, caption.replace("**", ""))

        JOBS[job_id] = {"status": "done", "stage": "Sent!", "message_id": msg_id}
    except Exception as e:
        logger.exception("Telegram background upload failed")
        JOBS[job_id] = {"status": "error", "stage": str(e), "message": str(e)}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


async def handle_job_status(request: web.Request) -> web.Response:
    job_id = request.query.get("id", "").strip()
    job = JOBS.get(job_id)
    if not job:
        return web.json_response({"success": False, "status": "not_found", "message": "Job not found"}, status=404, headers=cors_headers())
    return web.json_response({"success": True, **job}, headers=cors_headers())


async def handle_telegram_send(request: web.Request) -> web.Response:
    global tg_client
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"success": False, "message": "Invalid JSON body"}, status=400, headers=cors_headers())

    url = (body.get("url") or "").strip()
    chat_id = int(body.get("chat_id") or DEFAULT_CHAT_ID)
    raw_title = (body.get("title") or "").strip()
    title = sanitize_filename(raw_title, "") if raw_title else ""
    kind = (body.get("type") or "").lower()
    output_format = (body.get("format") or "mp4").lower()
    quality = (body.get("quality") or "best").strip()
    req_bot_token = (body.get("bot_token") or BOT_TOKEN or "").strip()

    if not tg_client and not req_bot_token:
        return web.json_response(
            {"success": False, "message": "Set API_ID, API_HASH, and BOT_TOKEN in Render Environment Variables for 2 GB uploads."},
            status=400,
            headers=cors_headers(),
        )

    if not url.startswith(("http://", "https://")):
        return web.json_response({"success": False, "message": "Invalid file url"}, status=400, headers=cors_headers())

    # Clean old finished jobs if dict grows large
    if len(JOBS) > 50:
        for k in list(JOBS.keys())[:25]:
            if JOBS[k].get("status") in ("done", "error"):
                JOBS.pop(k, None)

    job_id = uuid.uuid4().hex[:12]
    JOBS[job_id] = {"status": "running", "stage": "Queued on server..."}
    asyncio.create_task(_run_telegram_job(job_id, url, chat_id, title, kind, req_bot_token, output_format, quality))
    return web.json_response({"success": True, "queued": True, "job_id": job_id}, headers=cors_headers())


_maint_task: asyncio.Task | None = None


async def _maintenance_loop():
    while True:
        await asyncio.sleep(600)
        try:
            now_mono = time.monotonic()
            for k in [k for k, (ts, _) in RESOLVE_CACHE.items() if now_mono - ts > 600]:
                RESOLVE_CACHE.pop(k, None)
            if len(JOBS) > 40:
                for k in [k for k, v in list(JOBS.items()) if v.get("status") in ("done", "error")][:20]:
                    JOBS.pop(k, None)
            now_wall = time.time()
            tmp_root = Path(tempfile.gettempdir())
            for p in tmp_root.glob("tg_up_*"):
                try:
                    if p.is_dir() and (now_wall - p.stat().st_mtime) > 7200:
                        shutil.rmtree(p, ignore_errors=True)
                except Exception:
                    pass
        except Exception as e:
            logger.warning("Maintenance loop error: %s", e)


async def on_startup(_app: web.Application):
    global tg_client, _maint_task
    get_session()
    _maint_task = asyncio.create_task(_maintenance_loop())
    if API_ID and API_HASH and BOT_TOKEN:
        try:
            tg_client = Client("server_uploader", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN, workers=16, max_concurrent_transmissions=8)
            await tg_client.start()
            logger.info("Pyrogram MTProto client started (2 GB Telegram uploads enabled).")
        except Exception as e:
            logger.error("Pyrogram startup failed (web server still running): %s", e)
            tg_client = None
    else:
        logger.warning("API_ID / API_HASH / BOT_TOKEN not set; 2 GB /api/telegram_send disabled.")


async def on_cleanup(_app: web.Application):
    global http_session, _maint_task
    if _maint_task:
        _maint_task.cancel()
    if tg_client:
        try:
            await tg_client.stop()
        except Exception:
            pass
    if http_session and not http_session.closed:
        await http_session.close()


def create_app() -> web.Application:
    app = web.Application(middlewares=[error_middleware])
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    app.router.add_get("/", handle_index)
    app.router.add_get("/ping", handle_ping)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/api/resolve", handle_resolve)
    app.router.add_get("/api/proxy", handle_proxy)
    app.router.add_get("/api/download", handle_download)
    app.router.add_post("/api/telegram_send", handle_telegram_send)
    app.router.add_get("/api/job_status", handle_job_status)
    app.router.add_route("OPTIONS", "/{tail:.*}", handle_options)
    return app


if __name__ == "__main__":
    logger.info("Starting Universal Downloader Server on 0.0.0.0:%s", PORT)
    web.run_app(create_app(), host="0.0.0.0", port=PORT)
