"""Single-worker web service for YouTube speech clips."""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Literal
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

import audio

ROOT = Path(__file__).resolve().parent
LIMIT = int(os.getenv("MAX_CLIP_SECONDS", "3600"))
PASSWORD = os.getenv("APP_PASSWORD", "")
POOL = ThreadPoolExecutor(max_workers=1)
LOOKUPS = threading.BoundedSemaphore(3)
LOCK = threading.Lock()
VIDEOS = {}
JOBS = {}
TTL = 900


def expire():
    now = time.monotonic()
    with LOCK:
        for key in list(VIDEOS):
            if VIDEOS[key]["expires"] <= now:
                del VIDEOS[key]
        for key in list(JOBS):
            if JOBS[key].get("expires", float("inf")) <= now:
                shutil.rmtree(app.state.temp / key, ignore_errors=True)
                del JOBS[key]


@asynccontextmanager
async def lifespan(app):
    async def sweep():
        while True:
            await asyncio.sleep(30)
            expire()
    with tempfile.TemporaryDirectory(prefix="clipwave-") as tmp:
        app.state.temp = Path(tmp)
        task = asyncio.create_task(sweep())
        try:
            yield
        finally:
            task.cancel()
            POOL.shutdown(wait=True, cancel_futures=True)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def protect(request: Request, call_next):
    if PASSWORD and request.url.path != "/health":
        expected = "Basic " + base64.b64encode(("clip:" + PASSWORD).encode()).decode()
        if not secrets.compare_digest(request.headers.get("authorization", "").encode(), expected.encode()):
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="Clipwave"'})
    if request.method == "POST":
        if request.headers.get("content-type","").split(";")[0] != "application/json":
            return Response(status_code=415)
        if request.headers.get("sec-fetch-site") == "cross-site":
            return Response(status_code=403)
        length = request.headers.get("content-length", "")
        if not length.isdigit() or len(length) > 5 or int(length) > 8192:
            return Response(status_code=413)
    result = await call_next(request)
    result.headers["Cache-Control"] = "no-store"
    result.headers["Referrer-Policy"] = "no-referrer"
    result.headers["X-Content-Type-Options"] = "nosniff"
    result.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' https://i.ytimg.com; "
        "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
    )
    return result


class Link(BaseModel):
    url: str = Field(min_length=1, max_length=2048)


class Clip(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    token: str = Field(pattern=r"^[a-f0-9]{32}$")
    start: int = Field(ge=0)
    seconds: int = Field(ge=1, le=LIMIT)
    mode: Literal["auto", "on", "off"] = "auto"
    format: Literal["mp3", "wav"] = "mp3"


def video_id(raw):
    raw = raw.strip()
    try:
        u = urlsplit(raw if "://" in raw else "https://" + raw)
        parts = u.path.strip("/").split("/")
        key = ""
        if u.scheme in ("http", "https") and not u.username and not u.password:
            if u.hostname in ("youtu.be", "www.youtu.be") and len(parts) == 1:
                key = parts[0]
            elif u.hostname in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"):
                if parts == ["watch"]:
                    key = parse_qs(u.query).get("v", [""])[0]
                elif len(parts) == 2 and parts[0] in ("shorts", "embed", "live"):
                    key = parts[1]
        if re.fullmatch(r"[a-zA-Z0-9_-]{11}", key):
            return key
    except ValueError:
        pass
    raise HTTPException(400, "Paste a YouTube video link, including its video ID.")


def inspect_video(key):
    # Only a canonical URL assembled from a validated ID reaches yt-dlp.
    cmd = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist",
           "--no-cache-dir", "--js-runtimes", "node", "--socket-timeout", "15",
           "--retries", "2", "--skip-download", "--dump-single-json", "--no-warnings",
           "-f", "bestaudio[protocol=https]", "--", "https://www.youtube.com/watch?v=" + key]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=65, check=True)
        info = json.loads(result.stdout)
        stream = urlsplit(info["url"])
        if (stream.scheme != "https" or not (stream.hostname or "").endswith(".googlevideo.com")
                or info["id"] != key or info.get("is_live") or not info.get("duration")):
            raise ValueError
    except (ValueError, KeyError, subprocess.SubprocessError):
        raise HTTPException(422, "YouTube did not return a playable recording. Try a public, non-live video or check the server’s YouTube access.") from None
    return dict(title=info["title"][:180], author=info.get("uploader") or "YouTube",
                duration=int(info["duration"]), key=key, stream=info["url"],
                agent=info.get("http_headers", {}).get("User-Agent", "Mozilla/5.0"))


