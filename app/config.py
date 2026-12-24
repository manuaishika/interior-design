"""Configuration for the room-analysis + generation pipeline.

Everything that is likely to drift (hosted model slugs, thresholds, lock policy)
lives here so it can be tuned without touching pipeline code.
"""

from __future__ import annotations

import os
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

# ---------------------------------------------------------------------------
# Label taxonomy
# ---------------------------------------------------------------------------

# The closed set of categories the vision-language model is allowed to return.
# "furniture" additionally carries a free-form `name` ("sofa", "coffee table").
#
# "clutter" is deliberately separate from "furniture": real room photos are full
# of laundry, carrier bags, water bottles, loose cables and stacked paperwork. A
# renovation render is supposed to make those disappear, so they need a category
# of their own rather than being swept into "other" (which is preserved).
CATEGORIES = (
    "furniture",
    "clutter",
    "door",
    "window",
    "wall",
    "floor",
    "walkway",
    "other",
)

# Lock profiles decide which categories survive generation untouched.
#
# Both profiles pin the four categories from the spec:
#   locked   -> door, window, walkway
#   unlocked -> furniture, floor ("open floor space")
#
# They differ only in how much benefit of the doubt they give a region:
#
#   "renovate"  full redesign. Strip everything that is not structure. An
#               unidentified region gets regenerated, because leaving frozen
#               islands scattered through a full renovation looks worse than
#               re-imagining them.
#   "restyle"   conservative. An unidentified region is preserved. Use when the
#               room should stay recognisably itself.
#
# `wall` is unlocked in both: repainting is a core interior-design edit, and
# locking walls would freeze the largest surface in most rooms.
LOCK_PROFILES: dict[str, dict[str, bool]] = {
    "renovate": {
        "furniture": False,
        "clutter": False,
        "door": True,
        "window": True,
        "wall": False,
        "floor": False,
        "walkway": True,
        "other": False,
    },
    "restyle": {
        "furniture": False,
        "clutter": False,
        "door": True,
        "window": True,
        "wall": False,
        "floor": False,
        "walkway": True,
        "other": True,
    },
}

DEFAULT_PROFILE = "renovate"

