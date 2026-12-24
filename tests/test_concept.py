"""The design concept and the materials board: what a picture is drawn from is
specific, and is what the page shows underneath it."""
import asyncio
from pathlib import Path

import pytest

from app import checking, concept, planning
from app.config import Settings
from app.generation import (MATERIALS, STYLES, build_prompt, focus_clause,
                            tidy_materials)

ROOT = Path(__file__).resolve().parent.parent
RAW = {"title": "Quiet Travertine", "summary": "Warm stone against the dark floor.",
       "palette": [{"name": "Travertine", "hex": "#e0d8ca"}, {"name": "Bad", "hex": "teal"}],
       "elements": [{"name": "Feature wall", "detail": "Travertine cladding with a niche."},
                    {"name": "", "detail": "dropped"}],
       "kept": ["the dark herringbone floor"], "check": "Measure the wall."}


def test_clean_keeps_only_what_can_be_used():
    c = concept.clean(RAW)
    assert c["palette"] == [{"name": "Travertine", "hex": "#E0D8CA"}]
    assert [e["name"] for e in c["elements"]] == ["Feature wall"]
    assert concept.clean({"title": "x", "elements": []}) is None
    assert concept.clean("nonsense") is None


def test_the_question_is_specific_to_the_brief():
    q = concept.ask("modern-luxury", "living", ["panelling"], "replace",
                    ["calacatta-marble", "brushed-brass"], "a wine accent", 0)
    assert "Calacatta marble" in q and "brushed brass" in q
    assert "a wine accent" in q and "exactly five" in q
    assert "One hero material" in q and "vertically" in q
    # not ticked, so they are part of the structure
    assert "the ceiling and the flooring exactly as now" in q


def test_ticking_the_ceiling_frees_it():
    assert "ceiling" not in concept.base_rule(["false-ceiling"])
    assert "flooring" in concept.base_rule(["false-ceiling", "rug"])


def test_each_option_gets_its_own_wall():
    walls = {concept.ask("industrial", "living", [], "", [], "", i) for i in range(3)}
    assert len(walls) == 3


def test_every_wall_list_belongs_to_a_real_look():
    assert set(concept.WALLS) <= set(STYLES)


def test_the_prompt_carries_the_concept_before_the_clients_words():
    text = concept.render(concept.clean(RAW))
    p = build_prompt("contemporary-modern", "no plants please", depth="renovate",
                     focus=["panelling"], furniture="replace",
                     materials=["travertine"], concept=text)
    assert "Travertine (#E0D8CA)" in p and "honed beige travertine" in p
    assert p.index("THE DESIGN CONCEPT") < p.index("no plants please")
    assert "The ceiling stays exactly as it is." in p


def test_materials_are_known_unique_and_at_most_three():
    assert tidy_materials("walnut,walnut,fake,travertine,oak,chrome") == \
        ["walnut", "travertine", "oak"]
    assert "Materials the client picked" in focus_clause([], "", ["oak"])


def test_every_material_has_a_picture_on_both_copies():
    for m in MATERIALS:
        for base in ("static", "docs/static"):
            assert (ROOT / base / "materials" / f"{m}.jpg").exists(), m


@pytest.fixture(autouse=True)
def _fresh():
    concept._cache.clear()
    yield
    concept._cache.clear()


def test_angles_of_one_room_share_one_concept_and_failure_is_quiet(monkeypatch):
    calls = []

    async def fake(prompt, photos, settings, seed=0, max_tokens=0):
        calls.append(len(photos))
        return RAW
    monkeypatch.setattr(planning, "ask_json", fake)

    async def both():
        kw = dict(style="japandi", focus=["panelling"], settings=Settings())
        return await asyncio.gather(concept.make_concept([b"a", b"b"], **kw),
                                    concept.make_concept([b"b", b"a"], **kw))
    one, two = asyncio.run(both())
    assert one == two and calls == [2]

    async def broken(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(planning, "ask_json", broken)
    assert asyncio.run(concept.make_concept([b"z"], style="japandi",
                                            settings=Settings())) is None


def test_a_changed_floor_is_redrawn_unless_it_was_asked_for():
    raw = {"changed_base": ["floor"]}
    assert checking.verdict(raw, "renovate", ["panelling", "rug"], "replace")
    assert checking.verdict(raw, "renovate", ["floor"], "replace") == []
    assert checking.verdict({"changed_base": ["ceiling"]}, "renovate",
                            ["false-ceiling"], "replace") == []


def _page():
    return (ROOT / "static" / "showcase.html").read_text()


def test_the_board_offers_exactly_the_materials_the_engine_knows():
    import re
    block = _page()[_page().index("var MAT_GROUPS"):_page().index("var MAT_MAX")]
    ids = re.findall(r"\['([a-z-]+)', '", block)
    assert sorted(ids) == sorted(MATERIALS)
    assert "f.append('materials', matSel.join(','));" in _page()


def test_every_look_on_the_page_is_known_to_the_engine():
    import re
    block = _page()[_page().index("var STYLES = ["):_page().index("var ROOMS = [")]
    assert set(re.findall(r"id: '([a-z-]+)'", block)) <= set(STYLES)


def test_pictures_named_on_the_page_exist_on_both_copies():
    import re
    for src in set(re.findall(r"static/(?:examples|videos)/[\w/-]+\.(?:jpg|mp4)", _page())):
        assert (ROOT / src).exists(), src
        assert (ROOT / "docs" / src).exists(), src


def test_business_rooms_stay_picked_on_a_laptop():
    """The room box used the home list on a wide screen, so choosing Office
    under Business quietly became Bedroom."""
    assert "var pool = wiz ? wizRooms() : ROOM_TYPES;" in _page()


def test_the_pricing_table_style_does_not_reach_the_compare_button():
    """Both used the class `cmp`; the table's min-width pushed Compare over the
    next design."""
    import re
    assert not re.search(r"^\s*\.cmp[ .{]", _page(), re.M)
    assert "  .cmp-wrap { overflow-x: auto;" in _page()   # the table scrolls, not the page
    assert "var ROOMS = [" in _page()
    # one name, one thing: a variable called furniture hid the drawing function
    assert "function furniture(" in _page() and "var furniture " not in _page()
