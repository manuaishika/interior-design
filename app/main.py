"""FastAPI surface for the interior-design prototype.

Endpoints:
    GET  /                 the site: hero, studio (upload -> style -> generate),
                           method, gallery
    GET  /api/styles       available style presets
    POST /api/analyze      upload -> structured room JSON (analysis only)
    POST /api/generate     upload + style -> generated image AND room JSON
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import os
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.exc import OperationalError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import auth, catalogue, google_login, payments, store
from .openai_images import image_models as openai_images_chain
from urllib.parse import quote, unquote

from .config import (DEFAULT_TIER, LOCK_PROFILES, Settings, TIERS,
                     get_settings, resolve_backend)
from .generation import (RETIRED_STYLES, STYLES, GenerationError, custom_brief,
                         preset, tidy_materials, with_colour)
from .imaging import load_mask
from .models import AnalyzeResponse, GenerateResponse
from .pipeline import analyze_room, edit_design, prepare_image, run_pipeline
from .reading import NotARoomError, ReadingError, discuss, read_room
from .segmentation import SegmentationError

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

app = FastAPI(title="AI Interior Design", version="0.2.0")

# The published site and the engine live on different hosts: the page is a
# stable URL the studio owns, the engine is wherever a GPU happens to be that
# day. The browser blocks that call unless the engine says it is allowed.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"https?://.*",
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# A client's own photos, when they sent a folder of JPEGs rather than a
# website — see catalogue.CATALOG_IMAGES_DIR and data/README.md. Created
# eagerly so the mount never fails on a deploy that has not imported a
# catalogue with local photos yet.
# Vercel's disk is read-only, so there it cannot be made. That must not stop
# the site from starting: with no folder there are no such photos to serve.
try:
    catalogue.CATALOG_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    log.info("Read-only disk: no local catalogue photos on this host")
app.mount(catalogue.CATALOG_IMAGES_URL_PREFIX,
         StaticFiles(directory=catalogue.CATALOG_IMAGES_DIR, check_dir=False),
         name="catalog-images")


def _parse_ids(raw: str | None) -> set[str]:
    """Parse a comma-separated mask_id list from a form field."""
    if not raw:
        return set()
    return {part.strip() for part in raw.split(",") if part.strip()}


async def _read_upload(photo: UploadFile, settings: Settings) -> bytes:
    if photo.content_type and not photo.content_type.startswith("image/"):
        raise HTTPException(400, f"Expected an image, got {photo.content_type}")
    data = await photo.read()
    if not data:
        raise HTTPException(400, "Uploaded file is empty")
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(
            413,
            f"Image is {len(data) / 1e6:.1f} MB; limit is "
            f"{settings.max_upload_bytes / 1e6:.0f} MB",
        )
    return data


@app.get("/", include_in_schema=False)
async def index():
    """The site. The studio section posts back to the endpoints below."""
    page = STATIC_DIR / "showcase.html"
    if not page.is_file():
        raise HTTPException(404, "UI not installed")
    return FileResponse(page)


@app.on_event("startup")
async def _open_the_books() -> None:
    """Tables are created on boot rather than by a migration step.

    There is one schema and no history to migrate, and a deploy that needs a
    second manual command is a deploy somebody eventually forgets to finish.
    When the schema starts changing under real users, this is the line that
    becomes Alembic.
    """
    settings = get_settings()
    store.configure(settings.database_url)
    try:
        await store.create_tables()
    except Exception as exc:        # noqa: BLE001 — see below
        # A database that is down (suspended, restarting, wrong URL) used to
        # stop the whole site from booting, so even the home page and the
        # health check were gone. Boot anyway, say so in the log, and keep
        # trying in the background; requests that need the database get a
        # plain 503 meanwhile (see _database_down).
        log.error("Database not reachable at startup (%s); retrying", exc)
        _TABLE_RETRY.append(asyncio.create_task(_create_tables_when_possible()))


_TABLE_RETRY: list[asyncio.Task] = []


async def _create_tables_when_possible(every: float = 30.0) -> None:
    while True:
        await asyncio.sleep(every)
        try:
            await store.create_tables()
        except Exception as exc:    # noqa: BLE001
            log.warning("Database still not reachable (%s)", exc)
        else:
            log.info("Database reachable; tables are ready")
            return


@app.exception_handler(OperationalError)
async def _database_down(request: Request, exc: OperationalError):
    log.error("Database error on %s: %s", request.url.path, exc)
    return JSONResponse(
        {"detail": "Saving and sign-in are unavailable for a moment. "
                   "Please try again shortly."}, status_code=503)


@app.exception_handler(Exception)
async def _anything_else(request: Request, exc: Exception):
    """An unexpected error on an API route used to come back as the plain text
    "Internal Server Error", which the page tried to read as JSON and showed as
    "Unexpected token 'I'". Say it properly instead, and log the real cause."""
    log.exception("Unhandled error on %s", request.url.path)
    return JSONResponse(
        {"detail": "Something went wrong on our side. Please try again in a moment."},
        status_code=500)


@app.get("/privacy", include_in_schema=False)
async def privacy():
    return _legal("privacy.html")


@app.get("/terms", include_in_schema=False)
async def terms():
    return _legal("terms.html")


def _legal(name: str):
    page = STATIC_DIR / name
    if not page.is_file():
        raise HTTPException(404, "Not found")
    return FileResponse(page)


@app.on_event("shutdown")
async def _close_the_books() -> None:
    for task in _TABLE_RETRY:
        task.cancel()
    await store.dispose()


def _media_type(data: bytes) -> str:
    """What this actually is, rather than what it used to be.

    Designs are stored as JPEG now and older rows are still PNG, so the two
    magic numbers decide — a PNG served as a JPEG downloads with the wrong
    extension and some viewers refuse it outright.
    """
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    return "application/octet-stream"


def _build_marker() -> str:
    """The short commit hash actually running, or "" if there is no way to
    know one. RENDER_GIT_COMMIT is set by Render itself, with no
    configuration — the full SHA of whatever commit this build was built
    from. This exists because "is the thing I just pushed actually live"
    was, until now, a question nobody could answer except by trusting that
    a deploy happened — checked here instead of guessed at.
    """
    commit = os.environ.get("RENDER_GIT_COMMIT", "")
    return commit[:7]


@app.get("/api/health")
async def health():
    """What this deployment can actually do, right now.

    The page reads `can_read` and `can_draw` to decide what to offer, and
    `engine` to say so out loud. Guessing from key names would go wrong the
    moment a second engine existed, so the resolution happens in one place
    and is reported rather than inferred.
    """
    settings = get_settings()
    engine = resolve_backend(settings)

    if engine == "free":
        can_read = can_draw = bool(settings.google_api_key)
        models = {"reading": settings.google_vision_model,
                  "drawing": settings.google_image_model}
    elif engine == "openai":
        can_read = can_draw = bool(settings.openai_api_key)
        models = {"reading": settings.vlm_model,
                  "structure": settings.vlm_model,
                  "drawing": openai_images_chain(settings)[0]}
    elif engine == "local":
        can_read = can_draw = True
        models = {"reading": settings.local_seg_model,
                  "drawing": settings.local_inpaint_model}
    else:
        can_read = bool(settings.openai_api_key)
        can_draw = bool(settings.replicate_api_token)
        models = {"segmentation": settings.sam2_model,
                  "labeling": settings.vlm_model,
                  "generation": settings.inpaint_model}

    # The free path has never had a mask: the lock is asked for, not enforced.
    # The openai path used to always mask, but a mask on a strong editing
    # model turned out to be a demolition order for everything that was not a
    # door or window — the desk, the television, the wardrobe — so it is only
    # sent when USE_INPAINT_MASK asks for it. hosted and local always mask;
    # their generators are weak inpainting models that need to be told where
    # to look, so a mask is the right tool there rather than the wrong one.
    locks_are_enforced = {
        "free": False,
        "openai": settings.use_inpaint_mask,
        "hosted": True,
        "local": True,
    }.get(engine, True)

    return {
        "status": "ok",
        "engine": engine,
        "locks_are_enforced": locks_are_enforced,
        "replicate_configured": bool(settings.replicate_api_token),
        "openai_configured": bool(settings.openai_api_key),
        "google_configured": bool(settings.google_api_key),
        "can_read": can_read,
        "can_draw": can_draw,
        "models": models,
        "build": _build_marker(),
    }


def _land(request: Request, response: Response, settings: Settings,
          user_id: int) -> None:
    token, max_age = auth.issue(settings, user_id)
    auth.set_cookie(response, token, max_age, secure=auth.over_https(request))


def _card(user) -> dict:
    return {"email": user.email, "name": user.name,
            "google": bool(user.google_id), "tier": user.tier,
            "kind": user.kind or "customer", "company": user.company or ""}


def _tier_card(tier: str) -> dict:
    key = (tier or "").strip().lower()
    if key not in TIERS:
        key = DEFAULT_TIER
    info = TIERS[key]
    return {"id": key, "label": info["label"], "quality": info["quality"],
            "variants": info["variants"]}


async def _tier_for(request: Request, settings: Settings) -> str:
    """The tier that actually governs this request.

    A signed-in account's own `store.User.tier`, so two people signed into
    the same deployment can be on different plans — the gap TODO.md #4
    closed. `Settings.tier` is only the fallback for a session with no
    account at all: a code-only visitor let in by STUDIO_ACCESS_CODE, who
    is admitted but nobody in particular (see auth.py) and so has nowhere
    to keep a tier of their own.
    """
    who = auth.current_user_id(request, settings)
    if who is None:
        return settings.tier
    try:
        async with store.session() as db:
            user = await store.by_id(db, who)
            return (user.tier if user else None) or settings.tier
    except Exception as exc:        # noqa: BLE001 — the plan lookup must not stop a design
        log.error("Could not read the account's plan (%s); using the default", exc)
        return settings.tier


async def _credit(key: str, n: int) -> None:
    """Count designs against today's allowance. A design that was drawn is
    handed over even if the meter cannot be written to."""
    try:
        async with store.session() as db:
            await store.bump_usage(db, key, n)
    except Exception as exc:        # noqa: BLE001
        log.error("Could not record %d design(s) for %s (%s)", n, key, exc)


async def _usage_gate(request: Request, settings: Settings, tier: str) -> str:
    """Refuses a request once its identity has spent today's designs.

    auth.guard only asks "is this deployment open" — with no access code
    set, that is anyone, no account required, which is the point of a free
    demo. Without a daily cap behind it, "free demo" and "unmetered key" are
    the same sentence. A signed-in account is metered against its own tier
    (TIERS[...]["daily"]); a stranger with none is metered by IP, the only
    identity an anonymous request carries, at settings.anon_daily_designs.
    Returns the identity key, for the caller to credit after a real design
    actually comes back — a request that fails before drawing anything must
    not cost the person any of their quota.
    """
    who = auth.current_user_id(request, settings)
    if who is None:
        key, limit, plan = f"ip:{auth.client_ip(request)}", settings.anon_daily_designs, None
    else:
        key, plan = f"user:{who}", _tier_card(tier)
        limit = TIERS.get(plan["id"], TIERS[DEFAULT_TIER])["daily"]
    # Nothing to check it against: fail open rather than 500 every design
    # because the meter itself is unreachable. Same call store.catalogue
    # makes when it is not configured — a soft limit should not become a
    # hard outage.
    if limit is None or not store.is_configured():
        return key
    try:
        async with store.session() as db:
            used = await store.usage_today(db, key)
    except Exception as exc:        # noqa: BLE001 — see the comment above: fail open
        log.error("Could not read today's usage (%s); letting the request through", exc)
        return key
    if used < limit:
        return key
    if plan is None:
        raise HTTPException(
            429, "You have used your free tries for today. Sign in, it is free, "
                 "to keep drawing and to save your designs.")
    raise HTTPException(
        429, f"That's today's {limit} designs on the {plan['label']} plan. "
             "Upgrade for more, or come back tomorrow.")


@app.get("/api/session")
async def session_state(request: Request):
    """Who is signed in, and what this deployment lets a stranger do."""
    settings = get_settings()
    who = auth.current_user_id(request, settings)
    account = None
    if who is not None:
        async with store.session() as db:
            user = await store.by_id(db, who)
            account = _card(user) if user else None
    tier = account["tier"] if account else settings.tier
    return {
        "required": auth.required(settings),
        "signed_in": auth.signed_in(request, settings),
        "account": account,
        "google_available": google_login.configured(settings),
        "tier": _tier_card(tier),
        "contact": _contact(settings),
        "payments": payments.configured(settings),
    }


def _contact(settings) -> dict | None:
    """Where a finished design sends people, or nothing if nobody is set to
    answer. Digits only: wa.me takes 971501234567, not +971 50 123 4567."""
    number = "".join(ch for ch in settings.whatsapp_number if ch.isdigit())
    if not number:
        return None
    return {"whatsapp": number, "business": settings.business_name}


def _site(request: Request) -> str:
    scheme = "https" if auth.over_https(request) else request.url.scheme
    return f"{scheme}://{request.url.netloc}"


async def _payer(request: Request, settings: Settings, db):
    if not payments.configured(settings):
        raise HTTPException(503, "Paid plans are not open yet.")
    who = auth.current_user_id(request, settings)
    user = await store.by_id(db, who) if who is not None else None
    if user is None:
        raise HTTPException(401, "Sign in first, so the plan goes on your account.")
    return user


@app.post("/api/checkout")
async def checkout(request: Request, plan: str = Form(...), period: str = Form("month")):
    """The address of Dodo's payment page for one plan."""
    settings = get_settings()
    if plan not in payments.PLANS or period not in payments.PERIODS:
        raise HTTPException(400, "Choose Pro or Plus.")
    async with store.session() as db:
        user = await _payer(request, settings, db)
        if user.tier in payments.PLANS and user.sub_id:
            # A second checkout would bill them twice.
            raise HTTPException(409, "You already have a plan. Use Manage plan to change it.")
        try:
            url = await payments.checkout_url(
                settings, user, plan, period, _site(request) + "/?paid=1#/pricing")
        except payments.PaymentError as exc:
            raise HTTPException(502, str(exc)) from exc
    return {"url": url}


