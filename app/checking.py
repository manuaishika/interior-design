"""Looking at a finished design before anyone else does.

The drawing prompt asks for a lot — same room, same doors and windows, one bed
stays one bed, and (in a full redesign) every loose piece replaced — and an
image model keeps only some of it, some of the time. Until now nobody checked:
the first the client heard of a second bed was seeing it.

So each finished design is shown, next to the original photograph, to a vision
model that answers a short list of yes/no questions. If a serious rule was
broken it names the faults and the design is drawn once more with those faults
called out. One retry, not a loop: it bounds the cost and the wait, and a
second attempt that is told exactly what went wrong is right far more often
than a first that was told nothing.

The check is advisory in both directions: if it cannot run, the design ships as
it is; if it passes a design, that is a judgement, not a guarantee.
"""

from __future__ import annotations

import logging

from .config import Settings
from . import planning
from .generation import before_client

log = logging.getLogger(__name__)

JUDGE = """\
You are checking an AI-drawn interior redesign against the original photograph.
Image 1 is the ORIGINAL room. Image 2 is the REDESIGN drawn from it.
{expected}
Answer as JSON only:
{{"same_viewpoint": true,
  "structure_ok": true,
  "counts_ok": true,
  "unchanged_pieces": [""],
  "unchanged_layers": [""],
  "changed_base": [""],
  "invented": [""],
  "problems": [""]}}

- same_viewpoint: is it the same room seen from the same spot, at about the same
  angle and crop? false if the camera moved, zoomed, or the room's proportions
  changed.
- structure_ok: every door and window is still there, in the same place and
  about the same size; nothing new (a door, a window, a doorway) has been added
  in a wall; the air conditioner and fixed lights have not moved. A built-in
  wardrobe must still be a wardrobe.
- counts_ok: the same number of beds, doors and windows as the original.
- unchanged_pieces: pieces of loose furniture or furnishings (bed, desk, chair,
  sofa, table, rug, curtains...) that look like the SAME piece as in the
  original, only cleaner or recoloured. Empty if each was genuinely replaced.
  Only list real, clearly visible ones.
- unchanged_layers: which of these look essentially as they were in the original
  (only name ones you can see clearly): "walls" (colour AND any design on
  them), "ceiling", "floor", "lighting", "window dressing" (curtains or
  blinds), "soft furnishings". Empty if each visibly changed. For
  minor changes leave this empty.
- changed_base: "ceiling" if the ceiling's shape or finish differs from the
  original, "floor" if the flooring itself (not a rug on it) is a different
  material or colour. Different light on them does not count. Empty if both
  are the same.
- invented: things that should not be there: a second bed, a duplicated object,
  melted or distorted furniture, text, a watermark, more than two plants.
- problems: the faults to fix, as short imperative sentences ("Keep one bed
  only", "Put the window back on the left wall"). Empty if none.
Be strict about structure and counts, and fair about taste. Do not mark
something wrong just because you would have designed it differently.
"""


# Which judged layer each studio answer is about, so a layer the client did
# not ask to change is never a reason to redraw.
_FOCUS_LAYERS = {
    "false-ceiling": "ceiling", "cove-light": "ceiling",
    "wall-colour": "walls", "wallpaper": "walls", "panelling": "walls",
    "floor": "floor", "rug": "floor",
    "warm-light": "lighting", "fixtures": "lighting",
    "curtains": "window dressing", "headboard": "walls",
}


def _expected(depth: str, plan_text: str, focus=None, furniture: str = "",
              materials=None) -> str:
    from .generation import focus_clause
    brief = focus_clause(focus, furniture, materials)
    if brief:
        return ("This redesign followed the client's own brief:\n" + brief + "\n"
                "Only judge unchanged_pieces if the brief says to replace the "
                "furniture, and only list unchanged_layers that the brief asked "
                "to change.\n")
    if (depth or "").strip().lower() == "renovate":
        out = ("This was a FULL redesign: the loose furniture was meant to be "
               "replaced with different pieces.\n")
        if plan_text.strip():
            out += f"The plan it was meant to follow:\n{plan_text.strip()}\n"
        return out
    return ("This was MINOR CHANGES: new furnishings, lights and wall woodwork, "
            "with the ceiling and the flooring left as they were. Do not list "
            "unchanged_pieces.\n")


