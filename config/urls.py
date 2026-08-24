"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from django.views.generic import RedirectView

urlpatterns = [
    path('favicon.ico', RedirectView.as_view(url='/static/billing/favicon.svg', permanent=False)),
    path('admin/', admin.site.urls),
    path('login/', auth_views.LoginView.as_view(template_name='registration/login.html'), name='login'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('account/password-reset/', auth_views.PasswordResetView.as_view(
        template_name='registration/customer_password_reset_form.html',
        email_template_name='registration/customer_password_reset_email.html',
        subject_template_name='registration/customer_password_reset_subject.txt',
        success_url='/account/password-reset/done/',
    ), name='customer_password_reset'),
    path('account/password-reset/done/', auth_views.PasswordResetDoneView.as_view(
        template_name='registration/customer_password_reset_done.html'), name='customer_password_reset_done'),
    path('account/reset/<uidb64>/<token>/', auth_views.PasswordResetConfirmView.as_view(
        template_name='registration/customer_password_reset_confirm.html',
        success_url='/account/reset/complete/',
    ), name='password_reset_confirm'),
    path('account/reset/complete/', auth_views.PasswordResetCompleteView.as_view(
        template_name='registration/customer_password_reset_complete.html'), name='password_reset_complete'),
    path('', include('billing.urls')),
]