@app.post("/api/billing")
async def billing(request: Request):
    """The address of the page where someone changes or cancels their plan."""
    settings = get_settings()
    async with store.session() as db:
        user = await _payer(request, settings, db)
        if not user.customer_id:
            raise HTTPException(404, "There is no paid plan on this account.")
        try:
            return {"url": await payments.portal_url(settings, user.customer_id)}
        except payments.PaymentError as exc:
            raise HTTPException(502, str(exc)) from exc


@app.post("/api/webhooks/dodo", include_in_schema=False)
async def dodo_webhook(request: Request):
    """Dodo telling us a plan started, renewed or ended. Signed, or refused.
    A database error is left to become a 500, so Dodo sends it again."""
    settings = get_settings()
    if not payments.configured(settings):
        raise HTTPException(404)
    body = await request.body()
    if len(body) > 256 * 1024 or not payments.verify(settings.dodo_webhook_key, request.headers, body):
        raise HTTPException(401, "Bad signature")
    try:
        event = json.loads(body)
    except ValueError as exc:
        raise HTTPException(400, "Not JSON") from exc
    if not isinstance(event, dict):
        raise HTTPException(400, "Not an event")
    async with store.session() as db:
        did = await payments.apply(db, settings, event)
    log.info("Dodo %s: %s", event.get("type"), did)
    return {"received": True}