def verdict(raw: dict | None, depth: str, focus=None, furniture: str = "",
            materials=None) -> list[str]:
    """The faults serious enough to redraw for, or [] for a pass.

    Serious means: the viewpoint moved, structure or counts broke, something
    was invented, or (full redesign only) half or more of the loose furniture
    visibly survived. Anything smaller is taste, and is left alone.
    """
    if not isinstance(raw, dict):
        return []
    faults: list[str] = []
    if raw.get("same_viewpoint") is False:
        faults.append("Keep the camera exactly where the original photograph "
                      "has it: same angle, same crop, same proportions.")
    if raw.get("structure_ok") is False:
        faults.append("Keep every door, window and fixed light exactly where "
                      "the original has them, and add no new openings.")
    if raw.get("counts_ok") is False:
        faults.append("Keep the same number of beds, doors and windows as the "
                      "original.")
    invented = [str(x).strip() for x in (raw.get("invented") or []) if str(x).strip()]
    if invented:
        faults.append("Remove: " + "; ".join(invented[:3]) + ".")

    from .generation import tidy_focus
    focus = tidy_focus(focus)
    furniture = (furniture or "").strip().lower()
    briefed = (bool(focus) or bool(materials)
               or furniture in ("keep", "restyle", "replace"))
    if briefed:
        # The client's brief decides what had to change. Furniture they kept
        # is not a fault; a layer they did not ask for is not a fault.
        wanted = {_FOCUS_LAYERS[f] for f in focus if f in _FOCUS_LAYERS}
        left = [str(x).strip() for x in (raw.get("unchanged_pieces") or [])
                if str(x).strip()]
        if furniture == "replace" and len(left) >= 2:
            faults.append("These are still the old pieces and must be replaced "
                          "with genuinely different designs: "
                          + "; ".join(left[:4]) + ".")
        layers = [str(x).strip().lower() for x in (raw.get("unchanged_layers") or [])
                  if str(x).strip()]
        missed = [l for l in layers if any(w in l for w in wanted)]
        # The other way round: the ceiling and floor are the base the client
        # expects back untouched unless they ticked them.
        moved = [str(x).strip().lower() for x in (raw.get("changed_base") or [])
                 if str(x).strip()]
        moved = [b for b in ("ceiling", "floor")
                 if focus and any(b in m for m in moved) and not
                 (b == "floor" and "floor" in focus
                  or b == "ceiling" and b in wanted)]
        if moved:
            faults.append("Put these back exactly as they are in the original "
                          "photograph: " + ", ".join(moved) + ".")
        if missed:
            faults.append("The client asked for these to change and they still "
                          "look as they were: " + ", ".join(missed[:4]) + ".")
    elif (depth or "").strip().lower() == "renovate":
        left = [str(x).strip() for x in (raw.get("unchanged_pieces") or [])
                if str(x).strip()]
        if len(left) >= 2:
            faults.append("These are still the old pieces and must be replaced "
                          "with genuinely different designs: "
                          + "; ".join(left[:4]) + ".")
        layers = [str(x).strip().lower() for x in (raw.get("unchanged_layers") or [])
                  if str(x).strip()]
        # The walls are the biggest surface in the room, so they get their own
        # rule: one layer left alone is a miss if it is the walls, and a miss
        # otherwise only when it is more than one.
        if any("wall" in l for l in layers):
            faults.append("The walls look unchanged. Give them a clear design, "
                          "not just a new colour: fluted or slatted wood, "
                          "panelling, textured plaster, wallpaper or a feature "
                          "wall, plus framed art or a mirror.")
        others = [l for l in layers if "wall" not in l]
        if len(others) >= 2:
            faults.append("These layers still look as they were and must visibly "
                          "change: " + ", ".join(others[:4]) + ".")
    # Only keep specific, imperative sentences it wrote itself if a hard fault
    # is already there; on their own they are taste.
    if faults:
        extra = [str(x).strip() for x in (raw.get("problems") or []) if str(x).strip()]
        for line in extra[:2]:
            if line not in faults and len(faults) < 5:
                faults.append(line if line.endswith(".") else line + ".")
    return faults


async def check(original: bytes, result: bytes, *, depth: str, plan_text: str,
                settings: Settings, focus=None, furniture: str = "",
                materials=None) -> list[str]:
    """Faults in this design worth redrawing for. [] means ship it — and also
    means "could not check", by design."""
    if not settings.self_check:
        return []
    try:
        raw = await planning.ask_json(
            JUDGE.format(expected=_expected(depth, plan_text, focus, furniture, materials)),
            [original, result], settings, seed=7, max_tokens=700)
    except Exception as exc:        # noqa: BLE001 — advisory, see module docstring
        log.warning("Self-check unavailable (%s); shipping the design", exc)
        return []
    faults = verdict(raw, depth, focus, furniture, materials)
    if faults:
        log.info("Self-check found %d fault(s): %s", len(faults), faults)
    return faults


def with_faults(prompt: str, faults: list[str]) -> str:
    """The same prompt, with the faults called out before the client's words
    (which stay last)."""
    return before_client(
        prompt, "A previous attempt at this exact design had these faults. Do "
                "not repeat them:\n" + "\n".join(f"- {f}" for f in faults))