# Backwards-compatible alias for the active default profile.
LOCK_POLICY = LOCK_PROFILES[DEFAULT_PROFILE]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- credentials -------------------------------------------------------
    replicate_api_token: str = ""
    openai_api_key: str = ""
    # Reads a room free; drawing one needs billing. aistudio.google.com/apikey
    google_api_key: str = ""

    # --- backend -----------------------------------------------------------
    # "hosted" calls Replicate + OpenAI and needs two paid accounts.
    # "free"   calls Google AI Studio for both halves on a no-card key.
    # "local"  runs open-weight models in-process and needs a GPU.
    #
    # Left unset this resolves itself from whichever keys are present, so a
    # deploy needs one environment variable rather than two that must agree.
    backend: str = ""

    # --- the free path -----------------------------------------------------
    # gemini-2.5-flash was retired for new API keys in 2026 ("no longer
    # available to new users"), so this tracks a current one. The
    # `gemini-flash-latest` alias exists but has been seen returning 503
    # ("high demand") while dated models answer fine, so pin a version.
    google_vision_model: str = "gemini-3.6-flash"
    # Image generation on the Gemini API is NOT on the free tier any more —
    # Google set `generate_content_free_tier_requests` to 0 for every image
    # model, so this half returns HTTP 429 until billing is enabled on the
    # Google Cloud project (a card, pay-as-you-go, ~$0.04/image — but no ID
    # check, unlike the GPT Image models). gemini-2.5-flash-image is also
    # retired for new keys; this is its current successor.
    google_image_model: str = "gemini-3.1-flash-image"

    # --- accounts ----------------------------------------------------------
    # Postgres in production, a file on disk otherwise. On a free Render web
    # service the filesystem is wiped on every deploy, so set this before
    # anybody real signs up or their designs go with it.
    database_url: str = ""
    # Continue with Google. Made at console.cloud.google.com; leave blank and
    # the button simply does not appear.
    google_client_id: str = ""
    google_client_secret: str = ""

    # --- the business behind it -------------------------------------------
    # Where a finished design sends people: a WhatsApp number in
    # international form (971501234567 — any spaces or "+" are stripped).
    # Blank and the button does not appear.
    whatsapp_number: str = ""
    # --- paid plans (Dodo Payments) -----------------------------------------
    # All six or nothing: see payments.configured. "test" takes test cards only.
    dodo_mode: str = "test"
    dodo_api_key: str = ""
    dodo_webhook_key: str = ""
    dodo_pro_monthly: str = ""
    dodo_pro_yearly: str = ""
    dodo_plus_monthly: str = ""
    dodo_plus_yearly: str = ""

    # Named in the message WhatsApp opens with, nowhere else.
    business_name: str = "Eleganza Interiors"
    # What the cost estimate is priced in, and for where. A budget in rupees
    # at Indian labour rates is not an estimate for a flat in Dubai; it is a
    # wrong number that looks like a right one. The page never names the
    # city — this only steers the figures.
    currency: str = "AED"
    market: str = "Dubai, UAE"

    # --- the door ----------------------------------------------------------
    # Set a code and the studio asks for it before spending anything. Leave it
    # blank and there is no door, which is what local development wants.
    studio_access_code: str = ""
    # A stranger with no account at all and nothing set above walks straight
    # through auth.guard — that is the point of a free demo. Without a cap
    # here, though, "free demo" and "unmetered key" are the same sentence.
    # Identified by IP, the only thing an anonymous request carries; see
    # store.Usage. A signed-in account's own limit is TIERS[...]["daily"].
    # Six is two full runs of three: enough to see it work, then a free account.
    # The page does not advertise it. Nothing drawn this way is saved.
    anon_daily_designs: int = 6
    # Reading /api/feedback needs this exact value as ?key=. Blank — the
    # default — means the endpoint always 404s: unlike studio_access_code,
    # where blank opens the door, blank here keeps it shut, because what it
    # guards is what real people said about their own rooms.
    feedback_key: str = ""
    # Set this and sessions survive a restart. Leave it and they do not, which
    # is the safe direction to fail.
    session_secret: str = ""

    # --- keyless (local) models ---------------------------------------------
    # One ADE20K segmentation model replaces both SAM2 and the VLM: its class
    # list already names walls, floors, doors, windows and furnishings.
    local_seg_model: str = "nvidia/segformer-b4-finetuned-ade-512-512"
    local_inpaint_model: str = "runwayml/stable-diffusion-inpainting"
    # SD 1.x inpainting is trained at 512; generating larger produces mush.
    local_generation_size: int = 512

    # --- hosted models -----------------------------------------------------
    # SAM2 in automatic-mask-generation mode. Unpinned so Replicate resolves the
    # latest version; pin to "meta/sam-2:<version-sha>" for reproducibility.
    sam2_model: str = "meta/sam-2"

    # Vision-language model used to label each mask. Note: the original
    # "gpt-4-vision-preview" ("GPT-4V") checkpoint has been retired by OpenAI;
    # gpt-4o is its current vision-capable successor and speaks the same
    # image_url message format.
    vlm_model: str = "gpt-4o"

    # Mask-conditioned (inpainting) image generation.
    inpaint_model: str = "stability-ai/stable-diffusion-inpainting"

    # OpenAI's own image editor. It takes a mask, which is what lets one
    # OpenAI key hold the doors in place with no Replicate account at all.
    #
    # Blank means "newest this account can see" — see openai_images.IMAGE_MODELS,
    # which tries gpt-image-2.5-sunburst first (the edit-optimised model: "choose
    # Sunburst for workflows where editing precision matters most") and falls
    # back toward gpt-image-1 if an account cannot see the newer ones. Set this
    # to pin one model instead of the chain. All of them sit behind the same
    # one-time API Organization Verification (an ID check) — a funded key is
    # not enough on its own; verified, we confirmed end-to-end on a live key.
    openai_image_model: str = ""

    # --- what a tier is allowed -------------------------------------------
    # Image cost is charged in tokens, so quality is a dial and not a label:
    # the published range per 1024x1024 runs from about $0.006 at "low" to
    # about $0.211 at "max", a factor of thirty-five. Sending nothing meant
    # every render used the expensive default and nobody had chosen it.
    #
    # Quality and count together are the whole ladder the pricing page sells.
    #
    # This is now only the fallback for a session with no account at all — a
    # code-only visitor admitted by STUDIO_ACCESS_CODE, who is nobody in
    # particular (see auth.py). A signed-in account's tier lives on
    # store.User.tier instead, so two people signed into the same
    # deployment can be on different plans; see main._tier_for.
    tier: str = "free"

    # --- SAM2 tuning -------------------------------------------------------
    sam2_points_per_side: int = 32
    sam2_pred_iou_thresh: float = 0.88
    sam2_stability_score_thresh: float = 0.95

    # --- mask filtering ----------------------------------------------------
    # SAM2's automatic mode happily returns 100+ masks on a busy room photo, and
    # every one of them would cost a VLM call. Filter hard before labeling.
    min_mask_area_frac: float = 0.004  # drop specks below 0.4% of the image
    max_mask_area_frac: float = 0.95   # drop the "whole image" mask
    max_masks: int = 24                # label at most N masks, largest first
    dedupe_iou_thresh: float = 0.80    # collapse near-duplicate masks

    # --- labeling ----------------------------------------------------------
    label_concurrency: int = 6
    crop_padding_frac: float = 0.12    # context padding around each crop

    # --- inpainting mask ---------------------------------------------------
    # Grow locked regions by this many pixels before generation. Diffusion
    # models bleed across mask boundaries, so a small cushion keeps door frames
    # and window reveals genuinely intact.
    locked_dilation_px: int = 12
    # Hand the generator a mask, or let it edit the whole photograph.
    #
    # A mask says "replace everything I have left open", and everything except
    # the doors and windows is left open — so the desk, the television and the
    # wardrobe were erased and reinvented, a cupboard came back as a doorway,
    # and a one-bed room came back with two beds. A strong editing model does
    # better with the whole picture plus words describing what must survive,
    # which is what ChatGPT does with the same photograph and the same account.
    #
    # Kept as a switch because a mask is the right tool for weaker inpainting
    # models, which is what the Replicate path still uses.
    # Look at each finished design next to the original and redraw it once if
    # it broke a hard rule (camera moved, door added, second bed, or a full
    # redesign that mostly kept the old furniture). One extra vision call per
    # design, plus one extra drawing when it fails. SELF_CHECK=false turns it off.
    self_check: bool = True
    use_inpaint_mask: bool = False

    # Most Stable-Diffusion inpainting endpoints treat WHITE as "repaint this".
    # Set to True for endpoints using the opposite convention.
    invert_inpaint_mask: bool = False

    # --- generation --------------------------------------------------------
    # How many design options to render per request. Each is a separate call to
    # the generator, run concurrently, differing by seed.
    default_variants: int = 2
    max_variants: int = 4
    generation_steps: int = 30
    generation_guidance: float = 7.5

    # --- misc --------------------------------------------------------------
    request_timeout_s: float = 180.0
    max_upload_bytes: int = 20 * 1024 * 1024
    # Longest edge the uploaded photo is resized to before analysis.
    max_image_edge: int = 1536


