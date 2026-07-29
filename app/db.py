"""SQLite persistence: scrape queue, job state, and review candidates."""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator

from config import DB_PATH, OUTPUT_DIR

# Serialize writers — parallel scrape threads opening connections froze on Windows.
_DB_WRITE_LOCK = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS queue_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  url TEXT NOT NULL UNIQUE,
  title TEXT,
  status TEXT DEFAULT 'pending',
  error TEXT DEFAULT '',
  detail TEXT DEFAULT '',
  created_at REAL
);

CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  status TEXT DEFAULT 'idle',
  phase TEXT DEFAULT 'idle',
  message TEXT DEFAULT '',
  progress REAL DEFAULT 0,
  total INTEGER DEFAULT 0,
  completed INTEGER DEFAULT 0,
  hits INTEGER DEFAULT 0,
  workers INTEGER DEFAULT 2,
  error TEXT DEFAULT '',
  updated_at REAL
);

CREATE TABLE IF NOT EXISTS candidates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id TEXT NOT NULL,
  start_sec REAL NOT NULL,
  end_sec REAL NOT NULL,
  peak_score REAL,
  mean_score REAL,
  rank_score REAL,
  hit_count INTEGER,
  best_cue TEXT,
  source_url TEXT,
  decision TEXT DEFAULT '',
  notes TEXT DEFAULT '',
  created_at REAL
);

