"""Background scrape: claim queue rows → download → scan → save local stills + candidates."""

from __future__ import annotations

import shutil
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from pathlib import Path

import config as app_config
from config import (
    CROPS_DIR,
    DEFAULT_FPS,
    DEFAULT_WORKERS,
    MAX_WORKERS,
    VIDEOS_DIR,
    load_env,
)
from db import get_job, init_db, insert_candidates, set_job, set_queue_status, take_pending
from download import delete_local_video, download_queue_item

# Live scrape workers: queue_id -> {title, phase, detail, started}
_lock = threading.Lock()
_active = {"scrape": False}
_scrape_live: dict[int, dict] = {}
_scrape_counts = {"done": 0, "hits": 0, "errors": 0, "total": 0}
_counts_lock = threading.Lock()

# Per-thread models so workers can scan in parallel safely.
_tls = threading.local()

_SKIP_MARKERS = (
    "private video",
    "video unavailable",
    "members-only",
    "members only",
    "sign in to confirm",
    "this video has been removed",
    "account associated with this video has been terminated",
)


def _is_permanent_skip(err: str) -> bool:
    low = (err or "").lower()
    return any(m in low for m in _SKIP_MARKERS)


def _short_title(title: str, n: int = 52) -> str:
    t = (title or "video").strip().replace("\n", " ")
    return t if len(t) <= n else t[: n - 1] + "…"


def _safe_queue_status(item_id: int, status: str, error: str = "", detail: str = "") -> None:
    try:
        set_queue_status(item_id, status, error=error, detail=detail)
    except Exception as e:
        try:
            set_job("scrape", error=f"queue_status_failed #{item_id}: {e}"[:400])
        except Exception:
            pass


def _set_worker_phase(row: dict, phase: str, detail: str = "") -> None:
    """Memory-only phase update from worker threads (no SQLite)."""
    qid = int(row["id"])
    with _lock:
        _scrape_live[qid] = {
            "title": row.get("title") or row.get("url") or "video",
            "phase": phase,
            "detail": detail,
            "started": time.time(),
        }


def _touch_worker(qid: int, *, phase: str | None = None, detail: str | None = None) -> None:
    with _lock:
        info = _scrape_live.get(qid)
        if not info:
            return
        if phase is not None:
            info["phase"] = phase
        if detail is not None:
            info["detail"] = detail


def _clear_worker(qid: int) -> None:
    with _lock:
        _scrape_live.pop(int(qid), None)


def get_live_workers() -> list[dict]:
    now = time.time()
    with _lock:
        return [
            {
                "id": qid,
                "title": info.get("title") or "",
                "phase": info.get("phase") or "",
                "detail": info.get("detail") or "",
                "elapsed_sec": int(now - float(info.get("started") or now)),
            }
            for qid, info in sorted(_scrape_live.items())
        ]


def _publish_scrape_status() -> None:
    with _counts_lock:
        done = _scrape_counts["done"]
        hits = _scrape_counts["hits"]
        errors = _scrape_counts["errors"]
        total = max(_scrape_counts["total"], 1)
    live = get_live_workers()

    lines = [f"{done}/{total} done · {hits} hits · {errors} err · {len(live)} active"]
    for w in live[:8]:
        bit = f"#{w['id']} {w['phase']}: {_short_title(w['title'])}"
        if w["detail"]:
            bit += f" ({w['detail']})"
        lines.append(bit)

    pct = 5 + int(90 * done / total)
    try:
        set_job(
            "scrape",
            completed=done,
            hits=hits,
            progress=min(99, pct),
            message="\n".join(lines)[:1200],
            phase="scraping",
        )
    except Exception:
        pass


def _models():
    """Each worker thread gets its own YOLO + CLIP scorer (safe parallel scans)."""
    if not getattr(_tls, "ready", False):
        from ultralytics import YOLO

        from vision.cues import YOLO_WEIGHTS
        from vision.scoring import CueScorer

        _tls.yolo = YOLO(YOLO_WEIGHTS)
        _tls.scorer = CueScorer()
        _tls.ready = True
    return _tls.yolo, _tls.scorer


def _warm_worker_models(n: int) -> None:
    """Preload one model set per scrape worker so first videos aren't delayed."""
    n = max(1, int(n))

    def _load(_: int) -> None:
        _models()

    with ThreadPoolExecutor(max_workers=n) as ex:
        list(ex.map(_load, range(n)))


