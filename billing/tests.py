from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.core.files.uploadedfile import SimpleUploadedFile

from accounts.models import Business, User
from network.models import Location, Router, RouterCommandLog

from .models import Customer, CustomerAccount, ImportBatch, Invoice, InvoiceItem, NotificationLog, Payment, PaymentIntent, Refund, ServicePlan, Subscription
from .notifications import notify_network_incident, send_subscription_reminders
from .payment_services import complete_payment_intent, fail_payment_intent
from .services import activate_subscription, expire_due_subscriptions, refresh_overdue_invoices, renew_subscription, suspend_subscription


class SubscriptionRouterServiceTests(TestCase):
    def setUp(self):
        self.business = Business.objects.create(name="Demo ISP", business_code="ISP", phone="0700000000")
        self.location = Location.objects.create(business=self.business, name="Main")
        self.router = Router.objects.create(
            location=self.location,
            name="Simulator",
            backend=Router.Backend.SIMULATED,
        )
        self.customer = Customer.objects.create(
            business=self.business,
            location=self.location,
            full_name="Test Customer",
            phone="0711111111",
            account_number="ACC-001",
        )
        self.plan = ServicePlan.objects.create(
            business=self.business,
            name="Home 10",
            download_speed_mbps=10,
            upload_speed_mbps=4,
            price="10000.00",
        )
        self.subscription = Subscription.objects.create(
            customer=self.customer,
            service_plan=self.plan,
            router=self.router,
            status=Subscription.Status.SUSPENDED,
            started_on=date(2026, 8, 21),
            ended_on=date(2026, 9, 20),
        )

    def test_activation_provisions_plan_and_marks_subscription_active(self):
        account = activate_subscription(self.subscription)
        self.subscription.refresh_from_db()
        self.assertEqual(self.subscription.status, Subscription.Status.ACTIVE)
        self.assertEqual(account.username, "ACC-001")
        self.assertEqual(account.download_speed_mbps, 10)
        self.assertEqual(account.upload_speed_mbps, 4)
        self.assertIsNotNone(account.expires_at)

    def test_suspension_disables_router_account(self):
        account = activate_subscription(self.subscription)
        suspend_subscription(self.subscription)
        account.refresh_from_db()
        self.subscription.refresh_from_db()
        self.assertFalse(account.is_active)
        self.assertEqual(self.subscription.status, Subscription.Status.SUSPENDED)
        self.assertEqual(RouterCommandLog.objects.count(), 3)

    def test_activation_requires_router(self):
        self.subscription.router = None
        with self.assertRaises(ValidationError):
            activate_subscription(self.subscription)

    def test_expiry_suspends_subscription_and_router_account(self):
        account = activate_subscription(self.subscription)
        result = expire_due_subscriptions(today=date(2026, 9, 21))
        account.refresh_from_db()
        self.subscription.refresh_from_db()
        self.assertEqual(result["due"], 1)
        self.assertEqual(result["suspended"], 1)
        self.assertFalse(account.is_active)
        self.assertEqual(self.subscription.status, Subscription.Status.SUSPENDED)

    def test_expiry_does_not_suspend_on_inclusive_end_date(self):
        account = activate_subscription(self.subscription)
        result = expire_due_subscriptions(today=date(2026, 9, 20))
        account.refresh_from_db()
        self.assertEqual(result["due"], 0)
        self.assertTrue(account.is_active)

    def test_expiry_dry_run_does_not_change_access(self):
        account = activate_subscription(self.subscription)
        result = expire_due_subscriptions(today=date(2026, 9, 21), dry_run=True)
        account.refresh_from_db()
        self.subscription.refresh_from_db()
        self.assertEqual(result["due"], 1)
        self.assertEqual(result["suspended"], 0)
        self.assertTrue(account.is_active)
        self.assertEqual(self.subscription.status, Subscription.Status.ACTIVE)

    def test_renewal_restarts_expired_subscription_from_today(self):
        self.subscription.ended_on = date(2026, 8, 10)
        self.subscription.status = Subscription.Status.SUSPENDED
        self.subscription.save(update_fields=["ended_on", "status"])
        account = renew_subscription(self.subscription, today=date(2026, 8, 21))
        self.subscription.refresh_from_db()
        self.assertEqual(self.subscription.ended_on, date(2026, 9, 20))
        self.assertEqual(self.subscription.status, Subscription.Status.ACTIVE)
        self.assertTrue(account.is_active)

    def test_renewal_extends_current_subscription_after_existing_end(self):
        account = renew_subscription(self.subscription, today=date(2026, 8, 21))
        self.subscription.refresh_from_db()
        self.assertEqual(self.subscription.ended_on, date(2026, 10, 20))
        self.assertEqual(account.expires_at.date(), date(2026, 10, 20))

    def test_two_period_renewal(self):
        renew_subscription(self.subscription, periods=2, today=date(2026, 8, 21))
        self.subscription.refresh_from_db()
        self.assertEqual(self.subscription.ended_on, date(2026, 11, 20))


