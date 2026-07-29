"""Paths, ports, and tunables for the slim local app."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
VIDEOS_DIR = DATA_DIR / "videos"
OUTPUT_DIR = ROOT / "output"
CONTACT_DIR = OUTPUT_DIR / "contact_sheets"
CROPS_DIR = OUTPUT_DIR / "hit_crops"
DB_PATH = OUTPUT_DIR / "shtetlframes.db"
WEB_DIR = ROOT / "web"

PORT = int(os.environ.get("PORT") or "8787")

DEFAULT_WORKERS = 2
MAX_WORKERS = 8
QUEUE_PAGE_SIZE = 100

USER_AGENT = "ShtetlFramesSlim/1.0 (research; respectful archival use)"

# YouTube anti-bot: pull cookies from a local signed-in browser
# (edge / chrome / firefox / brave / opera). Empty or "none" disables.
YT_COOKIES_BROWSER = (os.environ.get("YT_COOKIES_BROWSER") or "edge").strip().lower()

from vision.cues import DEFAULT_FPS, DEFAULT_SCORE_THRESHOLD  # noqa: E402

try:
    SCORE_THRESHOLD = float(os.environ.get("SCORE_THRESHOLD") or DEFAULT_SCORE_THRESHOLD)
except ValueError:
    SCORE_THRESHOLD = DEFAULT_SCORE_THRESHOLD


def load_env() -> None:
    """Load KEY=VALUE lines from .env next to run.py (real env wins)."""
    global PORT, YT_COOKIES_BROWSER, SCORE_THRESHOLD
    env_path = ROOT / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    try:
        PORT = int(os.environ.get("PORT") or "8787")
    except ValueError:
        PORT = 8787
    YT_COOKIES_BROWSER = (os.environ.get("YT_COOKIES_BROWSER") or "edge").strip().lower()
    try:
        SCORE_THRESHOLD = float(os.environ.get("SCORE_THRESHOLD") or DEFAULT_SCORE_THRESHOLD)
    except ValueError:
        SCORE_THRESHOLD = DEFAULT_SCORE_THRESHOLD
    SCORE_THRESHOLD = max(-0.5, min(0.35, SCORE_THRESHOLD))
