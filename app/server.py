"""Local web server: add URLs → scrape → review, plus /api/health."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import health
import scrape
from config import CONTACT_DIR, CROPS_DIR, OUTPUT_DIR, VIDEOS_DIR, WEB_DIR, load_env
from db import (
    candidate_stats,
    clear_queue,
    delete_queue_url,
    get_job,
    init_db,
    insert_queue_items,
    list_candidates,
    list_queue_page,
    queue_stats,
    reset_stale_jobs,
    update_review,
)
from http_util import bytes_response, cors, file_response, json_response, parse_json_body


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        print(f"[web] {self.address_string()} {fmt % args}")

    def _json(self, code: int, payload: object) -> None:
        json_response(self, code, payload)

    def _file(self, path: Path, content_type: str | None = None) -> None:
        file_response(self, path, content_type)

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        cors(self)
        self.end_headers()

    # —— GET ————————————————————————————————————————————————————————

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        if path == "/api/health":
            try:
                self._json(200, health.build_health_snapshot())
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e)[:400], "alerts": [], "workers": []})
            return

        if path == "/api/jobs":
            init_db()
            self._json(200, {"scrape": get_job("scrape"), "running": scrape.is_scrape_running()})
            return

        if path == "/api/queue":
            init_db()
            qs = parse_qs(parsed.query)
            offset = int((qs.get("offset") or ["0"])[0] or 0)
            limit = int((qs.get("limit") or ["100"])[0] or 100)
            status = (qs.get("status") or [""])[0].strip()
            q = (qs.get("q") or [""])[0].strip()
            page = list_queue_page(offset=offset, limit=limit, status=status, q=q)
            self._json(200, {**queue_stats(), **page})
            return

        if path == "/api/candidates":
            init_db()
            qs = parse_qs(parsed.query)
            rows = list_candidates(limit=5000)
            status = (qs.get("status") or [""])[0].lower().strip()
            if status == "pending":
                rows = [r for r in rows if not (r.get("decision") or "").strip()]
            elif status in ("accept", "reject"):
                rows = [r for r in rows if r.get("decision") == status]
            q = (qs.get("q") or [""])[0].lower().strip()
            if q:
                rows = [
                    r
                    for r in rows
                    if q in (r.get("video_id") or "").lower()
                    or q in (r.get("best_cue") or "").lower()
                ]
            limit = int((qs.get("limit") or ["2000"])[0])
            self._json(200, {"candidates": rows[:limit], "total": len(rows)})
            return

        if path == "/api/stats":
            init_db()
            self._json(200, {"ok": True, **candidate_stats()})
            return

        if path.startswith("/media/sheet/"):
            name = Path(path.split("/media/sheet/", 1)[1]).name
            sheet = CONTACT_DIR / name
            import mimetypes

            guessed = mimetypes.guess_type(name)[0] or "image/jpeg"
            self._file(sheet, guessed)
            return

        if path in ("/", "/index.html"):
            self._file(WEB_DIR / "index.html", "text/html; charset=utf-8")
            return
        if path in ("/review", "/review.html"):
            self._file(WEB_DIR / "review.html", "text/html; charset=utf-8")
            return
        if path in ("/health", "/health.html"):
            self._file(WEB_DIR / "health.html", "text/html; charset=utf-8")
            return
        if path.startswith("/assets/"):
            name = Path(path.split("/assets/", 1)[1]).name
            self._file(WEB_DIR / "assets" / name)
            return

        self._json(404, {"error": "not found"})

    # —— POST ————————————————————————————————————————————————————————

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        body = parse_json_body(self)
        if body is None:
            return
        body = body if isinstance(body, dict) else {}

        if path == "/api/queue/add":
            url = (body.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                self._json(400, {"ok": False, "error": "url_required_http"})
                return
            init_db()
            result = insert_queue_items(
                [{"url": url, "title": (body.get("title") or url)[:300]}]
            )
            self._json(200, {"ok": True, **result, **queue_stats()})
            return

        if path == "/api/queue/delete":
            init_db()
            ok = delete_queue_url(body.get("url", ""))
            self._json(200 if ok else 400, {"ok": ok, "error": None if ok else "not_found"})
            return

        if path == "/api/queue/clear":
            init_db()
            clear_queue()
            self._json(200, {"ok": True, **queue_stats()})
            return

        if path == "/api/scrape":
            result = scrape.start_scrape(
                max_videos=body.get("max_videos", "all"),
                workers=body.get("workers", 2),
            )
            self._json(200 if result.get("ok") else 409, result)
            return

        if path == "/api/review":
            key = body.get("key")
            decision = body.get("decision", "")
            notes = body.get("notes", "")
            if not key:
                self._json(400, {"error": "key required"})
                return
            if decision not in ("", "accept", "reject", "clear"):
                self._json(400, {"error": "invalid decision"})
                return
            try:
                cand_id = int(key)
            except (TypeError, ValueError):
                self._json(400, {"error": "key must be candidate id"})
                return
            init_db()
            decision_final = "" if decision in ("", "clear") else decision
            update_review(cand_id, decision_final, notes or "")
            self._json(200, {"ok": True, "key": key, "decision": decision_final})
            return

        self._json(404, {"error": "not found"})


def main() -> None:
    load_env()
    init_db()
    reset_stale_jobs()
    for d in (WEB_DIR, WEB_DIR / "assets", CONTACT_DIR, CROPS_DIR, VIDEOS_DIR, OUTPUT_DIR):
        d.mkdir(parents=True, exist_ok=True)

    import config as app_config

    host = "127.0.0.1"
    port = app_config.PORT
    url = f"http://{host}:{port}"
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"ShtetlFrames Slim -> {url}")
    print(f"  Scrape -> {url}/  ·  Review -> {url}/review  ·  Health -> {url}/health")
    try:
        import threading
        import webbrowser

        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    except Exception:
        pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopped.")
        server.server_close()


if __name__ == "__main__":
    main()
