from django.db import models
from django.core.exceptions import ValidationError


class Location(models.Model):
    business = models.ForeignKey(
        "accounts.Business",
        on_delete=models.CASCADE,
        related_name="locations",
    )
    name = models.CharField(max_length=150)
    address = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["business__name", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["business", "name"],
                name="unique_location_name_per_business",
            )
        ]

    def __str__(self):
        return f"{self.business.name} - {self.name}"


class Router(models.Model):
    class Backend(models.TextChoices):
        SIMULATED = "SIMULATED", "Simulated router"
        MIKROTIK = "MIKROTIK", "MikroTik RouterOS"

    location = models.ForeignKey(
        Location,
        on_delete=models.CASCADE,
        related_name="routers",
    )
    name = models.CharField(max_length=150)
    backend = models.CharField(max_length=20, choices=Backend.choices, default=Backend.SIMULATED)
    ip_address = models.GenericIPAddressField(protocol="IPv4", null=True, blank=True)
    api_port = models.PositiveIntegerField(default=8729)
    username = models.CharField(max_length=100, blank=True)
    password = models.CharField(max_length=255, blank=True)
    use_tls = models.BooleanField(
        default=True,
        help_text="Use the encrypted RouterOS API-SSL service (recommended).",
    )
    verify_tls_certificate = models.BooleanField(
        default=True,
        help_text="Reject untrusted or mismatched router certificates.",
    )
    last_connection_check = models.DateTimeField(null=True, blank=True, editable=False)
    last_connection_ok = models.BooleanField(null=True, blank=True, editable=False)
    last_connection_error = models.CharField(max_length=255, blank=True, editable=False)
    router_identity = models.CharField(max_length=150, blank=True, editable=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["location__name", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["location", "name"],
                name="unique_router_name_per_location",
            ),
            models.UniqueConstraint(
                fields=["location", "ip_address"],
                name="unique_router_ip_per_location",
            ),
        ]

    def __str__(self):
        address = self.ip_address or self.get_backend_display()
        return f"{self.location.name} - {self.name} ({address})"

    def clean(self):
        super().clean()
        if self.backend == self.Backend.SIMULATED:
            return
        missing = [field for field in ("ip_address", "username", "password") if not getattr(self, field)]
        if missing:
            raise ValidationError({field: "This field is required for a MikroTik router." for field in missing})
        if self.use_tls and self.api_port == 8728:
            raise ValidationError({"api_port": "Port 8728 is normally unencrypted. Use API-SSL port 8729."})
        if not self.use_tls and self.verify_tls_certificate:
            raise ValidationError(
                {"verify_tls_certificate": "Certificate verification requires TLS to be enabled."}
            )


class RouterAccessAccount(models.Model):
    router = models.ForeignKey(Router, on_delete=models.CASCADE, related_name="access_accounts")
    username = models.CharField(max_length=100)
    download_speed_mbps = models.PositiveIntegerField()
    upload_speed_mbps = models.PositiveIntegerField()
    is_active = models.BooleanField(default=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    external_id = models.CharField(max_length=100, blank=True)
    password_hash = models.CharField(max_length=128, blank=True, editable=False)
    credential_created_at = models.DateTimeField(null=True, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["router", "username"]
        constraints = [
            models.UniqueConstraint(
                fields=["router", "username"],
                name="unique_router_access_username",
            )
        ]

    def __str__(self):
        return f"{self.router.name} - {self.username}"


class RouterCommandLog(models.Model):
    router = models.ForeignKey(Router, on_delete=models.CASCADE, related_name="command_logs")
    command = models.CharField(max_length=50)
    target = models.CharField(max_length=150, blank=True)
    succeeded = models.BooleanField(default=True)
    message = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.router.name}: {self.command} {self.target}".strip()


class RouterSession(models.Model):
    account = models.ForeignKey(RouterAccessAccount, on_delete=models.CASCADE, related_name="sessions")
    session_key = models.UUIDField(unique=True, editable=False)
    client_ip = models.GenericIPAddressField(null=True, blank=True)
    client_mac = models.CharField(max_length=17, blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    disconnect_reason = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.account.username} - {self.started_at}"