@app.post("/api/signup")
async def signup(request: Request, response: Response,
                 email: str = Form(...), password: str = Form(...),
                 name: str = Form(""), kind: str = Form("customer"),
                 company: str = Form("")):
    settings = get_settings()
    if kind not in store.ACCOUNT_KINDS:
        raise HTTPException(400, "Choose customer or firm.")
    if not name.strip():
        raise HTTPException(400, "Tell us your name.")
    if kind == "firm" and not company.strip():
        raise HTTPException(400, "Tell us your company's name.")
    if len(password) < 8:
        raise HTTPException(400, "Use at least 8 characters.")
    if "@" not in email or "." not in email.split("@")[-1]:
        raise HTTPException(400, "That does not look like an email address.")
    async with store.session() as db:
        try:
            user = await store.sign_up(db, email, password, name, kind, company)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        card = _card(user)
        user_id = user.id
    _land(request, response, settings, user_id)
    return {"signed_in": True, "account": card}


@app.post("/api/login")
async def login(request: Request, response: Response,
                email: str = Form(""), password: str = Form(""),
                code: str = Form("")):
    """Two doors, one endpoint.

    An email and password signs you into an account. The access code, where a
    deployment sets one, only opens the studio — it makes you admitted but
    nobody in particular, which is why it cannot save anything.
    """
    settings = get_settings()

    if email:
        async with store.session() as db:
            user = await store.sign_in(db, email, password)
            if user is None:
                raise HTTPException(401, "That email and password do not match.")
            card, user_id = _card(user), user.id
        _land(request, response, settings, user_id)
        return {"signed_in": True, "account": card}

    if not auth.required(settings):
        return {"signed_in": True, "account": None}
    if not auth.matches(code, settings):
        raise HTTPException(401, "That code is not right.")
    token, max_age = auth.issue(settings)
    auth.set_cookie(response, token, max_age, secure=auth.over_https(request))
    return {"signed_in": True, "account": None}


