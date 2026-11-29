"""Report 6: the Ops dashboard must not slow down as referrals accumulate."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from referrals.events import record_event
from referrals.models import Claim, Offer, Referral, ReferralEvent

pytestmark = pytest.mark.django_db


@pytest.fixture
def ops_client(make_user, client_for):
    return client_for(make_user("ops.test", is_staff=True))


@pytest.fixture
def make_history(make_agent, make_referral):
    agents = [make_agent(f"agent.h{i}") for i in range(3)]

    def _make(n, start=0):
        for i in range(start, start + n):
            referral = make_referral(
                external_id=f"lead-h{i}", status=Referral.Status.ASSIGNED,
                assigned_agent=agents[0],
            )
            Claim.objects.create(referral=referral, agent=agents[0], active=False)
            for agent in agents:
                Offer.objects.create(
                    referral=referral, agent=agent, score=0.5, status=Offer.Status.EXPIRED,
                    eligibility_snapshot={"eligible": True, "reasons": []},
                    expires_at=timezone.now() - timedelta(days=1),
                )
            for _ in range(5):
                record_event(referral, ReferralEvent.Type.OFFER_SENT, actor="matching")

    return _make


def _queries(client, url):
    with CaptureQueriesContext(connection) as ctx:
        response = client.get(url)
    assert response.status_code == 200
    return len(ctx), response


def test_query_count_does_not_grow_with_referrals(ops_client, make_history):
    make_history(5)
    few, _ = _queries(ops_client, "/api/ops/referrals/")
    make_history(30, start=5)
    many, _ = _queries(ops_client, "/api/ops/referrals/")
    assert many == few
    assert few <= 15


def test_dashboard_is_paginated_newest_first(ops_client, make_history):
    make_history(60)
    _, first = _queries(ops_client, "/api/ops/referrals/")
    assert first.data["count"] == 60
    assert len(first.data["results"]) == 50
    assert first.data["next_offset"] == 50
    assert first.data["results"][0]["external_id"] == "lead-h59"

    _, rest = _queries(ops_client, "/api/ops/referrals/?offset=50")
    assert [r["external_id"] for r in rest.data["results"]][-1] == "lead-h0"
    assert len(rest.data["results"]) == 10
    assert rest.data["next_offset"] is None


def test_limit_is_capped(ops_client, make_history):
    make_history(3)
    _, response = _queries(ops_client, "/api/ops/referrals/?limit=100000")
    assert response.data["limit"] == 200


def test_list_rows_keep_offers_and_agent_but_not_full_timeline(ops_client, make_history):
    make_history(1)
    _, response = _queries(ops_client, "/api/ops/referrals/")
    row = response.data["results"][0]
    assert row["assigned_agent"]["name"] == "Agent H0"
    assert len(row["offers"]) == 3
    assert row["offers"][0]["agent"]
    assert "events" not in row
    assert row["event_count"] == 5


def test_timeline_endpoint_returns_events(ops_client, make_history):
    make_history(1)
    referral = Referral.objects.get()
    response = ops_client.get(f"/api/ops/referrals/{referral.id}/events/")
    assert response.status_code == 200
    assert len(response.data) == 5
