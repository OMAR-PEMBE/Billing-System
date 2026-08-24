from django.contrib.auth.models import AbstractUser
from django.db import models


class Business(models.Model):
    name = models.CharField(max_length=150)
    business_code = models.CharField(max_length=50, unique=True)
    phone = models.CharField(max_length=20)
    email = models.EmailField(blank=True)
    address = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class User(AbstractUser):
    class Role(models.TextChoices):
        SUPER_ADMIN = "SUPER_ADMIN", "Super Admin"
        BUSINESS_OWNER = "BUSINESS_OWNER", "Business Owner"
        MANAGER = "MANAGER", "Manager"
        AGENT = "AGENT", "Agent / Operator"
        CUSTOMER = "CUSTOMER", "Customer"

    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="users",
    )

    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.AGENT,
    )
    assigned_locations = models.ManyToManyField(
        "network.Location", blank=True, related_name="assigned_users",
        help_text="Location scope for managers and agents. Business owners cover every business location.",
    )

    @property
    def is_platform_admin(self):
        return self.is_superuser and self.role == self.Role.SUPER_ADMIN

    def __str__(self):
        return self.username