class SimulatedPaymentTests(SubscriptionRouterServiceTests):
    def setUp(self):
        super().setUp()
        self.invoice = Invoice.objects.create(
            business=self.business,
            customer=self.customer,
            subscription=self.subscription,
            issued_on=date(2026, 8, 21),
            due_date=date(2026, 8, 21),
            billing_period_start=date(2026, 8, 21),
            billing_period_end=date(2026, 9, 20),
        )
        InvoiceItem.objects.create(invoice=self.invoice, description="Monthly Wi-Fi", unit_price=Decimal("10000.00"))
        self.intent = PaymentIntent.objects.create(
            invoice=self.invoice,
            method=Payment.Method.MPESA,
            phone="0711111111",
        )

    def test_confirmation_pays_invoice_and_activates_access(self):
        payment, subscription, account = complete_payment_intent(self.intent, provider_reference="SIM-TEST-1")
        self.intent.refresh_from_db()
        self.invoice.refresh_from_db()
        subscription.refresh_from_db()
        self.assertEqual(payment.amount, self.invoice.total_amount)
        self.assertEqual(self.intent.status, PaymentIntent.Status.COMPLETED)
        self.assertEqual(self.invoice.status, Invoice.Status.PAID)
        self.assertEqual(subscription.status, Subscription.Status.ACTIVE)
        self.assertTrue(account.is_active)

    def test_confirmation_is_idempotent(self):
        first, _, _ = complete_payment_intent(self.intent, provider_reference="SIM-TEST-2")
        second, _, account = complete_payment_intent(self.intent, provider_reference="SIM-TEST-2")
        self.assertEqual(first.pk, second.pk)
        self.assertIsNone(account)
        self.assertEqual(Payment.objects.filter(payment_intent=self.intent).count(), 1)

    @override_settings(DEBUG=True)
    def test_simulator_endpoint_completes_payment(self):
        response = self.client.post(
            f"/portal/payment/{self.intent.pk}/simulate-success/",
        )
        self.assertEqual(response.status_code, 200, response.content.decode())
        self.assertContains(response, "Payment successful")
        self.intent.refresh_from_db()
        self.assertEqual(self.intent.status, PaymentIntent.Status.COMPLETED)

