"""The studio's "What should change?" answers: the drawing prompt follows them,
and the self-check never redraws for something the client chose to keep."""
from app import checking
from app.generation import FOCUS, build_prompt, focus_clause, tidy_focus


def test_unknown_ids_are_dropped_and_order_is_fixed():
    assert tidy_focus("wallpaper, nonsense,false-ceiling") == ["false-ceiling", "wallpaper"]
    assert tidy_focus(None) == []


def test_the_brief_leads_the_prompt_and_woodwork_gets_the_care():
    p = build_prompt("japandi", "warmer please", depth="renovate",
                     focus=["false-ceiling", "panelling", "tv-unit"], furniture="keep")
    head = p[:p.index("PRESERVE") if "PRESERVE" in p else len(p)]
    assert "THE CLIENT'S BRIEF" in p
    assert FOCUS["false-ceiling"] in p and FOCUS["tv-unit"] in p
    assert "woodwork are the heart of this redesign" in p
    assert "same sofa" in p
    # the generic "replace every piece" instruction is not sent alongside it
    assert "carted away" not in p
    assert p.index("THE CLIENT'S BRIEF") < p.index("warmer please")


def test_without_a_brief_the_old_full_redesign_still_runs():
    p = build_prompt("japandi", depth="renovate")
    assert "FULL REDESIGN" in p and "THE CLIENT'S BRIEF" not in p
    assert "built-in woodwork matter most" in p


def test_kept_furniture_is_never_a_fault():
    raw = {"unchanged_pieces": ["sofa", "armchair", "table"], "unchanged_layers": ["floor"]}
    assert checking.verdict(raw, "renovate", ["false-ceiling"], "keep") == []
    faults = checking.verdict(raw, "renovate", ["false-ceiling"], "replace")
    assert any("old pieces" in f for f in faults)


def test_only_requested_layers_are_checked():
    raw = {"unchanged_layers": ["walls", "floor"]}
    assert checking.verdict(raw, "renovate", ["false-ceiling"], "keep") == []
    faults = checking.verdict(raw, "renovate", ["panelling"], "keep")
    assert faults and "walls" in faults[0]


def test_empty_brief_is_empty():
    assert focus_clause([], "") == ""
