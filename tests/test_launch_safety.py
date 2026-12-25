"""The site boots without its database, and the legal pages exist."""
import asyncio

from fastapi.testclient import TestClient

from app import main, store


def test_boots_when_database_is_down(monkeypatch):
    async def down():
        raise OSError("connection refused")
    monkeypatch.setattr(store, "create_tables", down)
    with TestClient(main.app) as client:
        assert client.get("/").status_code == 200
        assert client.get("/api/health").status_code == 200


def test_database_errors_become_503(monkeypatch):
    from sqlalchemy.exc import OperationalError

    async def boom(*a, **k):
        raise OperationalError("select", {}, Exception("down"))
    monkeypatch.setattr(store, "create_tables", boom)
    assert main._database_down is not None
    res = asyncio.run(main._database_down(
        type("R", (), {"url": type("U", (), {"path": "/x"})()})(),
        OperationalError("select", {}, Exception("down"))))
    assert res.status_code == 503


def test_privacy_and_terms_are_served():
    with TestClient(main.app) as client:
        for path, word in (("/privacy", "Privacy"), ("/terms", "Terms of use")):
            res = client.get(path)
            assert res.status_code == 200 and word in res.text


def test_footer_links_to_them_on_both_pages():
    for page in ("static/showcase.html", "docs/index.html"):
        text = open(page).read()
        assert 'href="/privacy"' in text and 'href="/terms"' in text


def test_designs_page_is_in_the_nav_and_has_its_pictures():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for page, base in (("static/showcase.html", "static"), ("docs/index.html", "docs")):
        text = (root / page).read_text()
        assert 'id="v-designs"' in text
        assert text.count('data-go="designs"') >= 2          # nav + footer
        assert "'designs'" in text                              # routed
        for name in ("design-1-before.jpg", "design-1-after.jpg"):
            assert f"static/designs/{name}" in text
            assert (root / base / "static" / "designs" / name).exists() or \
                   (root / "static" / "designs" / name).exists()


def test_how_it_works_has_the_draggable_walkthrough_and_home_has_the_video():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for page in ("static/showcase.html", "docs/index.html"):
        text = (root / page).read_text()
        how = text[text.index('id="v-how"'):text.index('id="v-pricing"')]
        assert 'id="reelPhoto"' in how and "sliderDrag(photo)" in text
        home = text[text.index('id="v-home"'):text.index('id="v-studio"')]
        assert "static/videos/one-room-five-looks.mp4" in home
        designs = text[text.index('id="v-designs"'):text.index('id="v-how"')]
        assert 'id="reel"' not in designs and 'id="catPic"' in designs
    for name in ("one-room-five-looks.mp4", "one-room-five-looks.jpg"):
        assert (root / "static" / "videos" / name).exists()
        assert (root / "docs" / "static" / "videos" / name).exists()


def _request():
    from starlette.requests import Request
    return Request({"type": "http", "headers": [], "client": ("1.2.3.4", 1), "method": "POST", "path": "/api/generate"})


def test_a_dead_database_does_not_stop_a_design(monkeypatch):
    """The meter and the plan lookup are soft: if the database is gone (a
    suspended free instance, a bad URL) the design is still drawn."""
    from app import config, main, store

    def broken():
        raise OSError("connection refused")

    monkeypatch.setattr(store, "is_configured", lambda: True)
    monkeypatch.setattr(store, "session", broken)
    key = asyncio.run(main._usage_gate(_request(), config.Settings(), "free"))
    assert key.startswith("ip:")
    asyncio.run(main._credit(key, 2))                       # swallowed, not raised


def test_an_unexpected_crash_comes_back_as_json():
    import json
    from app import main
    res = asyncio.run(main._anything_else(_request(), ZeroDivisionError("x")))
    assert res.status_code == 500
    assert "went wrong" in json.loads(res.body)["detail"]


def test_the_page_can_read_a_reply_that_is_not_json():
    from pathlib import Path
    text = (Path(__file__).resolve().parent.parent / "static" / "showcase.html").read_text()
    assert "async function readJson(r)" in text
    assert "await r.json();\n      if (!r.ok) throw new Error(d.detail || 'Could not draw')" not in text


def test_neon_style_database_urls_work_with_asyncpg():
    from app.store import _url
    got = _url("postgresql://u:p@ep-x.neon.tech/db?sslmode=require&channel_binding=require")
    assert got == "postgresql+asyncpg://u:p@ep-x.neon.tech/db?ssl=require"
    assert _url("postgres://u:p@h/db") == "postgresql+asyncpg://u:p@h/db"


def test_only_an_openai_key_is_enough_to_draw():
    from app.config import Settings, resolve_backend
    assert resolve_backend(Settings(_env_file=None, backend="", openai_api_key="k", replicate_api_token="",
                                    google_api_key="")) == "openai"


def test_the_site_opens_in_dark_mode_and_remembers_a_switch():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for page in ("static/showcase.html", "docs/index.html", "static/privacy.html", "static/terms.html"):
        head = (root / page).read_text().split("<style>")[0].replace(" ", "")
        assert "setAttribute('data-theme','dark')" in head, page
        assert "getItem('sd-mode')==='light'" in head, page
    assert "setItem('sd-mode'" in (root / "static" / "showcase.html").read_text()


def test_the_first_page_says_what_a_chat_app_leaves_to_you():
    from pathlib import Path
    text = (Path(__file__).resolve().parent.parent / 'static' / 'showcase.html').read_text()
    home = text[text.index('id="v-home"'):text.index('id="v-studio"')]
    for part in ('AI chat tools', 'Room design apps', 'The brief', 'Your room', 'The cost', 'Getting it built', 'Contact us'):
        assert part in home, part


def test_the_villa_project_is_gone():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for page in ("static/showcase.html", "docs/index.html"):
        text = (root / page).read_text()
        assert "villa" not in text.lower() and "Redesign in progress" not in text
    assert not (root / "static" / "projects").exists()
    assert not (root / "docs" / "static" / "projects").exists()


def test_the_catalogue_prices_every_design_and_says_it_is_an_example():
    """Five lines for every look (so choosing one never moves the page), each
    a real range, every picture on disk, and never passed off as a quotation."""
    import json
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    text = (root / "static" / "showcase.html").read_text()
    start = text.index("  var CAT = ") + len("  var CAT = ")
    rooms, _ = json.JSONDecoder().raw_decode(text[start:])
    assert [r["name"] for r in rooms] == ["Living room", "Living and dining", "Family lounge"]
    for room in rooms:
        assert (root / room["before"]).exists() and "before" in room["before"]
        for name, picture, costs in room["looks"]:
            assert (root / picture).exists() and (root / "docs" / picture).exists(), picture
            assert "before" not in picture
            assert len(costs) == 5, name
            assert all(0 < low < high for _, _, low, high in costs), name
    designs = text[text.index('id="v-designs"'):text.index('id="v-how"')]
    assert "Example figures" in designs and "not a quotation" in designs
    assert "Contact us" in designs


def test_the_first_page_video_is_sized_to_the_page():
    """Its three rules once went out with an unrelated block, and the video
    pushed the first page wider than a phone."""
    from pathlib import Path
    text = (Path(__file__).resolve().parent.parent / "static" / "showcase.html").read_text()
    assert ".vid video { width: 100%;" in text


def test_how_it_works_is_a_stack_of_cards_that_talk():
    from pathlib import Path
    text = (Path(__file__).resolve().parent.parent / "static" / "showcase.html").read_text()
    how = text[text.index('id="v-how"'):text.index('id="v-pricing"')]
    assert how.count('class="pcd"') == 6
    assert how.count('class="you') >= 6 and how.count('class="us') >= 6
    # the sums in the conversation are the catalogue's own
    assert "36,500 to 66,000" in how and "31,500 to 57,000" in how


def test_the_four_dropped_looks_are_gone_from_the_site():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for page in ("static/showcase.html", "docs/index.html"):
        text = (root / page).read_text().lower()
        for look in ("japandi", "scandinavian", "mid-century", "bohemian"):
            assert look not in text, (page, look)


def test_sign_in_is_an_ordinary_box():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for page in ("static/showcase.html", "docs/index.html"):
        text = (root / page).read_text()
        assert "This page is a preview" not in text and "link is a preview" not in text, page
        assert "Continue with Google" in text, page