class BusinessManagementTests(TestCase):
    def setUp(self):
        self.business = Business.objects.create(name="Managed ISP", business_code="MANAGED", phone="0700000000")
        self.other_business = Business.objects.create(name="Other ISP", business_code="OTHER", phone="0722222222")
        self.owner = User.objects.create_user(
            username="owner", password="test-password", business=self.business, role=User.Role.BUSINESS_OWNER
        )
        self.location = Location.objects.create(business=self.business, name="Main")
        self.customer = Customer.objects.create(
            business=self.business, location=self.location, full_name="Searchable Customer",
            phone="0711111111", account_number="ACC-SEARCH",
        )
        self.other_location = Location.objects.create(business=self.other_business, name="Other")
        self.other_customer = Customer.objects.create(
            business=self.other_business, location=self.other_location, full_name="Private Customer",
            phone="0733333333", account_number="PRIVATE",
        )
        self.client.force_login(self.owner)

    def test_customer_list_searches_within_business(self):
        response = self.client.get(reverse("billing:operations", args=["customers"]), {"q": "Searchable"})
        self.assertContains(response, "Searchable Customer")
        self.assertNotContains(response, "Private Customer")

    def test_owner_can_edit_own_customer(self):
        response = self.client.post(
            reverse("billing:edit_record", args=["customers", self.customer.pk]),
            {
                "full_name": "Updated Customer", "phone": self.customer.phone, "email": "",
                "location": self.location.pk, "address": "", "account_number": self.customer.account_number,
                "is_active": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.full_name, "Updated Customer")

    def test_owner_cannot_archive_another_business_record(self):
        response = self.client.post(reverse("billing:archive_record", args=["customers", self.other_customer.pk]))
        self.assertEqual(response.status_code, 404)
        self.other_customer.refresh_from_db()
        self.assertTrue(self.other_customer.is_active)

    def test_owner_can_manage_locations_and_staff_users(self):
        location_response = self.client.get(reverse("billing:operations", args=["locations"]))
        users_response = self.client.get(reverse("billing:operations", args=["users"]))
        self.assertEqual(location_response.status_code, 200)
        self.assertEqual(users_response.status_code, 200)

    def test_manager_only_sees_assigned_location(self):
        manager = User.objects.create_user(
            username="manager", password="test-password", business=self.business,
            role=User.Role.MANAGER,
        )
        manager.assigned_locations.add(self.location)
        self.client.force_login(manager)
        response = self.client.get(reverse("billing:operations", args=["customers"]))
        self.assertContains(response, "Searchable Customer")
        self.assertNotContains(response, "Private Customer")
        self.assertEqual(self.client.get(reverse("billing:operations", args=["routers"])).status_code, 403)

    def test_csv_export_is_tenant_scoped(self):
        response = self.client.get(reverse("billing:export_records", args=["customers"]))
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response["Content-Type"])
        content = response.content.decode()
        self.assertIn("Searchable Customer", content)
        self.assertNotIn("Private Customer", content)

    def test_bulk_archive_only_changes_selected_business_records(self):
        response = self.client.post(
            reverse("billing:bulk_archive_records", args=["customers"]),
            {"selected": [self.customer.pk, self.other_customer.pk]},
        )
        self.assertEqual(response.status_code, 302)
        self.customer.refresh_from_db()
        self.other_customer.refresh_from_db()
        self.assertFalse(self.customer.is_active)
        self.assertTrue(self.other_customer.is_active)

    def test_csv_template_download(self):
        response = self.client.get(reverse("billing:import_template", args=["locations"]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content.decode().splitlines()[0], "name,address,is_active")

    def test_location_import_previews_then_commits_atomically(self):
        upload = SimpleUploadedFile(
            "locations.csv",
            b"name,address,is_active\nImported Site,Market Road,true\n",
            content_type="text/csv",
        )
        preview = self.client.post(reverse("billing:import_records", args=["locations"]), {"csv_file": upload})
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "Imported Site")
        self.assertFalse(Location.objects.filter(business=self.business, name="Imported Site").exists())
        token_key = next(key for key in self.client.session.keys() if key.startswith("csv_import_"))
        token = token_key.removeprefix("csv_import_")
        commit = self.client.post(reverse("billing:import_records", args=["locations"]), {"token": token})
        self.assertEqual(commit.status_code, 302)
        self.assertTrue(Location.objects.filter(business=self.business, name="Imported Site").exists())
        self.assertEqual(ImportBatch.objects.filter(business=self.business, imported_rows=1).count(), 1)

    def test_duplicate_rows_block_entire_import(self):
        upload = SimpleUploadedFile(
            "locations.csv",
            b"name,address,is_active\nDuplicate,A,true\nDuplicate,B,true\n",
            content_type="text/csv",
        )
        response = self.client.post(reverse("billing:import_records", args=["locations"]), {"csv_file": upload})
        self.assertContains(response, "duplicate name")
        self.assertFalse(Location.objects.filter(business=self.business, name="Duplicate").exists())

    def test_agent_cannot_import(self):
        agent = User.objects.create_user(
            username="import-agent", password="test-password", business=self.business, role=User.Role.AGENT
        )
        self.client.force_login(agent)
        response = self.client.get(reverse("billing:import_records", args=["customers"]))
        self.assertEqual(response.status_code, 403)


