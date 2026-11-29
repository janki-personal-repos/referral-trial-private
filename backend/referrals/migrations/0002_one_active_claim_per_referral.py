from django.db import migrations, models
from django.db.models import Count
from django.utils import timezone


def release_duplicate_active_claims(apps, schema_editor):
    """Resolve pre-existing double assignments so the constraint can be added.

    For each referral with more than one active claim, keep the claim held by
    the referral's assigned_agent (what the dashboard already shows), or the
    earliest claim if none matches. Release the others and leave an audit event
    so Operations can follow up with the released agent and the customer.
    """
    Claim = apps.get_model("referrals", "Claim")
    Referral = apps.get_model("referrals", "Referral")
    ReferralEvent = apps.get_model("referrals", "ReferralEvent")
    Agent = apps.get_model("referrals", "Agent")

    duplicated = (
        Claim.objects.filter(active=True)
        .values("referral_id")
        .annotate(n=Count("id"))
        .filter(n__gt=1)
        .values_list("referral_id", flat=True)
    )
    now = timezone.now()
    for referral in Referral.objects.filter(pk__in=list(duplicated)):
        active = list(Claim.objects.filter(referral=referral, active=True).order_by("created_at"))
        keep = next((c for c in active if c.agent_id == referral.assigned_agent_id), active[0])
        for claim in active:
            if claim.pk == keep.pk:
                continue
            claim.active = False
            claim.released_at = now
            claim.save(update_fields=["active", "released_at"])
            agent = Agent.objects.get(pk=claim.agent_id)
            if agent.active_referral_count > 0:
                agent.active_referral_count -= 1
                agent.save(update_fields=["active_referral_count"])
            ReferralEvent.objects.create(
                referral=referral,
                event_type="ops_override",
                actor="system:migration-0002",
                payload={
                    "reason": "duplicate_active_claim_released",
                    "released_claim_id": claim.pk,
                    "released_agent_id": claim.agent_id,
                    "kept_claim_id": keep.pk,
                    "kept_agent_id": keep.agent_id,
                    "note": "Double assignment found when enforcing one active claim "
                    "per referral. Follow up with the released agent and customer.",
                },
            )


class Migration(migrations.Migration):

    dependencies = [
        ("referrals", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(release_duplicate_active_claims, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="claim",
            constraint=models.UniqueConstraint(
                condition=models.Q(("active", True)),
                fields=("referral",),
                name="one_active_claim_per_referral",
            ),
        ),
    ]
