"""Vercel refuses any request or reply over 4.5 MB."""
import io
from pathlib import Path

import numpy as np
from PIL import Image

from app import store

LIMIT = 4.5e6


def _detailed_png():
    """Heavier than any real render: a smooth room with grain on every pixel."""
    y, x = np.mgrid[0:1024, 0:1536]
    base = np.stack([x / 8, y / 6, (x + y) / 14], -1)
    grain = np.random.default_rng(1).normal(0, 14, base.shape)
    out = io.BytesIO()
    Image.fromarray(np.clip(base + grain, 0, 255).astype("uint8")).save(out, format="PNG")
    return out.getvalue()


def test_a_finished_design_fits_in_one_reply():
    raw = _detailed_png()
    assert len(raw) * 4 / 3 > LIMIT * .9          # as it comes, it is about too big
    sent = store.for_page(raw)
    assert sent[:3] == b"\xff\xd8\xff" and len(sent) * 4 / 3 < LIMIT * .6
    assert Image.open(io.BytesIO(sent)).size == (1536, 1024)
    assert store.for_page(sent) is sent            # never squeezed twice
    assert store.for_page(b"not a picture") == b"not a picture"


def test_every_reply_with_a_design_goes_through_it():
    app = Path(__file__).resolve().parent.parent / "app"
    for name in ("main.py", "pipeline.py"):
        assert "b64encode(result)" not in (app / name).read_text(), name


def test_four_photos_fit_in_one_request():
    page = (Path(__file__).resolve().parent.parent / "static" / "showcase.html").read_text()
    assert "file.size < 9e5" in page and "var PHOTO_EDGE = 1536;" in page
