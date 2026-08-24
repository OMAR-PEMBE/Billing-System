from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import Business, User


@admin.register(Business)
class BusinessAdmin(admin.ModelAdmin):
    list_display = (
        'name',
        'business_code',
        'phone',
        'is_active',
        'created_at',
    )
    search_fields = (
        'name',
        'business_code',
        'phone',
    )
    list_filter = ('is_active',)

    def has_module_permission(self, request):
        return request.user.is_superuser


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    fieldsets = UserAdmin.fieldsets + (
        (
            'ISP Information',
            {
                'fields': (
                    'business',
                    'role',
                    'assigned_locations',
                ),
            },
        ),
    )

    add_fieldsets = UserAdmin.add_fieldsets + (
        (
            'ISP Information',
            {
                'fields': (
                    'business',
                    'role',
                    'assigned_locations',
                ),
            },
        ),
    )

    list_display = (
        'username',
        'email',
        'business',
        'role',
        'is_active',
    )

    list_filter = (
        'role',
        'business',
        'is_active',
    )

    search_fields = (
        'username',
        'email',
    )

    filter_horizontal = UserAdmin.filter_horizontal + ('assigned_locations',)

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser
