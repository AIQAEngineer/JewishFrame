"""ShtetlFrames Slim — local scrape → review → health.

Run:  python run.py   (then open http://127.0.0.1:8787)
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "app"))

from server import main  # noqa: E402

if __name__ == "__main__":
    main()