class InvoiceFunctionalityTests(TestCase):
    def setUp(self):
        self.business = Business.objects.create(name="Invoice ISP", business_code="INV", phone="0700000000")
        self.location = Location.objects.create(business=self.business, name="Main")
        self.customer = Customer.objects.create(
            business=self.business, location=self.location, full_name="Invoice Customer",
            phone="0711111111", email="invoice@example.com", account_number="INV-CUST",
        )
        self.plan = ServicePlan.objects.create(
            business=self.business, name="Monthly", download_speed_mbps=10, upload_speed_mbps=5,
            price=Decimal("10000.00"),
        )
        self.subscription = Subscription.objects.create(
            customer=self.customer, service_plan=self.plan, started_on=date(2026, 8, 1), ended_on=date(2026, 8, 31),
        )
        self.invoice = Invoice.objects.create(
            business=self.business, customer=self.customer, subscription=self.subscription,
            issued_on=date(2026, 8, 1), due_date=date(2026, 8, 10),
            billing_period_start=date(2026, 8, 1), billing_period_end=date(2026, 8, 31),
            tax_rate=Decimal("18.00"), discount_amount=Decimal("1000.00"), credit_amount=Decimal("500.00"),
        )
        InvoiceItem.objects.create(invoice=self.invoice, description="Internet", quantity=Decimal("2"), unit_price=Decimal("5000"))
        InvoiceItem.objects.create(invoice=self.invoice, description="Installation", quantity=Decimal("1"), unit_price=Decimal("2000"))

    def test_multiple_items_tax_discount_and_credit_totals(self):
        self.assertEqual(self.invoice.subtotal, Decimal("12000.00"))
        self.assertEqual(self.invoice.tax_amount, Decimal("2160.00"))
        self.assertEqual(self.invoice.total_amount, Decimal("12660.00"))

    def test_invoice_dates_and_subscription_customer_are_validated(self):
        self.invoice.due_date = date(2026, 7, 31)
        with self.assertRaises(ValidationError):
            self.invoice.full_clean()

    def test_overpayment_and_excess_refund_are_blocked(self):
        with self.assertRaises(ValidationError):
            Payment.objects.create(
                invoice=self.invoice, amount=Decimal("20000"), payment_date=date(2026, 8, 2), method=Payment.Method.MPESA,
            )
        payment = Payment.objects.create(
            invoice=self.invoice, amount=Decimal("1000"), payment_date=date(2026, 8, 2), method=Payment.Method.MPESA,
        )
        with self.assertRaises(ValidationError):
            Refund.objects.create(payment=payment, amount=Decimal("1001"), refund_date=date(2026, 8, 3))

    def test_sequence_numbers_are_monotonic(self):
        second = Invoice.objects.create(
            business=self.business, customer=self.customer, issued_on=date(2026, 8, 2), due_date=date(2026, 8, 3),
            billing_period_start=date(2026, 8, 1), billing_period_end=date(2026, 8, 31),
        )
        self.assertTrue(self.invoice.invoice_number.endswith("000001"))
        self.assertTrue(second.invoice_number.endswith("000002"))

    def test_overdue_refresh_updates_inactive_invoice(self):
        self.invoice.status = Invoice.Status.UNPAID
        self.invoice.save(update_fields=["status"])
        self.assertEqual(refresh_overdue_invoices(today=date(2026, 8, 11)), 1)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, Invoice.Status.OVERDUE)

    def test_pdf_download_is_valid_pdf(self):
        owner = User.objects.create_user(
            username="invoice-owner", password="test-password", business=self.business, role=User.Role.BUSINESS_OWNER
        )
        self.client.force_login(owner)
        response = self.client.get(reverse("billing:invoice_pdf", args=[self.invoice.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"%PDF"))
        self.assertIn(self.invoice.invoice_number, response["Content-Disposition"])


class CustomerSelfServiceTests(TestCase):
    def setUp(self):
        self.business = Business.objects.create(name="Portal ISP", business_code="PORTAL", phone="0700000000")
        self.location = Location.objects.create(business=self.business, name="Main")
        self.router = Router.objects.create(location=self.location, name="Simulator", backend=Router.Backend.SIMULATED)
        self.customer = Customer.objects.create(
            business=self.business, location=self.location, full_name="Portal Customer",
            phone="0712345678", email="portal@example.com", account_number="PC-001",
        )
        self.plan = ServicePlan.objects.create(
            business=self.business, name="Monthly", download_speed_mbps=10, upload_speed_mbps=5,
            price=Decimal("10000.00"),
        )
        self.subscription = Subscription.objects.create(
            customer=self.customer, service_plan=self.plan, router=self.router,
            status=Subscription.Status.ACTIVE, started_on=date(2026, 8, 1), ended_on=date(2026, 8, 31),
        )
        self.invoice = Invoice.objects.create(
            business=self.business, customer=self.customer, subscription=self.subscription,
            issued_on=date(2026, 8, 1), due_date=date(2026, 8, 1),
            billing_period_start=date(2026, 8, 1), billing_period_end=date(2026, 8, 31),
        )
        InvoiceItem.objects.create(invoice=self.invoice, description="Monthly Wi-Fi", unit_price=Decimal("10000"))

    def register_and_login(self):
        return self.client.post(reverse("billing:customer_register"), {
            "account_number": "PC-001", "phone": "0712345678", "email": "portal@example.com",
            "password1": "Strong-test-password!", "password2": "Strong-test-password!",
        })

    def test_customer_can_register_and_view_account_history(self):
        response = self.register_and_login()
        self.assertRedirects(response, reverse("billing:customer_account"))
        response = self.client.get(reverse("billing:customer_account"))
        self.assertContains(response, "Portal Customer")
        self.assertContains(response, self.invoice.invoice_number)
        self.assertEqual(self.customer.account.user.role, User.Role.CUSTOMER)
        self.assertFalse(self.customer.account.user.is_staff)

    def test_customer_is_redirected_away_from_staff_dashboard(self):
        self.register_and_login()
        response = self.client.get(reverse("billing:dashboard"))
        self.assertRedirects(response, reverse("billing:customer_account"))

    def test_customer_cannot_view_another_customers_invoice(self):
        self.register_and_login()
        other = Customer.objects.create(
            business=self.business, location=self.location, full_name="Other", phone="0700",
            email="other@example.com", account_number="OTHER",
        )
        other_invoice = Invoice.objects.create(
            business=self.business, customer=other, issued_on=date(2026, 8, 1), due_date=date(2026, 8, 1),
            billing_period_start=date(2026, 8, 1), billing_period_end=date(2026, 8, 31),
        )
        response = self.client.get(reverse("billing:customer_invoice", args=[other_invoice.pk]))
        self.assertEqual(response.status_code, 404)

    def test_profile_update_synchronizes_recovery_email(self):
        self.register_and_login()
        response = self.client.post(reverse("billing:customer_profile"), {
            "full_name": "Updated Name", "phone": "0799999999", "email": "new@example.com", "address": "New address",
        })
        self.assertRedirects(response, reverse("billing:customer_account"))
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.phone, "0799999999")
        self.assertEqual(self.customer.account.user.email, "new@example.com")

    def test_renewal_payment_extends_subscription(self):
        self.register_and_login()
        response = self.client.post(reverse("billing:customer_renew", args=[self.subscription.pk]), {
            "payment_method": Payment.Method.MPESA, "phone": self.customer.phone,
        })
        intent = PaymentIntent.objects.latest("pk")
        self.assertEqual(intent.purpose, PaymentIntent.Purpose.RENEWAL)
        self.assertRedirects(response, reverse("billing:payment_pending", args=[intent.pk]))
        complete_payment_intent(intent)
        self.subscription.refresh_from_db()
        self.assertEqual(self.subscription.ended_on, date(2026, 9, 30))


