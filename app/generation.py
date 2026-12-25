"""Step 2 — mask-constrained image generation.

The locked regions from the analysis become an inpainting mask, so the model
only repaints unlocked areas and leaves doors, windows and walkways alone.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
from typing import Any

import httpx
import replicate
from PIL import Image

from .config import Settings
from .imaging import image_to_base64, image_to_data_uri

log = logging.getLogger(__name__)


class GenerationError(RuntimeError):
    pass


# Two of these are not looks at all. "none" is for someone who wants the room
# fixed rather than restyled, and "brief" is for someone who would rather
# describe what they want than pick a label off a list — the commonest thing a
# real client does. Both live here rather than as a special case in the caller,
# so every path that resolves a style resolves these too.
STYLES: dict[str, str] = {
    "none": (
        "a clean, well-resolved contemporary interior that follows the room's "
        "own architecture rather than any particular decorating style"
    ),
    "brief": (
        "the interior described in the instructions that follow, and no other "
        "decorating style"
    ),
    "scandinavian": (
        "Scandinavian interior, pale oak, soft white walls, linen textiles, "
        "minimal uncluttered furniture, abundant natural light"
    ),
    "mid-century-modern": (
        "mid-century modern interior, walnut furniture with tapered legs, "
        "muted olive and mustard accents, clean low-profile silhouettes"
    ),
    # A refined residential reading, not a warehouse: light brick or greige
    # texture paint, one wall material at a time.
    "industrial": (
        "modern industrial interior, refined and residential rather than a "
        "rustic warehouse: one light wall finish (washed brick, concrete "
        "effect or greige texture paint), black steel shelving, warm oak, "
        "cognac or camel upholstery, geometric black metal lighting"
    ),
    "modern-minimal": (
        "modern minimal interior, warm grey large-format panels with fine "
        "shadow gaps, low clean-lined furniture, one muted accent colour such "
        "as slate blue, stone tables, opal glass and black metal lighting"
    ),
    "classical": (
        "classical European interior, symmetrical picture-frame wall "
        "mouldings, rolled-arm upholstery on turned wooden legs, walnut and "
        "marble tables, antique brass lights with pleated shades, muted sage, "
        "ivory and taupe, elegant and not ornate"
    ),
    "contemporary-modern": (
        "contemporary modern interior, travertine and walnut veneer walls, "
        "soft curved furniture in ivory boucle, organic stone and wood "
        "tables, champagne-metal sculptural lighting, one deep accent such as "
        "teal"
    ),
    "japandi": (
        "Japandi interior, low natural wood furniture, neutral earth palette, "
        "paper lantern lighting, calm negative space, wabi-sabi ceramics"
    ),
    "bohemian": (
        "bohemian interior, layered patterned rugs, rattan and macrame, "
        "one or two houseplants at most, warm terracotta and ochre palette"
    ),
    "modern-luxury": (
        "modern luxury interior, full-height champagne-taupe panels with fine "
        "fluting, a hint of Calacatta marble with brushed-gold trims, vertical "
        "accent lights, tailored velvet upholstery, marble and smoked-glass "
        "tables, a statement glass chandelier, one rich accent such as muted "
        "wine"
    ),
}

# No longer offered. Kept only so a design saved in one of these still opens
# and can be edited.
RETIRED_STYLES = {"japandi", "scandinavian", "mid-century-modern", "bohemian"}

NEGATIVE_PROMPT = (
    "clutter, mess, laundry, clothes on the bed, bags, boxes, "
    "blurry, distorted geometry, warped walls, extra doors, extra windows, "
    "blocked doorway, merged furniture, furniture floating, "
    "low quality, watermark, text"
)


# A look and a purpose are different axes, and conflating them is what makes
# "Nursery" feel like a missing style. It is not one: a nursery can perfectly
# well be Japandi. The look supplies the palette and the materials; the room
# supplies what has to be in it and what must not be.
#
# Kept apart, six looks cover sixteen rooms. Merged, you would need ninety-six
# and a client would have to choose between the aesthetic they want and the
# room they actually have.
ROOM_BRIEFS: dict[str, str] = {
    "bedroom": "a bedroom, with a made bed, light to read by, and clothes put away",
    "living": "a living room, with seating that faces itself, a surface within "
              "reach of every seat, and lighting at more than one height",
    "dining": "a dining room, with a table, chairs that can pull fully out, and "
              "a light centred over the table",
    "kitchen": "a kitchen, with an unbroken run of worktop, storage above and "
               "below it, and light falling on the counter rather than behind you",
    "study": "a study, with a desk at working height, a chair that supports a "
             "back, task lighting, and shelving within arm's reach",
    "bathroom": "a bathroom, with sanitaryware, a mirror lit on the face rather "
                "than from above, and surfaces that tolerate water",
    "hallway": "a hallway, kept clear enough to walk through carrying things, "
               "with somewhere for coats and shoes and a mirror",
    "stairway": "a stairway or landing, with the treads and handrail completely "
                "unobstructed, light at the top and the bottom, and nothing "
                "stored on the steps",
    # The one that shows why this list exists. None of these requirements are
    # aesthetic, and no decorating style implies a single one of them.
    "nursery": "a nursery, with a cot holding nothing but a flat firm mattress, "
               "low storage a carer can reach one-handed while holding a child, "
               "a soft floor to kneel on, a blackout blind, and a chair to feed "
               "in. Nothing heavy, breakable or shelved above the cot. No blind "
               "cords, cables or anything with a loop within reach of it",
    "utility": "a utility room, with appliances plumbed in, somewhere to dry and "
               "fold, and hard-wearing surfaces",
    "balcony": "a balcony or terrace, with weatherproof furniture, planting, and "
               "the railing left intact and impossible to climb",
    "gym": "a home gym, with clear floor to move in, flooring that absorbs "
           "impact, a mirror, and equipment stored back against the walls",
    "studio-flat": "a studio flat, with sleeping, sitting, eating and storage "
                   "each given their own zone without blocking the route through",
    "open-plan": "an open-plan living and kitchen, the cooking and sitting zones "
                 "distinct but continuous",
    "retail": "a shop, café or salon, with a clear route for customers, a "
              "service point, display or seating, and commercial-grade finishes",
    "cafe": "a café or restaurant, with a clear route from the door to the "
            "counter, seating at more than one scale, a service point with the "
            "back of house kept out of sight, and warm lighting that flatters "
            "the food and the faces",
    "salon": "a salon or spa, with styling or treatment stations spaced to "
             "work around, mirrors lit on the face, a reception point at the "
             "entrance, a waiting area, and surfaces that wipe clean",
    "office": "an office, with desks at working height and a supportive chair "
              "at each, task lighting, room to walk between workstations, "
              "somewhere to meet, and storage that keeps surfaces clear",
    "reception": "a reception or lobby, with a desk that can be seen from the "
                 "entrance, a waiting area, a clear wall for the brand, and a "
                 "route through that never crosses the desk",
    "clinic": "a clinic or consulting room, with a desk and chairs set for a "
              "conversation, an examination couch with clear access on both "
              "sides, handwashing within reach, calm lighting and surfaces "
              "that can be disinfected",
    "studio-space": "a studio space for making or working — photography, "
                    "dance, art or crafts — with a large clear floor or "
                    "worktop, controlled natural light, equipment stored "
                    "against the walls, and surfaces that tolerate hard use",
    "fitness": "a gym or fitness studio, with clear floor to move in, "
               "impact-absorbing flooring, mirrors on one wall, equipment kept "
               "back against the walls with space around each piece, and good "
               "ventilation",
}


# Spaces people work, shop or are treated in. The plan's defaults for the walls
# and lighting differ here (the walls carry the brand).
COMMERCIAL_ROOMS = frozenset({"retail", "cafe", "salon", "office", "reception",
                              "clinic", "studio-space", "fitness"})


def room_brief(room: str) -> str:
    """What this kind of room has to be, regardless of how it is decorated."""
    return ROOM_BRIEFS.get((room or "").strip().lower(), "")


# Everything that stops this being a picture of a different room.
#
# This used to be a mask's job: the doors and windows were painted out and the
# rest of the frame was handed to the generator to repaint. That is exactly
# what it did — the desk, the television, the wardrobe and the air conditioner
# were all inside the repaint zone, so they were erased and something new was
# invented in their place. A cupboard came back as a door. A one-bed room came
# back with two beds.
#
# ChatGPT, given the same photograph and the same account, keeps all of it,
# because it is not handed a mask instructing it to replace everything. So the
# protection moved here, into words, where it can name the things a rectangle
# cannot: that a wardrobe stays a wardrobe, that the air conditioner cannot
# move to another wall, that one bed stays one bed.
PRESERVE = (
    "This is a photograph of a real room and the result must be recognisably "
    "the same room — the same architecture, seen from the same spot. What is "
    "furnished inside it is the redesign instruction's to change, not this "
    "list's.\n\n"
    "Keep exactly as they are, in the same places and at the same sizes:\n"
    "- the camera position, angle, height and field of view. Do not crop, "
    "zoom, straighten or change the proportions of the room\n"
    "- the walls and the floor plan\n"
    "- the ceiling HEIGHT — how far up it is — and where it meets the walls\n"
    "- every door and every window, each at its own position and size\n"
    "- built-in storage. A wardrobe stays a wardrobe in the same place with "
    "the same doors. It must never become a doorway, a wall or a window\n"
    "- fixed services exactly where they are mounted: the air conditioner, "
    "the ceiling fan, lights, switches and sockets. An air conditioner "
    "cannot move to a different wall, and there is only ever one of it\n\n"
    "Never change how many beds, doors, windows or other fixed things there "
    "already are. If the photograph shows one bed, the result shows one bed "
    "— never invent a second bed, a second door or a second window. Do not turn a private room into a "
    "hotel room, all matching pairs and decorative clutter.\n\n"
    "This is about count, not about the room staying exactly as furnished. "
    "Whether a genuinely new piece — a wardrobe where there was none, a "
    "reading chair a brief asked for — belongs here is the redesign "
    "instruction's call, below, not this one's: a full redesign is allowed "
    "to add what the room actually needs; minor changes add only what "
    "their own instruction names.\n\n"
    "None of this freezes finish, only structure. The wall surfaces, the "
    "ceiling's own treatment — a false ceiling, cove lighting, coving, a "
    "different colour — and the floor covering are all fair game; only "
    "their positions and the ceiling's height are fixed."
)


# What kind of picture comes back. Without this the model's default is the
# glossy, over-lit, too-perfect look of a 3D visualisation, which is the one
# thing a designer's client can spot at a glance. This is about the look of the
# photograph only: the camera stays where the original photo put it (PRESERVE),
# so "eye level" and the lens describe the finish, never a new viewpoint.
PHOTO_FINISH = (
    "Photographic finish: this must read as a photograph from a high-quality "
    "interior design magazine or a professional photographer's portfolio — not "
    "a 3D render, not an architectural visualisation, not an AI concept image. "
    "Natural morning or late-afternoon window light with realistic shadows; "
    "authentic materials and real wood grain; subtle imperfections; slightly "
    "lived-in styling with natural fabric wrinkles; believable furniture "
    "proportions. As if shot on a full-frame camera with a 28–35mm interior "
    "lens at eye level: natural exposure, realistic depth of field, subtle lens "
    "characteristics, high dynamic range that does not look HDR.\n"
    "This describes the look of the picture only. It never changes the camera "
    "position, angle, crop or field of view, which stay exactly as in the "
    "original photograph, and \"lived-in\" means a folded throw or a book on "
    "a table, never clutter."
)

# Image models dress every "styled" room like a plant shop: a fern on every
# shelf, a vase on every surface, trailing vines over the window. A client's
# room is a home, not a greenhouse. Placed before the client's own words, so
# "fill it with plants" still wins when someone actually asks for that.
DECOR_RESTRAINT = (
    "Restraint with decoration: at most one or two plants in the whole room, "
    "each in a sensible spot (a floor plant in a corner, or one small pot), "
    "and no cut flowers, hanging or trailing plants, or plants on every shelf "
    "and surface unless the client asks for them. The same goes for "
    "ornaments, vases and cushions: a few, chosen, never a styled-showroom "
    "pile. If the original photograph has plants, keep them as they are; do "
    "not multiply them."
)


# The standing instructions a designer types every time, so nobody has to know
# to type them. Applied to every drawing, however short the client's brief is.
HOUSE_STANDARD = (
    "Always, whatever the brief: the picture is bright, clear and evenly lit, "
    "with detail in the corners and no gloomy areas. Fittings are layered and "
    "switched on, and the main light is a well-chosen piece that suits the "
    "look. Woodwork is made to measure for this wall: floor to ceiling where "
    "it can be, crisp joints and shadow gaps, concealed lighting, real grain, "
    "handles and edges you could build from. Fabrics, stone and metal look "
    "like the real material close up. Pieces are in proportion to the room and "
    "to each other, with a clear way to walk through. No soft toys, novelty "
    "objects, people, pets, text or logos."
)


# How far to go. This existed as a control on the page and as a lock profile
# in the config, and reached the generator through neither — so "full redesign"
# and "light restyle" produced the same picture, and asking for something
# brighter only ever repainted the wall.
DEPTHS: dict[str, str] = {
    "renovate": (
        "This is a FULL REDESIGN: a renovation, not a clean-up. Picture every "
        "loose piece of furniture and furnishing in the photograph carted "
        "away and a new, different set bought for this room. The new bed is a "
        "different bed, the new desk a different desk, the same for the "
        "seating, storage, tables, lighting, curtains, rug and bedding: "
        "different silhouettes, different materials, different colours. "
        "A full redesign works through EVERY layer of the space, and leaving "
        "one out is a failure just as polishing the furniture is: the "
        "furniture; the ceiling (a false ceiling, cove lighting, coving or a "
        "new colour — not a repaint of what was there); the walls, which get "
        "a real design and not only a new colour (fluted or slatted wood, "
        "panelling, textured plaster, wallpaper, a feature wall, wall art or "
        "mirrors); the floor or a large rug; the lighting; the curtains or "
        "blinds; and the soft furnishings. Doing the ceiling and the TV unit "
        "and leaving the walls as they were is half a redesign. The same "
        "goes for a large room, an office, a shop or any commercial space: "
        "go through every zone of it, not just the part nearest the camera."
        "\n\n"
        "A result in which the furniture is still recognisably the same pieces, "
        "only cleaner, brighter, shinier or better finished, has FAILED this "
        "instruction: that is what a light restyle is, and this is not one. "
        "It should look like a different, better-furnished room that happens "
        "to have the same walls, doors and windows. If the room is nearly "
        "empty, furnish it fully.\n\n"
        "What stays: the structure and fixed items listed below, what the room "
        "is for, and any piece the client has said to keep. Every function the "
        "room has now it must still have.\n\n"
        "The fixed finishes and built-in woodwork matter most and get the "
        "most care: the false ceiling and its lighting, the wall treatment "
        "(panelling, fluting, wallpaper), and joinery such as a TV unit, "
        "shelving and wardrobes in real materials with good detailing.\n\n"
        "This also covers what the room is missing, not only what it "
        "already owns: if there is nowhere to put things away, add real "
        "storage — a wardrobe, shelving, a chest, whatever actually suits "
        "the room — sized and placed for the space shown, not squeezed in "
        "as an afterthought."
    ),
    "restyle": (
        "This is MINOR CHANGES: everything here can be done without building "
        "work. The ceiling and the flooring stay exactly as they are, and so "
        "do the doors, the windows and every fixed service. What changes is "
        "the furnishing (seating, tables, fabrics, curtains, a rug, lamps and "
        "light fittings, artwork) and the main wall, which gets made-to-measure "
        "woodwork fitted onto it: a wall panel, a TV unit, shelving, whatever "
        "suits the room. Anything the client has asked to keep stays. The "
        "result must be clearly different from the photograph at a glance, "
        "not the same room tidied."
    ),
}


# Things that are the building, not the furnishing. In a full redesign these
# are the only items that stay by default; everything else is the client's
# stuff and is being replaced.
STRUCTURAL = re.compile(
    r"\b(doors?|doorway|windows?|a/?c|air[- ]?condition\w*|radiators?|"
    r"ceiling (fan|light)s?|light (fitting|fixture)s?|chandeliers?|switch(es)?|"
    r"sockets?|outlets?|built[- ]?ins?|fitted|fireplace|stair\w*|railings?|"
    r"balustrade|banister|pillars?|columns?|beams?|skirting|vents?|sink|toilet|"
    r"bath ?tub|shower|basin|hob|oven|worktop|counter ?top)\b")


def is_structural(name: str) -> bool:
    return bool(STRUCTURAL.search((name or "").strip().lower()))


def _names(contents: str) -> list[str]:
    """Item names from a "2 beds, desk, chair" description."""
    out = []
    for part in (contents or "").split(","):
        words = part.strip().split(" ", 1)
        name = words[1] if words and words[0].isdigit() and len(words) > 1 else part
        if name.strip():
            out.append(name.strip().lower())
    return out


def effective_keep(keep: str, items: list[dict] | None, contents: str,
                   depth: str) -> str:
    """What a full redesign should actually treat as must-stay.

    The studio ticks EVERY item it finds as "must stay" the moment a room is
    read, so that nothing vanishes unasked in a light restyle. Sent as it
    stands, that told a full redesign "the room must still contain the bed,
    the desk, the chair and the lamp, replaced at most by better versions of
    the same thing" — which is exactly the polish-instead-of-redesign result.

    So in a full redesign, a list that keeps every piece of loose furniture is
    read as the default, not as a decision, and only the structural items in
    it stay. A list that leaves some furniture out was edited by a person, and
    is respected exactly.
    """
    if (depth or "").strip().lower() != "renovate":
        return keep
    kept = [k.strip() for k in (keep or "").split(",") if k.strip()]
    if not kept:
        return ""
    names = [str(i.get("name", "")).strip().lower() for i in (items or [])
             if isinstance(i, dict)] or _names(contents)
    movable = [n for n in names if n and not is_structural(n)]
    kept_l = [k.lower() for k in kept]
    if movable and all(n in kept_l for n in movable):
        return ", ".join(k for k in kept if is_structural(k))
    return ", ".join(kept)


CLIENT_MARKER = "\n\nThe client asks:"


def before_client(prompt: str, note: str) -> str:
    """Add a paragraph without letting it become the last thing read: the
    client's own words, when there are any, stay at the very end."""
    note = note.strip()
    if CLIENT_MARKER in prompt:
        head, tail = prompt.split(CLIENT_MARKER, 1)
        return f"{head}\n\n{note}{CLIENT_MARKER}{tail}"
    return f"{prompt}\n\n{note}"


