from django.contrib import admin
from django.contrib import messages

from .backends import get_router_backend, test_router_connection
from .models import Location, Router, RouterAccessAccount, RouterCommandLog, RouterSession
from .routeros import RouterConnectionError


@admin.register(Location)
class LocationAdmin(admin.ModelAdmin):
    list_display = ("name", "business", "address", "is_active", "created_at")
    list_filter = ("business", "is_active")
    search_fields = ("name", "address", "business__name")


@admin.register(Router)
class RouterAdmin(admin.ModelAdmin):
    list_display = (
        "name", "location", "backend", "ip_address", "api_port", "use_tls",
        "last_connection_ok", "last_connection_check", "is_active", "created_at",
    )
    list_filter = ("location__business", "location", "backend", "use_tls", "last_connection_ok", "is_active")
    search_fields = ("name", "ip_address", "location__name")
    readonly_fields = (
        "last_connection_check", "last_connection_ok", "last_connection_error", "router_identity",
    )
    actions = ("check_connections",)

    @admin.action(description="Test selected router connections")
    def check_connections(self, request, queryset):
        successes = 0
        for router in queryset:
            try:
                test_router_connection(router)
                successes += 1
            except RouterConnectionError:
                # The sanitized failure is stored on the router for review.
                pass
        failures = queryset.count() - successes
        self.message_user(
            request,
            f"Connection checks complete: {successes} succeeded, {failures} failed.",
            messages.SUCCESS if failures == 0 else messages.WARNING,
        )


@admin.register(RouterAccessAccount)
class RouterAccessAccountAdmin(admin.ModelAdmin):
    list_display = (
        "username", "router", "download_speed_mbps", "upload_speed_mbps",
        "is_active", "expires_at", "updated_at",
    )
    list_filter = ("router", "is_active")
    search_fields = ("username", "router__name")
    readonly_fields = ("password_hash", "credential_created_at", "external_id", "created_at", "updated_at")
    actions = ("reset_credentials",)

    @admin.action(description="Generate new access codes for selected accounts")
    def reset_credentials(self, request, queryset):
        credentials = []
        failures = []
        for account in queryset.select_related("router"):
            try:
                code = get_router_backend(account.router).reset_access_code(account)
                credentials.append(f"{account.username}: {code}")
            except RouterConnectionError as exc:
                failures.append(f"{account.username}: {exc}")
        if credentials:
            self.message_user(
                request,
                "Save these one-time access codes now - they cannot be viewed again. " + " | ".join(credentials),
                messages.WARNING,
            )
        if failures:
            self.message_user(request, " | ".join(failures), messages.ERROR)


@admin.register(RouterCommandLog)
class RouterCommandLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "router", "command", "target", "succeeded", "message")
    list_filter = ("router", "command", "succeeded")
    search_fields = ("target", "message")
    readonly_fields = ("router", "command", "target", "succeeded", "message", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(RouterSession)
class RouterSessionAdmin(admin.ModelAdmin):
    list_display = ("account", "client_ip", "client_mac", "started_at", "ended_at", "is_active")
    list_filter = ("account__router", "is_active")
    search_fields = ("account__username", "client_ip", "client_mac")
    readonly_fields = (
        "account", "session_key", "client_ip", "client_mac", "started_at",
        "ended_at", "is_active", "disconnect_reason",
    )
    actions = ("disconnect_sessions",)

    @admin.action(description="Disconnect selected active sessions")
    def disconnect_sessions(self, request, queryset):
        disconnected = 0
        for session in queryset.filter(is_active=True).select_related("account__router"):
            get_router_backend(session.account.router).disconnect(session, "Disconnected by administrator")
            disconnected += 1
        self.message_user(request, f"{disconnected} session(s) disconnected.", messages.SUCCESS)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