@app.post("/api/logout")
async def logout(response: Response):
    auth.clear_cookie(response)
    return {"signed_in": False}


# --- Continue with Google ----------------------------------------------

def _redirect_uri(request: Request) -> str:
    """Must match, character for character, what is registered with Google."""
    return _site(request) + "/api/auth/google/callback"


@app.get("/api/auth/google")
async def google_start(request: Request, kind: str = "customer",
                       company: str = ""):
    settings = get_settings()
    if not google_login.configured(settings):
        raise HTTPException(503, "Google sign-in is not set up on this server.")

    state = google_login.new_state()
    response = RedirectResponse(
        google_login.start_url(settings, _redirect_uri(request), state))
    # The state travels to Google in the URL and is kept here to be compared on
    # the way back. That is what stops somebody else's sign-in being replayed
    # at you to land you in their account.
    response.set_cookie(google_login.STATE_COOKIE, state, max_age=600,
                        httponly=True, samesite="lax",
                        secure=auth.over_https(request), path="/")
    # Who they said they are, kept for the callback. It only ever applies when
    # this sign-in creates a new account; an existing one is left as it is.
    who = json.dumps({"kind": store.tidy_kind(kind), "company": company[:160]})
    response.set_cookie("sd_google_who", quote(who), max_age=600,
                        httponly=True, samesite="lax",
                        secure=auth.over_https(request), path="/")
    return response