def depth_clause(depth: str) -> str:
    return DEPTHS.get((depth or "").strip().lower(), "")


# What the client asked to change, from the studio's "What should change?"
# question. The firm behind this does fit-out — ceilings, walls, woodwork —
# more than furniture, so a person who never types a good prompt still gets
# the finishes worked on, in words a designer would use.
FOCUS: dict[str, str] = {
    "false-ceiling": "a false ceiling (a stepped or tray gypsum ceiling, with coving)",
    "cove-light": "cove lighting hidden in the ceiling edge, plus recessed downlights",
    "wall-colour": "a new wall colour throughout",
    "wallpaper": "a wallpaper or textured feature wall",
    "panelling": "wall panelling or fluted / slatted wood on the main wall",
    "tv-unit": "a built-in TV unit in fine woodwork, with concealed lighting",
    "storage": "built-in storage and wardrobes in matching woodwork",
    "bookshelf": "a full-height built-in bookshelf in fine woodwork",
    "crockery-unit": "a built-in crockery unit with glass-fronted display and closed storage",
    "bar-unit": "a built-in bar unit with bottle storage and concealed lighting",
    "headboard": "a full-width headboard wall in panelling or upholstery, with built-in bedside units",
    "shelving": "built-in shelving or display niches with integrated lighting",
    "floor": "new flooring",
    "rug": "a new large rug",
    "warm-light": "warmer, layered lighting (lamps and wall lights)",
    "fixtures": "new light fittings (pendant or chandelier)",
    "curtains": "new curtains or blinds",
    "art": "new artwork and a few chosen decor pieces",
}
FURNITURE: dict[str, str] = {
    "keep": ("Keep every piece of loose furniture exactly as it is: the same "
             "sofa, chairs, tables and beds, same design, same fabric, same "
             "place. Only cushions and throws may change."),
    "restyle": ("Keep each piece of furniture where it is and keep its shape, "
                "but give it new upholstery, colour or finish that suits the "
                "new scheme."),
    "replace": ("Replace the loose furniture with new pieces that suit the "
                "scheme, sized for the room and placed where the old ones were."),
}


