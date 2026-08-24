"""Payment confirmation services shared by simulators and future provider callbacks."""

import uuid

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import Payment, PaymentIntent
from .services import activate_subscription, renew_subscription
from .notifications import notify_payment_confirmed, notify_payment_failed


@transaction.atomic
def complete_payment_intent(intent, *, provider_reference=None):
    """Record one confirmed payment and activate access exactly once."""
    intent = (
        PaymentIntent.objects.select_for_update()
        .select_related("invoice__subscription__router", "invoice__subscription__customer", "invoice__subscription__service_plan")
        .get(pk=intent.pk)
    )
    if intent.status == PaymentIntent.Status.COMPLETED:
        if hasattr(intent, "payment"):
            return intent.payment, intent.invoice.subscription, None
        raise ValidationError("This payment intent is completed but has no payment record.")
    if intent.status != PaymentIntent.Status.PENDING:
        raise ValidationError(f"A {intent.get_status_display().lower()} payment request cannot be completed.")
    if intent.invoice.subscription_id is None:
        raise ValidationError("This invoice is not linked to a subscription.")

    amount = intent.invoice.balance_due
    if amount <= 0:
        raise ValidationError("This invoice has no outstanding balance.")
    reference = provider_reference or f"SIM-{uuid.uuid4().hex[:12].upper()}"
    payment = Payment.objects.create(
        invoice=intent.invoice,
        payment_intent=intent,
        amount=amount,
        payment_date=timezone.localdate(),
        method=intent.method,
        reference_number=reference,
        notes="Confirmed by the simulated payment gateway.",
    )
    if intent.purpose == PaymentIntent.Purpose.RENEWAL:
        account = renew_subscription(intent.invoice.subscription)
    else:
        account = activate_subscription(intent.invoice.subscription)
    intent.status = PaymentIntent.Status.COMPLETED
    intent.provider_reference = reference
    intent.completed_at = timezone.now()
    intent.save(update_fields=["status", "provider_reference", "completed_at"])
    transaction.on_commit(lambda: notify_payment_confirmed(payment))
    return payment, intent.invoice.subscription, account


@transaction.atomic
def fail_payment_intent(intent, *, reason=""):
    intent = PaymentIntent.objects.select_for_update().select_related("invoice__customer__business").get(pk=intent.pk)
    if intent.status == PaymentIntent.Status.PENDING:
        intent.status = PaymentIntent.Status.FAILED
        intent.save(update_fields=["status"])
        transaction.on_commit(lambda: notify_payment_failed(intent, reason))
    return intent
