"""Vercel entry point.

Vercel looks for `app` in this file. Everything real lives in `app/`. The
engine is picked from whichever key is set (OPENAI_API_KEY on its own is
enough), the same way it is everywhere else.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# A Vercel function can only write under /tmp. Without a real database
# (DATABASE_URL, e.g. Neon from the Vercel Marketplace) accounts and saved
# designs live in a file there, and vanish whenever the function restarts.
if os.environ.get("VERCEL") and not os.environ.get("DATABASE_URL"):
    os.environ["DATABASE_URL"] = "sqlite:////tmp/second-draft.db"

from app.main import app  # noqa: E402

__all__ = ["app"]
