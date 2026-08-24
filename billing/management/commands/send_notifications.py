from django.core.management.base import BaseCommand

from billing.notifications import send_subscription_reminders


class Command(BaseCommand):
    help = "Send deduplicated subscription renewal reminders. Run daily."

    def handle(self, *args, **options):
        sent = send_subscription_reminders()
        self.stdout.write(self.style.SUCCESS(f"Created {sent} notification delivery record(s)."))
