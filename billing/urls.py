from django.urls import path

from . import views

app_name = "billing"

urlpatterns = [
    path("account/login/", views.customer_login, name="customer_login"),
    path("account/register/", views.customer_register, name="customer_register"),
    path("account/logout/", views.customer_logout, name="customer_logout"),
    path("account/", views.customer_account, name="customer_account"),
    path("account/profile/", views.customer_profile, name="customer_profile"),
    path("account/invoices/<int:invoice_id>/", views.customer_invoice, name="customer_invoice"),
    path("account/invoices/<int:invoice_id>/pdf/", views.customer_invoice_pdf, name="customer_invoice_pdf"),
    path("account/receipts/<int:payment_id>/", views.customer_receipt, name="customer_receipt"),
    path("account/subscriptions/<int:subscription_id>/renew/", views.customer_renew, name="customer_renew"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("reports/", views.reports, name="reports"),
    path("manage/<str:model_name>/", views.operations, name="operations"),
    path("manage/<str:model_name>/<int:record_id>/edit/", views.edit_record, name="edit_record"),
    path("manage/<str:model_name>/<int:record_id>/", views.record_detail, name="record_detail"),
    path("manage/<str:model_name>/<int:record_id>/archive/", views.archive_record, name="archive_record"),
    path("manage/<str:model_name>/export/", views.export_records, name="export_records"),
    path("manage/<str:model_name>/bulk-archive/", views.bulk_archive_records, name="bulk_archive_records"),
    path("manage/<str:model_name>/import/", views.import_records, name="import_records"),
    path("manage/<str:model_name>/import-template/", views.import_template, name="import_template"),
    path("invoices/<int:invoice_id>/print/", views.print_invoice, name="print_invoice"),
    path("invoices/<int:invoice_id>/pdf/", views.invoice_pdf, name="invoice_pdf"),
    path("invoices/<int:invoice_id>/email/", views.email_invoice, name="email_invoice"),
    path("invoices/<int:invoice_id>/refund/", views.create_refund, name="create_refund"),
    path("portal/<int:router_id>/", views.captive_portal, name="captive_portal"),
    path("portal/<int:router_id>/login/", views.wifi_login, name="wifi_login"),
    path("portal/session/<uuid:session_key>/logout/", views.wifi_logout, name="wifi_logout"),
    path("portal/payment/<int:intent_id>/", views.payment_pending, name="payment_pending"),
    path("portal/payment/<int:intent_id>/simulate-success/", views.simulate_payment_success, name="simulate_payment_success"),
]