@app.get("/api/auth/google/callback")
async def google_callback(request: Request, code: str = "", state: str = "",
                          error: str = ""):
    settings = get_settings()
    expected = request.cookies.get(google_login.STATE_COOKIE)

    def back(message: str = "") -> RedirectResponse:
        # Always land back on the site. A person who cancelled a sign-in should
        # see the studio again, not a JSON error page.
        target = "/#/studio"
        if message:
            target = "/?auth_error=" + quote(message) + "#/studio"
        out = RedirectResponse(target, status_code=303)
        out.delete_cookie(google_login.STATE_COOKIE, path="/")
        return out

    if error:
        return back("Google sign-in was cancelled.")
    if not code or not state or not expected:
        return back("That sign-in link had expired. Try again.")
    if not hmac.compare_digest(state, expected):
        return back("That sign-in link did not match. Try again.")

    try:
        profile = await google_login.exchange(settings, code,
                                              _redirect_uri(request))
    except google_login.GoogleLoginError as exc:
        log.warning("Google sign-in failed: %s", exc)
        return back(str(exc))

    try:
        who = json.loads(unquote(request.cookies.get("sd_google_who", "") or "{}"))
    except ValueError:
        who = {}
    async with store.session() as db:
        user = await store.from_google(db, profile["google_id"],
                                       profile["email"], profile["name"],
                                       str(who.get("kind", "customer")),
                                       str(who.get("company", "")))
        user_id = user.id

    out = back()
    out.delete_cookie("sd_google_who", path="/")
    _land(request, out, settings, user_id)
    return out


# --- designs somebody kept ---------------------------------------------

@app.get("/api/designs")
async def list_designs(request: Request):
    settings = get_settings()
    who = auth.require_user(request, settings)
    async with store.session() as db:
        rows = await store.designs_for(db, who)
        return {"designs": [
            {"id": d.id, "title": d.title, "room": d.room, "style": d.style,
             "note": d.note, "created_at": d.created_at.isoformat(),
             "url": f"/api/designs/{d.id}/image"}
            for d in rows
        ]}


@app.post("/api/designs")
async def keep_design(request: Request, image: UploadFile = File(...),
                      title: str = Form(""), room: str = Form(""),
                      style: str = Form(""), note: str = Form(""),
                      conversation_id: int | None = Form(None)):
    settings = get_settings()
    who = auth.require_user(request, settings)
    data = await _read_upload(image, settings)
    async with store.session() as db:
        # Only hang this off a thread that is actually the caller's — an id
        # for somebody else's conversation is ignored rather than trusted,
        # the same way a design_id from someone else's collection is.
        conv_id = None
        if conversation_id is not None:
            conv = await store.conversation_for(db, who, conversation_id)
            conv_id = conv.id if conv else None
        design = await store.save_design(db, who, data, title=title, room=room,
                                         style=style, note=note,
                                         conversation_id=conv_id)
        design_id = design.id
    return {"id": design_id, "url": f"/api/designs/{design_id}/image"}


# --- conversations, so a thread survives closing the tab ----------------

def _conversation_card(c: "store.Conversation") -> dict:
    return {"id": c.id, "title": c.title, "room": c.room, "style": c.style,
            "created_at": c.created_at.isoformat(),
            "updated_at": c.updated_at.isoformat()}


@app.get("/api/conversations")
async def list_conversations(request: Request):
    settings = get_settings()
    who = auth.require_user(request, settings)
    async with store.session() as db:
        rows = await store.conversations_for(db, who)
        return {"conversations": [_conversation_card(c) for c in rows]}


