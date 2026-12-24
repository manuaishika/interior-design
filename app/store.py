"""People, and the rooms they have had drawn.

Why this exists
---------------
The studio used to have a shared access code, which answers "are you allowed
in". It does not answer "who are you", and so it could not answer "where are
my designs" either. Saving work needs identity, and identity needs somewhere
to put it.

Where it lives
--------------
Postgres when `DATABASE_URL` is set, SQLite on disk otherwise. Both work; the
difference is only whether the data survives the host. On a free Render web
service the filesystem is wiped on every deploy, so SQLite there means losing
everyone's designs at the next push — set `DATABASE_URL` before anyone real
signs up.

Images are stored as bytes in the row. That is the wrong answer at a hundred
thousand designs and exactly the right one at a thousand: no bucket, no
credentials, no signed URLs, nothing else to go wrong. `image` is the only
column that would have to move to object storage later.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import logging
import os
import secrets

from sqlalchemy import (
    DateTime, ForeignKey, Integer, LargeBinary, String, Text, func, inspect,
    select, text,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

log = logging.getLogger(__name__)

# scrypt is in the standard library, so this needs no bcrypt, no passlib and
# no argon2 wheel on a slow free dyno. The parameters are the interactive-login
# set from the RFC; raising N is the knob if hardware moves on.
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${key.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_hex, key_hex = stored.split("$")
        if scheme != "scrypt":
            return False
        key = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex),
                             **_SCRYPT)
    except (ValueError, TypeError):
        return False
    # compare_digest so a wrong password cannot be narrowed down by timing.
    return secrets.compare_digest(key.hex(), key_hex)


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Stored lowercased. Someone who signs up as Anna@ and returns as anna@ is
    # the same person and would otherwise get a second, empty account.
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    # Null for anyone who only ever signs in with Google — there is no password
    # to store, and inventing one would be worse than not having it.
    password_hash: Mapped[str | None] = mapped_column(String(255), default=None)
    google_id: Mapped[str | None] = mapped_column(String(64), unique=True,
                                                  index=True, default=None)
    # What this account is allowed to draw at — see config.TIERS. A paid
    # plan is set by app/payments.py when Dodo confirms it. This column is
    # where quality and design count are read from, not from one
    # Settings value shared by everyone who opens the studio.
    tier: Mapped[str] = mapped_column(String(16), default="free")
    # "customer" (a person redesigning their own space) or "firm" (an interior
    # or fit-out business, which also gives a company name). Chosen at sign-up.
    # The subscription that pays for `tier`, and when we last heard about it.
    sub_id: Mapped[str | None] = mapped_column(String(64), index=True, default=None)
    sub_at: Mapped[str | None] = mapped_column(String(40), default=None)
    customer_id: Mapped[str | None] = mapped_column(String(64), default=None)
    kind: Mapped[str] = mapped_column(String(16), default="customer")
    company: Mapped[str] = mapped_column(String(160), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True),
                                                    default=now)


class Design(Base):
    __tablename__ = "designs"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # Null for a design kept outside any conversation — the common case today.
    # Set when it was kept from inside a thread, so reopening the thread shows
    # what was actually drawn while talking about it.
    conversation_id: Mapped[int | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True,
        default=None)
    title: Mapped[str] = mapped_column(String(160), default="")
    room: Mapped[str] = mapped_column(String(60), default="")
    style: Mapped[str] = mapped_column(String(60), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    image: Mapped[bytes] = mapped_column(LargeBinary)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True),
                                                    default=now, index=True)


class Conversation(Base):
    """A thread about one room: the photo it started from, and everything
    said about it since. Designs kept while the thread is open hang off it
    (see Design.conversation_id), so reopening one shows what was drawn too.
    """
    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(160), default="")
    room: Mapped[str] = mapped_column(String(60), default="")
    style: Mapped[str] = mapped_column(String(60), default="")
    # The original room photo, so a thread can be reopened and talked about
    # again without asking the person to upload it a second time.
    photo: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True),
                                                    default=now, index=True)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True),
                                                     default=now, index=True)


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16))          # "user" | "assistant"
    content: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True),
                                                    default=now)


class Usage(Base):
    """How many designs one identity has drawn today, so a free path can be
    offered to a stranger without one script draining the OpenAI key.

    `key` is "user:<id>" for a signed-in account, or "ip:<address>" for a
    visitor with no account — the only identity an anonymous request
    carries. Coarse (an office sharing one IP shares a quota) but that is
    the honest tradeoff for a free path nobody has to sign up for; the
    alternative is requiring an account before anyone gets to try it at
    all. `day` is a UTC date, so the reset is at a fixed clock time rather
    than a rolling window nobody could predict.
    """
    __tablename__ = "usage"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(80), index=True)
    day: Mapped[str] = mapped_column(String(10))            # "2026-09-27"
    count: Mapped[int] = mapped_column(Integer, default=0)


class Feedback(Base):
    """Whether one design was close to what was actually asked for — and, if
    not, why not, in the person's own words.

    This exists because "why isn't the agent getting better" has no honest
    answer from inside one session: a room, a brief and a result that reads
    as barely-touched to the person who asked for it is a data point, not a
    verdict, and one data point is what a prompt has been getting tuned
    against so far. `prompt` is the exact text sent for this design, not a
    reconstruction of it after the fact — so a pattern across a run of
    "not quite"s (a depth, a room type, a phrase in the brief) is something
    that can actually be read back later, not re-guessed.

    No image is kept here. The prompt that produced it, and what someone
    thought of the result, are the two things worth keeping; the picture
    itself already lives wherever it was saved, if it was.
    """
    __tablename__ = "feedback"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Null for a visitor with no account — feedback from someone who never
    # signed in is still real feedback.
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True, default=None)
    good: Mapped[bool] = mapped_column()
    note: Mapped[str] = mapped_column(Text, default="")
    room: Mapped[str] = mapped_column(String(60), default="")
    style: Mapped[str] = mapped_column(String(60), default="")
    depth: Mapped[str] = mapped_column(String(20), default="")
    prompt: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True),
                                                    default=now, index=True)


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

_engine = None
_sessions: async_sessionmaker[AsyncSession] | None = None


def _url(raw: str) -> str:
    """Normalise whatever the host handed us into an async driver URL.

    Render and Heroku both hand out `postgres://`, which SQLAlchemy has not
    accepted for years, and neither hands out the `+asyncpg` this needs. Fixing
    it here means nobody has to know that to deploy.
    """
    if not raw:
        # A Vercel function can only write under /tmp.
        folder = "/tmp" if os.environ.get("VERCEL") else "."
        return f"sqlite+aiosqlite:///{folder}/second-draft.db"
    if raw.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://"):]
    if raw.startswith("postgresql://"):
        raw = "postgresql+asyncpg://" + raw[len("postgresql://"):]
    if raw.startswith("postgresql+asyncpg://") and "?" in raw:
        # Neon and Supabase hand out libpq options (?sslmode=require&
        # channel_binding=require) that asyncpg rejects as unknown keywords.
        # asyncpg spells the first one ssl= and has no second.
        from urllib.parse import parse_qsl, urlencode
        base, query = raw.split("?", 1)
        opts = []
        for k, v in parse_qsl(query):
            if k == "sslmode":
                opts.append(("ssl", v))
            elif k != "channel_binding":
                opts.append((k, v))
        raw = base + ("?" + urlencode(opts) if opts else "")
    if raw.startswith("sqlite://") and "+aiosqlite" not in raw:
        raw = raw.replace("sqlite://", "sqlite+aiosqlite://", 1)
    return raw


def configure(database_url: str = "") -> None:
    global _engine, _sessions
    _engine = create_async_engine(_url(database_url), pool_pre_ping=True)
    _sessions = async_sessionmaker(_engine, expire_on_commit=False)


def _add_missing_columns(sync_conn) -> None:
    """create_all only creates tables that do not exist yet — it never alters
    one that does. `designs` already existed, with real people's designs in
    it, by the time conversation_id was added to the model, and `users`
    already existed, with real accounts in it, by the time tier did. This is
    the one-line-per-column version of a migration for a project with one
    schema and, until now, no history to migrate (see HANDOFF.md); if more
    of these accumulate, that line is where this becomes Alembic.
    """
    inspector = inspect(sync_conn)
    tables = inspector.get_table_names()

    if "designs" in tables:
        existing = {c["name"] for c in inspector.get_columns("designs")}
        if "conversation_id" not in existing:
            # No FK clause on SQLite: it does not enforce one without a
            # pragma nothing here turns on, and ALTER TABLE ... ADD
            # CONSTRAINT is not supported there anyway. Postgres gets the
            # real constraint.
            if sync_conn.dialect.name == "postgresql":
                sync_conn.execute(text(
                    "ALTER TABLE designs ADD COLUMN conversation_id INTEGER "
                    "REFERENCES conversations(id) ON DELETE CASCADE"))
            else:
                sync_conn.execute(text(
                    "ALTER TABLE designs ADD COLUMN conversation_id INTEGER"))

    if "users" in tables:
        existing = {c["name"] for c in inspector.get_columns("users")}
        if "tier" not in existing:
            sync_conn.execute(text(
                "ALTER TABLE users ADD COLUMN tier VARCHAR(16) "
                "DEFAULT 'free'"))
        if "kind" not in existing:
            sync_conn.execute(text(
                "ALTER TABLE users ADD COLUMN kind VARCHAR(16) "
                "DEFAULT 'customer'"))
        if "company" not in existing:
            sync_conn.execute(text(
                "ALTER TABLE users ADD COLUMN company VARCHAR(160) "
                "DEFAULT ''"))
        for name, size in (("sub_id", 64), ("sub_at", 40), ("customer_id", 64)):
            if name not in existing:
                sync_conn.execute(text(
                    f"ALTER TABLE users ADD COLUMN {name} VARCHAR({size})"))


async def create_tables() -> None:
    if _engine is None:
        raise RuntimeError("store.configure() was never called")
    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_add_missing_columns)


def session() -> AsyncSession:
    if _sessions is None:
        raise RuntimeError("store.configure() was never called")
    return _sessions()


def is_configured() -> bool:
    return _sessions is not None


async def dispose() -> None:
    global _engine, _sessions
    if _engine is not None:
        await _engine.dispose()
    _engine, _sessions = None, None


# ---------------------------------------------------------------------------
# People
# ---------------------------------------------------------------------------

def tidy_email(email: str) -> str:
    return (email or "").strip().lower()


async def by_email(db: AsyncSession, email: str) -> User | None:
    return await db.scalar(select(User).where(User.email == tidy_email(email)))


async def by_id(db: AsyncSession, user_id: int) -> User | None:
    return await db.get(User, user_id)


ACCOUNT_KINDS = ("customer", "firm")


def tidy_kind(kind: str) -> str:
    return kind if kind in ACCOUNT_KINDS else "customer"


async def sign_up(db: AsyncSession, email: str, password: str,
                  name: str = "", kind: str = "customer",
                  company: str = "") -> User:
    email = tidy_email(email)
    if await by_email(db, email):
        raise ValueError("There is already an account with that email.")
    kind = tidy_kind(kind)
    user = User(email=email, name=name.strip(),
                password_hash=hash_password(password), kind=kind,
                company=company.strip() if kind == "firm" else "")
    db.add(user)
    await db.commit()
    return user


async def sign_in(db: AsyncSession, email: str, password: str) -> User | None:
    user = await by_email(db, email)
    # Hash regardless of whether the account exists, so the time taken does not
    # reveal which emails are registered.
    stored = user.password_hash if user and user.password_hash else hash_password("x")
    ok = verify_password(password, stored)
    return user if (ok and user and user.password_hash) else None


async def from_google(db: AsyncSession, google_id: str, email: str,
                      name: str = "", kind: str = "customer",
                      company: str = "") -> User:
    """Find or make the account behind a Google sign-in.

    Matching on the email as well as the Google id is what lets someone who
    signed up with a password later click "Continue with Google" and land in
    the same account instead of a second empty one.
    """
    email = tidy_email(email)
    user = await db.scalar(select(User).where(User.google_id == google_id))
    if user is None:
        user = await by_email(db, email)
    if user is None:
        kind = tidy_kind(kind)
        user = User(email=email, name=name.strip(), google_id=google_id,
                    kind=kind, company=company.strip() if kind == "firm" else "")
        db.add(user)
    else:
        user.google_id = google_id
        if not user.name and name:
            user.name = name.strip()
    await db.commit()
    return user


# ---------------------------------------------------------------------------
# Designs
# ---------------------------------------------------------------------------

# Rooms are photographs, so JPEG at a high quality is visually the same file
# and roughly a tenth of the size. That matters now that every design saves
# itself: a free Postgres is a gigabyte, a PNG render is a couple of megabytes,
# and nobody wants to discover that ceiling by hitting it.
JPEG_QUALITY = 88
STORED_MEDIA_TYPE = "image/jpeg"


def for_page(image: bytes) -> bytes:
    """A design on its way to the browser. Vercel refuses any reply over
    4.5 MB, and a PNG render grows by a third once it is base64, so a detailed
    room could be drawn, paid for, and then never arrive."""
    return image if image[:3] == b"\xff\xd8\xff" else compress(image, 93)


def compress(image: bytes, quality: int = JPEG_QUALITY) -> bytes:
    """Shrink a render for storage. Returns the original if anything is odd
    about it — a design that saves imperfectly beats one that fails to save."""
    try:
        from PIL import Image

        picture = Image.open(io.BytesIO(image))
        picture.load()
        if picture.mode in ("RGBA", "LA", "P"):
            picture = picture.convert("RGB")
        out = io.BytesIO()
        picture.save(out, format="JPEG", quality=quality, optimize=True)
        smaller = out.getvalue()
        return smaller if 0 < len(smaller) < len(image) else image
    except Exception:
        log.warning("Could not compress a design; storing it as it came")
        return image


async def save_design(db: AsyncSession, user_id: int, image: bytes, *,
                      title: str = "", room: str = "", style: str = "",
                      note: str = "", width: int = 0, height: int = 0,
                      conversation_id: int | None = None) -> Design:
    # conversation_id is trusted here — the caller must already have checked
    # it belongs to user_id (conversation_for does that), the same way every
    # other write in this module leaves ownership to its caller's lookup.
    design = Design(user_id=user_id, image=compress(image), title=title[:160],
                    room=room[:60], style=style[:60], note=note,
                    width=width, height=height, conversation_id=conversation_id)
    db.add(design)
    await db.commit()
    return design


async def designs_for(db: AsyncSession, user_id: int,
                      limit: int = 200) -> list[Design]:
    rows = await db.scalars(
        select(Design).where(Design.user_id == user_id)
        .order_by(Design.created_at.desc()).limit(limit)
    )
    return list(rows)


async def design_for(db: AsyncSession, user_id: int, design_id: int) -> Design | None:
    """Always scoped to the owner, so an id from someone else's collection
    returns nothing rather than their picture."""
    return await db.scalar(
        select(Design).where(Design.id == design_id, Design.user_id == user_id))


async def delete_design(db: AsyncSession, user_id: int, design_id: int) -> bool:
    design = await design_for(db, user_id, design_id)
    if design is None:
        return False
    await db.delete(design)
    await db.commit()
    return True


# ---------------------------------------------------------------------------
# Conversations
# ---------------------------------------------------------------------------

def _title_for(first_message: str, room: str, style: str) -> str:
    """Never blank — a list of "Untitled" is not a history.

    The person's own words, if there are any yet, because that is what they
    will recognise the thread by later. Otherwise what the thread is *of*,
    which is still more useful than a number.
    """
    first_message = (first_message or "").strip()
    if first_message:
        return first_message[:60]
    room = (room or "a room").strip().replace("-", " ").title() or "A room"
    style = (style or "").strip().replace("-", " ").title()
    stamp = now().strftime("%d %b")
    return f"{room} · {style} · {stamp}" if style else f"{room} · {stamp}"


async def start_conversation(db: AsyncSession, user_id: int, photo: bytes, *,
                             room: str = "", style: str = "",
                             first_message: str = "") -> Conversation:
    conv = Conversation(
        user_id=user_id, photo=photo, room=room[:60], style=style[:60],
        title=_title_for(first_message, room, style),
    )
    db.add(conv)
    await db.commit()
    return conv


async def conversations_for(db: AsyncSession, user_id: int,
                            limit: int = 60) -> list[Conversation]:
    rows = await db.scalars(
        select(Conversation).where(Conversation.user_id == user_id)
        .order_by(Conversation.updated_at.desc()).limit(limit)
    )
    return list(rows)


async def conversation_for(db: AsyncSession, user_id: int,
                           conversation_id: int) -> Conversation | None:
    """Always scoped to the owner, so an id from someone else's thread
    returns nothing rather than their photo and messages."""
    return await db.scalar(
        select(Conversation).where(Conversation.id == conversation_id,
                                   Conversation.user_id == user_id))


async def messages_for(db: AsyncSession, conversation_id: int) -> list[Message]:
    rows = await db.scalars(
        select(Message).where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.asc())
    )
    return list(rows)


async def designs_for_conversation(db: AsyncSession,
                                   conversation_id: int) -> list[Design]:
    rows = await db.scalars(
        select(Design).where(Design.conversation_id == conversation_id)
        .order_by(Design.created_at.desc())
    )
    return list(rows)


async def add_message(db: AsyncSession, conversation: Conversation, role: str,
                      content: str) -> Message:
    """Appends one turn and bumps updated_at, so the thread list stays sorted
    by when it was last actually talked in rather than when it was made."""
    message = Message(conversation_id=conversation.id, role=role,
                      content=content)
    db.add(message)
    conversation.updated_at = now()
    await db.commit()
    return message


async def rename_conversation(db: AsyncSession, user_id: int,
                              conversation_id: int, title: str) -> Conversation | None:
    conv = await conversation_for(db, user_id, conversation_id)
    if conv is None:
        return None
    title = title.strip()[:160]
    if title:
        conv.title = title
    await db.commit()
    return conv


async def delete_conversation(db: AsyncSession, user_id: int,
                              conversation_id: int) -> bool:
    """Deletes the thread and everything hung off it.

    `ondelete="CASCADE"` is real on Postgres but SQLite only honours it with
    `PRAGMA foreign_keys=ON`, which nothing here turns on — and this project
    runs on both. Rather than make the app's correctness depend on a pragma
    the async SQLite driver may or may not have applied, the messages and any
    designs kept from this thread are deleted explicitly, so this behaves the
    same on a laptop's SQLite file as it does in production.
    """
    conv = await conversation_for(db, user_id, conversation_id)
    if conv is None:
        return False
    for message in await messages_for(db, conversation_id):
        await db.delete(message)
    for design in await designs_for_conversation(db, conversation_id):
        await db.delete(design)
    await db.delete(conv)
    await db.commit()
    return True


# ---------------------------------------------------------------------------
# Daily usage
# ---------------------------------------------------------------------------

def today() -> str:
    return now().date().isoformat()


async def usage_today(db: AsyncSession, key: str) -> int:
    """How many designs this identity has already drawn today. Summed rather
    than read off one row, so a rare race that inserts two rows for the same
    key and day still adds up to the true count instead of losing one."""
    total = await db.scalar(
        select(func.coalesce(func.sum(Usage.count), 0))
        .where(Usage.key == key, Usage.day == today())
    )
    return int(total or 0)


async def bump_usage(db: AsyncSession, key: str, by: int) -> None:
    """Credits `by` more designs to this identity's count for today. Called
    after generation succeeds, with however many designs actually came back
    — a request that fails before drawing anything must not cost the
    person any of their quota."""
    if by <= 0:
        return
    row = await db.scalar(
        select(Usage).where(Usage.key == key, Usage.day == today())
    )
    if row is None:
        row = Usage(key=key, day=today(), count=0)
        db.add(row)
    row.count += by
    await db.commit()


# ---------------------------------------------------------------------------
# Feedback
# ---------------------------------------------------------------------------

async def add_feedback(db: AsyncSession, *, user_id: int | None, good: bool,
                       note: str, room: str, style: str, depth: str,
                       prompt: str) -> Feedback:
    row = Feedback(user_id=user_id, good=good, note=note.strip(),
                   room=room, style=style, depth=depth, prompt=prompt)
    db.add(row)
    await db.commit()
    return row


async def recent_feedback(db: AsyncSession, limit: int = 200) -> list[Feedback]:
    """Newest first — reading a run of "not quite"s in the order they
    happened is how a pattern (a depth, a room, a phrase) actually shows
    up, rather than in whatever order the database felt like."""
    result = await db.scalars(
        select(Feedback).order_by(Feedback.created_at.desc()).limit(limit)
    )
    return list(result)
