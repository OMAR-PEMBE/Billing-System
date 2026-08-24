from decimal import Decimal

from django.db import models
from django.db.models import Sum
from django.core.exceptions import ValidationError
from django.db import transaction


class Customer(models.Model):
    business = models.ForeignKey(
        "accounts.Business",
        on_delete=models.CASCADE,
        related_name="customers",
    )
    location = models.ForeignKey(
        "network.Location",
        on_delete=models.PROTECT,
        related_name="customers",
    )
    full_name = models.CharField(max_length=150)
    phone = models.CharField(max_length=20)
    email = models.EmailField(blank=True)
    address = models.CharField(max_length=255, blank=True)
    account_number = models.CharField(max_length=50)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["business__name", "full_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["business", "account_number"],
                name="unique_customer_account_number_per_business",
            )
        ]

    def __str__(self):
        return f"{self.full_name} ({self.account_number})"


class CustomerAccount(models.Model):
    user = models.OneToOneField(
        "accounts.User", on_delete=models.CASCADE, related_name="customer_account"
    )
    customer = models.OneToOneField(
        Customer, on_delete=models.CASCADE, related_name="account"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Portal account for {self.customer}"


class ServicePlan(models.Model):
    class BillingPeriod(models.TextChoices):
        DAILY = "DAILY", "Daily"
        WEEKLY = "WEEKLY", "Weekly"
        MONTHLY = "MONTHLY", "Monthly"

    business = models.ForeignKey(
        "accounts.Business",
        on_delete=models.CASCADE,
        related_name="service_plans",
    )
    name = models.CharField(max_length=100)
    download_speed_mbps = models.PositiveIntegerField()
    upload_speed_mbps = models.PositiveIntegerField()
    billing_period = models.CharField(
        max_length=10,
        choices=BillingPeriod.choices,
        default=BillingPeriod.MONTHLY,
    )
    price = models.DecimalField(max_digits=10, decimal_places=2)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["business__name", "billing_period", "price", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["business", "name"],
                name="unique_service_plan_name_per_business",
            )
        ]

    def __str__(self):
        return f"{self.name} ({self.get_billing_period_display()}) - {self.price}"


