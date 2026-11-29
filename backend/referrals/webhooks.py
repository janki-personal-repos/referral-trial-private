"""Intake webhook for referrals delivered by the upstream lead platform."""

import logging

from django.conf import settings
from django.db import IntegrityError, transaction
from rest_framework import status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from . import matching
from .events import record_event
from .models import Referral, ReferralEvent

logger = logging.getLogger("referrals.webhooks")

REQUIRED_FIELDS = [
    "event_id",
    "external_id",
    "customer_name",
    "customer_email",
    "customer_phone",
    "state",
    "postal_code",
    "estimated_price",
]


@api_view(["POST"])
@authentication_classes([])
@permission_classes([])
def intake_referral(request):
    if request.headers.get("X-Webhook-Token") != settings.WEBHOOK_TOKEN:
        return Response({"detail": "invalid webhook token"}, status=status.HTTP_403_FORBIDDEN)

    payload = request.data
    missing = [f for f in REQUIRED_FIELDS if not payload.get(f)]
    if missing:
        return Response(
            {"detail": "missing fields", "fields": missing},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Idempotency key: the upstream lead id. Retries arrive with a *new*
    # event_id (see the lead-77401 log excerpt), so event_id cannot be used.
    # The unique constraint on Referral.external_id is the source of truth, so
    # this holds across restarts, multiple workers and concurrent deliveries.
    event_id = str(payload["event_id"])
    external_id = str(payload["external_id"])

    existing = Referral.objects.filter(external_id=external_id).first()
    if existing is not None:
        return _duplicate(existing, event_id)

    try:
        # Referral + offers commit together: if matching fails, nothing is
        # stored and the upstream retry can create the referral cleanly.
        with transaction.atomic():
            referral = Referral.objects.create(
                external_id=external_id,
                customer_name=payload["customer_name"],
                customer_email=payload["customer_email"],
                customer_phone=payload["customer_phone"],
                state=payload["state"],
                postal_code=payload["postal_code"],
                estimated_price=int(payload["estimated_price"]),
                intent_level=payload.get("intent_level", Referral.Intent.WARM),
            )
            record_event(
                referral,
                ReferralEvent.Type.REFERRAL_RECEIVED,
                actor="intake-webhook",
                payload={"event_id": event_id},
            )
            offers = matching.build_offers(referral)
    except IntegrityError:
        # A concurrent delivery of the same lead won the insert.
        return _duplicate(Referral.objects.get(external_id=external_id), event_id)

    logger.info(
        "referral ingested: event_id=%s external_id=%s offers=%d",
        event_id,
        referral.external_id,
        len(offers),
    )
    return Response(
        {"status": "created", "referral_id": referral.id, "offers": len(offers)},
        status=status.HTTP_201_CREATED,
    )


def _duplicate(referral, event_id):
    logger.info(
        "duplicate delivery ignored: event_id=%s external_id=%s referral_id=%s",
        event_id,
        referral.external_id,
        referral.id,
    )
    record_event(
        referral,
        ReferralEvent.Type.DUPLICATE_DELIVERY_IGNORED,
        actor="intake-webhook",
        payload={"event_id": event_id},
    )
    return Response(
        {"status": "duplicate_ignored", "event_id": event_id, "referral_id": referral.id}
    )
