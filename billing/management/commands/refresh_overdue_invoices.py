from django.core.management.base import BaseCommand

from billing.services import refresh_overdue_invoices


class Command(BaseCommand):
    help = "Mark unpaid invoices overdue when their due date has passed."

    def handle(self, *args, **options):
        count = refresh_overdue_invoices()
        self.stdout.write(self.style.SUCCESS(f"Marked {count} invoice(s) overdue."))
