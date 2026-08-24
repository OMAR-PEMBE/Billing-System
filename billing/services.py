"""Application services that coordinate billing state with router state."""

from datetime import datetime, time, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from network.backends import get_router_backend
from network.routeros import RouterConnectionError

from .models import Subscription
from .models import Invoice
from .periods import extend_end_date


def _subscription_expiry(subscription):
    if subscription.ended_on is None:
        return None
    naive = datetime.combine(subscription.ended_on, time.max)
    return timezone.make_aware(naive, timezone.get_current_timezone())


def activate_subscription(subscription):
    """Provision router access first, then mark the subscription active."""
    if subscription.router_id is None:
        raise ValidationError("Select a router before activating this subscription.")
    if not subscription.router.is_active:
        raise ValidationError("The selected router is inactive.")
    if not subscription.service_plan.is_active:
        raise ValidationError("The selected service plan is inactive.")
    if subscription.ended_on and subscription.ended_on < timezone.localdate():
        raise ValidationError("This subscription has already expired.")

    backend = get_router_backend(subscription.router)
    account = backend.provision_account(
        username=subscription.customer.account_number,
        download_speed_mbps=subscription.service_plan.download_speed_mbps,
        upload_speed_mbps=subscription.service_plan.upload_speed_mbps,
        expires_at=_subscription_expiry(subscription),
    )
    with transaction.atomic():
        subscription.status = Subscription.Status.ACTIVE
        subscription.save()
    return account


def suspend_subscription(subscription):
    """Disable router access before marking the subscription suspended."""
    if subscription.router_id is None:
        raise ValidationError("This subscription has no router assigned.")
    backend = get_router_backend(subscription.router)
    if not backend.suspend_account(subscription.customer.account_number):
        raise RouterConnectionError("The customer's router access account was not found.")
    subscription.status = Subscription.Status.SUSPENDED
    subscription.save(update_fields=["status"])


def expire_due_subscriptions(*, today=None, dry_run=False):
    """Suspend every active subscription whose inclusive end date has passed."""
    today = today or timezone.localdate()
    due = Subscription.objects.filter(
        status=Subscription.Status.ACTIVE,
        ended_on__lt=today,
    ).select_related("router", "customer", "service_plan")

    result = {"due": due.count(), "suspended": 0, "failed": []}
    if dry_run:
        return result

    for subscription in due:
        try:
            suspend_subscription(subscription)
            result["suspended"] += 1
            from .notifications import notify_subscription_expired
            notify_subscription_expired(subscription)
        except (ValidationError, RouterConnectionError) as exc:
            result["failed"].append(
                {"subscription_id": subscription.pk, "customer": str(subscription.customer), "error": str(exc)}
            )
            if isinstance(exc, RouterConnectionError) and subscription.router_id:
                from .notifications import notify_network_incident
                notify_network_incident(subscription.router, str(exc))
    return result


def renew_subscription(subscription, *, periods=1, today=None):
    """Extend access by whole plan periods and reactivate it on the router."""
    if periods < 1:
        raise ValidationError("Renewal periods must be at least one.")
    today = today or timezone.localdate()

    if subscription.ended_on and subscription.ended_on >= today:
        renewal_start = subscription.ended_on + timedelta(days=1)
    else:
        renewal_start = today

    subscription.ended_on = extend_end_date(
        renewal_start,
        subscription.service_plan.billing_period,
        periods,
    )
    if subscription.started_on > today:
        subscription.started_on = today
    return activate_subscription(subscription)


def refresh_overdue_invoices(*, today=None):
    today = today or timezone.localdate()
    return Invoice.objects.filter(
        status=Invoice.Status.UNPAID,
        due_date__lt=today,
    ).update(status=Invoice.Status.OVERDUE)
