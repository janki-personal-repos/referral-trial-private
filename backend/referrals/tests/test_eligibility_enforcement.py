"""Report 1: eligibility is a hard constraint everywhere, enforced server-side."""

from datetime import timedelta

import pytest
from django.utils import timezone

from referrals import matching
from referrals.models import Agent, Claim, Offer, Referral

pytestmark = pytest.mark.django_db

INELIGIBLE = [
    pytest.param({"suspended": True}, id="suspended"),
    pytest.param({"licensed_states": ["TX"]}, id="not_licensed"),
    pytest.param({"service_area_zip_prefixes": ["750"]}, id="outside_area"),
    pytest.param({"maximum_price": 400_000}, id="price"),
    pytest.param({"capacity": 2, "active_referral_count": 2}, id="at_capacity"),
]


def _offer(referral, agent, snapshot_eligible=True):
    return Offer.objects.create(
        referral=referral,
        agent=agent,
        score=0.9,
        eligibility_snapshot={"eligible": snapshot_eligible, "reasons": []},
        expires_at=timezone.now() + timedelta(minutes=10),
    )


# --- matching -------------------------------------------------------------

@pytest.mark.parametrize("bad", INELIGIBLE)
def test_matching_never_offers_to_ineligible_agents(bad, make_agent, make_referral):
    # The ineligible agent would otherwise out-score the eligible one: a perfect
    # performance score used to outweigh the 0.10 penalty per failed rule.
    ineligible = make_agent("agent.bad", performance_score=1.0, **bad)
    eligible = make_agent("agent.good", performance_score=0.1)
    referral = make_referral()

    offers = matching.build_offers(referral)

    assert [o.agent_id for o in offers] == [eligible.id]
    assert all(o.eligibility_snapshot["eligible"] for o in offers)
    assert not Offer.objects.filter(agent=ineligible).exists()


def test_matching_with_no_eligible_agents_sends_nothing(make_agent, make_referral):
    make_agent("agent.texas", licensed_states=["TX"], service_area_zip_prefixes=["750"])
    referral = make_referral()

    assert matching.build_offers(referral) == []
    referral.refresh_from_db()
    assert referral.status == Referral.Status.NEW
    generated = referral.events.get(event_type="candidates_generated")
    assert generated.payload["eligible"] == 0


# --- agent queue ----------------------------------------------------------

def test_queue_hides_offers_for_ineligible_referrals(make_agent, make_referral, client_for):
    carol = make_agent("agent.carol")  # licensed in CO only
    texas = make_referral(external_id="lead-tx", state="TX", postal_code="75201")
    # A stale offer created before the fix, even with a snapshot claiming eligibility.
    _offer(texas, carol, snapshot_eligible=True)

    response = client_for(carol.user).get("/api/offers/mine/")

    assert response.status_code == 200
    assert response.data == []
    assert "Casey Example" not in response.content.decode()


def test_queue_hides_offers_once_agent_becomes_ineligible(
    make_agent, make_referral, client_for
):
    agent = make_agent()
    _offer(make_referral(), agent)
    Agent.objects.filter(pk=agent.pk).update(suspended=True)

    assert client_for(agent.user).get("/api/offers/mine/").data == []


def test_queue_does_not_expose_contact_details_before_claim(
    make_agent, make_referral, client_for
):
    agent = make_agent()
    _offer(make_referral(), agent)

    referral = client_for(agent.user).get("/api/offers/mine/").data[0]["referral"]

    assert "customer_phone" not in referral
    assert "customer_email" not in referral
    body = client_for(agent.user).get("/api/offers/mine/").content.decode()
    assert "555-0100" not in body
    assert "casey.example@example.com" not in body


# --- claim ----------------------------------------------------------------

@pytest.mark.parametrize("bad", INELIGIBLE)
def test_agent_who_became_ineligible_cannot_claim(bad, make_agent, make_referral, client_for):
    agent = make_agent()
    offer = _offer(make_referral(), agent)
    Agent.objects.filter(pk=agent.pk).update(**bad)

    response = client_for(agent.user).post(f"/api/offers/{offer.id}/claim/")

    assert response.status_code == 400
    assert response.data["code"] == "not_eligible"
    assert not Claim.objects.exists()
    assert Offer.objects.get(pk=offer.pk).status == Offer.Status.PENDING


# --- referral detail ------------------------------------------------------

def test_referral_detail_is_hidden_from_unrelated_agents(make_agent, make_referral, client_for):
    referral = make_referral()
    outsider = make_agent("agent.outsider")
    assert client_for(outsider.user).get(f"/api/referrals/{referral.id}/").status_code == 404


def test_referral_detail_visible_to_assigned_agent_and_ops(
    make_agent, make_user, make_referral, client_for
):
    owner = make_agent("agent.owner")
    referral = make_referral(status=Referral.Status.ASSIGNED, assigned_agent=owner)
    ops = make_user("ops.test", is_staff=True)

    for user in (owner.user, ops):
        response = client_for(user).get(f"/api/referrals/{referral.id}/")
        assert response.status_code == 200
        assert response.data["customer_phone"] == "555-0100"
