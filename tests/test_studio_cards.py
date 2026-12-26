"""The studio: four questions, one at a time, the photo last; then one large
design with everything optional behind a single Customise button."""

import pathlib
import re

import pytest

from app.generation import COLOURS, FOCUS, FURNITURE, ROOM_BRIEFS

SOURCE = pathlib.Path("static/showcase.html").read_text(encoding="utf-8")
STUDIO = SOURCE[SOURCE.index('id="v-studio"'):SOURCE.index("</main>", SOURCE.index('id="v-studio"'))]
CARDS = STUDIO[:STUDIO.index('id="pane"')]


def between(a, b):
    i = SOURCE.index(a)
    return SOURCE[i:SOURCE.index(b, i)]


def test_four_questions_and_the_photo_is_last():
    assert "var WIZ_STEPS = ['room', 'depth', 'look', 'final'];" in SOURCE
    assert re.findall(r'data-g="(\w+)"', CARDS) == ["room", "depth", "look", "final"]
    assert CARDS.index('id="lookTiles"') < CARDS.index('id="shotsIn"') < CARDS.index('id="go"')


def test_nothing_about_materials_colours_or_business_is_asked_up_front():
    for gone in ("matBox", "colBox", "focusBox", "furnBox", "settingPills"):
        assert gone not in CARDS
    assert "Business" not in STUDIO and "BUSINESS_ROOMS" not in SOURCE


def test_minor_and_major_each_say_what_they_are():
    block = between("var DEPTHS = [", "];")
    assert "Minor changes" in block and "Major changes" in block
    assert "No building work" in block and "false ceiling" in block
    for old in ("Light restyle", "Full redesign"):
        assert old not in SOURCE


def test_one_photo_is_enough_for_either():
    assert "function photosNeeded() { return 1; }" in SOURCE


def test_minor_is_one_design_and_major_is_two_different_ones():
    assert "var DESIGN_CAP = 2;" in SOURCE
    assert "depth.id === 'renovate' ? Math.max(1, designMax()) : 1" in SOURCE
    # both from the first photo, each with its own offset, so they differ
    assert "drawOne(i, saving, progress, currentPhoto(), shots.slice(1), i)" in SOURCE


def test_every_room_offered_has_a_brief_on_the_server():
    ids = set(re.findall(r"id: '([a-z-]+)'", between("var ROOM_TYPES = [", "];")))
    assert ids - {"other"} <= set(ROOM_BRIEFS)


def test_a_look_is_a_photograph_and_leaving_it_to_us_is_an_answer():
    body = between("function setLook(", "$('lookTiles').onclick")
    assert "photosFor(l)[0]" in body
    assert "You choose for me" in body


def test_customise_offers_only_what_the_server_knows():
    assert set(re.findall(r"\['([a-z-]+)', '", between("var FOCUS_GROUPS = [", "];"))) <= set(FOCUS)
    assert set(re.findall(r"\['([a-z-]+)', '", between("var COLOURS = [", "];"))) == set(COLOURS)
    assert set(re.findall(r"\['([a-z-]+)', '", between("var FURNITURE_MODES = [", "];"))) == set(FURNITURE)


def test_building_work_is_not_offered_on_minor_changes():
    assert "name: 'Ceiling and floor', major: true" in SOURCE
    assert "!g.major || depth.id === 'renovate'" in SOURCE


def test_customise_changes_the_design_on_screen():
    body = between("async function applyChange(", "$('apply').onclick")
    assert "/api/edit" in body and "f.append('colour', picks.colour);" in body


def test_the_design_is_the_page_once_a_run_starts():
    assert ".panel-body.has-run:not(.asking) .controls { display: none; }" in SOURCE
    assert "#v-studio .shots figure.cur { display: block; }" in SOURCE
    assert 'id="big"' in SOURCE and 'id="changeAnswers"' in SOURCE


def test_the_words_under_a_design_are_folded_away():
    assert "About this design" in between("function appendDesign(", "function shotNow(")


def test_a_failed_first_run_goes_back_to_the_questions():
    assert "classList.remove('has-run')" in between("$('go').onclick = async", "$('askGo').onclick")


def test_inputs_stay_at_16px_on_a_phone():
    assert ".controls textarea.brief { min-height: 70px; font-size: 16px; }" in SOURCE


@pytest.mark.parametrize("part", ["shell", "wire", "ceil", "floor", "wood", "light", "furn"])
def test_the_drawn_room_has_every_part(part):
    assert f'<g class="{part}">' in between("function roomDrawing(", "function roomBuild(")


def test_minor_changes_leave_the_drawn_ceiling_and_floor_out():
    body = between("function roomParts(", "}\n")
    assert body.rstrip().endswith("{ shell: 1, wood: 1, light: 1, furn: 1 };")


HOME = SOURCE[SOURCE.index('id="v-home"'):SOURCE.index('id="v-studio"')]


def test_home_builds_a_room_as_you_scroll_and_names_no_other_product():
    assert 'id="buildRoom"' in HOME and "Pick a look" not in HOME
    for name in ("ChatGPT", "Gemini", "Midjourney"):
        assert name not in SOURCE
    assert "prefers-reduced-motion: reduce) { .build, .build.seen { height: auto; }" in SOURCE


def test_how_it_works_explains_minor_and_major():
    how = SOURCE[SOURCE.index('id="v-how"'):SOURCE.index('id="v-pricing"')]
    assert 'data-depth="restyle"' in how and 'data-depth="renovate"' in how


def test_the_studio_has_its_own_drawing_with_a_room_for_every_answer():
    house = between("var HOUSE = {", "};")
    ids = set(re.findall(r"id: '([a-z-]+)'", between("var ROOM_TYPES = [", "];")))
    for room in ids - {"other", "open-plan"}:   # those two light the whole house, or two rooms
        assert re.search(rf"'?{room}'?: \[", house), room
    assert "houseDrawing(" in between("function studioRoom(", "function working(")
    assert "roomDrawing(" not in between("function studioRoom(", "/* One button.")


def test_the_room_on_the_first_page_plays_both_ways_and_faster_once_seen():
    assert "far" not in between("function paintAt(t)", "function go()").split("roomBuild")[0]
    assert ".build { height: 460vh;" in SOURCE and ".build.seen { height: 203vh; }" in SOURCE
    assert "classList.add('seen')" in between("function shorten()", "function rest()")


def test_minor_and_major_pictures_say_what_changes():
    marks = between("function markRoom(", "function build()")
    for words in ("Ceiling stays", "Floor stays", "New ceiling", "New floor", "New walls", "New woodwork", "New furniture"):
        assert words in marks


def test_the_minor_room_never_shows_ceiling_light():
    assert ".rm.marked:not(.major) .cove," in SOURCE
