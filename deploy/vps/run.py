"""VPS entrypoint: the Space app, bound to loopback so only Caddy can reach it."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hf-space"))
from app import Backend, launch  # noqa: E402

launch(Backend(), host="127.0.0.1")