def is_scrape_running() -> bool:
    with _lock:
        return bool(_active["scrape"])


def start_scrape(max_videos: str | int = "all", workers: int = DEFAULT_WORKERS) -> dict:
    init_db()
    load_env()
    with _lock:
        if _active["scrape"]:
            return {"ok": False, "error": "busy", "job": get_job("scrape")}
        _active["scrape"] = True

    workers = max(1, min(int(workers or DEFAULT_WORKERS), MAX_WORKERS))

    if isinstance(max_videos, str) and max_videos.lower() == "all":
        limit = None
        max_label = "all"
    else:
        try:
            limit = max(1, int(max_videos))
            max_label = str(limit)
        except (TypeError, ValueError):
            limit = None
            max_label = "all"

    items = take_pending(limit)
    if not items:
        with _lock:
            _active["scrape"] = False
        set_job(
            "scrape",
            status="error",
            phase="error",
            message="No pending or failed videos to retry. Add a URL first.",
            progress=100,
        )
        return {"ok": False, "error": "queue_empty", "job": get_job("scrape")}

    n_retry = sum(1 for r in items if (r.get("status") or "") == "error")
    start_msg = f"Starting scrape of {len(items)} video(s) · workers={workers}"
    if n_retry:
        start_msg += f" · retrying {n_retry} earlier error(s)"

    set_job(
        "scrape",
        status="running",
        phase="scraping",
        message=start_msg,
        progress=2,
        total=len(items),
        completed=0,
        hits=0,
        error="",
        workers=workers,
    )
    t = threading.Thread(target=_scrape_job, args=(items, workers), daemon=True)
    t.start()
    return {"ok": True, "job": get_job("scrape")}


def _scrape_job(items: list[dict], workers: int) -> None:
    with _lock:
        _scrape_live.clear()
    with _counts_lock:
        _scrape_counts.update({"done": 0, "hits": 0, "errors": 0, "total": len(items)})

    ticker_stop = threading.Event()

    def _ticker() -> None:
        while not ticker_stop.wait(1.25):
            try:
                _publish_scrape_status()
            except Exception:
                pass

    try:
        set_job("scrape", message=f"Loading {workers} worker model set(s)…", progress=5)
        _warm_worker_models(workers)
        CROPS_DIR.mkdir(parents=True, exist_ok=True)
        VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
        _publish_scrape_status()
        threading.Thread(target=_ticker, name="scrape-status-ticker", daemon=True).start()

        # Sliding window — keep only `workers` futures in flight at once.
        with ThreadPoolExecutor(max_workers=workers) as ex:
            item_iter = iter(items)
            inflight: dict = {}
            more_items = {"v": True}

            def _submit_more() -> None:
                while len(inflight) < workers:
                    try:
                        row = next(item_iter)
                    except StopIteration:
                        more_items["v"] = False
                        return
                    qid = int(row["id"])
                    _set_worker_phase(row, "scanning", "starting…")
                    _safe_queue_status(qid, "scanning", detail="starting…")
                    fut = ex.submit(_process_one, row)
                    inflight[fut] = row

            _submit_more()
            while inflight or more_items["v"]:
                if not inflight:
                    break
                try:
                    fut = next(as_completed(inflight, timeout=1.0))
                except TimeoutError:
                    _submit_more()
                    continue
                row = inflight.pop(fut)
                qid = row["id"]
                title = _short_title(row.get("title") or "")
                _clear_worker(qid)
                try:
                    n = fut.result()
                    with _counts_lock:
                        _scrape_counts["hits"] += n
                        _scrape_counts["done"] += 1
                    _safe_queue_status(qid, "done", error="", detail=f"{n} hit segment(s)")
                except Exception as e:
                    err_txt = str(e)[:800]
                    skip = _is_permanent_skip(err_txt)
                    with _counts_lock:
                        _scrape_counts["done"] += 1
                        if not skip:
                            _scrape_counts["errors"] += 1
                    if skip:
                        _safe_queue_status(
                            qid, "done", error="", detail=f"skipped: {err_txt[:160]}"
                        )
                    else:
                        _safe_queue_status(qid, "error", error=err_txt, detail="")
                        try:
                            set_job("scrape", error=err_txt)
                        except Exception:
                            pass
                _publish_scrape_status()
                _submit_more()

        with _counts_lock:
            done = _scrape_counts["done"]
            hits_total = _scrape_counts["hits"]
            errors = _scrape_counts["errors"]
        done_msg = (
            f"Done — {done}/{len(items)} videos · {hits_total} hit segments · {errors} errors."
        )
        set_job(
            "scrape",
            status="done",
            phase="done",
            progress=100,
            completed=done,
            hits=hits_total,
            message=done_msg,
        )
    except Exception as e:
        set_job(
            "scrape",
            status="error",
            phase="error",
            message=str(e)[:400],
            error=traceback.format_exc()[-1200:],
            progress=100,
        )
    finally:
        ticker_stop.set()
        with _lock:
            _scrape_live.clear()
            _active["scrape"] = False


