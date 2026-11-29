"""Report 5: a claim must never be left half-done or reported inaccurately."""

from datetime import timedelta

import pytest
from django.utils import timezone

from referrals import claims
from referrals.models import Agent, Claim, Offer, Referral, ReferralEvent

pytestmark = pytest.mark.django_db


@pytest.fixture
def offer_for(make_agent, make_referral):
    def _make(**referral_kwargs):
        return Offer.objects.create(
            referral=make_referral(**referral_kwargs),
            agent=make_agent(),
            score=0.9,
            eligibility_snapshot={"eligible": True, "reasons": []},
            expires_at=timezone.now() + timedelta(minutes=10),
        )

    return _make


def test_notification_failure_keeps_claim_and_is_audited(offer_for, client_for):
    # The phone number from the lead-00004 log excerpt.
    offer = offer_for(customer_phone="555-0157 ext. TBD")

    response = client_for(offer.agent.user).post(f"/api/offers/{offer.id}/claim/")

    assert response.status_code == 200
    assert response.data["status"] == "claimed"
    assert response.data["notification_sent"] is False
    assert response.data["warning"]

    referral = Referral.objects.get(pk=offer.referral_id)
    assert referral.status == Referral.Status.ASSIGNED
    assert referral.assigned_agent_id == offer.agent_id
    assert Claim.objects.filter(referral=referral, active=True).count() == 1

    events = list(referral.events.values_list("event_type", flat=True))
    assert events[-3:] == [
        ReferralEvent.Type.CLAIM_ATTEMPTED,
        ReferralEvent.Type.CLAIM_SUCCEEDED,
        ReferralEvent.Type.NOTIFICATION_FAILED,
    ]
    failed = referral.events.get(event_type=ReferralEvent.Type.NOTIFICATION_FAILED)
    assert "ext. TBD" in failed.payload["error"]


def test_successful_claim_reports_notification_sent(offer_for, client_for):
    offer = offer_for()
    response = client_for(offer.agent.user).post(f"/api/offers/{offer.id}/claim/")
    assert response.status_code == 200
    assert response.data["notification_sent"] is True
    assert "warning" not in response.data


def test_failure_mid_claim_rolls_back_everything(offer_for, monkeypatch):
    """If anything breaks while assigning, no partial state may be left behind."""
    offer = offer_for()
    count_before = offer.agent.active_referral_count
    real_record_event = claims.record_event

    def failing_record_event(referral, event_type, **kwargs):
        if event_type == ReferralEvent.Type.CLAIM_SUCCEEDED:
            raise RuntimeError("database hiccup")
        return real_record_event(referral, event_type, **kwargs)

    monkeypatch.setattr(claims, "record_event", failing_record_event)

    with pytest.raises(RuntimeError):
        claims.claim_offer(offer, offer.agent)

    referral = Referral.objects.get(pk=offer.referral_id)
    assert referral.status != Referral.Status.ASSIGNED
    assert referral.assigned_agent_id is None
    assert not Claim.objects.filter(referral=referral).exists()
    assert Offer.objects.get(pk=offer.pk).status == Offer.Status.PENDING
    assert Agent.objects.get(pk=offer.agent_id).active_referral_count == count_before
