"""The design concept: what this look means for this room, decided first.

A look's name is not a brief. "Modern luxe" drawn from the name alone comes
back as the same room with a gold lamp, and nobody can say why it looks as it
does. A designer does it the other way round: names five colours, says what
the main wall becomes, then what each piece becomes, and only then draws.

So before a design with a client brief is drawn, a vision model looks at the
photograph and writes that concept: a title, a palette of five named colours,
one line per element, and what must be checked on site. The drawing is built
from it, and the same words are shown under the picture, so what the client
reads is what was asked for.

The house rules in CONCEPT are the corrections a client gave across a real
session of five themes: one hero material on the wall (brick and concrete
together was "too much"), vertical panels rather than a floating horizontal
one, a hint of marble rather than a marble wall, different furniture shapes
and not only colours, and the floor, ceiling, doors and windows left alone.

Like the plan in planning.py this is optional: if it fails, the design is
drawn from the brief alone and no concept is shown.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time

from .config import Settings
from . import planning
from .generation import (FOCUS, FURNITURE, MATERIALS, STYLES, room_brief,
                         tidy_focus, tidy_materials)

log = logging.getLogger(__name__)

# How each look treats the architecture. The style text in generation.STYLES
# says what a look is; this says what to do with the wall, which is where a
# fit-out is judged. Each has several answers so a second option is a second
# idea and not the first one recoloured.
WALLS: dict[str, tuple[str, ...]] = {
    "modern-minimal": (
        "large-format warm grey panels with thin vertical shadow gaps and one "
        "concealed vertical light line",
        "a seamless mineral-plaster wall with a single slim recessed niche",
        "full-height flush storage doors in one matt tone, reading as a wall",
    ),
    "classical": (
        "symmetrical picture-frame mouldings with a slim cornice, painted in "
        "one soft tone",
        "tall raised-and-fielded panels with a dado rail and a pair of wall lights",
        "moulded panels framing a built-in bookcase with an arched top",
    ),
    "industrial": (
        "one continuous wall of light washed brick with a slim full-height "
        "black steel and oak bookshelf at one end",
        "light greige texture paint, seamless, with asymmetrical black metal "
        "wall shelving and an integrated light under one shelf",
        "large concrete-effect panels with fine shuttering joints and black "
        "metal shelving",
    ),
    "contemporary-modern": (
        "travertine-effect cladding meeting a full-height walnut veneer panel, "
        "with one soft-edged illuminated niche",
        "curved plaster panels with a walnut reveal and a concealed light line",
        "book-matched walnut veneer with an integrated low travertine ledge",
    ),
    "modern-luxury": (
        "full-height champagne-taupe panels, fine fluting in the centre, one "
        "slender Calacatta marble strip with brushed-gold trims and two "
        "off-centre vertical light lines",
        "upholstered vertical panels with thin metal inlays and one backlit "
        "onyx-effect strip",
        "tall smoked-mirror and taupe panels with a marble-framed display niche",
    ),
}

CONCEPT = """\
You are a senior interior designer. The attached photograph(s) show one real \
room as it is now. Write the design concept for it: specific to THIS room and \
THIS look, detailed enough for an illustrator to draw and a joiner to price.

Look: {style}
Room: {room}
{walls}{brief}{materials}{words}
House rules:
1. The structure stays: walls, doors, windows, room proportions and the camera \
position. {base}
2. Give the look its own identity. Someone should name the look from the wall \
alone. Change shapes and details, not only colours.
3. The main wall leads. One hero material on it, at most one supporting \
accent. Never two heavy textures side by side. Panels run vertically, floor to \
ceiling. Expensive accents (marble, gold) are a hint: a strip or a trim, not a \
whole wall.
4. Built-in woodwork and storage belong to the wall design, not beside it.
5. One consistent language of form (all curved, or all crisp) through wall, \
lights and tables. Repeat the metal finish in at least two places.
6. Lighting is warm white, 3000K, with at least one concealed source.
7. Realistic, buyable, in proportion, uncluttered. At most one or two plants.
8. Say exact materials, colours, finishes and shapes ("low-profile sofa in \
muted slate-blue wool, slim arms, 3 cushions"), never "stylish" or "elegant \
furniture".

Answer as JSON only:
{{"title": "",
  "summary": "",
  "palette": [{{"name": "", "hex": "#RRGGBB"}}],
  "elements": [{{"name": "", "detail": ""}}],
  "kept": [""],
  "check": ""}}
