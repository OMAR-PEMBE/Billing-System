from django.conf import settings
from django.core.mail import send_mail
from django.utils.module_loading import import_string
from django.utils import timezone

from accounts.models import User

from .models import NotificationLog, Subscription


def _deliver(*, business, customer, channel, event, recipient, subject, message, dedupe_key=None):
    if not recipient:
        return None
    if dedupe_key and NotificationLog.objects.filter(dedupe_key=dedupe_key).exists():
        return None
    status, error = NotificationLog.Status.SENT, ""
    try:
        if channel == NotificationLog.Channel.EMAIL:
            send_mail(subject, message, settings.DEFAULT_FROM_EMAIL, [recipient], fail_silently=False)
        else:
            import_string(settings.SMS_BACKEND)().send(recipient, message)
    except Exception as exc:
        status, error = NotificationLog.Status.FAILED, str(exc)[:255]
    return NotificationLog.objects.create(
        business=business, customer=customer, channel=channel, event=event,
        recipient=recipient, subject=subject, message=message, status=status,
        error=error, dedupe_key=dedupe_key,
    )


def notify_customer(customer, event, subject, message, *, dedupe_prefix=None):
    results = []
    for channel, recipient in ((NotificationLog.Channel.SMS, customer.phone), (NotificationLog.Channel.EMAIL, customer.email)):
        key = f"{dedupe_prefix}:{channel}" if dedupe_prefix else None
        result = _deliver(business=customer.business, customer=customer, channel=channel, event=event,
                          recipient=recipient, subject=subject, message=message, dedupe_key=key)
        if result:
            results.append(result)
    return results


def notify_payment_confirmed(payment):
    customer = payment.invoice.customer
    message = f"Payment {payment.amount} confirmed for invoice {payment.invoice.invoice_number}. Reference: {payment.reference_number}."
    return notify_customer(customer, NotificationLog.Event.PAYMENT_CONFIRMED, "Payment confirmed", message,
                           dedupe_prefix=f"payment-confirmed:{payment.pk}")


def notify_payment_failed(intent, reason=""):
    customer = intent.invoice.customer
    message = f"Payment for invoice {intent.invoice.invoice_number} failed. Please try again."
    if reason:
        message += f" Reason: {reason}"
    return notify_customer(customer, NotificationLog.Event.PAYMENT_FAILED, "Payment failed", message,
                           dedupe_prefix=f"payment-failed:{intent.pk}")


def notify_network_incident(router, error):
    business = router.location.business
    subject = f"Router incident: {router.name}"
    message = f"Connection check failed for {router.name} at {router.location.name}: {error}"
    recipients = set(User.objects.filter(is_superuser=True, is_active=True).exclude(email="").values_list("email", flat=True))
    if business.email:
        recipients.add(business.email)
    results = [_deliver(business=business, customer=None, channel=NotificationLog.Channel.EMAIL,
                        event=NotificationLog.Event.NETWORK_INCIDENT, recipient=email,
                        subject=subject, message=message) for email in recipients]
    if business.phone:
        results.append(_deliver(business=business, customer=None, channel=NotificationLog.Channel.SMS,
                                event=NotificationLog.Event.NETWORK_INCIDENT, recipient=business.phone,
                                subject=subject, message=message))
    return [result for result in results if result]


def send_subscription_reminders(*, today=None):
    today = today or timezone.localdate()
    sent = 0
    for subscription in Subscription.objects.filter(status=Subscription.Status.ACTIVE, ended_on__isnull=False).select_related("customer__business", "service_plan"):
        days = (subscription.ended_on - today).days
        if days in settings.RENEWAL_REMINDER_DAYS:
            message = f"Your {subscription.service_plan.name} package expires in {days} day(s), on {subscription.ended_on}. Renew from your customer account."
            sent += len(notify_customer(subscription.customer, NotificationLog.Event.RENEWAL_REMINDER,
                                        "Wi-Fi package renewal reminder", message,
                                        dedupe_prefix=f"renewal:{subscription.pk}:{subscription.ended_on}:{days}"))
    return sent


def notify_subscription_expired(subscription):
    message = f"Your {subscription.service_plan.name} package expired on {subscription.ended_on}. Renew to restore access."
    return notify_customer(subscription.customer, NotificationLog.Event.SUBSCRIPTION_EXPIRED,
                           "Wi-Fi package expired", message,
                           dedupe_prefix=f"expired:{subscription.pk}:{subscription.ended_on}")
