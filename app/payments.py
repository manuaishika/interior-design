"""Paid plans, through Dodo Payments.

Dodo is a merchant of record: it is the seller on the customer's bill, takes the
card, and handles tax. It only sells digital products, which is what a plan here
is. Fit-out work (design by people, furniture, labour) must never go through it.

How a plan is granted
---------------------
1. `checkout_url` opens Dodo's own payment page. No card detail touches us. The
   account's id goes along as metadata.
2. Dodo calls /api/webhooks/dodo. `verify` checks the signature, and `apply`
   sets the plan on that account.

The page coming back from checkout grants nothing: anyone can type that address.
Only a signed webhook changes a plan.

It is off until every setting is there, and the page then offers WhatsApp.
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import hmac
import logging
import time

import httpx
from sqlalchemy import select

from . import store
from .config import Settings

log = logging.getLogger(__name__)

PLANS = ("pro", "plus")
PERIODS = ("month", "year")
HOSTS = {"test": "https://test.dodopayments.com", "live": "https://live.dodopayments.com"}
TOLERANCE_S = 300
# past_due is Dodo's grace period after a failed renewal: access continues.
KEEPS_ACCESS = {"active", "past_due"}
ENDS_ACCESS = {"on_hold", "paused", "cancelled", "expired", "failed"}


class PaymentError(RuntimeError):
    """Dodo could not be reached, or refused. Safe to show."""


def products(settings: Settings) -> dict[tuple[str, str], str]:
    return {("pro", "month"): settings.dodo_pro_monthly,
            ("pro", "year"): settings.dodo_pro_yearly,
            ("plus", "month"): settings.dodo_plus_monthly,
            ("plus", "year"): settings.dodo_plus_yearly}


def configured(settings: Settings) -> bool:
    """Everything, or nothing. Half set up means taking money for a plan that
    never turns on. In live mode that includes a database that lasts: SQLite on
    a free host is wiped, and the paid plan with it."""
    if settings.dodo_mode not in HOSTS:
        return False
    if settings.dodo_mode == "live" and not settings.database_url.startswith("postgres"):
        return False
    return bool(settings.dodo_api_key and settings.dodo_webhook_key
                and all(products(settings).values()))


async def _post(settings: Settings, path: str, body: dict | None = None,
                params: dict | None = None) -> dict:
    try:
        async with httpx.AsyncClient(timeout=20) as http:
            r = await http.post(HOSTS[settings.dodo_mode] + path, json=body, params=params,
                                headers={"Authorization": f"Bearer {settings.dodo_api_key}"})
            r.raise_for_status()
            return r.json()
    except (httpx.HTTPError, ValueError) as exc:
        # The status only: the response can carry the customer's details.
        log.error("Dodo %s failed (%s)", path.split("/")[1], type(exc).__name__)
        raise PaymentError("The payment page did not open. Nothing was charged. "
                           "Please try again in a moment.") from exc


async def checkout_url(settings: Settings, user, plan: str, period: str,
                       return_url: str) -> str:
    out = await _post(settings, "/checkouts", {
        "product_cart": [{"product_id": products(settings)[(plan, period)], "quantity": 1}],
        "customer": {"email": user.email, "name": user.name or user.email},
        "metadata": {"user_id": str(user.id)},
        "return_url": return_url,
    })
    url = out.get("checkout_url") or ""
    if not url.startswith("https://"):
        raise PaymentError("The payment page did not open. Nothing was charged.")
    return url


async def portal_url(settings: Settings, customer_id: str) -> str:
    """Dodo's own page for changing the card, moving plan or cancelling."""
    out = await _post(settings, f"/customers/{customer_id}/customer-portal/session")
    link = out.get("link") or ""
    if not link.startswith("https://"):
        raise PaymentError("Your billing page did not open. Please try again.")
    return link


def verify(secret: str, headers, body: bytes, now: float | None = None) -> bool:
    """Standard Webhooks: HMAC-SHA256 of "{id}.{timestamp}.{raw body}"."""
    msg_id = headers.get("webhook-id", "")
    stamp = headers.get("webhook-timestamp", "")
    try:
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
        fresh = abs((time.time() if now is None else now) - int(stamp)) <= TOLERANCE_S
    except (ValueError, binascii.Error):
        return False
    if not (msg_id and key and fresh):
        return False
    want = base64.b64encode(hmac.new(key, f"{msg_id}.{stamp}.".encode() + body,
                                     hashlib.sha256).digest())
    # compared as bytes: compare_digest refuses non-ASCII text with an exception
    given = [part[3:].encode() for part in headers.get("webhook-signature", "").split()
             if part.startswith("v1,")]
    return any([hmac.compare_digest(want, g) for g in given])


def _when(text) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


async def apply(db, settings: Settings, event: dict) -> str:
    """Set the plan this event describes. Safe to receive twice or late: it
    writes the state the event reports, and an older event never undoes a newer
    one. Returns what it did, for the log and the tests."""
    if not str(event.get("type", "")).startswith("subscription."):
        return "ignored"
    data = event.get("data") or {}
    sub, status = str(data.get("subscription_id") or ""), str(data.get("status") or "")
    when = _when(event.get("timestamp"))
    if not sub or when is None or status not in KEEPS_ACCESS | ENDS_ACCESS:
        return "ignored"

    user = await db.scalar(select(store.User).where(store.User.sub_id == sub)
                           .with_for_update())
    if user is None:
        raw = str((data.get("metadata") or {}).get("user_id") or "")
        user = (await db.get(store.User, int(raw), with_for_update=True)
                if raw.isascii() and raw.isdigit() and len(raw) < 10 else None)
    if user is None:
        log.error("A payment arrived for no account we know (subscription %s)", sub)
        return "no account"

    if user.sub_id and user.sub_id != sub and status in ENDS_ACCESS:
        return "another subscription"     # an old one ending must not end the new one
    last = _when(user.sub_at) if user.sub_at else None
    if last and when < last:
        return "older"

    if status in KEEPS_ACCESS:
        plan = next((p for (p, _), pid in products(settings).items()
                     if pid and pid == data.get("product_id")), None)
        if plan is None:
            log.error("Subscription %s is for a product this site does not sell", sub)
            return "unknown product"
        user.tier = plan
    else:
        user.tier = "free"
    user.sub_id, user.sub_at = sub, when.isoformat()
    customer = str((data.get("customer") or {}).get("customer_id") or "")
    if customer:
        user.customer_id = customer
    await db.commit()
    return user.tier
