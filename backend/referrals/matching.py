"""Candidate scoring and offer generation for incoming referrals."""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from . import eligibility
from .events import record_event
from .models import Agent, Offer, Referral, ReferralEvent

OFFER_TTL_MINUTES = 10
MAX_OFFERS_PER_REFERRAL = 3

# Weights tuned during the Q2 spike; see notebook in the pilot planning doc.
WEIGHT_GEO = 0.30
WEIGHT_PRICE = 0.20
WEIGHT_PERFORMANCE = 0.30
WEIGHT_CAPACITY = 0.20


def score_agent(agent, referral):
    """Score an agent for a referral. Higher is better.

    Ranking only: callers must exclude ineligible agents first (see build_offers).
    """
    explanation = {}

    geo = 0.0
    if referral.state in (agent.licensed_states or []):
        geo += 0.5
    if any(referral.postal_code.startswith(p) for p in (agent.service_area_zip_prefixes or [])):
        geo += 0.5
    explanation["geo_fit"] = round(geo, 3)

    span = max(agent.maximum_price - agent.minimum_price, 1)
    midpoint = agent.minimum_price + span / 2
    price = max(0.0, 1.0 - abs(referral.estimated_price - midpoint) / max(midpoint, 1))
    explanation["price_fit"] = round(price, 3)

    performance = agent.performance_score if agent.performance_score is not None else 1.0
    explanation["performance"] = round(performance, 3)

    capacity_headroom = max(agent.capacity - agent.active_referral_count, 0)
    capacity = min(capacity_headroom / max(agent.capacity, 1), 1.0)
    explanation["capacity"] = round(capacity, 3)

    score = (
        WEIGHT_GEO * geo
        + WEIGHT_PRICE * price
        + WEIGHT_PERFORMANCE * performance
        + WEIGHT_CAPACITY * capacity
    )

    snapshot = eligibility.evaluate(agent, referral)
    explanation["total"] = round(score, 3)

    return score, explanation, snapshot


def _ranked_candidates(referral, exclude_agent_ids=()):
    """Eligible agents for the referral, best first. Returns (considered, candidates)."""
    considered = 0
    candidates = []
    agents = Agent.objects.filter(active=True, suspended=False).exclude(pk__in=exclude_agent_ids)
    for agent in agents:
        considered += 1
        score, explanation, snapshot = score_agent(agent, referral)
        if snapshot["eligible"]:
            candidates.append((score, agent, explanation, snapshot))
    candidates.sort(key=lambda item: item[0], reverse=True)
    return considered, candidates


def _send_offers(referral, candidates, limit, now, round_name):
    offers = []
    for score, agent, explanation, snapshot in candidates[:limit]:
        offer = Offer.objects.create(
            referral=referral,
            agent=agent,
            score=score,
            score_explanation=explanation,
            eligibility_snapshot=snapshot,
            expires_at=now + timedelta(minutes=OFFER_TTL_MINUTES),
        )
        offers.append(offer)
        record_event(
            referral,
            ReferralEvent.Type.OFFER_SENT,
            actor="matching",
            payload={"agent_id": agent.id, "score": round(score, 3), "round": round_name},
        )
    return offers


def build_offers(referral):
    """Rank eligible agents for a referral and create offers for the top candidates.

    Eligibility is a hard constraint (brief: domain rules): an agent failing any
    rule is never offered the referral, however well they would score.
    """
    now = timezone.now()
    considered, candidates = _ranked_candidates(referral)
    record_event(
        referral,
        ReferralEvent.Type.CANDIDATES_GENERATED,
        actor="matching",
        payload={"considered": considered, "eligible": len(candidates)},
    )
    offers = _send_offers(referral, candidates, MAX_OFFERS_PER_REFERRAL, now, "initial")
    if offers:
        referral.status = Referral.Status.OFFERED
        referral.save(update_fields=["status"])
    return offers


def refill_offers(referral):
    """Top the referral back up to MAX_OFFERS_PER_REFERRAL live offers.

    Called after an offer is declined or expires, so the workflow continues to
    the next eligible agent (brief: claiming rules). Agents who already had an
    offer for this referral are not asked again. When nobody is left, the
    referral returns to "new" with a matching_exhausted event so Operations can
    step in. Must run inside transaction.atomic(): the referral row is locked,
    which serializes refills with each other and with claims.
    """
    now = timezone.now()
    referral = Referral.objects.select_for_update().get(pk=referral.pk)
    if referral.status not in (Referral.Status.NEW, Referral.Status.OFFERED):
        return []  # assigned or closed: nothing to hand on

    live = referral.offers.filter(status=Offer.Status.PENDING, expires_at__gt=now).count()
    offers = []
    if live < MAX_OFFERS_PER_REFERRAL:
        already_offered = list(referral.offers.values_list("agent_id", flat=True))
        _, candidates = _ranked_candidates(referral, exclude_agent_ids=already_offered)
        offers = _send_offers(
            referral, candidates, MAX_OFFERS_PER_REFERRAL - live, now, "refill"
        )

    if live or offers:
        if referral.status != Referral.Status.OFFERED:
            referral.status = Referral.Status.OFFERED
            referral.save(update_fields=["status"])
    elif referral.status == Referral.Status.OFFERED:
        referral.status = Referral.Status.NEW
        referral.save(update_fields=["status"])
        record_event(
            referral,
            ReferralEvent.Type.MATCHING_EXHAUSTED,
            actor="matching",
            payload={"agents_offered": referral.offers.count()},
        )
    return offers


def expire_overdue_offers():
    """Expire overdue offers system-wide and hand their referrals on.

    Also revives referrals already stalled in "offered" with no pending offer
    (e.g. declined before refilling existed). Safe to run concurrently: offers
    being handled elsewhere are skipped, and refills lock the referral row.
    Run it on a schedule (manage.py expire_offers); the agent queue and Ops
    dashboard also call it so state is current whenever someone looks.
    """
    now = timezone.now()
    with transaction.atomic():
        overdue = list(
            Offer.objects.select_for_update(skip_locked=True, of=("self",))
            .select_related("referral")
            .filter(status=Offer.Status.PENDING, expires_at__lt=now)
        )
        for offer in overdue:
            offer.status = Offer.Status.EXPIRED
            offer.save(update_fields=["status"])
            record_event(
                offer.referral,
                ReferralEvent.Type.OFFER_EXPIRED,
                actor="system",
                payload={"offer_id": offer.id},
            )

    referral_ids = {offer.referral_id for offer in overdue}
    referral_ids.update(
        Referral.objects.filter(status=Referral.Status.OFFERED)
        .exclude(offers__status=Offer.Status.PENDING)
        .values_list("id", flat=True)
    )
    sent = 0
    for referral_id in sorted(referral_ids):
        with transaction.atomic():
            sent += len(refill_offers(Referral(pk=referral_id)))
    return {"expired": len(overdue), "referrals_checked": len(referral_ids), "offers_sent": sent}
