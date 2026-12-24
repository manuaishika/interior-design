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


def test_the_site_starts_when_it_cannot_make_a_folder():
    """Vercel's disk is read-only. Making a folder at start-up crashed the
    whole site there, so nothing showed at all."""
    import os
    import subprocess
    import sys
    code = """
import pathlib
real = pathlib.Path.mkdir
def refuse(self, *a, **k):
    if 'catalog-images' in str(self): raise PermissionError(13, 'read-only')
    return real(self, *a, **k)
pathlib.Path.mkdir = refuse
from app.main import app
from fastapi.testclient import TestClient
c = TestClient(app)
assert c.get('/').status_code == 200
assert c.get('/api/health').status_code == 200
from app import store
assert store._url('') == 'sqlite+aiosqlite:////tmp/second-draft.db'
"""
    root = Path(__file__).resolve().parent.parent
    done = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True,
                          env={**os.environ, "VERCEL": "1", "DATABASE_URL": ""}, timeout=60)
    assert done.returncode == 0, done.stderr[-800:]


def test_vercel_runs_the_app_directly():
    """A rewrite to /api/index made every page on Vercel answer Not Found."""
    import json
    conf = json.loads((Path(__file__).resolve().parent.parent / "vercel.json").read_text())
    assert conf["framework"] == "fastapi" and "rewrites" not in conf
    assert list(conf["functions"]) == ["app/main.py"]