def extract(video, clip, path):
    # Seek in the remote stream. FFmpeg performs accurate seeking during PCM decode.
    cmd = [audio.FFMPEG, "-nostdin", "-loglevel", "error", "-xerror",
           "-protocol_whitelist", "https,tls,tcp", "-rw_timeout", "20000000",
           "-user_agent", video["agent"], "-ss", str(clip.start), "-i", video["stream"],
           "-t", str(clip.seconds), "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "48000",
           "-c:a", "pcm_s16le", "-map_metadata", "-1", str(path)]
    subprocess.run(cmd, check=True, timeout=max(120, clip.seconds), stderr=subprocess.DEVNULL)
    # YouTube rounds metadata length to a whole second. Allow a short final second.
    if path.stat().st_size < max(4800, (clip.seconds - 1) * 96000):
        raise ValueError("Missing audio")


def render(key, video, clip):
    directory = app.state.temp / key
    def update(**data):
        with LOCK:
            JOBS[key].update(data)
    def report(msg):
        update(message=msg)
        if msg.startswith("Cleanup unavailable"):
            update(warning=msg)
    try:
        directory.mkdir()
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            folder = Path(tmp)
            source = folder / "clip.wav"
            update(state="working", message="Extracting your selection")
            extract(video, clip, source)
            result, restored = audio.process(source, clip.mode, clip.format, folder, report, web=True)
            size = result.stat().st_size
            result.replace(directory / ("clip." + clip.format))
        update(state="ready", message="Clip ready", size=size, restored=restored,
               expires=time.monotonic()+TTL)
    except Exception as exc:
        logging.warning("Export failed (%s)", type(exc).__name__)
        update(state="failed", message="Export failed. Reload the video to refresh its stream or try turning Sidon off.",
               expires=time.monotonic()+60)


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/api/video")
def metadata(link: Link):
    key = video_id(link.url)
    if not LOOKUPS.acquire(blocking=False):
        raise HTTPException(429, "The server is busy. Try again shortly.")
    try:
        video = inspect_video(key)
    finally:
        LOOKUPS.release()
    token = secrets.token_hex(16)
    with LOCK:
        if len(VIDEOS) >= 256:
            raise HTTPException(429, "Too many lookups. Try again later.")
        VIDEOS[token] = dict(video, expires=time.monotonic()+1800)
    return dict(token=token, limit=LIMIT, **{k: video[k] for k in ("key","title","author","duration")})


@app.post("/api/clip", status_code=202)
def create(clip: Clip):
    with LOCK:
        video = VIDEOS.get(clip.token)
        if not video or video["expires"] < time.monotonic():
            raise HTTPException(410, "The link expired. Load the video again.")
        if clip.start + clip.seconds > video["duration"]:
            raise HTTPException(400, "Choose a clip that ends within the video.")
        if len(JOBS) >= 24 or sum(j["state"] in ("queued","working") for j in JOBS.values()) >= 4:
            raise HTTPException(429, "Export queue full. Please try again later.")
        key = secrets.token_hex(16)
        JOBS[key] = dict(state="queued", message="Waiting for the exporter", format=clip.format,
                         name=f'{video["key"]}-{clip.start}s-{clip.seconds}s.{clip.format}')
    POOL.submit(render, key, video, clip)
    return {"id": key}


@app.get("/api/jobs/{key}")
def status(key: str):
    with LOCK:
        if key not in JOBS:
            raise HTTPException(404, "Clip expired. Create it again.")
        return {k:v for k,v in JOBS[key].items() if k != "expires"}


@app.get("/api/jobs/{key}/file")
def download(key: str, inline: bool = False):
    item = status(key)
    if item["state"] != "ready":
        raise HTTPException(409, "This clip is not ready.")
    return FileResponse(app.state.temp / key / ("clip." + item["format"]),
                        filename=item["name"], content_disposition_type="inline" if inline else "attachment")


app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="ui")