# What a designer from the firm would do if the client says nothing more than
# "this room, this look". Most people never write a good prompt, so everyone
# starts from this one, and whatever they do say is added to it. Fitted
# woodwork leads, because it is what the firm makes and what cannot be bought
# off a shelf from the picture.
#
# Minor changes need no building work, so the ceiling and floor are never in
# them; major changes are where those belong.
CIVIL = ("false-ceiling", "cove-light", "floor")
ROOM_WOODWORK: dict[str, tuple[str, ...]] = {
    "living": ("panelling", "tv-unit", "shelving"),
    "open-plan": ("panelling", "tv-unit", "bar-unit"),
    "studio-flat": ("panelling", "tv-unit", "storage"),
    "dining": ("panelling", "crockery-unit"),
    "bedroom": ("headboard", "storage"),
    "nursery": ("wall-colour", "storage"),
    "study": ("bookshelf", "panelling"),
    "kitchen": ("storage",),
    "utility": ("storage",),
    "bathroom": ("storage",),
    "hallway": ("panelling", "storage"),
    "stairway": ("panelling",),
    "gym": ("panelling", "storage"),
    "balcony": (),
}
_NO_CURTAINS = {"kitchen", "bathroom", "utility", "hallway", "stairway", "gym",
                "balcony"}


