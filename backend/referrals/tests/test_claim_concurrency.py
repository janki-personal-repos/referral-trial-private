"""Report 3: two agents must never both own the same referral."""

import threading
from datetime import timedelta

import pytest
from django.db import IntegrityError, connection
from django.utils import timezone

from referrals import claims
from referrals.models import Claim, Offer, Referral, ReferralEvent


def _offer(referral, agent):
    return Offer.objects.create(
        referral=referral,
        agent=agent,
        score=0.9,
        eligibility_snapshot={"eligible": True, "reasons": []},
        expires_at=timezone.now() + timedelta(minutes=10),
    )


def _claim_concurrently(offers):
    """Fire claim_offer for every offer at the same instant, one thread each."""
    barrier = threading.Barrier(len(offers))
    results = {}

    def worker(offer):
        try:
            barrier.wait()
            claims.claim_offer(Offer.objects.get(pk=offer.pk), offer.agent)
            results[offer.agent_id] = "claimed"
        except claims.ClaimError as exc:
            results[offer.agent_id] = exc.code
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(o,)) for o in offers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("attempt", range(5))
def test_concurrent_claims_produce_exactly_one_owner(attempt, make_agent, make_referral):
    referral = make_referral(external_id=f"lead-race-{attempt}")
    agents = [make_agent(f"agent.race{attempt}{i}") for i in range(3)]
    offers = [_offer(referral, a) for a in agents]

    results = _claim_concurrently(offers)

    assert sorted(results.values()) == ["already_claimed", "already_claimed", "claimed"]
    winner_id = next(aid for aid, r in results.items() if r == "claimed")

    referral.refresh_from_db()
    assert referral.status == Referral.Status.ASSIGNED
    assert referral.assigned_agent_id == winner_id
    assert list(Claim.objects.filter(referral=referral, active=True).values_list(
        "agent_id", flat=True)) == [winner_id]
    assert referral.events.filter(event_type=ReferralEvent.Type.CLAIM_SUCCEEDED).count() == 1
    assert referral.events.filter(event_type=ReferralEvent.Type.CLAIM_CONFLICTED).count() == 2

    # Losers' offers stay untouched; only the winner's offer is accepted.
    statuses = dict(Offer.objects.filter(referral=referral).values_list("agent_id", "status"))
    assert statuses.pop(winner_id) == Offer.Status.ACCEPTED
    assert set(statuses.values()) == {Offer.Status.PENDING}


@pytest.mark.django_db
def test_losing_claim_gets_409_and_is_audited(make_agent, make_referral, client_for):
    referral = make_referral()
    first, second = make_agent("agent.first"), make_agent("agent.second")
    offer_a, offer_b = _offer(referral, first), _offer(referral, second)

    assert client_for(first.user).post(f"/api/offers/{offer_a.id}/claim/").status_code == 200

    response = client_for(second.user).post(f"/api/offers/{offer_b.id}/claim/")
    assert response.status_code == 409
    assert response.data["code"] == "already_claimed"

    conflict = referral.events.get(event_type=ReferralEvent.Type.CLAIM_CONFLICTED)
    assert conflict.actor == second.name
    assert conflict.payload["offer_id"] == offer_b.id


@pytest.mark.django_db
def test_database_rejects_second_active_claim(make_agent, make_referral):
    referral = make_referral()
    Claim.objects.create(referral=referral, agent=make_agent("agent.one"))
    with pytest.raises(IntegrityError):
        Claim.objects.create(referral=referral, agent=make_agent("agent.two"))