CREATE INDEX IF NOT EXISTS idx_cand_rank ON candidates(rank_score DESC);
CREATE INDEX IF NOT EXISTS idx_queue_status ON queue_items(status);
"""


def _connect() -> sqlite3.Connection:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


@contextmanager
def db(*, write: bool = False) -> Iterator[sqlite3.Connection]:
    """Open SQLite. Pass write=True for mutations so writers serialize."""
    acquired = False
    if write:
        _DB_WRITE_LOCK.acquire()
        acquired = True
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
        if acquired:
            _DB_WRITE_LOCK.release()


def init_db() -> None:
    with db(write=True) as conn:
        conn.executescript(SCHEMA)
        conn.execute(
            "INSERT OR IGNORE INTO jobs (id, status, phase, updated_at) VALUES ('scrape', 'idle', 'idle', ?)",
            (time.time(),),
        )


# —— jobs ————————————————————————————————————————————————————————————

def set_job(job_id: str, **kwargs: Any) -> dict:
    kwargs["updated_at"] = time.time()
    cols = ", ".join(f"{k}=?" for k in kwargs)
    with db(write=True) as conn:
        conn.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*kwargs.values(), job_id))
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return dict(row) if row else {}


def get_job(job_id: str) -> dict:
    with db() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return dict(row) if row else {"id": job_id, "status": "idle", "phase": "idle"}


def reset_stale_jobs() -> None:
    """Clear a 'running' scrape left over after a server kill. Call once at startup."""
    with db(write=True) as conn:
        row = conn.execute("SELECT status FROM jobs WHERE id='scrape'").fetchone()
        if row and row["status"] == "running":
            conn.execute(
                """UPDATE jobs SET status='idle', phase='idle',
                   message='Previous run interrupted — press Start again.',
                   error='', progress=0, updated_at=? WHERE id='scrape'""",
                (time.time(),),
            )
        conn.execute(
            "UPDATE queue_items SET status='pending', detail='' WHERE status IN "
            "('queued','scanning','downloading')"
        )


# —— queue ————————————————————————————————————————————————————————————

def insert_queue_items(items: list[dict]) -> dict:
    """Batch-insert queue rows; skip duplicates (UNIQUE url + INSERT OR IGNORE)."""
    now = time.time()
    rows = []
    seen: set[str] = set()
    skipped = 0
    for it in items:
        url = (it.get("url") or "").strip()
        if not url or url in seen:
            skipped += 1
            continue
        seen.add(url)
        rows.append((url, (it.get("title") or url)[:300], now))
    if not rows:
        return {"n_added": 0, "n_skipped": skipped}
    with db(write=True) as conn:
        before = conn.execute("SELECT COUNT(*) AS n FROM queue_items").fetchone()["n"]
        conn.executemany(
            "INSERT OR IGNORE INTO queue_items (url, title, status, created_at) "
            "VALUES (?, ?, 'pending', ?)",
            rows,
        )
        after = conn.execute("SELECT COUNT(*) AS n FROM queue_items").fetchone()["n"]
    added = after - before
    return {"n_added": added, "n_skipped": skipped + len(rows) - added}


def list_queue_page(*, offset: int = 0, limit: int = 100, status: str = "", q: str = "") -> dict:
    offset = max(0, int(offset))
    limit = max(1, min(int(limit), 500))
    clauses = ["1=1"]
    params: list = []
    if status:
        clauses.append("status=?")
        params.append(status)
    if q:
        clauses.append("(title LIKE ? OR url LIKE ? OR error LIKE ?)")
        like = f"%{q}%"
        params.extend([like, like, like])
    where = " AND ".join(clauses)
    with db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS n FROM queue_items WHERE {where}", params
        ).fetchone()["n"]
        rows = conn.execute(
            f"""SELECT id, url, title, status, error, detail, created_at
                FROM queue_items WHERE {where}
                ORDER BY
                  CASE status
                    WHEN 'downloading' THEN 0
                    WHEN 'scanning' THEN 1
                    WHEN 'error' THEN 2
                    WHEN 'queued' THEN 3
                    WHEN 'pending' THEN 4
                    WHEN 'done' THEN 5
                    ELSE 6
                  END,
                  id DESC
                LIMIT ? OFFSET ?""",
            [*params, limit, offset],
        ).fetchall()
    return {"items": [dict(r) for r in rows], "total": total, "offset": offset, "limit": limit}


def queue_stats() -> dict:
    with db() as conn:
        total = conn.execute("SELECT COUNT(*) AS n FROM queue_items").fetchone()["n"]
        pending = conn.execute(
            "SELECT COUNT(*) AS n FROM queue_items "
            "WHERE status IN ('pending','queued','scanning','downloading')"
        ).fetchone()["n"]
        done = conn.execute(
            "SELECT COUNT(*) AS n FROM queue_items WHERE status='done'"
        ).fetchone()["n"]
        active = conn.execute(
            "SELECT COUNT(*) AS n FROM queue_items "
            "WHERE status IN ('scanning','downloading')"
        ).fetchone()["n"]
        errn = conn.execute(
            "SELECT COUNT(*) AS n FROM queue_items WHERE status='error'"
        ).fetchone()["n"]
    return {
        "n_queue": total,
        "n_pending": pending,
        "n_done": done,
        "n_active": active,
        "n_error": errn,
    }


def clear_queue() -> None:
    with db(write=True) as conn:
        conn.execute("DELETE FROM queue_items")


def delete_queue_url(url: str) -> bool:
    with db(write=True) as conn:
        cur = conn.execute("DELETE FROM queue_items WHERE url=?", (url,))
        return cur.rowcount > 0


def take_pending(limit: int | None) -> list[dict]:
    """Claim downloadable rows (fresh pending first, then errors/stuck); mark 'queued'."""
    claim = "status IN ('pending','queued','scanning','downloading','error')"
    order = (
        "ORDER BY CASE status "
        "WHEN 'pending' THEN 0 "
        "WHEN 'queued' THEN 1 "
        "WHEN 'error' THEN 2 "
        "ELSE 3 END, id ASC"
    )
    with db(write=True) as conn:
        if limit is None:
            rows = conn.execute(f"SELECT * FROM queue_items WHERE {claim} {order}").fetchall()
        else:
            rows = conn.execute(
                f"SELECT * FROM queue_items WHERE {claim} {order} LIMIT ?", (limit,)
            ).fetchall()
        ids = [r["id"] for r in rows]
        if ids:
            conn.executemany(
                "UPDATE queue_items SET status='queued', error='', detail='' WHERE id=?",
                [(i,) for i in ids],
            )
    return [dict(r) for r in rows]


def set_queue_status(item_id: int, status: str, error: str = "", detail: str = "") -> None:
    last_err: Exception | None = None
    for attempt in range(1, 4):
        try:
            with db(write=True) as conn:
                conn.execute(
                    "UPDATE queue_items SET status=?, error=?, detail=? WHERE id=?",
                    (status, (error or "")[:1000], (detail or "")[:500], item_id),
                )
            return
        except Exception as e:
            last_err = e
            time.sleep(0.15 * attempt)
    raise RuntimeError(f"set_queue_status_failed:{last_err}")


# —— candidates / review ———————————————————————————————————————————————

def insert_candidates(rows: list[dict]) -> int:
    """Insert candidates; ``_local_still`` paths are copied to contact_sheets/cand_{id}.jpg."""
    from stills import save_candidate_still

    now = time.time()
    with db(write=True) as conn:
        for r in rows:
            cur = conn.execute(
                """INSERT INTO candidates
                   (video_id, start_sec, end_sec, peak_score, mean_score, rank_score,
                    hit_count, best_cue, source_url, decision, notes, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?)""",
                (
                    r.get("video_id"),
                    r.get("start_sec"),
                    r.get("end_sec"),
                    r.get("peak_score"),
                    r.get("mean_score"),
                    r.get("rank_score"),
                    r.get("hit_count"),
                    r.get("best_cue"),
                    r.get("source_url"),
                    (r.get("notes") or "")[:1000],
                    now,
                ),
            )
            cid = int(cur.lastrowid)
            still = r.get("_local_still")
            if still:
                try:
                    saved = save_candidate_still(cid, path=still)
                except Exception:
                    saved = None
                if saved is None:
                    conn.execute(
                        "UPDATE candidates SET notes=? WHERE id=?",
                        ((f"no_still_bytes {(r.get('notes') or '').strip()}".strip())[:1000], cid),
                    )
    return len(rows)


def list_candidates(limit: int = 2000) -> list[dict]:
    from stills import local_still_url

    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM candidates ORDER BY rank_score DESC LIMIT ?", (limit,)
        ).fetchall()
    out = []
    for i, r in enumerate(rows, 1):
        d = dict(r)
        d["rank"] = i
        d["key"] = str(d["id"])
        d["contact_url"] = local_still_url(d["id"])
        out.append(d)
    return out


def candidate_stats() -> dict:
    with db() as conn:
        n = conn.execute("SELECT COUNT(*) AS n FROM candidates").fetchone()["n"]
        pending = conn.execute(
            "SELECT COUNT(*) AS n FROM candidates WHERE decision IS NULL OR decision=''"
        ).fetchone()["n"]
        accepted = conn.execute(
            "SELECT COUNT(*) AS n FROM candidates WHERE decision='accept'"
        ).fetchone()["n"]
        videos = conn.execute(
            "SELECT COUNT(DISTINCT video_id) AS n FROM candidates"
        ).fetchone()["n"]
    return {
        "n_candidates": n,
        "n_pending": pending,
        "n_accepted": accepted,
        "videos_scanned": videos,
    }


def update_review(cand_id: int, decision: str, notes: str) -> None:
    with db(write=True) as conn:
        conn.execute(
            "UPDATE candidates SET decision=?, notes=? WHERE id=?",
            (decision, notes or "", cand_id),
        )