def preset(depth: str, room: str, style: str, focus, furniture: str) -> tuple[list[str], str]:
    """(focus, furniture) with the firm's own brief filled in where the client
    left it empty. A choice the client did make is never added to or changed,
    except that minor changes never include building work."""
    focus = tidy_focus(focus)
    furniture = (furniture or "").strip().lower()
    furniture = furniture if furniture in FURNITURE else ""
    depth = (depth or "").strip().lower()
    minor = depth == "restyle"
    if minor:
        focus = [f for f in focus if f not in CIVIL]
    if depth not in ("restyle", "renovate") or focus or furniture \
            or (style or "").strip().lower() == "brief":
        return focus, furniture
    room = (room or "").strip().lower()
    wanted = list(ROOM_WOODWORK.get(room, ("panelling", "shelving")))
    wanted += ["warm-light", "fixtures", "art"]
    if room not in _NO_CURTAINS:
        wanted += ["curtains", "rug"]
    if not minor:
        wanted += list(CIVIL)
    return tidy_focus(wanted), "replace"


# The one colour question worth asking. Everything finer is a material.
COLOURS: dict[str, str] = {
    "neutral": ("Colour: completely neutral. Whites, creams, greys, beiges and "
                "natural wood only, with no accent colour anywhere."),
    "accent": ("Colour: neutral walls and base, with one clear accent colour "
               "carried by the furniture and repeated once or twice."),
    "colourful": ("Colour: confidently colourful. Colour on a wall and on the "
                  "furniture, two or three shades that belong together."),
}


