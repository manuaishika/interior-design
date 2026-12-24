"""Paid plans. A plan is only ever granted by a webhook Dodo signed."""
import base64
import hashlib
import hmac
import json
import time

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from app import main, payments, store
from app.config import TIERS, Settings
from app.main import app

SECRET = "whsec_" + base64.b64encode(b"a-test-signing-key").decode()
IDS = dict(dodo_api_key="k", dodo_webhook_key=SECRET, dodo_pro_monthly="pm",
           dodo_pro_yearly="py", dodo_plus_monthly="lm", dodo_plus_yearly="ly")


@pytest_asyncio.fixture
async def on(monkeypatch, tmp_path):
    s = Settings(openai_api_key="sk-test", session_secret="s",
                 database_url=f"sqlite+aiosqlite:///{tmp_path}/t.db", **IDS)
    monkeypatch.setattr(main, "get_settings", lambda: s)
    store.configure(s.database_url)
    await store.create_tables()
    with TestClient(app) as c:
        yield c
    await store.dispose()


def join(c, email="a@example.test"):
    r = c.post("/api/signup", data={"email": email, "password": "longenough", "name": "A"})
    assert r.status_code == 200, r.text


def tell(c, status="active", sub="s1", product="pm", at="2027-01-01T00:00:00Z", user="1",
         kind="subscription.updated", secret=SECRET, stamp=None, tamper=False):
    body = json.dumps({"type": kind, "timestamp": at, "data": {
        "subscription_id": sub, "status": status, "product_id": product,
        "customer": {"customer_id": "cus_1"}, "metadata": {"user_id": user}}}).encode()
    stamp = str(int(time.time()) if stamp is None else stamp)
    key = base64.b64decode(secret.removeprefix("whsec_"))
    sig = base64.b64encode(hmac.new(key, f"m.{stamp}.".encode() + body, hashlib.sha256).digest()).decode()
    if tamper:
        body = body.replace(b'"pm"', b'"lm"')
    return c.post("/api/webhooks/dodo", content=body, headers={
        "webhook-id": "m", "webhook-timestamp": stamp, "webhook-signature": "v1,xx v1," + sig})


def plan(c):
    return c.get("/api/session").json()["account"]["tier"]


class TestSwitch:
    def test_off_until_every_setting_is_there(self):
        assert not payments.configured(Settings())
        for missing in IDS:
            assert not payments.configured(Settings(**{**IDS, missing: ""})), missing
        assert payments.configured(Settings(**IDS))

    def test_live_money_needs_a_database_that_lasts(self):
        assert not payments.configured(Settings(**IDS, dodo_mode="live", database_url=""))
        assert not payments.configured(Settings(**IDS, dodo_mode="live", database_url="sqlite:////tmp/x.db"))
        assert payments.configured(Settings(**IDS, dodo_mode="live", database_url="postgresql://x"))

    def test_the_plans_match_the_pricing_page(self):
        assert (TIERS["pro"]["daily"], TIERS["plus"]["daily"]) == (60, 150)


class TestWebhook:
    def test_a_signed_event_turns_the_plan_on(self, on):
        join(on)
        assert plan(on) == "free"
        assert tell(on).status_code == 200
        assert plan(on) == "pro"
        tell(on, product="ly", at="2027-01-02T00:00:00Z")
        assert plan(on) == "plus"

    def test_forged_changed_or_old_messages_are_refused(self, on):
        join(on)
        other = "whsec_" + base64.b64encode(b"someone-else").decode()
        assert tell(on, secret=other).status_code == 401
        assert tell(on, tamper=True).status_code == 401
        assert tell(on, stamp=int(time.time()) - 3600).status_code == 401
        assert on.post("/api/webhooks/dodo", content=b"{}").status_code == 401
        odd = {"webhook-id": "m", "webhook-timestamp": str(int(time.time())),
               "webhook-signature": "v1,é".encode("latin-1")}
        assert on.post("/api/webhooks/dodo", content=b"{}", headers=odd).status_code == 401
        assert plan(on) == "free"

    @pytest.mark.parametrize("status", sorted(payments.ENDS_ACCESS))
    def test_when_it_ends_the_plan_goes_back_to_free(self, on, status):
        join(on)
        tell(on)
        tell(on, status=status, at="2027-02-01T00:00:00Z")
        assert plan(on) == "free"

    def test_the_grace_period_keeps_the_plan(self, on):
        join(on)
        tell(on)
        tell(on, status="past_due", at="2027-02-01T00:00:00Z")
        assert plan(on) == "pro"

    def test_twice_or_late_changes_nothing(self, on):
        join(on)
        tell(on)
        tell(on)
        tell(on, status="cancelled", at="2027-02-01T00:00:00Z")
        tell(on, at="2027-01-15T00:00:00Z")          # late "active", after the cancel
        assert plan(on) == "free"

    def test_an_old_subscription_ending_does_not_end_the_new_one(self, on):
        join(on)
        tell(on, sub="old")
        tell(on, sub="new", product="lm", at="2027-01-05T00:00:00Z")
        tell(on, sub="old", status="cancelled", at="2027-01-06T00:00:00Z")
        assert plan(on) == "plus"

    def test_unknown_products_people_and_shapes_grant_nothing(self, on):
        join(on)
        tell(on, product="something-else")
        for user in ("999", "", "1 or 1", "²", "9" * 40):
            assert tell(on, user=user).status_code == 200
        assert tell(on, kind="payment.succeeded").status_code == 200
        assert tell(on, status="pending").status_code == 200
        assert plan(on) == "free"


class TestCheckout:
    @pytest.fixture
    def sent(self, monkeypatch):
        calls = []

        async def post(settings, path, body=None, params=None):
            calls.append((path, body))
            return {"checkout_url": "https://pay.test/x", "link": "https://pay.test/me"}
        monkeypatch.setattr(payments, "_post", post)
        return calls

    def test_it_needs_an_account(self, on, sent):
        assert on.post("/api/checkout", data={"plan": "pro"}).status_code == 401
        assert not sent

    def test_it_opens_the_right_product_for_this_person(self, on, sent):
        join(on)
        r = on.post("/api/checkout", data={"plan": "plus", "period": "year"})
        assert r.json() == {"url": "https://pay.test/x"}
        path, body = sent[0]
        assert path == "/checkouts"
        assert body["product_cart"] == [{"product_id": "ly", "quantity": 1}]
        assert body["metadata"] == {"user_id": "1"}
        assert plan(on) == "free"                     # opening it grants nothing

    def test_someone_on_a_plan_is_never_billed_twice(self, on, sent):
        join(on)
        tell(on)
        assert on.post("/api/checkout", data={"plan": "plus"}).status_code == 409
        assert not sent
        assert on.post("/api/billing").json() == {"url": "https://pay.test/me"}
        assert sent[0][0] == "/customers/cus_1/customer-portal/session"

    def test_only_real_plans(self, on, sent):
        join(on)
        for bad in ("free", "studio", "home"):
            assert on.post("/api/checkout", data={"plan": bad}).status_code == 400

    def test_switched_off_it_says_so(self, monkeypatch, on, sent):
        monkeypatch.setattr(main, "get_settings", lambda: Settings(session_secret="s"))
        assert on.post("/api/checkout", data={"plan": "pro"}).status_code == 503
        assert on.post("/api/webhooks/dodo", content=b"{}").status_code == 404
        assert on.get("/api/session").json()["payments"] is False
