"""Expire overdue offers and hand their referrals to the next eligible agents.

Run every minute from cron/a scheduler in production, or locally:
    python manage.py expire_offers            # one sweep
    python manage.py expire_offers --loop 30  # sweep every 30 seconds
"""

import time

from django.core.management.base import BaseCommand

from referrals.matching import expire_overdue_offers


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument(
            "--loop", type=int, default=0, metavar="SECONDS",
            help="Keep sweeping every SECONDS seconds instead of running once.",
        )

    def handle(self, *args, loop=0, **options):
        while True:
            result = expire_overdue_offers()
            if result["expired"] or result["offers_sent"] or not loop:
                self.stdout.write(
                    f"expired={result['expired']} referrals_checked={result['referrals_checked']} "
                    f"offers_sent={result['offers_sent']}"
                )
            if not loop:
                return
            time.sleep(loop)
