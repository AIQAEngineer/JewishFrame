"""Download queue videos: direct file, archive.org item, or anything yt-dlp handles."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

import requests

from config import USER_AGENT, VIDEOS_DIR, YT_COOKIES_BROWSER

VIDEO_EXTS = {".mp4", ".webm", ".mkv", ".avi", ".mov", ".ogv"}


def slugify(text: str, max_len: int = 80) -> str:
    """Filesystem-safe slug from a title or URL fragment."""
    cleaned = re.sub(r"[^\w\s-]", "", (text or "video").lower())
    cleaned = re.sub(r"[-\s]+", "_", cleaned).strip("_")
    return cleaned[:max_len] or "video"


def is_direct_video_url(url: str) -> bool:
    path = urlparse(url).path.lower()
    return any(path.endswith(ext) for ext in VIDEO_EXTS)


def download_http(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    r = requests.get(url, stream=True, timeout=120, headers={"User-Agent": USER_AGENT})
    r.raise_for_status()
    tmp = dest.with_suffix(dest.suffix + ".part")
    with tmp.open("wb") as f:
        for chunk in r.iter_content(1024 * 256):
            if chunk:
                f.write(chunk)
    tmp.replace(dest)
    return dest


def download_archive_org(identifier: str, dest_dir: Path) -> Path | None:
    """Download the largest video file from an Internet Archive item."""
    meta_url = f"https://archive.org/metadata/{identifier}"
    r = requests.get(meta_url, timeout=60, headers={"User-Agent": USER_AGENT})
    r.raise_for_status()
    files = (r.json() or {}).get("files") or []
    candidates = []
    for f in files:
        name = f.get("name", "")
        ext = Path(name).suffix.lower()
        if ext in VIDEO_EXTS and not name.endswith(".thumbs"):
            candidates.append((int(f.get("size") or 0), name))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    name = candidates[0][1]
    url = f"https://archive.org/download/{identifier}/{name}"
    return download_http(url, dest_dir / f"ia_{slugify(identifier)}_{Path(name).name}")


def _ytdlp_run(url: str, dest_dir: Path, out_name: str, *, use_cookies: bool) -> tuple[Path | None, str]:
    pattern = str(dest_dir / f"{out_name}.%(ext)s")
    cmd = [
        sys.executable,
        "-m",
        "yt_dlp",
        "-f",
        "bv*[height<=720]+ba/b[height<=720]/b",
        "--merge-output-format",
        "mp4",
        "-o",
        pattern,
        "--no-playlist",
        "--retries",
        "5",
        "--fragment-retries",
        "5",
        "--sleep-requests",
        "1",
        "--newline",
        "-4",
    ]
    if use_cookies and YT_COOKIES_BROWSER and YT_COOKIES_BROWSER not in ("none", "off", "0"):
        cmd.extend(["--cookies-from-browser", YT_COOKIES_BROWSER])
    cmd.append(url)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        return None, "yt-dlp_timeout"
    matches = [
        p
        for p in dest_dir.glob(f"{out_name}.*")
        if p.suffix.lower() in VIDEO_EXTS and p.stat().st_size > 0
    ]
    if proc.returncode == 0 and matches:
        return matches[0], ""
    err = (proc.stderr or proc.stdout or "")[-400:]
    last_err = err.strip() or f"exit_{proc.returncode}"
    if matches:
        return matches[0], ""
    return None, last_err


def download_ytdlp(url: str, dest_dir: Path, out_name: str) -> Path | None:
    """yt-dlp; retry with browser cookies when the first pass is bot-blocked."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    existing = [
        p
        for p in dest_dir.glob(f"{out_name}.*")
        if p.suffix.lower() in VIDEO_EXTS and p.stat().st_size > 0
    ]
    if existing:
        return existing[0]

    is_youtube = "youtube.com" in url.lower() or "youtu.be" in url.lower()
    path, last_err = _ytdlp_run(url, dest_dir, out_name, use_cookies=is_youtube)
    if path:
        return path
    if is_youtube:
        # Bot-check fallback: signed-in browser cookies often clear it.
        path, last_err = _ytdlp_run(url, dest_dir, out_name, use_cookies=True)
        if path:
            return path
    (dest_dir / f"{out_name}.ytdlp_error.txt").write_text(last_err[-2000:], encoding="utf-8")
    return None


def download_queue_item(row: dict) -> dict:
    """Download one queue row; returns {video_id, path, source_url, error}."""
    url = (row.get("url") or "").strip()
    title = row.get("title") or "video"
    vid = slugify(title)
    VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
    result: dict = {"video_id": vid, "url": url, "title": title, "path": None, "error": None}

    try:
        if is_direct_video_url(url):
            ext = Path(urlparse(url).path).suffix or ".mp4"
            path = download_http(url, VIDEOS_DIR / f"{vid}{ext}")
        elif "archive.org/details/" in url:
            identifier = url.rstrip("/").split("/")[-1].split("?")[0]
            path = download_archive_org(identifier, VIDEOS_DIR)
            if path is None:
                raise RuntimeError(f"No video files for IA item {identifier}")
        elif "archive.org/download/" in url:
            name = Path(urlparse(url).path).name or "ia_file.mp4"
            path = download_http(url, VIDEOS_DIR / f"{vid}_{name}")
        else:
            path = download_ytdlp(url, VIDEOS_DIR, vid)
            if path is None:
                side = VIDEOS_DIR / f"{vid}.ytdlp_error.txt"
                detail = ""
                if side.exists():
                    detail = ": " + side.read_text(encoding="utf-8", errors="ignore")[:400]
                raise RuntimeError(f"yt-dlp returned no file{detail}")
        result["path"] = str(path)
    except Exception as e:
        result["error"] = str(e)

    result["source_url"] = url
    return result


def delete_local_video(path: Path | None) -> None:
    """Wipe the downloaded video + sidecars after scanning (stills live elsewhere)."""
    if not path:
        return
    p = Path(path)
    if p.exists() and p.is_file():
        try:
            p.unlink()
        except OSError:
            pass
    for m in VIDEOS_DIR.glob(f"{p.stem}*"):
        if m.is_file() and m.suffix.lower() not in VIDEO_EXTS:
            try:
                m.unlink()
            except OSError:
                pass


def write_meta(video_id: str, payload: dict) -> None:
    VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
    (VIDEOS_DIR / f"{video_id}.meta.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
