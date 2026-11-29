from django.utils import timezone
from rest_framework import serializers

from .models import Agent, Claim, Offer, Referral, ReferralEvent


class AgentSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Agent
        fields = ["id", "name", "email", "performance_score", "active_referral_count", "capacity"]


class ReferralSerializer(serializers.ModelSerializer):
    assigned_agent = AgentSummarySerializer(read_only=True)

    class Meta:
        model = Referral
        fields = [
            "id",
            "external_id",
            "customer_name",
            "customer_email",
            "customer_phone",
            "state",
            "postal_code",
            "estimated_price",
            "intent_level",
            "status",
            "assigned_agent",
            "created_at",
        ]


class OfferReferralSerializer(serializers.ModelSerializer):
    """What an agent may see before owning the referral: no contact details.

    Phone and email are only available once claimed (see ReferralSerializer via
    the referral detail endpoint, restricted to the assigned agent and Ops).
    """

    class Meta:
        model = Referral
        fields = [
            "id",
            "external_id",
            "customer_name",
            "state",
            "postal_code",
            "estimated_price",
            "intent_level",
            "status",
            "created_at",
        ]


class OfferSerializer(serializers.ModelSerializer):
    referral = OfferReferralSerializer(read_only=True)

    class Meta:
        model = Offer
        fields = [
            "id",
            "referral",
            "score",
            "score_explanation",
            "eligibility_snapshot",
            "status",
            "offered_at",
            "expires_at",
            "responded_at",
        ]


class ReferralEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReferralEvent
        fields = ["id", "event_type", "actor", "payload", "created_at"]


class ClaimSerializer(serializers.ModelSerializer):
    agent = AgentSummarySerializer(read_only=True)

    class Meta:
        model = Claim
        fields = ["id", "agent", "active", "created_at", "released_at"]


class OpsReferralSerializer(serializers.ModelSerializer):
    """Dashboard row. Expects the queryset from views.ops_referral_queryset():
    everything below reads prefetched data, so the query count is constant.
    The full event timeline is fetched per referral on demand (events endpoint).
    """

    assigned_agent = serializers.SerializerMethodField()
    offers = serializers.SerializerMethodField()
    event_count = serializers.IntegerField(read_only=True)
    age_minutes = serializers.SerializerMethodField()

    class Meta:
        model = Referral
        fields = [
            "id",
            "external_id",
            "customer_name",
            "state",
            "postal_code",
            "estimated_price",
            "intent_level",
            "status",
            "assigned_agent",
            "age_minutes",
            "offers",
            "event_count",
            "created_at",
        ]

    def get_assigned_agent(self, obj):
        agent = obj.assigned_agent
        if agent is None:
            return None
        return {"id": agent.id, "name": agent.name, "email": agent.email}

    def get_offers(self, obj):
        # obj.offers.all() is prefetched (newest first); no per-row query.
        return [
            {
                "id": offer.id,
                "agent": offer.agent.name,
                "score": offer.score,
                "status": offer.status,
                "offered_at": offer.offered_at,
                "expires_at": offer.expires_at,
            }
            for offer in obj.offers.all()
        ]

    def get_age_minutes(self, obj):
        return int((timezone.now() - obj.created_at).total_seconds() // 60)
