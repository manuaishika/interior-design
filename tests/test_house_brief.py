"""The firm's own brief: what everyone gets however little they type."""
from app.generation import (CIVIL, COLOURS, FOCUS, HOUSE_STANDARD, ROOM_BRIEFS,
                            ROOM_WOODWORK, build_prompt, custom_brief,
                            focus_clause, preset, with_colour)

WOOD = {"panelling", "tv-unit", "storage", "shelving", "bookshelf",
        "crockery-unit", "bar-unit", "headboard"}


def test_saying_nothing_still_gets_a_designers_brief():
    for depth in ("restyle", "renovate"):
        focus, furniture = preset(depth, "living", "classical", "", "")
        assert WOOD & set(focus) and furniture == "replace"


def test_minor_never_includes_building_work():
    for room in ROOM_BRIEFS:
        assert not set(CIVIL) & set(preset("restyle", room, "industrial", "", "")[0])
    assert preset("restyle", "living", "industrial", "false-ceiling,floor,rug", "")[0] == ["rug"]
    text = build_prompt("industrial", depth="restyle", focus=["panelling"])
    assert "ceiling stays exactly" in text and "flooring stays exactly" in text


def test_major_includes_the_ceiling_and_the_floor():
    assert set(CIVIL) <= set(preset("renovate", "living", "industrial", "", "")[0])


def test_a_choice_the_client_made_is_left_alone():
    assert preset("renovate", "living", "classical", "curtains", "keep") == (["curtains"], "keep")
    assert preset("renovate", "living", "classical", "", "keep") == ([], "keep")
    assert preset("renovate", "living", "brief", "", "") == ([], "")
    assert preset("", "living", "classical", "", "") == ([], "")


def test_every_room_preset_is_a_real_choice():
    for room, ids in ROOM_WOODWORK.items():
        assert room in ROOM_BRIEFS and set(ids) <= set(FOCUS), room


def test_the_standard_is_in_every_drawing_and_the_client_comes_last():
    for kw in ({}, {"depth": "restyle"}, {"depth": "renovate", "focus": ["rug"]}):
        text = build_prompt("classical", "a blue sofa", **kw)
        assert HOUSE_STANDARD in text and text.rstrip().endswith("a blue sofa")


def test_colour_is_one_question():
    assert set(COLOURS) == {"neutral", "accent", "colourful"}
    assert with_colour("more light", "neutral").endswith("more light")
    assert with_colour("more light", "") == "more light" == with_colour("more light", "zzz")


def test_customise_becomes_one_instruction():
    text = custom_brief("and a lamp", "bar-unit", "keep", "walnut", "accent")
    for part in ("bar unit", "exactly as it is", "walnut", "accent colour", "and a lamp"):
        assert part in text
    assert custom_brief("", "", "", "", "") == ""
