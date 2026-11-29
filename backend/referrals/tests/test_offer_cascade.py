"""Report 4: a declined or expired offer must hand the referral to the next agent."""

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone

from referrals import claims, matching
from referrals.models import Claim, Offer, Referral, ReferralEvent

pytestmark = pytest.mark.django_db


@pytest.fixture
def ranked_agents(make_agent):
    """Five eligible agents, best first (ranking is driven by performance)."""
    return [make_agent(f"agent.r{i}", performance_score=0.9 - i * 0.1) for i in range(5)]


@pytest.fixture
def offered_referral(ranked_agents, make_referral):
    referral = make_referral()
    matching.build_offers(referral)  # offers to r0, r1, r2
    return referral


def pending_agents(referral):
    return set(
        referral.offers.filter(status=Offer.Status.PENDING).values_list("agent__user__username",
                                                                        flat=True)
    )


def expire(offer):
    Offer.objects.filter(pk=offer.pk).update(expires_at=timezone.now() - timedelta(seconds=1))


def test_decline_offers_referral_to_next_best_agent(offered_referral):
    assert pending_agents(offered_referral) == {"agent.r0", "agent.r1", "agent.r2"}
    declined = offered_referral.offers.get(agent__user__username="agent.r0")

    claims.decline_offer(declined, declined.agent)

    assert pending_agents(offered_referral) == {"agent.r1", "agent.r2", "agent.r3"}
    new_offer = offered_referral.offers.get(agent__user__username="agent.r3")
    assert new_offer.eligibility_snapshot["eligible"] is True
    assert new_offer.expires_at > timezone.now() + timedelta(minutes=9)


def test_expired_offers_are_swept_and_replaced(offered_referral):
    for offer in offered_referral.offers.filter(agent__user__username__in=["agent.r0", "agent.r1"]):
        expire(offer)

    result = matching.expire_overdue_offers()

    assert result["expired"] == 2
    assert pending_agents(offered_referral) == {"agent.r2", "agent.r3", "agent.r4"}
    expired_events = offered_referral.events.filter(event_type=ReferralEvent.Type.OFFER_EXPIRED)
    assert expired_events.count() == 2


def test_agents_are_never_offered_the_same_referral_twice(offered_referral):
    for _ in range(3):
        for offer in offered_referral.offers.filter(status=Offer.Status.PENDING):
            expire(offer)
        matching.expire_overdue_offers()

    agent_ids = list(offered_referral.offers.values_list("agent_id", flat=True))
    assert len(agent_ids) == len(set(agent_ids)) == 5


def test_exhausted_referral_is_flagged_for_ops(offered_referral):
    for _ in range(3):
        for offer in offered_referral.offers.filter(status=Offer.Status.PENDING):
            expire(offer)
        matching.expire_overdue_offers()

    offered_referral.refresh_from_db()
    assert offered_referral.status == Referral.Status.NEW
    assert not offered_referral.offers.filter(status=Offer.Status.PENDING).exists()
    exhausted = offered_referral.events.filter(event_type=ReferralEvent.Type.MATCHING_EXHAUSTED)
    assert exhausted.count() == 1  # flagged once, not on every sweep


def test_refill_skips_ineligible_agents(offered_referral, ranked_agents):
    ranked_agents[3].suspended = True
    ranked_agents[3].save()
    declined = offered_referral.offers.get(agent=ranked_agents[0])

    claims.decline_offer(declined, declined.agent)

    assert pending_agents(offered_referral) == {"agent.r1", "agent.r2", "agent.r4"}


def test_no_refill_once_referral_is_assigned(offered_referral, ranked_agents):
    winner = offered_referral.offers.get(agent=ranked_agents[0])
    claims.claim_offer(winner, ranked_agents[0])
    loser = offered_referral.offers.get(agent=ranked_agents[1])

    claims.decline_offer(loser, ranked_agents[1])
    matching.expire_overdue_offers()

    assert not offered_referral.offers.filter(agent__in=ranked_agents[3:]).exists()
    assert Claim.objects.filter(referral=offered_referral, active=True).count() == 1


def test_sweep_revives_already_stalled_referrals(ranked_agents, make_referral):
    """lead-00007/8/9: status 'offered' but every offer already declined/expired."""
    referral = make_referral(status=Referral.Status.OFFERED)
    for agent in ranked_agents[:3]:
        Offer.objects.create(
            referral=referral, agent=agent, score=0.5, status=Offer.Status.EXPIRED,
            eligibility_snapshot={"eligible": True, "reasons": []},
            expires_at=timezone.now() - timedelta(hours=2),
        )

    matching.expire_overdue_offers()

    assert pending_agents(referral) == {"agent.r3", "agent.r4"}


def test_loading_any_queue_runs_the_sweep(offered_referral, ranked_agents, client_for):
    for offer in offered_referral.offers.filter(agent=ranked_agents[0]):
        expire(offer)

    # r3 has never been offered this referral; loading their queue sweeps first.
    response = client_for(ranked_agents[3].user).get("/api/offers/mine/")

    assert [o["referral"]["id"] for o in response.data] == [offered_referral.id]


def test_expire_offers_command(offered_referral):
    for offer in offered_referral.offers.all():
        expire(offer)
    call_command("expire_offers")
    assert pending_agents(offered_referral) == {"agent.r3", "agent.r4"}
