"""GET /api/health — local ops snapshot: scrape job, queue, candidates, workers, alerts."""

from __future__ import annotations

import time
from typing import Any

from db import candidate_stats, get_job, queue_stats


def _job_brief(job: dict | None) -> dict[str, Any]:
    if not isinstance(job, dict):
        return {"status": "none"}
    return {
        "status": job.get("status") or "",
        "phase": job.get("phase") or "",
        "message": (job.get("message") or "")[:600],
        "workers": job.get("workers"),
        "completed": job.get("completed"),
        "total": job.get("total"),
        "hits": job.get("hits"),
        "progress": job.get("progress"),
        "error": (job.get("error") or "")[:300],
        "updated_at": job.get("updated_at"),
    }


def build_health_snapshot() -> dict[str, Any]:
    import scrape

    t0 = time.time()
    job = get_job("scrape")
    q = queue_stats()
    c = candidate_stats()
    running = scrape.is_scrape_running()
    workers = scrape.get_live_workers()

    alerts: list[dict[str, str]] = []

    def alert(level: str, code: str, msg: str) -> None:
        alerts.append({"level": level, "code": code, "message": msg})

    if (job.get("status") or "") == "error":
        alert("red", "scrape_error", f"Scrape failed: {(job.get('message') or '')[:140]}")
    pending = int(q.get("n_pending") or 0)
    n_error = int(q.get("n_error") or 0)
    if pending > 0 and not running:
        alert("amber", "scrape_idle", f"{pending} video(s) waiting — scrape is not running")
    if running and not workers and (job.get("phase") or "") == "scraping":
        alert("amber", "no_workers", "Scrape running but no active workers")
    if n_error > 0:
        alert("amber", "queue_errors", f"{n_error} queue item(s) errored — Start scrape retries them")

    level_rank = {"red": 0, "amber": 1}
    alerts.sort(key=lambda a: (level_rank.get(a["level"], 9), a["code"]))

    return {
        "ok": True,
        "ts": time.time(),
        "probe_ms": int((time.time() - t0) * 1000),
        "alerts": alerts,
        "summary": {
            "scrape_status": "running" if running else (job.get("status") or "idle"),
            "scrape_progress": job.get("progress") or 0,
            "workers_active": len(workers),
            "queue_pending": pending,
            "queue_done": q.get("n_done") or 0,
            "queue_errors": n_error,
            "candidates": c.get("n_candidates") or 0,
            "candidates_pending": c.get("n_pending") or 0,
            "candidates_kept": c.get("n_accepted") or 0,
            "videos_scanned": c.get("videos_scanned") or 0,
        },
        "jobs": {"scrape": _job_brief(job)},
        "queue": q,
        "candidates": c,
        "workers": workers,
    }