class Subscription(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        SUSPENDED = "SUSPENDED", "Suspended"
        CANCELLED = "CANCELLED", "Cancelled"

    customer = models.ForeignKey(
        Customer,
        on_delete=models.CASCADE,
        related_name="subscriptions",
    )
    service_plan = models.ForeignKey(
        ServicePlan,
        on_delete=models.PROTECT,
        related_name="subscriptions",
    )
    router = models.ForeignKey(
        "network.Router",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="subscriptions",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    started_on = models.DateField()
    ended_on = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-started_on", "customer__full_name"]

    def __str__(self):
        return f"{self.customer} - {self.service_plan}"


class Invoice(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        UNPAID = "UNPAID", "Unpaid"
        PARTIALLY_PAID = "PARTIALLY_PAID", "Partially Paid"
        PAID = "PAID", "Paid"
        OVERDUE = "OVERDUE", "Overdue"
        CANCELLED = "CANCELLED", "Cancelled"

    business = models.ForeignKey(
        "accounts.Business",
        on_delete=models.PROTECT,
        related_name="invoices",
    )
    customer = models.ForeignKey(
        Customer,
        on_delete=models.PROTECT,
        related_name="invoices",
    )
    subscription = models.ForeignKey(
        Subscription,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invoices",
    )
    invoice_number = models.CharField(max_length=50, blank=True)
    issued_on = models.DateField()
    due_date = models.DateField()
    billing_period_start = models.DateField()
    billing_period_end = models.DateField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.UNPAID)
    notes = models.TextField(blank=True)
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    credit_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-issued_on", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["business", "invoice_number"],
                name="unique_invoice_number_per_business",
            )
        ]

    def save(self, *args, **kwargs):
        if not self.invoice_number:
            with transaction.atomic():
                sequence, _ = InvoiceSequence.objects.get_or_create(business=self.business)
                sequence = InvoiceSequence.objects.select_for_update().get(pk=sequence.pk)
                number = sequence.next_number
                sequence.next_number += 1
                sequence.save(update_fields=["next_number"])
                self.invoice_number = f"INV-{self.business_id}-{number:06d}"
                return super().save(*args, **kwargs)
        return super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        errors = {}
        if self.customer_id and self.business_id and self.customer.business_id != self.business_id:
            errors["customer"] = "The customer must belong to the invoice business."
        if self.subscription_id and self.customer_id and self.subscription.customer_id != self.customer_id:
            errors["subscription"] = "The subscription must belong to the selected customer."
        if self.due_date and self.issued_on and self.due_date < self.issued_on:
            errors["due_date"] = "The due date cannot be before the issue date."
        if self.billing_period_end and self.billing_period_start and self.billing_period_end < self.billing_period_start:
            errors["billing_period_end"] = "The billing period end cannot be before its start."
        if self.tax_rate < 0 or self.tax_rate > 100:
            errors["tax_rate"] = "Tax rate must be between 0 and 100."
        if self.discount_amount < 0:
            errors["discount_amount"] = "Discount cannot be negative."
        if self.credit_amount < 0:
            errors["credit_amount"] = "Credit cannot be negative."
        if errors:
            raise ValidationError(errors)

    @property
    def subtotal(self):
        return self.items.aggregate(total=Sum("line_total"))["total"] or Decimal("0.00")

    @property
    def tax_amount(self):
        return (self.subtotal * self.tax_rate / Decimal("100.00")).quantize(Decimal("0.01"))

    @property
    def total_amount(self):
        return max(self.subtotal + self.tax_amount - self.discount_amount - self.credit_amount, Decimal("0.00"))

    @property
    def paid_amount(self):
        paid = self.payments.aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
        refunded = Refund.objects.filter(payment__invoice=self).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
        return paid - refunded

    @property
    def balance_due(self):
        return self.total_amount - self.paid_amount

    def update_payment_status(self):
        if self.status in {self.Status.DRAFT, self.Status.CANCELLED}:
            return

        if self.balance_due <= Decimal("0.00") and self.total_amount > Decimal("0.00"):
            self.status = self.Status.PAID
        elif self.paid_amount > Decimal("0.00"):
            self.status = self.Status.PARTIALLY_PAID
        elif self.due_date < self._today():
            self.status = self.Status.OVERDUE
        else:
            self.status = self.Status.UNPAID
        self.save(update_fields=["status"])

    @staticmethod
    def _today():
        from django.utils import timezone

        return timezone.localdate()

    def __str__(self):
        return self.invoice_number


class InvoiceItem(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="items")
    description = models.CharField(max_length=255)
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("1.00"))
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    line_total = models.DecimalField(max_digits=12, decimal_places=2, editable=False)

    class Meta:
        ordering = ["id"]

    def save(self, *args, **kwargs):
        self.line_total = self.quantity * self.unit_price
        super().save(*args, **kwargs)

    def __str__(self):
        return self.description


class Payment(models.Model):
    class Method(models.TextChoices):
        MPESA = "MPESA", "M-Pesa"
        HALOPESA = "HALOPESA", "HaloPesa"
        TIGOPESA = "TIGOPESA", "Tigo Pesa"
        AIRTEL_MONEY = "AIRTEL_MONEY", "Airtel Money"

    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="payments")
    payment_intent = models.OneToOneField(
        "PaymentIntent",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="payment",
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    payment_date = models.DateField()
    method = models.CharField(max_length=20, choices=Method.choices)
    reference_number = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-payment_date", "-id"]

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)
        self.invoice.update_payment_status()

    def clean(self):
        super().clean()
        if self.amount is not None and self.amount <= 0:
            raise ValidationError({"amount": "Payment amount must be greater than zero."})
        if self.invoice_id and self.amount and not self.pk and self.amount > self.invoice.balance_due:
            raise ValidationError({"amount": "Payment cannot exceed the invoice balance."})

    def delete(self, *args, **kwargs):
        invoice = self.invoice
        super().delete(*args, **kwargs)
        invoice.update_payment_status()

    def __str__(self):
        return f"{self.invoice.invoice_number} - {self.amount}"