- title: two to four words naming the concept.
- summary: one or two plain sentences: the idea, and why it suits what is \
already there (the existing floor, the light).
- palette: exactly five, each named after a material or shade in the design \
("Travertine", "Deep teal"), hex matching it.
- elements: six to nine, in this order where they apply: Feature wall, \
Woodwork, Ceiling, Lighting, Sofa, Tables, Accent seating, Curtains, Rug, \
Artwork. Use the names that suit this room (a bedroom has a Bed). One sentence \
each. Leave out anything that is not changing.
- kept: what stays exactly as it is, as you see it in the photograph.
- check: one sentence on what has to be measured or confirmed on site.
{nudge}"""

NUDGES = (
    "",
    "\nThis is a SECOND option for the same look, shown beside the first. "
    "Someone comparing them must see two different designs at a glance: a "
    "different wall design in a different hero material, a different woodwork "
    "layout, a different sofa shape and colour, different lights.",
    "\nThis is a THIRD option for the same look, shown beside the first two. "
    "Make built-in shelving or storage the focal point, with no artwork, in a "
    "quieter palette, and with different furniture shapes from the obvious ones.",
    "\nThis is a FOURTH option for the same look. Lead with the lighting and "
    "one bold accent colour.",
)

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_cache: dict[str, tuple[float, dict]] = {}
_inflight: dict[str, asyncio.Future] = {}


def _text(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def clean(raw: object) -> dict | None:
    """What is usable of the answer. A concept with no elements is no concept."""
    if not isinstance(raw, dict):
        return None
    palette = []
    for row in raw.get("palette") or []:
        if isinstance(row, dict) and _HEX.match(str(row.get("hex", "")).strip()) \
                and _text(row.get("name"), 28):
            palette.append({"name": _text(row["name"], 28),
                            "hex": str(row["hex"]).strip().upper()})
    elements = []
    for row in raw.get("elements") or []:
        if isinstance(row, dict) and _text(row.get("name"), 30) \
                and _text(row.get("detail"), 260):
            elements.append({"name": _text(row["name"], 30),
                             "detail": _text(row["detail"], 260)})
    if not elements:
        return None
    kept = raw.get("kept") if isinstance(raw.get("kept"), list) else []
    return {"title": _text(raw.get("title"), 60),
            "summary": _text(raw.get("summary"), 320),
            "palette": palette[:5], "elements": elements[:9],
            "kept": [_text(k, 80) for k in kept if _text(k, 80)][:8],
            "check": _text(raw.get("check"), 220)}


def base_rule(focus) -> str:
    """The ceiling and floor are structure unless the client ticked them."""
    focus = tidy_focus(focus)
    keep = []
    if not {"false-ceiling", "cove-light"} & set(focus):
        keep.append("the ceiling")
    if "floor" not in focus:
        keep.append("the flooring")
    return (f"Also keep {' and '.join(keep)} exactly as now." if keep else "")


def ask(style: str, room: str, focus, furniture: str, materials,
        extra: str, option: int) -> str:
    """The question put to the designer. Split out so a test can read it."""
    key = style.strip().lower()
    walls = WALLS.get(key, ())
    focus, materials = tidy_focus(focus), tidy_materials(materials)
    return CONCEPT.format(
        style=STYLES.get(key, style.strip()),
        room=room_brief(room) or room or "a room",
        walls=(f"A wall treatment that suits this look, as a starting point: "
               f"{walls[option % len(walls)]}. Adapt it to this wall.\n"
               if walls else ""),
        brief=(("The client wants these changed, and nothing else: "
                + "; ".join(FOCUS[f] for f in focus) + ".\n" if focus else "")
               + (f"Furniture: {FURNITURE[furniture]}\n"
                  if furniture in FURNITURE else "")),
        materials=("The client picked these materials. Every one must be clearly "
                   "visible, used where it makes sense, and named in the "
                   "elements and palette: "
                   + "; ".join(MATERIALS[m] for m in materials) + ". They win "
                   "over the look's usual materials.\n" if materials else ""),
        words=(f"In the client's own words: {extra.strip()[:600]}\n"
               if extra.strip() else ""),
        base=base_rule(focus), nudge=NUDGES[option % len(NUDGES)])


async def make_concept(photos: list[bytes], *, style: str, room: str = "",
                       focus=None, furniture: str = "", materials=None,
                       extra: str = "", option: int = 0,
                       settings: Settings) -> dict | None:
    """The concept for these photographs, or None. Never raises.

    Keyed on the photographs and the brief, so a room shot from three corners
    gets one concept, and requests that arrive together share one call.
    """
    photos = [p for p in photos if p]
    if not photos:
        return None
    question = ask(style, room, focus, furniture, materials, extra, option)
    digests = "/".join(sorted(hashlib.sha1(p).hexdigest() for p in photos))
    key = hashlib.sha1((digests + "#" + question).encode()).hexdigest()

    hit = _cache.get(key)
    if hit and time.time() - hit[0] < planning.CACHE_SECONDS:
        return hit[1]
    pending = _inflight.get(key)
    if pending is not None:
        return await asyncio.shield(pending)

    future: asyncio.Future = asyncio.get_running_loop().create_future()
    _inflight[key] = future
    concept = None
    try:
        concept = clean(await planning.ask_json(
            question, photos, settings, seed=int(key[:8], 16) % (2 ** 31),
            max_tokens=1600))
    except Exception as exc:       # noqa: BLE001 — a concept is never a dependency
        log.warning("Design concept unavailable (%s); drawing from the brief", exc)
    finally:
        _inflight.pop(key, None)
        if not future.done():
            future.set_result(concept)
    if concept is not None:
        if len(_cache) >= planning.CACHE_LIMIT:
            _cache.pop(min(_cache, key=lambda k: _cache[k][0]))
        _cache[key] = (time.time(), concept)
    return concept


def render(concept: dict | None) -> str:
    """The concept as an instruction for the image model."""
    if not concept:
        return ""
    lines = [f"THE DESIGN CONCEPT{': ' + concept['title'] if concept['title'] else ''}. "
             "Draw exactly this. Each line must be recognisable in the picture."]
    lines += [f"- {e['name']}: {e['detail']}" for e in concept["elements"]]
    if concept["palette"]:
        lines.append("Palette, used throughout: " + ", ".join(
            f"{c['name']} ({c['hex']})" for c in concept["palette"]) + ".")
    if concept["kept"]:
        lines.append("Unchanged, exactly as photographed: "
                     + "; ".join(concept["kept"]) + ".")
    return "\n".join(lines)
