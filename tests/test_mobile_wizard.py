"""Phone sizing, marking a spot, comparing, and pages that do not jump.
The question cards themselves are in test_studio_cards.py."""

import pathlib


def page(path="static/showcase.html"):
    return pathlib.Path(path).read_text(encoding="utf-8")


class TestTheLaptopPageIsUntouched:
    def test_every_step_is_transparent_on_wide_screens(self):
        assert ".step { display: contents; }" in page()


class TestTheQuestions:
    def test_messages_reach_the_visible_card(self):
        """#msg lives on the last card only, so say() also writes #wizMsg."""
        source = page()
        body = source[source.index("function say("):]
        body = body[:body.index("\n  }\n")]
        assert "$('wizMsg').textContent" in body


class TestResultsComeFirst:
    def test_a_run_and_a_reopened_design_both_mark_it(self):
        source = page()
        go = source[source.index("$('go').onclick = async function"):]
        go = go[:go.index("$('go').disabled = true;")]
        assert "markRun();" in go
        shown = source[source.index("function showResults()"):]
        assert "markRun();" in shown[:shown.index("}")]


def phone_sizing(source: str) -> str:
    start = source.index("phone sizing ----------")
    block = source.index("@media (max-width: 760px) {", start)
    return source[block:source.index("</style>", block)]


class TestPhoneScale:
    """A phone used to get the laptop's sizes in one long column."""


    def test_pictures_go_two_across(self):
        css = phone_sizing(page())
        assert ".grid { column-count: 2;" in css
        assert "grid-template-columns: repeat(2, minmax(0, 1fr))" in css


class TestCompareStaysOnThePicture:
    def test_the_drag_surface_is_the_image_only(self):
        source = page()
        body = source[source.index("function openCompare("):]
        body = body[:body.index("$('compareRange')")]
        assert "frame.appendChild(overlay)" in body
        assert "pointerdown" in body and "setPointerCapture" in body

    def test_a_vertical_swipe_still_scrolls_the_page(self):
        assert "touch-action: pan-y" in page()

    def test_the_hidden_slider_no_longer_covers_anything(self):
        source = page()
        rule = source[source.index(".shots figure .overlay input[type=range] {"):]
        rule = rule[:rule.index("}")]
        assert "pointer-events: none" in rule
        assert "inset: 0" not in rule

    def test_the_button_says_how_to_get_out(self):
        assert "cmp.textContent = 'Close compare';" in page()


class TestThePhoneStudioIsQuiet:
    """What a phone showed that it should not have."""


    def test_the_engine_line_no_longer_wraps_over_the_panel_title(self):
        css = phone_sizing(page())
        assert ".panel-top, .panel-top > span:first-child, #state { display: none; }" in css

    def test_the_results_scroll_with_the_page_not_in_a_box_of_their_own(self):
        css = phone_sizing(page())
        assert ".pane-scroll { flex: none; overflow: visible; }" in css


class TestMarkupSaysWhatToDoNext:
    def body(self):
        source = page()
        start = source.index("function startMarking(")
        return source[start:source.index("function designFeedback", start)]

    def test_three_steps_are_named_and_the_current_one_is_marked(self):
        body = self.body()
        assert "'1  Circle it', '2  Say what', '3  Tap Change'" in body
        assert "el.classList.toggle('on', k === at);" in body

    def test_the_next_thing_to_do_pulses(self):
        body = self.body()
        assert "input.classList.toggle('nudge', at === 1);" in body
        assert "go.classList.toggle('nudge', at === 2);" in body
        assert "@keyframes nudge" in page()

    def test_a_tip_sits_on_the_picture_until_the_first_stroke(self):
        body = self.body()
        assert "tip.textContent = 'Draw a circle around it';" in body
        assert "painted = true; tip.remove(); guide();" in body

    def test_change_is_never_a_dead_button(self):
        body = self.body()
        assert "go.disabled" not in body
        assert "First draw a circle on the picture" in body
        assert "input.focus();" in body

    def test_the_result_is_scrolled_to_and_flashes(self):
        body = self.body()
        assert "landed.scrollIntoView(" in body
        assert "landed.classList.add('landed')" in body

    def test_compare_on_an_edit_shows_the_design_it_came_from(self):
        assert "b64ToBlob(g.image_base64));" in self.body()

    def test_a_failed_edit_is_said_next_to_the_picture(self):
        body = self.body()
        assert "note.classList.add('bad');" in body
        assert "say((e && e.message)" not in body   # #msg is out of sight on a phone


class TestSignInIsOn:
    def test_the_button_and_the_save_prompt_show_again(self):
        source = page()
        assert "var SIGN_IN_OFF = false;" in source
        assert "$('login').classList.toggle('hidden', !signInVisible());" in source

    def test_a_phone_keeps_the_sign_in_button(self):
        top = page()[page().index("@media (max-width: 760px) {"):][:600]
        assert ".top-in .cta { display: none; }" not in top

    def test_the_page_never_claims_you_need_no_account(self):
        low = page().lower()
        for claim in ("no sign-up", "no sign up", "no sign-in", "no account needed", "without an account"):
            assert claim not in low, claim
        assert "20 designs a day with a free account" in page()


class TestNothingMovesUnderYourThumb:
    def test_an_answer_selects_and_only_next_moves_on(self):
        assert "wizAdvance" not in page()


    def test_changing_page_does_not_glide(self):
        assert "window.scrollTo({ top: 0, left: 0, behavior: 'instant' });" in page()