class RoleAndLocationPermissionTests(TestCase):
    def setUp(self):
        self.business = Business.objects.create(name="Scoped ISP", business_code="SCOPED", phone="0700")
        self.location_a = Location.objects.create(business=self.business, name="A")
        self.location_b = Location.objects.create(business=self.business, name="B")
        self.customer_a = Customer.objects.create(business=self.business, location=self.location_a, full_name="Allowed", phone="1", account_number="A")
        self.customer_b = Customer.objects.create(business=self.business, location=self.location_b, full_name="Restricted", phone="2", account_number="B")

    def test_manager_cannot_access_unassigned_location_or_customer_by_id(self):
        manager = User.objects.create_user(username="scoped-manager", password="password", business=self.business, role=User.Role.MANAGER)
        manager.assigned_locations.add(self.location_a)
        self.client.force_login(manager)
        listing = self.client.get(reverse("billing:operations", args=["customers"]))
        self.assertContains(listing, "Allowed")
        self.assertNotContains(listing, "Restricted")
        self.assertEqual(self.client.get(reverse("billing:record_detail", args=["customers", self.customer_b.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("billing:record_detail", args=["locations", self.location_b.pk])).status_code, 404)

    def test_agent_cannot_view_reports_or_create_payments(self):
        agent = User.objects.create_user(username="agent", password="password", business=self.business, role=User.Role.AGENT)
        agent.assigned_locations.add(self.location_a)
        self.client.force_login(agent)
        self.assertEqual(self.client.get(reverse("billing:reports")).status_code, 403)
        self.assertEqual(self.client.post(reverse("billing:operations", args=["payments"]), {}).status_code, 403)

    def test_owner_cannot_escalate_staff_to_super_admin(self):
        owner = User.objects.create_user(username="business-owner", password="password", business=self.business, role=User.Role.BUSINESS_OWNER)
        self.client.force_login(owner)
        response = self.client.post(reverse("billing:operations", args=["users"]), {
            "username": "attacker", "role": User.Role.SUPER_ADMIN, "new_password": "strong-password",
            "is_active": "on", "assigned_locations": [self.location_a.pk],
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username="attacker").exists())

    def test_super_admin_can_access_every_management_page(self):
        admin = User.objects.create_superuser(username="root-admin", password="password", role=User.Role.SUPER_ADMIN)
        self.client.force_login(admin)
        for page in ("customers", "plans", "subscriptions", "invoices", "payments", "locations", "routers", "users"):
            with self.subTest(page=page):
                self.assertEqual(self.client.get(reverse("billing:operations", args=[page])).status_code, 200)


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    SMS_BACKEND="billing.sms_backends.ConsoleSMSBackend",
    RENEWAL_REMINDER_DAYS=(7, 3, 1),
)
class NotificationTests(SubscriptionRouterServiceTests):
    def setUp(self):
        super().setUp()
        self.customer.email = "customer@example.com"
        self.customer.save(update_fields=["email"])

    def test_renewal_reminders_are_sent_once_per_channel_and_day(self):
        self.subscription.ended_on = date(2026, 8, 28)
        self.subscription.status = Subscription.Status.ACTIVE
        self.subscription.save(update_fields=["ended_on", "status"])
        self.assertEqual(send_subscription_reminders(today=date(2026, 8, 21)), 2)
        self.assertEqual(send_subscription_reminders(today=date(2026, 8, 21)), 0)
        self.assertEqual(NotificationLog.objects.filter(event=NotificationLog.Event.RENEWAL_REMINDER).count(), 2)

    def test_payment_confirmation_and_failure_are_logged(self):
        invoice = Invoice.objects.create(
            business=self.business, customer=self.customer, subscription=self.subscription,
            issued_on=date(2026, 8, 21), due_date=date(2026, 8, 21),
            billing_period_start=date(2026, 8, 21), billing_period_end=date(2026, 9, 20),
        )
        InvoiceItem.objects.create(invoice=invoice, description="Wi-Fi", unit_price=Decimal("1000"))
        intent = PaymentIntent.objects.create(invoice=invoice, method=Payment.Method.MPESA, phone=self.customer.phone)
        with self.captureOnCommitCallbacks(execute=True):
            complete_payment_intent(intent)
        self.assertEqual(NotificationLog.objects.filter(event=NotificationLog.Event.PAYMENT_CONFIRMED).count(), 2)

        failed_invoice = Invoice.objects.create(
            business=self.business, customer=self.customer, subscription=self.subscription,
            issued_on=date(2026, 8, 21), due_date=date(2026, 8, 21),
            billing_period_start=date(2026, 9, 21), billing_period_end=date(2026, 10, 20),
        )
        InvoiceItem.objects.create(invoice=failed_invoice, description="Wi-Fi", unit_price=Decimal("1000"))
        failed_intent = PaymentIntent.objects.create(invoice=failed_invoice, method=Payment.Method.MPESA, phone=self.customer.phone)
        with self.captureOnCommitCallbacks(execute=True):
            fail_payment_intent(failed_intent, reason="Provider declined")
        self.assertEqual(NotificationLog.objects.filter(event=NotificationLog.Event.PAYMENT_FAILED).count(), 2)

    def test_network_incident_notifies_business_contacts(self):
        self.business.email = "owner@example.com"
        self.business.save(update_fields=["email"])
        notify_network_incident(self.router, "Connection timed out")
        self.assertEqual(NotificationLog.objects.filter(event=NotificationLog.Event.NETWORK_INCIDENT).count(), 2)
