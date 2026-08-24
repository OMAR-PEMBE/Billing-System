import calendar
from datetime import timedelta

from .models import ServicePlan


def plan_end_date(start_date, billing_period):
    """Return the inclusive end date for one service-plan billing period."""
    if billing_period == ServicePlan.BillingPeriod.DAILY:
        return start_date
    if billing_period == ServicePlan.BillingPeriod.WEEKLY:
        return start_date + timedelta(days=6)

    month = start_date.month + 1
    year = start_date.year
    if month == 13:
        month = 1
        year += 1
    day = min(start_date.day, calendar.monthrange(year, month)[1])
    return start_date.replace(year=year, month=month, day=day) - timedelta(days=1)


def extend_end_date(start_date, billing_period, periods=1):
    if periods < 1:
        raise ValueError("Periods must be at least one.")
    period_start = start_date
    period_end = start_date
    for _ in range(periods):
        period_end = plan_end_date(period_start, billing_period)
        period_start = period_end + timedelta(days=1)
    return period_end
