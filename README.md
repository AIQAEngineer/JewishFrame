# ShtetlFrames Slim

A slim, fully local pipeline for finding traditional Orthodox (Hasidic + Litvish) dress
in archival film (~1900–1950). Three pages, one job:

1. **Scrape** (`/`) — add video URLs, run parallel download + scan workers.
2. **Review** (`/review`) — keep/pass each detected moment with local stills.
3. **Health** (`/health`) — live scrape / queue / review snapshot.

Everything is local: SQLite for state, stills under `output/contact_sheets/`,
downloaded videos deleted right after scanning. No cloud GPU, no external uploads.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
python run.py                   # http://127.0.0.1:8787
```

First run downloads the CLIP encoder (~1.7 GB, `ViT-L-14 / laion2b_s32b_b82k`)
and the YOLO weights (`yolov8s.pt`) automatically — model load takes a minute.

## Usage

- Paste a video URL (YouTube, direct `.mp4`/`.webm`, or an Archive.org item page)
  into **Add a video URL**, then **Start scrape**.
- Workers sample ~1.5 fps, crop detected people, and score crops with zero-shot
  CLIP against Orthodox-dress prompts (minus secular/uniform negatives).
- Hits become Review candidates with a collage still; open **Review** to keep or pass.
- **Health** shows the scrape job, queue counts, and per-worker progress.

## Options (environment / `.env`)

| Key | Default | Notes |
| --- | --- | --- |
| `PORT` | `8787` | Web server port. |
| `YT_COOKIES_BROWSER` | `edge` | Browser to pull YouTube cookies from (`chrome`, `firefox`, …; `none` disables). Needed when YouTube bot-blocks downloads. |
| `SCORE_THRESHOLD` | `0.10` | CLIP hit gate; clamped to `[-0.5, 0.35]`. Raise for fewer, cleaner hits. |

## Layout

```
run.py               entry point
app/
  config.py          paths, port, env loading
  db.py              SQLite: queue_items, jobs, candidates
  download.py        yt-dlp / direct http / archive.org downloads
  scrape.py          background scrape job (download → scan → stills → candidates)
  health.py          /api/health snapshot builder
  server.py          HTTP routes
  stills.py          contact-sheet persistence
  vision/
    cues.py          CLIP prompts + score gates
    scoring.py       CueScorer (OpenCLIP)
    scan.py          sequential decode + YOLO crops + scoring
    segments.py      hit aggregation + still collage
web/                 index / review / health pages
data/videos/         temp downloads (deleted after scan)
output/              SQLite DB + contact_sheets/
```