def with_colour(words: str, colour: str) -> str:
    """The client's own words, with the colour answer in front of them."""
    note = COLOURS.get((colour or "").strip().lower(), "")
    return " ".join(x for x in (note, (words or "").strip()) if x)


def custom_brief(words: str = "", focus=None, furniture: str = "",
                 materials=None, colour: str = "") -> str:
    """The Customise panel as one instruction for changing a finished design."""
    parts = []
    focus, materials = tidy_focus(focus), tidy_materials(materials)
    if focus:
        parts.append("Change or add these, each one obvious at a glance: "
                     + "; ".join(FOCUS[f] for f in focus) + ".")
    if (furniture or "").strip().lower() in FURNITURE:
        parts.append("Furniture: " + FURNITURE[furniture.strip().lower()])
    if materials:
        parts.append("Bring in these materials where they make sense, each one "
                     "clearly visible: "
                     + "; ".join(MATERIALS[m] for m in materials) + ".")
    parts.append(with_colour(words, colour))
    return " ".join(p for p in parts if p).strip()


# The studio's materials board. The page shows each as a close-up; this is what
# the pick means to whoever draws it. Ids match static/materials/<id>.jpg.
MATERIALS: dict[str, str] = {
    "calacatta-marble": "Calacatta marble, white with grey and gold veins, polished",
    "travertine": "honed beige travertine with fine linear pitting",
    "concrete": "light concrete-effect panels with small tie holes",
    "walnut": "straight-grain walnut veneer, matt lacquer",
    "oak": "natural oak with a visible cathedral grain, matt oil",
    "oak-louvre": "vertical oak louvre panels, slim slats on a dark backing",
    "fluted-panel": "finely fluted wall panels in a champagne-taupe finish",
    "wall-moulding": "classical picture-frame wall mouldings, painted",
    "white-brick": "light washed exposed brick",
    "texture-paint": "seamless greige texture paint with a soft mineral look",
    "palm-wallpaper": "a tonal palm-leaf wallpaper in warm grey-beige",
    "brushed-brass": "brushed brass",
    "black-steel": "matt black steel",
    "chrome": "polished chrome",
    "smoked-glass": "bronze smoked glass",
    "cognac-leather": "cognac aniline leather",
    "ivory-boucle": "ivory boucle fabric",
    "wine-velvet": "muted wine-red velvet",
}
MAX_MATERIALS = 3


