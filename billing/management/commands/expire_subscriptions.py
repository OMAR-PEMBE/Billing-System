import time

from django.core.management.base import BaseCommand, CommandError

from billing.services import expire_due_subscriptions, refresh_overdue_invoices
from billing.notifications import send_subscription_reminders
from network.backends import disconnect_expired_sessions


class Command(BaseCommand):
    help = "Suspend expired subscriptions and disable their router access."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report due subscriptions without changing anything.",
        )
        parser.add_argument(
            "--watch",
            action="store_true",
            help="Keep checking continuously (development use).",
        )
        parser.add_argument(
            "--interval",
            type=int,
            default=60,
            help="Seconds between checks in watch mode (default: 60).",
        )

    def handle(self, *args, **options):
        if options["interval"] < 10:
            raise CommandError("The monitoring interval must be at least 10 seconds.")
        if options["dry_run"] and options["watch"]:
            raise CommandError("Use either --dry-run or --watch, not both.")

        while True:
            result = expire_due_subscriptions(dry_run=options["dry_run"])
            session_result = (
                {"due": 0, "disconnected": 0, "failed": []}
                if options["dry_run"]
                else disconnect_expired_sessions()
            )
            overdue_count = 0 if options["dry_run"] else refresh_overdue_invoices()
            reminder_count = 0 if options["dry_run"] else send_subscription_reminders()
            self._report(result, session_result, options["dry_run"])
            if overdue_count:
                self.stdout.write(f"Marked {overdue_count} invoice(s) overdue.")
            if reminder_count:
                self.stdout.write(f"Sent/logged {reminder_count} renewal notification(s).")
            if not options["watch"]:
                return
            time.sleep(options["interval"])

    def _report(self, result, session_result, dry_run):
        prefix = "Dry run" if dry_run else "Expiry check"
        self.stdout.write(
            f"{prefix}: {result['due']} due, {result['suspended']} suspended, "
            f"{len(result['failed'])} failed; {session_result['disconnected']} sessions disconnected."
        )
        for failure in result["failed"]:
            self.stderr.write(
                f"Subscription {failure['subscription_id']} ({failure['customer']}): {failure['error']}"
            )
        for failure in session_result["failed"]:
            self.stderr.write(f"Session {failure['session_id']}: {failure['error']}")
