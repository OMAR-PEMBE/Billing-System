from django.contrib import admin
from django.contrib import messages
from django.core.exceptions import ValidationError

from network.routeros import RouterConnectionError

from .models import Customer, ImportBatch, Invoice, InvoiceItem, NotificationLog, Payment, PaymentIntent, Refund, ServicePlan, Subscription
from .services import activate_subscription, renew_subscription, suspend_subscription



@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ("full_name", "account_number", "business", "location", "phone", "is_active")
    list_filter = ("business", "location", "is_active")
    search_fields = ("full_name", "account_number", "phone", "email")


@admin.register(ServicePlan)
class ServicePlanAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "business",
        "download_speed_mbps",
        "upload_speed_mbps",
        "billing_period",
        "price",
        "is_active",
    )
    list_filter = ("business", "billing_period", "is_active")
    search_fields = ("name", "description")


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = ("customer", "service_plan", "router", "status", "started_on", "ended_on")
    list_filter = ("status", "service_plan", "router")
    search_fields = ("customer__full_name", "customer__account_number")
    date_hierarchy = "started_on"
    actions = ("activate_selected", "renew_selected", "suspend_selected")

    def save_model(self, request, obj, form, change):
        """Keep an admin status edit synchronized with the assigned router."""
        if obj.status == Subscription.Status.ACTIVE:
            try:
                activate_subscription(obj)
            except (ValidationError, RouterConnectionError) as exc:
                obj.status = Subscription.Status.SUSPENDED
                super().save_model(request, obj, form, change)
                self.message_user(
                    request,
                    f"Subscription was saved as suspended because router activation failed: {exc}",
                    messages.ERROR,
                )
            return
        if change and obj.status == Subscription.Status.SUSPENDED:
            had_account = (
                obj.router_id
                and obj.router.access_accounts.filter(username=obj.customer.account_number).exists()
            )
            if had_account:
                try:
                    suspend_subscription(obj)
                except (ValidationError, RouterConnectionError) as exc:
                    self.message_user(request, f"Router suspension failed: {exc}", messages.ERROR)
                    return
                return
        super().save_model(request, obj, form, change)

    @admin.action(description="Activate selected subscriptions on their routers")
    def activate_selected(self, request, queryset):
        self._run_router_action(request, queryset, activate_subscription, "activated")

    @admin.action(description="Suspend selected subscriptions on their routers")
    def suspend_selected(self, request, queryset):
        self._run_router_action(request, queryset, suspend_subscription, "suspended")

    @admin.action(description="Renew selected subscriptions for one billing period")
    def renew_selected(self, request, queryset):
        self._run_router_action(request, queryset, renew_subscription, "renewed and activated")

    def _run_router_action(self, request, queryset, action, verb):
        successes = 0
        failures = []
        for subscription in queryset.select_related("router", "customer", "service_plan"):
            try:
                action(subscription)
                successes += 1
            except (ValidationError, RouterConnectionError) as exc:
                failures.append(f"{subscription.customer}: {exc}")
        if successes:
            self.message_user(request, f"{successes} subscription(s) {verb}.", messages.SUCCESS)
        if failures:
            self.message_user(request, " ".join(failures), messages.ERROR)


class InvoiceItemInline(admin.TabularInline):
    model = InvoiceItem
    extra = 1
    readonly_fields = ("line_total",)


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = (
        "invoice_number",
        "customer",
        "issued_on",
        "due_date",
        "total_amount",
        "paid_amount",
        "balance_due",
        "status",
    )
    list_filter = ("business", "status", "issued_on", "due_date")
    search_fields = ("invoice_number", "customer__full_name", "customer__account_number")
    date_hierarchy = "issued_on"
    inlines = (InvoiceItemInline,)
    readonly_fields = ("invoice_number", "subtotal", "tax_amount", "total_amount", "paid_amount", "balance_due", "created_at")

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        form.instance.update_payment_status()


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("invoice", "amount", "payment_date", "method", "reference_number")
    list_filter = ("method", "payment_date")
    search_fields = ("invoice__invoice_number", "reference_number", "invoice__customer__full_name")
    date_hierarchy = "payment_date"


@admin.register(Refund)
class RefundAdmin(admin.ModelAdmin):
    list_display = ("payment", "amount", "refund_date", "reference_number")
    search_fields = ("payment__invoice__invoice_number", "reference_number")
    date_hierarchy = "refund_date"


@admin.register(PaymentIntent)
class PaymentIntentAdmin(admin.ModelAdmin):
    list_display = ("invoice", "method", "phone", "status", "provider_reference", "created_at")
    list_filter = ("method", "status")
    search_fields = ("invoice__invoice_number", "phone", "provider_reference")
    readonly_fields = ("created_at", "completed_at")


@admin.register(ImportBatch)
class ImportBatchAdmin(admin.ModelAdmin):
    list_display = ("created_at", "business", "model_name", "file_name", "imported_rows", "status", "imported_by")
    list_filter = ("business", "model_name", "status")
    readonly_fields = ("business", "imported_by", "model_name", "file_name", "total_rows", "imported_rows", "status", "errors", "created_at")

    def has_add_permission(self, request):
        return False


@admin.register(NotificationLog)
class NotificationLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "event", "channel", "recipient", "status", "business")
    list_filter = ("event", "channel", "status", "business")
    search_fields = ("recipient", "subject", "message", "customer__full_name")
    readonly_fields = ("business", "customer", "channel", "event", "recipient", "subject", "message", "status", "error", "dedupe_key", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