def tidy_materials(materials) -> list[str]:
    """Known ids only, in the order picked, no repeats, at most three: more
    than that on one wall is the clutter the board exists to avoid."""
    if isinstance(materials, str):
        materials = materials.split(",")
    out: list[str] = []
    for m in materials or []:
        m = str(m).strip().lower()
        if m in MATERIALS and m not in out:
            out.append(m)
    return out[:MAX_MATERIALS]


def tidy_focus(focus) -> list[str]:
    """Only the ids this file knows, in its own order, no repeats."""
    if isinstance(focus, str):
        focus = [f.strip() for f in focus.split(",")]
    wanted = {str(f).strip().lower() for f in (focus or [])}
    return [k for k in FOCUS if k in wanted]


def focus_clause(focus, furniture: str = "", materials=None) -> str:
    """The redesign brief built from the studio's answers, or "" for none."""
    focus = tidy_focus(focus)
    furniture = (furniture or "").strip().lower()
    materials = tidy_materials(materials)
    if not focus and furniture not in FURNITURE and not materials:
        return ""
    out = ""
    if focus:
        out += ("THE CLIENT'S BRIEF. Change these, clearly and fully, so each "
                "one is obvious at a glance: " + "; ".join(FOCUS[k] for k in focus)
                + ". The fixed finishes and woodwork are the heart of this "
                "redesign: give them the most care, real materials and good "
                "detailing. Parts of the room that are not on this list stay "
                "as they are now.")
        if not {"false-ceiling", "cove-light"} & set(focus):
            out += " The ceiling stays exactly as it is."
        if "floor" not in focus:
            out += " The flooring stays exactly as it is."
    if furniture in FURNITURE:
        out += (" " if out else "") + "Furniture: " + FURNITURE[furniture]
    if materials:
        out += ((" " if out else "") + "Materials the client picked, each one "
                "clearly visible in the result: "
                + "; ".join(MATERIALS[m] for m in materials) + ".")
    return out