@app.post("/api/conversations")
async def start_conversation(request: Request, photo: UploadFile = File(...),
                             room: str = Form(""), style: str = Form(""),
                             first_message: str = Form("")):
    settings = get_settings()
    who = auth.require_user(request, settings)
    data = await _read_upload(photo, settings)
    async with store.session() as db:
        conv = await store.start_conversation(
            db, who, data, room=room, style=style, first_message=first_message)
        return {"id": conv.id, "title": conv.title}


@app.get("/api/conversations/{conversation_id}")
async def get_conversation(request: Request, conversation_id: int):
    settings = get_settings()
    who = auth.require_user(request, settings)
    async with store.session() as db:
        conv = await store.conversation_for(db, who, conversation_id)
        if conv is None:
            raise HTTPException(404, "No such conversation.")
        messages = await store.messages_for(db, conversation_id)
        designs = await store.designs_for_conversation(db, conversation_id)
        return {
            **_conversation_card(conv),
            "photo_url": f"/api/conversations/{conversation_id}/photo",
            "messages": [
                {"role": m.role, "content": m.content,
                 "created_at": m.created_at.isoformat()}
                for m in messages
            ],
            "designs": [
                {"id": d.id, "title": d.title, "room": d.room,
                 "style": d.style, "note": d.note,
                 "created_at": d.created_at.isoformat(),
                 "url": f"/api/designs/{d.id}/image"}
                for d in designs
            ],
        }


@app.get("/api/conversations/{conversation_id}/photo")
async def conversation_photo(request: Request, conversation_id: int):
    settings = get_settings()
    who = auth.require_user(request, settings)
    async with store.session() as db:
        conv = await store.conversation_for(db, who, conversation_id)
        if conv is None:
            raise HTTPException(404, "No such conversation.")
        return Response(conv.photo, media_type=_media_type(conv.photo))


@app.patch("/api/conversations/{conversation_id}")
async def rename_conversation_endpoint(request: Request, conversation_id: int,
                                       title: str = Form(...)):
    settings = get_settings()
    who = auth.require_user(request, settings)
    async with store.session() as db:
        conv = await store.rename_conversation(db, who, conversation_id, title)
        if conv is None:
            raise HTTPException(404, "No such conversation.")
        return _conversation_card(conv)


@app.delete("/api/conversations/{conversation_id}")
async def drop_conversation(request: Request, conversation_id: int):
    settings = get_settings()
    who = auth.require_user(request, settings)
    async with store.session() as db:
        if not await store.delete_conversation(db, who, conversation_id):
            raise HTTPException(404, "No such conversation.")
    return {"deleted": conversation_id}


@app.get("/api/designs/{design_id}/image")
async def design_image(request: Request, design_id: int):
    settings = get_settings()
    who = auth.require_user(request, settings)
    async with store.session() as db:
        design = await store.design_for(db, who, design_id)
        if design is None:
            # 404 rather than 403: somebody else's id should not be confirmed
            # to exist merely by not being yours.
            raise HTTPException(404, "No such design.")
        return Response(design.image, media_type=_media_type(design.image))


@app.delete("/api/designs/{design_id}")
async def drop_design(request: Request, design_id: int):
    settings = get_settings()
    who = auth.require_user(request, settings)
    async with store.session() as db:
        if not await store.delete_design(db, who, design_id):
            raise HTTPException(404, "No such design.")
    return {"deleted": design_id}


@app.get("/api/styles")
async def list_styles():
    return {
        "styles": [{"id": k, "description": v} for k, v in STYLES.items()
                   if k not in RETIRED_STYLES],
        "lock_profiles": LOCK_PROFILES,
    }


