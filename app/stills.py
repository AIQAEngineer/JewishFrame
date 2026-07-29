"""Persist Review stills on disk under output/contact_sheets/."""

from __future__ import annotations

from pathlib import Path

from config import CONTACT_DIR


def candidate_still_path(cand_id: int) -> Path:
    return CONTACT_DIR / f"cand_{int(cand_id)}.jpg"


def local_still_url(cand_id: int) -> str | None:
    path = candidate_still_path(cand_id)
    if path.is_file() and path.stat().st_size > 200:
        return f"/media/sheet/{path.name}"
    return None


def _looks_like_image(raw: bytes) -> bool:
    if len(raw) < 200:
        return False
    if raw[:3] == b"\xff\xd8\xff":
        return True
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return True
    return False


def save_candidate_still(
    cand_id: int,
    *,
    raw: bytes | None = None,
    path: Path | str | None = None,
) -> Path | None:
    """Write a durable JPEG under contact_sheets/cand_{id}.jpg."""
    CONTACT_DIR.mkdir(parents=True, exist_ok=True)
    data = raw
    if data is None and path:
        p = Path(path)
        if p.is_file():
            data = p.read_bytes()
    if not data or not _looks_like_image(data):
        return None
    dest = candidate_still_path(cand_id)
    dest.write_bytes(data)
    return dest