# What each tier gets. The names match the pricing page, because a plan that
# promises "better designs" and delivers identical ones is a refund waiting to
# happen.

# "daily" is how many designs the account can draw in a UTC day, checked
# against store.Usage — None means uncapped, which is the paid tiers today:
# their cost per run is already bounded by quality and variants above, and
# nobody is on one without a card behind it. Free is the tier a stranger
# reaches with no card at all, which is exactly where an unmetered key
# turns into an open bill.
TIERS: dict[str, dict] = {
    "free":     {"quality": "medium", "variants": 3, "label": "Free", "daily": 20},
    # What the pricing page sells. Set by app/payments.py, never by hand.
    "pro":      {"quality": "high",   "variants": 3, "label": "Pro", "daily": 60},
    "plus":     {"quality": "xhigh",  "variants": 3, "label": "Plus", "daily": 150},
    "room":     {"quality": "high",   "variants": 3, "label": "One Room", "daily": None},
    "home":     {"quality": "high",   "variants": 4, "label": "Whole Home", "daily": None},
    "studio":   {"quality": "xhigh",  "variants": 4, "label": "Studio", "daily": None},
}
DEFAULT_TIER = "free"


def tier_of(tier: str | None) -> dict:
    """What a tier is allowed. `tier` is the resolved value for *this
    request* — a signed-in account's own `store.User.tier`, or
    `Settings.tier` for a session with no account — never Settings on its
    own, or every account would be on the same plan again."""
    return TIERS.get((tier or "").strip().lower(), TIERS[DEFAULT_TIER])


def resolve_backend(settings: Settings) -> str:
    """Which engine actually runs, given the keys that exist.

    An explicit BACKEND always wins. Otherwise: the paid pair if it is there,
    then the free key, then the paid path anyway so the error message names
    the key that is missing rather than silently doing nothing.

    Auto-resolving matters because the commonest way to deploy this wrong is
    to paste a key and forget the flag that turns its engine on.
    """
    chosen = (settings.backend or "").strip().lower()
    if chosen:
        return chosen
    if settings.openai_api_key and settings.replicate_api_token:
        return "hosted"
    # An OpenAI key on its own is enough for the whole job: GPT-4o finds the
    # structure, gpt-image-2.5 repaints around a mask made from it. Coarser than
    # SAM2's outlines, but the lock is enforced rather than requested.
    if settings.openai_api_key:
        return "openai"
    if settings.google_api_key:
        return "free"
    return "hosted"


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    # The SDKs read these from the environment rather than from us.
    if settings.replicate_api_token:
        os.environ.setdefault("REPLICATE_API_TOKEN", settings.replicate_api_token)
    return settings


def resolve_profile(profile: str | None) -> dict[str, bool]:
    """Look up a lock profile by name, falling back to the default."""
    return LOCK_PROFILES.get((profile or DEFAULT_PROFILE).strip().lower(),
                             LOCK_PROFILES[DEFAULT_PROFILE])


def is_locked(category: str, profile: str | None = None) -> bool:
    """Lock decision for a category, defaulting to locked when unknown.

    An unknown category is always locked regardless of profile: the profiles
    only speak for categories they actually list.
    """
    return resolve_profile(profile).get(category, True)
