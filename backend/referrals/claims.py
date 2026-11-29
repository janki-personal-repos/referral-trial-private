"""Claim handling: an agent accepts an offer and takes ownership of the referral."""

import logging
from typing import NamedTuple

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from . import eligibility, matching, notifications
from .events import record_event
from .models import Agent, Claim, Offer, Referral, ReferralEvent

logger = logging.getLogger("referrals.claims")


class ClaimResult(NamedTuple):
    claim: Claim
    notification_sent: bool


class ClaimError(Exception):
    def __init__(self, message, code="claim_failed"):
        super().__init__(message)
        self.code = code


def claim_offer(offer, agent):
    """Accept an offer on behalf of the agent and assign the referral.

    Concurrency: the referral row is locked (SELECT ... FOR UPDATE) for the
    duration of the check-and-assign, so concurrent claims on the same referral
    are serialized and only the first one wins. The partial unique constraint
    on Claim (one active claim per referral) is the database-level backstop.
    """
    record_event(
        offer.referral,
        ReferralEvent.Type.CLAIM_ATTEMPTED,
        actor=agent.name,
        payload={"offer_id": offer.id},
    )

    try:
        claim = _claim_locked(offer.pk, agent)
    except ClaimError as exc:
        if exc.code == "already_claimed":
            # Recorded outside the rolled-back transaction so Ops can see the loser.
            record_event(
                offer.referral,
                ReferralEvent.Type.CLAIM_CONFLICTED,
                actor=agent.name,
                payload={"offer_id": offer.id},
            )
        raise

    # The claim is committed at this point. The notification is a side effect:
    # if the gateway rejects it, the agent still owns the referral, so report
    # the failure (to the agent and in the audit trail) instead of erroring.
    try:
        notifications.send_claim_confirmation(claim)
    except notifications.NotificationError as exc:
        logger.warning("claim %s committed but notification failed: %s", claim.id, exc)
        record_event(
            claim.referral,
            ReferralEvent.Type.NOTIFICATION_FAILED,
            actor="notifications",
            payload={"claim_id": claim.id, "error": str(exc)},
        )
        return ClaimResult(claim=claim, notification_sent=False)
    return ClaimResult(claim=claim, notification_sent=True)


def _claim_locked(offer_id, agent):
    with transaction.atomic():
        # Lock the referral first: it is the contended resource across offers.
        offer = Offer.objects.select_related("referral").get(pk=offer_id)
        referral = Referral.objects.select_for_update().get(pk=offer.referral_id)
        offer = Offer.objects.select_for_update().get(pk=offer_id)  # fresh, post-lock

        if offer.status != Offer.Status.PENDING:
            raise ClaimError("This offer is no longer open.", code="offer_not_open")
        if offer.expires_at < timezone.now():
            raise ClaimError("This offer has expired.", code="offer_expired")
        if referral.status == Referral.Status.ASSIGNED:
            raise ClaimError("This referral has already been claimed.", code="already_claimed")
        if Claim.objects.filter(referral=referral, active=True).exists():
            raise ClaimError("This referral has already been claimed.", code="already_claimed")

        # Re-check eligibility against the agent's current state, not the offer's
        # snapshot: they may have been suspended or filled up since matching.
        # Locking the agent row stops two simultaneous claims on different
        # referrals from both taking the agent's last unit of capacity.
        locked_agent = Agent.objects.select_for_update().get(pk=agent.pk)
        snapshot = eligibility.evaluate(locked_agent, referral)
        if not snapshot["eligible"]:
            raise ClaimError(
                "You are not currently eligible for this referral "
                f"({', '.join(snapshot['reasons'])}).",
                code="not_eligible",
            )

        try:
            with transaction.atomic():
                claim = Claim.objects.create(referral=referral, agent=agent)
        except IntegrityError as exc:
            raise ClaimError(
                "This referral has already been claimed.", code="already_claimed"
            ) from exc

        referral.status = Referral.Status.ASSIGNED
        referral.assigned_agent = agent
        referral.save(update_fields=["status", "assigned_agent"])

        offer.status = Offer.Status.ACCEPTED
        offer.responded_at = timezone.now()
        offer.save(update_fields=["status", "responded_at"])

        # F() expression: an atomic increment, so concurrent claims by the same
        # agent on different referrals do not lose updates.
        Agent.objects.filter(pk=agent.pk).update(
            active_referral_count=F("active_referral_count") + 1
        )
        agent.refresh_from_db(fields=["active_referral_count"])

        record_event(
            referral,
            ReferralEvent.Type.CLAIM_SUCCEEDED,
            actor=agent.name,
            payload={"offer_id": offer.id, "claim_id": claim.id},
        )
        return claim


def decline_offer(offer, agent):
    """Record that the agent passed on the offer and hand the referral on."""
    with transaction.atomic():
        # Same lock order as claims (referral, then offer) to avoid deadlocks.
        Referral.objects.select_for_update().get(pk=offer.referral_id)
        offer = Offer.objects.select_for_update().select_related("referral").get(pk=offer.pk)
        if offer.status != Offer.Status.PENDING:
            raise ClaimError("This offer is no longer open.", code="offer_not_open")

        offer.status = Offer.Status.DECLINED
        offer.responded_at = timezone.now()
        offer.save(update_fields=["status", "responded_at"])

        record_event(
            offer.referral,
            ReferralEvent.Type.OFFER_DECLINED,
            actor=agent.name,
            payload={"offer_id": offer.id},
        )
        matching.refill_offers(offer.referral)
    return offer