def build_prompt(
    style: str, extra: str = "", contents: str = "", keep: str = "",
    room: str = "", depth: str = "", plan: str = "", views: int = 0,
    focus=None, furniture: str = "", materials=None, concept: str = "",
) -> str:
    """Compose the generation prompt.

    `contents` and `keep` come from the analysis, and used to say the same
    thing twice: `contents` is what there is more than one of, so the model
    does not invent an average room of that type — two single beds come
    back as two, not folded into one double. `keep` is what the *person*
    ticked as must-stay. Only `keep` is a preservation instruction; `contents`
    used to say "none of them may be removed" unconditionally, which meant
    unticking an item's "must stay" chip did nothing — the model was still
    told, in the very next sentence, that it could not be removed. A full
    redesign that promised "genuinely different and better pieces" a few
    lines later was fighting its own prompt, which is the shape of "it just
    tidied the room" and "where's the storage I asked for": everything the
    reader had already seen was still off-limits before the redesign
    instruction or the person's own words ever got a say.

    `room` says what the room is *for*. It is separate from the style on
    purpose: a nursery is not a look, it is a set of requirements, and it needs
    to be able to be a Japandi one.
    """
    key = style.strip().lower()
    base = STYLES.get(key, style.strip())
    verb = "photographed as" if key in ("none", "brief") else "restyled in"
    full = (depth or "").strip().lower() == "renovate"
    prompt = f"Redesign this room as {base}.\n\n"
    brief_text = focus_clause(focus, furniture, materials)
    if brief_text:
        # The client said what to change, so that is the job: said first, in
        # place of the generic "change every layer" instruction, which would
        # contradict a client who wants their sofa kept.
        prompt += brief_text + "\n\n"
        if concept.strip():
            prompt += concept.strip() + "\n\n"
    elif full:
        # Said first, before the list of what must not change: a model reads
        # the opening as the job and the rest as its limits, and putting the
        # limits first made the job a polish.
        prompt += depth_clause(depth) + "\n\n"
        if plan.strip():
            prompt += plan.strip() + "\n\n"
    prompt += f"{PRESERVE}\n"

    # Before the contents, because it governs what the contents should become.
    brief = room_brief(room)
    if brief:
        prompt += f" It must work as {brief}."

    if contents.strip():
        # Descriptive, not prescriptive: this is what a plain photograph of
        # the room would show a designer, including how many of each thing
        # — not an instruction that any of it survives the redesign. What
        # must survive is `keep`, below, and only `keep`.
        prompt += (
            f"\nA plain description of the room as it is now, so nothing "
            f"here is invented or miscounted: {contents.strip()}."
        )
    if keep.strip():
        # "Keep" means the thing is still there and still works, not that it
        # is untouched. A desk may become a better desk. It may not become a
        # side table, and it may not quietly disappear — which is what happens
        # when the model is never told the desk was there.
        if full and (furniture or "").strip().lower() not in ("keep", "restyle"):
            prompt += (
                f" Keep exactly as they are: {keep.strip()}. These stay as "
                "the same pieces in the same places, and the new design is "
                "built around them. Everything else loose is replaced."
            )
        else:
            prompt += (
                f" The room must still contain {keep.strip()}. These may be "
                "restyled, replaced with better versions of the same thing, or "
                "moved slightly — but every one of them must be clearly present "
                "and usable in the result. Do not remove or substitute them."
            )
    prompt += " Tidy and uncluttered.\n\n" + PHOTO_FINISH + "\n\n" + HOUSE_STANDARD
    prompt += "\n\n" + DECOR_RESTRAINT
    if views:
        prompt += (
            "\n\nSeveral photographs are supplied. The first is the view to "
            "draw. The others show the same room from other corners as it is "
            "NOW, with its old furniture: use them only to learn the layout and "
            "what is out of frame. Do not copy the old furniture from them. "
            "Every angle shows one and the same design."
        )
    how_far = "" if full else depth_clause(depth)
    if how_far:
        prompt += f"\n\n{how_far}"

    if extra.strip():
        # Last, so a person's own words are the most recent thing read.
        prompt = f"{prompt}\n\nThe client asks: {extra.strip()}"
    return prompt


