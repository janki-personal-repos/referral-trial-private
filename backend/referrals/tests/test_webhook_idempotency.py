"""Report 2: repeated upstream deliveries must not create duplicate referrals."""

import threading

import pytest
from django.db import IntegrityError, connection
from rest_framework.test import APIClient

from referrals import matching
from referrals.models import Offer, Referral, ReferralEvent

PAYLOAD = {
    "event_id": "evt-9f21c",
    "external_id": "lead-77401",
    "customer_name": "Rowan Mockwell",
    "customer_email": "rowan.mockwell@example.com",
    "customer_phone": "555-0114",
    "state": "CO",
    "postal_code": "80231",
    "estimated_price": 610_000,
    "intent_level": "warm",
}


def post(payload):
    return APIClient().post(
        "/api/webhooks/referrals/",
        payload,
        format="json",
        headers={"X-Webhook-Token": "dev-webhook-secret"},
    )


@pytest.fixture
def agents(make_agent):
    return [make_agent(f"agent.w{i}") for i in range(3)]


@pytest.mark.django_db
def test_retry_with_new_event_id_is_ignored(agents):
    """The log excerpt: same lead, different event ids, two minutes apart."""
    first = post(PAYLOAD)
    retry = post(dict(PAYLOAD, event_id="evt-a03d7"))

    assert first.status_code == 201
    assert retry.status_code == 200
    assert retry.data["status"] == "duplicate_ignored"
    assert retry.data["referral_id"] == first.data["referral_id"]

    assert Referral.objects.filter(external_id="lead-77401").count() == 1
    assert Offer.objects.count() == first.data["offers"]

    ignored = ReferralEvent.objects.get(event_type=ReferralEvent.Type.DUPLICATE_DELIVERY_IGNORED)
    assert ignored.referral_id == first.data["referral_id"]
    assert ignored.payload["event_id"] == "evt-a03d7"


@pytest.mark.django_db
def test_retry_with_same_event_id_is_ignored(agents):
    post(PAYLOAD)
    retry = post(PAYLOAD)
    assert retry.status_code == 200
    assert Referral.objects.count() == 1


@pytest.mark.django_db
def test_dedupe_survives_restart(agents, make_referral):
    """Nothing kept in process memory: a referral already in the DB is enough."""
    existing = make_referral(external_id="lead-77401")
    response = post(PAYLOAD)
    assert response.status_code == 200
    assert response.data["referral_id"] == existing.id
    assert Referral.objects.count() == 1


@pytest.mark.django_db
def test_database_rejects_duplicate_external_id(make_referral):
    make_referral(external_id="lead-77401")
    with pytest.raises(IntegrityError):
        make_referral(external_id="lead-77401")


@pytest.mark.django_db
def test_failed_matching_leaves_nothing_so_retry_can_succeed(agents, monkeypatch):
    def boom(referral):
        raise RuntimeError("matching crashed")

    monkeypatch.setattr(matching, "build_offers", boom)
    with pytest.raises(RuntimeError):
        post(PAYLOAD)
    assert not Referral.objects.exists()

    monkeypatch.undo()
    assert post(dict(PAYLOAD, event_id="evt-a03d7")).status_code == 201
    assert Referral.objects.get().offers.count() == 3


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_deliveries_create_one_referral(attempt, agents):
    barrier = threading.Barrier(3)
    codes = []

    def deliver(i):
        try:
            barrier.wait()
            codes.append(post(dict(PAYLOAD, event_id=f"evt-{attempt}-{i}")).status_code)
        finally:
            connection.close()

    threads = [threading.Thread(target=deliver, args=(i,)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(codes) == [200, 200, 201]
    assert Referral.objects.filter(external_id="lead-77401").count() == 1
    assert Offer.objects.count() == 3