def _process_one(row: dict) -> int:
    """Download → scan → save stills → insert candidates → wipe local video/crops."""
    qid = row["id"]
    title = row.get("title") or "video"
    _set_worker_phase(row, "downloading", "yt-dlp starting")
    info = download_queue_item(row)
    if not info.get("path") or info.get("error"):
        err = info.get("error") or "download_failed"
        raise RuntimeError(err)

    path = Path(info["path"])
    video_id = info.get("video_id") or path.stem
    source_url = info.get("source_url") or row.get("url") or ""
    size_mb = path.stat().st_size / (1024 * 1024) if path.exists() else 0
    _set_worker_phase(row, "scanning", f"downloaded {size_mb:.1f} MB · starting scan")
    crop_dir = CROPS_DIR / video_id
    try:
        from vision.scan import scan_video

        yolo, scorer = _models()

        def on_scan_progress(t_sec: float, duration: float, n_hits: int) -> None:
            if duration > 0:
                pct = min(100, int(100 * t_sec / duration))
                detail = f"{t_sec:.0f}s / {duration:.0f}s ({pct}%) · {n_hits} frame hits"
            else:
                detail = f"{t_sec:.0f}s · {n_hits} frame hits"
            _touch_worker(qid, phase="scanning", detail=detail)

        hits = scan_video(
            path,
            video_id=video_id,
            scorer=scorer,
            yolo=yolo,
            sample_fps=DEFAULT_FPS,
            score_threshold=app_config.SCORE_THRESHOLD,
            save_crops_dir=crop_dir,
            on_progress=on_scan_progress,
        )
        from vision.segments import aggregate_segments, write_sheet_from_crops

        segs = aggregate_segments(hits)

        _set_worker_phase(row, "saving", f"{len(segs)} segments · saving stills")
        cand_rows = []
        for i, s in enumerate(segs, 1):
            d = asdict(s)
            seg_hits = [
                h
                for h in hits
                if h.time_sec >= s.start_sec - 0.5
                and h.time_sec <= s.end_sec + 0.5
                and h.crop_path
            ]
            if not seg_hits:
                seg_hits = [max(hits, key=lambda h: h.score)] if hits else []
            local_still = None
            tmp_path: Path | None = None
            if seg_hits:
                with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
                    tmp_path = Path(tmp.name)
                wrote = write_sheet_from_crops(seg_hits, tmp_path)
                if wrote:
                    local_still = wrote
                else:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
            row_out = {
                "video_id": video_id,
                "start_sec": d["start_sec"],
                "end_sec": d["end_sec"],
                "peak_score": d["peak_score"],
                "mean_score": d["mean_score"],
                "rank_score": d["rank_score"],
                "hit_count": d["hit_count"],
                "best_cue": d["best_cue"],
                "source_url": source_url,
                "notes": "",
            }
            if local_still:
                row_out["_local_still"] = str(local_still)
            cand_rows.append(row_out)
            if i == 1 or i % 3 == 0 or i == len(segs):
                _touch_worker(qid, detail=f"stills {i}/{len(segs)}")

        if cand_rows:
            insert_candidates(cand_rows)
            for r in cand_rows:
                p = r.get("_local_still")
                if p:
                    try:
                        Path(p).unlink(missing_ok=True)
                    except OSError:
                        pass
        return len(cand_rows)
    finally:
        shutil.rmtree(crop_dir, ignore_errors=True)
        delete_local_video(path)
        for p in VIDEOS_DIR.glob(f"{video_id}*"):
            if p.is_file():
                try:
                    p.unlink()
                except OSError:
                    pass