class PaymentIntent(models.Model):
    class Purpose(models.TextChoices):
        PURCHASE = "PURCHASE", "New purchase"
        RENEWAL = "RENEWAL", "Subscription renewal"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        COMPLETED = "COMPLETED", "Completed"
        FAILED = "FAILED", "Failed"
        EXPIRED = "EXPIRED", "Expired"

    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="payment_intents")
    method = models.CharField(max_length=20, choices=Payment.Method.choices)
    phone = models.CharField(max_length=20)
    purpose = models.CharField(max_length=20, choices=Purpose.choices, default=Purpose.PURCHASE)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    provider_reference = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.invoice.invoice_number} - {self.get_method_display()}"


class InvoiceSequence(models.Model):
    business = models.OneToOneField("accounts.Business", on_delete=models.CASCADE, related_name="invoice_sequence")
    next_number = models.PositiveBigIntegerField(default=1)

    def __str__(self):
        return f"{self.business}: {self.next_number}"


class Refund(models.Model):
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name="refunds")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    refund_date = models.DateField()
    reference_number = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-refund_date", "-id"]

    def clean(self):
        super().clean()
        if self.amount is not None and self.amount <= 0:
            raise ValidationError({"amount": "Refund amount must be greater than zero."})
        if self.payment_id and self.amount:
            existing = self.payment.refunds.exclude(pk=self.pk).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
            if existing + self.amount > self.payment.amount:
                raise ValidationError({"amount": "Refunds cannot exceed the original payment."})

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)
        self.payment.invoice.update_payment_status()

    def delete(self, *args, **kwargs):
        invoice = self.payment.invoice
        super().delete(*args, **kwargs)
        invoice.update_payment_status()

    def __str__(self):
        return f"Refund {self.amount} for {self.payment}"


class ImportBatch(models.Model):
    class Status(models.TextChoices):
        COMPLETED = "COMPLETED", "Completed"
        FAILED = "FAILED", "Failed"

    business = models.ForeignKey("accounts.Business", on_delete=models.PROTECT, related_name="import_batches")
    imported_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="import_batches")
    model_name = models.CharField(max_length=30)
    file_name = models.CharField(max_length=255)
    total_rows = models.PositiveIntegerField(default=0)
    imported_rows = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=20, choices=Status.choices)
    errors = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.file_name} - {self.get_status_display()}"


class NotificationLog(models.Model):
    class Channel(models.TextChoices):
        EMAIL = "EMAIL", "Email"
        SMS = "SMS", "SMS"

    class Event(models.TextChoices):
        PAYMENT_CONFIRMED = "PAYMENT_CONFIRMED", "Payment confirmed"
        PAYMENT_FAILED = "PAYMENT_FAILED", "Payment failed"
        RENEWAL_REMINDER = "RENEWAL_REMINDER", "Renewal reminder"
        SUBSCRIPTION_EXPIRED = "SUBSCRIPTION_EXPIRED", "Subscription expired"
        NETWORK_INCIDENT = "NETWORK_INCIDENT", "Network incident"

    class Status(models.TextChoices):
        SENT = "SENT", "Sent"
        FAILED = "FAILED", "Failed"
        SKIPPED = "SKIPPED", "Skipped"

    business = models.ForeignKey("accounts.Business", on_delete=models.CASCADE, related_name="notifications")
    customer = models.ForeignKey(Customer, on_delete=models.SET_NULL, null=True, blank=True, related_name="notifications")
    channel = models.CharField(max_length=10, choices=Channel.choices)
    event = models.CharField(max_length=30, choices=Event.choices)
    recipient = models.CharField(max_length=254)
    subject = models.CharField(max_length=200, blank=True)
    message = models.TextField()
    status = models.CharField(max_length=10, choices=Status.choices)
    error = models.CharField(max_length=255, blank=True)
    dedupe_key = models.CharField(max_length=255, unique=True, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.get_event_display()} to {self.recipient}"