@app.post("/api/analyze", response_model=AnalyzeResponse)
async def analyze_endpoint(
    photo: UploadFile = File(...),
    profile: str | None = Form(None),
    keep_mask_ids: str | None = Form(None),
    replace_mask_ids: str | None = Form(None),
):
    """Run the analysis step alone — useful for inspecting detection."""
    settings = get_settings()
    data = await _read_upload(photo, settings)
    image = prepare_image(data, settings)
    try:
        analysis, _ = await analyze_room(
            image,
            settings,
            profile=profile,
            keep_mask_ids=_parse_ids(keep_mask_ids),
            replace_mask_ids=_parse_ids(replace_mask_ids),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except SegmentationError as exc:
        raise HTTPException(502, f"Segmentation failed: {exc}") from exc
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from exc
    return AnalyzeResponse(analysis=analysis)


@app.post("/api/read")
async def read_endpoint(
    request: Request,
    photo: UploadFile = File(...),
    room_type: str = Form("room"),
    currency: str = Form(""),
):
    """Look at a room and say what is in it, plus three directions.

    Vision only — no GPU — so this works on any ordinary host.
    """
    settings = get_settings()
    auth.guard(request, settings)
    data = await _read_upload(photo, settings)
    try:
        return await read_room(data, room_type, settings,
                               currency=currency or settings.currency)
    except NotARoomError as exc:
        # 422, not 502: nothing is broken, the picture is just not a room.
        raise HTTPException(422, str(exc)) from exc
    except ReadingError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post("/api/chat")
async def chat_endpoint(
    request: Request,
    room_summary: str = Form(...),
    turns: str = Form(...),
    design: UploadFile | None = File(None),
    conversation_id: int | None = Form(None),
):
    """Continue the conversation about a room already read.

    `conversation_id` is optional — chat works the same without it, for an
    anonymous or code-only session. Given one, the newest turn and the reply
    are appended to that thread, which is what makes it still there on
    reload. It is looked up scoped to whoever is actually signed in, so a
    code-only session (signed in, but nobody's account) or somebody else's id
    finds nothing and gets a plain 404 — the same non-answer either way.
    """
    settings = get_settings()
    auth.guard(request, settings)
    try:
        parsed = json.loads(turns)
        if not isinstance(parsed, list):
            raise ValueError("turns must be a list")
    except (json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(400, f"Bad turns: {exc}") from exc

    drawn = await _read_upload(design, settings) if design is not None else None

    conv = None
    if conversation_id is not None:
        who = auth.current_user_id(request, settings)
        if who is None:
            raise HTTPException(404, "No such conversation.")
        async with store.session() as db:
            conv = await store.conversation_for(db, who, conversation_id)
            if conv is None:
                raise HTTPException(404, "No such conversation.")

    try:
        reply = await discuss(room_summary, parsed, settings, design=drawn)
    except ReadingError as exc:
        raise HTTPException(502, str(exc)) from exc

    if conv is not None and parsed and parsed[-1].get("role") != "assistant":
        asked = str(parsed[-1].get("content", ""))
        async with store.session() as db:
            conv = await store.conversation_for(db, conv.user_id, conv.id)
            if asked:
                await store.add_message(db, conv, "user", asked)
            await store.add_message(db, conv, "assistant", reply)

    return {"reply": reply}


@app.post("/api/generate", response_model=GenerateResponse)
async def generate_endpoint(
    request: Request,
    photo: UploadFile = File(...),
    style: str = Form(...),
    room_type: str = Form(""),
    extras: list[UploadFile] = File(default_factory=list),
    contents: str = Form(""),
    keep: str = Form(""),
    items: str = Form(""),
    extra_prompt: str = Form(""),
    seed: int | None = Form(None),
    variants: int | None = Form(None),
    variant_offset: int = Form(0),
    profile: str | None = Form(None),
    keep_mask_ids: str | None = Form(None),
    replace_mask_ids: str | None = Form(None),
    focus: str = Form(""),
    furniture: str = Form(""),
    materials: str = Form(""),
    colour: str = Form(""),
):
    """Upload -> analyze -> masked generation.

    Returns N design options plus the structured JSON they were built from.
    `variant_offset` is for a caller firing one request per design rather
    than one request for a whole batch — see run_pipeline's docstring.
    """
    settings = get_settings()
    auth.guard(request, settings)
    tier = await _tier_for(request, settings)
    usage_key = await _usage_gate(request, settings, tier)
    data = await _read_upload(photo, settings)
    try:
        parsed_items = json.loads(items) if items else None
        if not isinstance(parsed_items, list):
            parsed_items = None
    except json.JSONDecodeError:
        parsed_items = None
    asked, furniture = preset(profile or "", room_type, style, focus, furniture)
    try:
        analysis, generations = await run_pipeline(
            data,
            style,
            settings,
            extra_prompt=with_colour(extra_prompt, colour),
            seed=seed,
            variants=variants,
            variant_offset=variant_offset,
            room=room_type,
            references=[await _read_upload(e, settings) for e in extras
                        if e is not None and e.filename],
            contents=contents,
            keep=keep,
            items=parsed_items,
            tier=tier,
            profile=profile,
            keep_mask_ids=_parse_ids(keep_mask_ids),
            replace_mask_ids=_parse_ids(replace_mask_ids),
            focus=asked,
            furniture=furniture,
            materials=tidy_materials(materials),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except SegmentationError as exc:
        raise HTTPException(502, f"Segmentation failed: {exc}") from exc
    except GenerationError as exc:
        raise HTTPException(502, f"Generation failed: {exc}") from exc
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from exc
    if generations and store.is_configured():
        await _credit(usage_key, len(generations))
    return GenerateResponse(analysis=analysis, generations=generations)


@app.post("/api/edit")
async def edit_endpoint(
    request: Request,
    design: UploadFile = File(...),
    instruction: str = Form(""),
    mask: UploadFile | None = File(None),
    x: float | None = Form(None),
    y: float | None = Form(None),
    w: float | None = Form(None),
    h: float | None = Form(None),
    focus: str = Form(""),
    furniture: str = Form(""),
    materials: str = Form(""),
    colour: str = Form(""),
):
    """A follow-up edits the design already on screen — see
    pipeline.edit_design for why this is not just another /api/generate
    call. Guarded like /api/generate and /api/chat: it costs money the
    moment it runs, so it now spends from the same daily quota — before
    this it was the one place left where a request that actually costs
    money did not, which someone hitting a limit on /api/generate could
    simply have called instead.

    mask: a real drawing someone made directly on the design — a brush,
    any shape, not a box — white where it should change, black
    everywhere else. Takes priority over x/y/w/h below when both somehow
    arrive, since a drawing says more than four numbers can.

    focus, furniture, materials, colour: the Customise panel's answers, in
    the same ids /api/generate takes. They join the instruction.

    x, y, w, h: the coarser fallback, a rectangle as fractions of the
    design (0-1). All four or none — a partial rectangle is not a
    smaller one, it is a broken request.
    """
    settings = get_settings()
    auth.guard(request, settings)
    tier = await _tier_for(request, settings)
    usage_key = await _usage_gate(request, settings, tier)
    instruction = custom_brief(instruction, focus, furniture, materials, colour)
    if not instruction:
        raise HTTPException(400, "Say what to change.")

    region = None
    given = (x, y, w, h)
    if any(v is not None for v in given):
        if None in given:
            raise HTTPException(400, "A marked area needs its full outline.")
        if not (0 <= x < 1 and 0 <= y < 1 and 0 < w <= 1 and 0 < h <= 1
                and x + w <= 1.001 and y + h <= 1.001):
            raise HTTPException(400, "That marked area is outside the photograph.")
        region = (x, y, w, h)

    mask_image = None
    if mask is not None and mask.filename:
        mask_data = await _read_upload(mask, settings)
        try:
            mask_image = load_mask(mask_data)
        except Exception as exc:
            raise HTTPException(400, "Could not read that marked area.") from exc

    data = await _read_upload(design, settings)
    try:
        result = await edit_design(data, instruction, settings, tier=tier,
                                   region=region, mask_image=mask_image)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from exc
    if store.is_configured():
        await _credit(usage_key, 1)
    return {"image_base64": base64.b64encode(store.for_page(result)).decode("ascii")}


@app.post("/api/feedback")
async def feedback_endpoint(
    request: Request,
    good: bool = Form(...),
    note: str = Form(""),
    room: str = Form(""),
    style: str = Form(""),
    depth: str = Form(""),
    prompt: str = Form(""),
):
    """"Why isn't the agent getting better" has no honest answer from
    inside one session — this collects the actual signal it needs instead:
    was this design close, and if not, why not, tied to the exact prompt
    that produced it rather than a guess reconstructed later. Same door as
    everything else (auth.guard); no sign-in required, because feedback
    from a visitor who never made an account is still real feedback.
    """
    settings = get_settings()
    auth.guard(request, settings)
    who = auth.current_user_id(request, settings)
    if not store.is_configured():
        raise HTTPException(503, "Feedback can't be saved right now.")
    async with store.session() as db:
        await store.add_feedback(
            db, user_id=who, good=good, note=note, room=room, style=style,
            depth=depth, prompt=prompt,
        )
    return {"saved": True}


@app.get("/api/feedback")
async def feedback_review(request: Request, key: str = ""):
    """What people actually said. Locked behind FEEDBACK_KEY, checked
    against a query param rather than the sign-in cookie, because reading
    this has nothing to do with which account happens to be signed in on
    this browser — it is a separate key, held by whoever is allowed to see
    what real rooms and real people said about their own designs.
    """
    settings = get_settings()
    if not settings.feedback_key or not hmac.compare_digest(key, settings.feedback_key):
        raise HTTPException(404)
    if not store.is_configured():
        return {"feedback": []}
    async with store.session() as db:
        rows = await store.recent_feedback(db)
    return {"feedback": [
        {"good": r.good, "note": r.note, "room": r.room, "style": r.style,
         "depth": r.depth, "prompt": r.prompt,
         "created_at": r.created_at.isoformat()}
        for r in rows
    ]}