def _extract_image_ref(output: Any) -> Any:
    """Normalise Replicate's output to a single image reference."""
    if output is None:
        raise GenerationError("Inpainting model returned no output")
    if isinstance(output, dict):
        for key in ("image", "output", "images"):
            if key in output:
                return _extract_image_ref(output[key])
        raise GenerationError(f"Unrecognised generation output keys: {list(output)}")
    if isinstance(output, list):
        if not output:
            raise GenerationError("Inpainting model returned an empty list")
        return output[0]
    return output


async def _read_image(ref: Any, timeout: float) -> tuple[bytes, str | None]:
    """Return (png bytes, source url) for a URL string, FileOutput, or bytes."""
    if isinstance(ref, (bytes, bytearray)):
        return bytes(ref), None

    url = getattr(ref, "url", None) or (ref if isinstance(ref, str) else None)

    read = getattr(ref, "read", None)
    if callable(read):
        data = read()
        if asyncio.iscoroutine(data):
            data = await data
        if isinstance(data, (bytes, bytearray)):
            return bytes(data), url

    if not url:
        raise GenerationError(f"Cannot read image from {type(ref).__name__}")

    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.get(url)
        response.raise_for_status()
        return response.content, url


async def generate_with_mask(
    image: Image.Image,
    inpaint_mask: Image.Image,
    prompt: str,
    settings: Settings,
    seed: int | None = None,
) -> tuple[str, str | None]:
    """Run mask-conditioned generation. Returns (base64 png, source url).

    `inpaint_mask` must already be in the provider's convention — see
    `imaging.build_inpaint_mask` and `Settings.invert_inpaint_mask`.
    """
    if not settings.replicate_api_token:
        raise GenerationError("REPLICATE_API_TOKEN is not set")
    if image.size != inpaint_mask.size:
        raise GenerationError(
            f"image size {image.size} != mask size {inpaint_mask.size}"
        )

    payload: dict[str, Any] = {
        "prompt": prompt,
        "negative_prompt": NEGATIVE_PROMPT,
        "image": image_to_data_uri(image),
        "mask": image_to_data_uri(inpaint_mask),
        "num_inference_steps": settings.generation_steps,
        "guidance_scale": settings.generation_guidance,
    }
    if seed is not None:
        payload["seed"] = seed

    log.info("Running inpainting (%s)", settings.inpaint_model)
    try:
        output = await asyncio.wait_for(
            replicate.async_run(settings.inpaint_model, input=payload),
            timeout=settings.request_timeout_s,
        )
    except asyncio.TimeoutError as exc:
        raise GenerationError(
            f"Generation timed out after {settings.request_timeout_s}s"
        ) from exc
    except GenerationError:
        raise
    except Exception as exc:
        raise GenerationError(f"Generation call failed: {exc}") from exc

    data, url = await _read_image(
        _extract_image_ref(output), settings.request_timeout_s
    )
    return base64.b64encode(data).decode("ascii"), url


def encode_mask(mask: Image.Image) -> str:
    return image_to_base64(mask)
