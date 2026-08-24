import uuid
import csv
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncMonth
from django.core.paginator import Paginator
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import make_password
from django.core.exceptions import ValidationError
from django.conf import settings
from django.core.mail import EmailMessage
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from network.backends import get_router_backend
from accounts.models import User
from network.models import Location, Router, RouterSession
from network.routeros import RouterConnectionError

from .forms import BusinessUserForm, CaptivePortalForm, CustomerForm, CustomerLoginForm, CustomerProfileForm, CustomerRegistrationForm, CustomerRenewalForm, InvoiceForm, InvoiceItemFormSet, LocationForm, PaymentForm, RefundForm, RouterForm, ServicePlanForm, SubscriptionForm, WiFiLoginForm
from .imports import IMPORT_SCHEMAS, build_form, validate_import
from .invoice_pdf import build_invoice_pdf
from .models import Customer, CustomerAccount, ImportBatch, Invoice, InvoiceItem, Payment, PaymentIntent, Refund, ServicePlan, Subscription
from .periods import plan_end_date
from .payment_services import complete_payment_intent
from .services import activate_subscription, suspend_subscription


def _portal_customer(request):
    if not request.user.is_authenticated:
        return None
    try:
        return request.user.customer_account.customer
    except CustomerAccount.DoesNotExist:
        return None


def customer_register(request):
    if request.user.is_authenticated:
        return redirect("billing:customer_account")
    form = CustomerRegistrationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        customer = form.cleaned_data["customer"]
        username = f"customer-{customer.business_id}-{customer.account_number}"[:150]
        user = User.objects.create(
            username=username,
            email=customer.email,
            first_name=customer.full_name,
            password=make_password(form.cleaned_data["password1"]),
            is_staff=False,
            business=None,
            role=User.Role.CUSTOMER,
        )
        CustomerAccount.objects.create(user=user, customer=customer)
        login(request, user)
        return redirect("billing:customer_account")
    return render(request, "billing/customer_register.html", {"form": form})


def customer_login(request):
    if _portal_customer(request):
        return redirect("billing:customer_account")
    form = CustomerLoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        accounts = CustomerAccount.objects.filter(
            customer__account_number__iexact=form.cleaned_data["account_number"].strip(),
            customer__is_active=True,
        ).select_related("user")
        user = None
        for account in accounts:
            user = authenticate(request, username=account.user.username, password=form.cleaned_data["password"])
            if user:
                break
        if user:
            login(request, user)
            return redirect(request.GET.get("next") or "billing:customer_account")
        form.add_error(None, "Invalid account number or password.")
    return render(request, "billing/customer_login.html", {"form": form})


def customer_logout(request):
    if request.method == "POST":
        logout(request)
    return redirect("billing:customer_login")


def customer_account(request):
    customer = _portal_customer(request)
    if customer is None:
        return redirect(f"{redirect('billing:customer_login').url}?next={request.path}")
    subscriptions = customer.subscriptions.select_related("service_plan", "router").all()
    invoices = customer.invoices.prefetch_related("items", "payments").all()
    payments = Payment.objects.filter(invoice__customer=customer).select_related("invoice")
    return render(request, "billing/customer_account.html", {"customer": customer, "subscriptions": subscriptions, "invoices": invoices, "payments": payments})


def customer_profile(request):
    customer = _portal_customer(request)
    if customer is None:
        return redirect("billing:customer_login")
    form = CustomerProfileForm(request.POST or None, instance=customer)
    if request.method == "POST" and form.is_valid():
        customer = form.save()
        request.user.email = customer.email
        request.user.first_name = customer.full_name
        request.user.save(update_fields=["email", "first_name"])
        return redirect("billing:customer_account")
    return render(request, "billing/customer_profile.html", {"form": form, "customer": customer})


def customer_invoice(request, invoice_id):
    customer = _portal_customer(request)
    if customer is None:
        return redirect("billing:customer_login")
    invoice = get_object_or_404(Invoice.objects.prefetch_related("items", "payments__refunds"), pk=invoice_id, customer=customer)
    return render(request, "billing/customer_invoice.html", {"invoice": invoice, "customer": customer})


def customer_invoice_pdf(request, invoice_id):
    customer = _portal_customer(request)
    if customer is None:
        return redirect("billing:customer_login")
    invoice = get_object_or_404(Invoice.objects.prefetch_related("items"), pk=invoice_id, customer=customer)
    response = HttpResponse(build_invoice_pdf(invoice), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{invoice.invoice_number}.pdf"'
    return response


def customer_receipt(request, payment_id):
    customer = _portal_customer(request)
    if customer is None:
        return redirect("billing:customer_login")
    payment = get_object_or_404(Payment.objects.select_related("invoice__business", "invoice__customer"), pk=payment_id, invoice__customer=customer)
    return render(request, "billing/customer_receipt.html", {"payment": payment, "customer": customer})


def customer_renew(request, subscription_id):
    customer = _portal_customer(request)
    if customer is None:
        return redirect("billing:customer_login")
    subscription = get_object_or_404(Subscription.objects.select_related("service_plan", "customer__business"), pk=subscription_id, customer=customer)
    form = CustomerRenewalForm(request.POST or None, initial={"phone": customer.phone})
    if request.method == "POST" and form.is_valid():
        today = timezone.localdate()
        start = max(today, subscription.ended_on + timedelta(days=1) if subscription.ended_on else today)
        end = plan_end_date(start, subscription.service_plan.billing_period)
        with transaction.atomic():
            invoice = Invoice.objects.create(business=customer.business, customer=customer, subscription=subscription, issued_on=today, due_date=today, billing_period_start=start, billing_period_end=end)
            InvoiceItem.objects.create(invoice=invoice, description=f"Renewal: {subscription.service_plan.name}", unit_price=subscription.service_plan.price)
            intent = PaymentIntent.objects.create(invoice=invoice, method=form.cleaned_data["payment_method"], phone=form.cleaned_data["phone"], purpose=PaymentIntent.Purpose.RENEWAL)
        return redirect("billing:payment_pending", intent_id=intent.pk)
    return render(request, "billing/customer_renew.html", {"form": form, "subscription": subscription, "customer": customer})


def captive_portal(request, router_id):
    router = get_object_or_404(
        Router.objects.select_related("location__business"),
        pk=router_id,
        is_active=True,
        location__is_active=True,
        location__business__is_active=True,
    )

    if request.method == "POST":
        form = CaptivePortalForm(request.POST, router=router)
        if form.is_valid():
            with transaction.atomic():
                business = router.location.business
                phone = form.cleaned_data["phone"].strip()
                customer = Customer.objects.filter(business=business, phone=phone).first()
                if customer is None:
                    account_number = f"PORTAL-{uuid.uuid4().hex[:10].upper()}"
                    customer = Customer.objects.create(
                        business=business,
                        location=router.location,
                        full_name=form.cleaned_data["full_name"].strip(),
                        phone=phone,
                        account_number=account_number,
                    )

                plan = form.cleaned_data["service_plan"]
                today = timezone.localdate()
                end_date = plan_end_date(today, plan.billing_period)
                subscription = Subscription.objects.create(
                    customer=customer,
                    service_plan=plan,
                    router=router,
                    status=Subscription.Status.SUSPENDED,
                    started_on=today,
                    ended_on=end_date,
                )
                invoice = Invoice.objects.create(
                    business=business,
                    customer=customer,
                    subscription=subscription,
                    issued_on=today,
                    due_date=today,
                    billing_period_start=today,
                    billing_period_end=end_date,
                )
                InvoiceItem.objects.create(
                    invoice=invoice,
                    description=f"{plan.name} ({plan.get_billing_period_display()})",
                    unit_price=plan.price,
                )
                intent = PaymentIntent.objects.create(
                    invoice=invoice,
                    method=form.cleaned_data["payment_method"],
                    phone=phone,
                )
            return redirect("billing:payment_pending", intent_id=intent.id)
    else:
        form = CaptivePortalForm(router=router)

    return render(
        request,
        "billing/captive_portal.html",
        {
            "router": router,
            "form": form,
            "plans": form.fields["service_plan"].queryset,
            "payment_methods": Payment.Method.choices,
        },
    )


def payment_pending(request, intent_id):
    intent = get_object_or_404(
        PaymentIntent.objects.select_related("invoice__customer", "invoice__subscription"),
        pk=intent_id,
    )
    can_simulate = bool(
        settings.DEBUG
        and intent.invoice.subscription_id
        and intent.invoice.subscription.router_id
        and intent.invoice.subscription.router.backend == Router.Backend.SIMULATED
    )
    return render(request, "billing/payment_pending.html", {"intent": intent, "can_simulate": can_simulate})


def simulate_payment_success(request, intent_id):
    if request.method != "POST" or not settings.DEBUG:
        return HttpResponseForbidden("Payment simulation is available only in development.")
    intent = get_object_or_404(
        PaymentIntent.objects.select_related("invoice__subscription__router"),
        pk=intent_id,
    )
    subscription = intent.invoice.subscription
    if not subscription or not subscription.router or subscription.router.backend != Router.Backend.SIMULATED:
        return HttpResponseForbidden("This payment request is not connected to a simulated router.")
    try:
        payment, subscription, account = complete_payment_intent(intent)
    except (ValidationError, RouterConnectionError) as exc:
        return render(request, "billing/payment_pending.html", {"intent": intent, "can_simulate": True, "payment_error": str(exc)})
    return render(
        request,
        "billing/payment_success.html",
        {
            "payment": payment,
            "subscription": subscription,
            "account": account,
            "access_code": getattr(account, "generated_access_code", None) if account else None,
        },
    )


def wifi_login(request, router_id):
    router = get_object_or_404(Router, pk=router_id, is_active=True)
    form = WiFiLoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            session = get_router_backend(router).authenticate(
                username=form.cleaned_data["username"].strip(),
                access_code=form.cleaned_data["access_code"],
                client_ip=request.META.get("REMOTE_ADDR"),
                client_mac=form.cleaned_data["client_mac"].strip(),
            )
        except RouterConnectionError as exc:
            form.add_error(None, str(exc))
        else:
            return render(request, "billing/wifi_connected.html", {"router": router, "session": session})
    return render(request, "billing/wifi_login.html", {"router": router, "form": form})


def wifi_logout(request, session_key):
    session = get_object_or_404(
        RouterSession.objects.select_related("account__router"),
        session_key=session_key,
        is_active=True,
    )
    if request.method == "POST":
        get_router_backend(session.account.router).disconnect(session)
        return render(request, "billing/wifi_disconnected.html", {"session": session})
    return redirect("billing:wifi_login", router_id=session.account.router_id)


@login_required
def dashboard(request):
    if request.user.role == User.Role.CUSTOMER or hasattr(request.user, "customer_account"):
        return redirect("billing:customer_account")
    if request.user.is_superuser:
        from accounts.models import Business
        businesses = Business.objects.filter(is_active=True)
        requested_business = request.GET.get("business")
        if requested_business and businesses.filter(pk=requested_business).exists():
            request.session["selected_business_id"] = int(requested_business)
        selected_id = request.session.get("selected_business_id")
        business = businesses.filter(pk=selected_id).first() if selected_id else None
        if business is None and businesses.count() == 1:
            business = businesses.first()
            request.session["selected_business_id"] = business.pk
    else:
        business = request.user.business
        if business is None:
            return HttpResponseForbidden("Your account is not assigned to a business.")
        businesses = [business]

    if business is None:
        business_count = businesses.count()
        customer_count = Customer.objects.filter(business__in=businesses, is_active=True).count()
        active_subscription_count = Subscription.objects.filter(
            customer__business__in=businesses,
            status=Subscription.Status.ACTIVE,
        ).count()
        invoices = Invoice.objects.filter(business__in=businesses)
        active_session_count = RouterSession.objects.filter(
            account__router__location__business__in=businesses,
            is_active=True,
        ).count()
    else:
        business_count = 1
        location_filter = {}
        if not request.user.is_superuser and request.user.role in {User.Role.MANAGER, User.Role.AGENT}:
            location_filter = {"location__in": request.user.assigned_locations.filter(business=business)}
        customer_count = Customer.objects.filter(business=business, is_active=True, **location_filter).count()
        subscription_location = {f"customer__{key}": value for key, value in location_filter.items()}
        active_subscription_count = Subscription.objects.filter(
            customer__business=business, **subscription_location,
            status=Subscription.Status.ACTIVE,
        ).count()
        invoices = Invoice.objects.filter(business=business, **subscription_location)
        active_session_count = RouterSession.objects.filter(
            account__router__location__business=business,
            is_active=True,
        ).count()
        if location_filter:
            active_session_count = RouterSession.objects.filter(
                account__router__location__in=request.user.assigned_locations.all(), is_active=True
            ).count()

    invoice_summary = invoices.aggregate(
        unpaid=Count("id", filter=Q(status=Invoice.Status.UNPAID)),
        overdue=Count("id", filter=Q(status=Invoice.Status.OVERDUE)),
        paid=Count("id", filter=Q(status=Invoice.Status.PAID)),
    )
    recent_invoices = invoices.select_related("customer").order_by("-issued_on", "-id")[:8]
    recent_payments = PaymentIntent.objects.filter(invoice__in=invoices).select_related(
        "invoice", "invoice__customer"
    )[:8]

    return render(
        request,
        "billing/dashboard.html",
        {
            "business": business,
            "business_count": business_count,
            "customer_count": customer_count,
            "active_subscription_count": active_subscription_count,
            "active_session_count": active_session_count,
            "invoice_summary": invoice_summary,
            "recent_invoices": recent_invoices,
            "recent_payment_intents": recent_payments,
        },
    )


def _dashboard_business(request):
    if request.user.is_superuser:
        from accounts.models import Business
        businesses = Business.objects.filter(is_active=True)
        selected = businesses.filter(pk=request.session.get("selected_business_id")).first()
        if selected:
            return selected
        if businesses.count() == 1:
            selected = businesses.first()
            request.session["selected_business_id"] = selected.pk
            return selected
        return None
    return request.user.business


MANAGEMENT_PAGES = {
    "customers": {
        "model": Customer, "form": CustomerForm, "title": "Customers", "scope": "business",
        "ordering": ("full_name",), "search": ("full_name", "account_number", "phone", "email"),
        "filter_field": "is_active", "filter_choices": (("1", "Active"), ("0", "Archived")), "sorts": (("full_name", "Name A-Z"), ("-created_at", "Newest")),
    },
    "plans": {
        "model": ServicePlan, "form": ServicePlanForm, "title": "Service plans", "scope": "business",
        "ordering": ("billing_period", "price", "name"), "search": ("name", "description"),
        "filter_field": "billing_period", "filter_choices": ServicePlan.BillingPeriod.choices, "sorts": (("price", "Lowest price"), ("-price", "Highest price"), ("name", "Name A-Z")),
    },
    "subscriptions": {
        "model": Subscription, "form": SubscriptionForm, "title": "Subscriptions", "scope": "customer__business",
        "ordering": ("-started_on",), "search": ("customer__full_name", "customer__account_number", "service_plan__name"),
        "filter_field": "status", "filter_choices": Subscription.Status.choices, "sorts": (("-started_on", "Newest"), ("ended_on", "Ending soon")),
    },
    "invoices": {
        "model": Invoice, "form": InvoiceForm, "title": "Invoices", "scope": "business",
        "ordering": ("-issued_on", "-id"), "search": ("invoice_number", "customer__full_name", "customer__account_number"),
        "filter_field": "status", "filter_choices": Invoice.Status.choices, "sorts": (("-issued_on", "Newest"), ("due_date", "Due date")),
    },
    "payments": {
        "model": Payment, "form": PaymentForm, "title": "Payments", "scope": "invoice__business",
        "ordering": ("-payment_date", "-id"), "search": ("reference_number", "invoice__invoice_number", "invoice__customer__full_name"),
        "filter_field": "method", "filter_choices": Payment.Method.choices, "sorts": (("-payment_date", "Newest"), ("-amount", "Highest amount")),
    },
    "locations": {
        "model": Location, "form": LocationForm, "title": "Locations", "scope": "business",
        "ordering": ("name",), "search": ("name", "address"), "filter_field": "is_active",
        "filter_choices": (("1", "Active"), ("0", "Archived")), "sorts": (("name", "Name A-Z"), ("-created_at", "Newest")),
    },
    "routers": {
        "model": Router, "form": RouterForm, "title": "Routers", "scope": "location__business",
        "ordering": ("location__name", "name"), "search": ("name", "ip_address", "location__name"),
        "filter_field": "backend", "filter_choices": Router.Backend.choices, "sorts": (("name", "Name A-Z"), ("location__name", "Location")),
    },
    "users": {
        "model": User, "form": BusinessUserForm, "title": "Staff users", "scope": "business",
        "ordering": ("username",), "search": ("username", "first_name", "last_name", "email"),
        "filter_field": "role", "filter_choices": User.Role.choices, "sorts": (("username", "Username A-Z"), ("-date_joined", "Newest")),
    },
}

ROLE_PAGES = {
    User.Role.BUSINESS_OWNER: set(MANAGEMENT_PAGES),
    User.Role.MANAGER: {"customers", "subscriptions", "plans", "invoices", "payments", "locations", "users"},
    User.Role.AGENT: {"customers", "subscriptions", "plans", "invoices", "payments"},
}


def _management_page(request, model_name):
    business = _dashboard_business(request)
    if business is None:
        return None, None
    if not request.user.is_superuser and model_name not in ROLE_PAGES.get(request.user.role, set()):
        return business, None
    return business, MANAGEMENT_PAGES.get(model_name)


def _scoped_records(page, business, request=None):
    records = page["model"].objects.filter(**{page["scope"]: business})
    if not request or request.user.is_superuser or request.user.role == User.Role.BUSINESS_OWNER:
        return records
    location_ids = request.user.assigned_locations.filter(business=business).values("pk")
    model = page["model"]
    location_lookups = {
        Customer: "location_id__in", Subscription: "customer__location_id__in",
        Invoice: "customer__location_id__in", Payment: "invoice__customer__location_id__in",
        Location: "pk__in", Router: "location_id__in",
    }
    if model in location_lookups:
        records = records.filter(**{location_lookups[model]: location_ids})
    elif model is User:
        records = records.filter(role=User.Role.AGENT, assigned_locations__in=location_ids).distinct()
    return records


def _build_management_form(page, request, business, **kwargs):
    if page["model"] is User:
        kwargs["actor"] = request.user
    form = page["form"](business=business, **kwargs)
    if not request.user.is_superuser and request.user.role in {User.Role.MANAGER, User.Role.AGENT}:
        locations = request.user.assigned_locations.filter(business=business)
        if "location" in form.fields:
            form.fields["location"].queryset = form.fields["location"].queryset.filter(pk__in=locations)
        if "customer" in form.fields:
            form.fields["customer"].queryset = form.fields["customer"].queryset.filter(location__in=locations)
        if "subscription" in form.fields:
            form.fields["subscription"].queryset = form.fields["subscription"].queryset.filter(customer__location__in=locations)
        if "router" in form.fields:
            form.fields["router"].queryset = form.fields["router"].queryset.filter(location__in=locations)
        if "invoice" in form.fields:
            form.fields["invoice"].queryset = form.fields["invoice"].queryset.filter(customer__location__in=locations)
    return form


def _action_permissions(request, model_name):
    if request.user.is_superuser:
        return True, True, True
    if request.user.role == User.Role.BUSINESS_OWNER:
        return True, True, True
    if request.user.role == User.Role.MANAGER:
        create = model_name in {"customers", "subscriptions", "invoices", "payments", "users"}
        edit = model_name in {"customers", "subscriptions", "users"}
        archive = model_name in {"customers", "subscriptions", "users"}
        return create, edit, archive
    if request.user.role == User.Role.AGENT:
        allowed = model_name in {"customers", "subscriptions"}
        return allowed, allowed, False
    return False, False, False


def _save_management_form(form, model, business, formset=None):
    record = form.save(commit=False)
    if model in {Customer, ServicePlan, Invoice, Location}:
        record.business = business
    if model is User:
        return form.save()
    if model is Subscription and record.status == Subscription.Status.ACTIVE:
        activate_subscription(record)
    else:
        record.save()
    if model is Invoice and formset is not None:
        formset.instance = record
        formset.save()
        record.update_payment_status()
    return record


@login_required
def operations(request, model_name):
    business, page = _management_page(request, model_name)
    if business is None:
        return HttpResponseForbidden("Only a business owner or manager assigned to a business can use this page.")
    if page is None:
        return HttpResponseForbidden("Unknown management page.")
    model, form_class, title = page["model"], page["form"], page["title"]
    can_create, can_edit, can_archive = _action_permissions(request, model_name)
    if request.method == "POST":
        if not can_create:
            return HttpResponseForbidden("Your role cannot create this record type.")
        form = _build_management_form(page, request, business, data=request.POST)
        formset = InvoiceItemFormSet(request.POST, instance=form.instance, prefix="items") if model is Invoice else None
        if form.is_valid() and (formset is None or formset.is_valid()):
            try:
                with transaction.atomic():
                    _save_management_form(form, model, business, formset)
            except (ValidationError, RouterConnectionError) as exc:
                form.add_error(None, str(exc))
            else:
                return redirect("billing:operations", model_name=model_name)
    else:
        form = _build_management_form(page, request, business)
        formset = InvoiceItemFormSet(instance=form.instance, prefix="items") if model is Invoice else None
    records = _scoped_records(page, business, request)
    query = request.GET.get("q", "").strip()
    if query:
        search_filter = Q()
        for field in page["search"]:
            search_filter |= Q(**{f"{field}__icontains": query})
        records = records.filter(search_filter)
    selected_filter = request.GET.get("filter", "")
    if selected_filter:
        records = records.filter(**{page["filter_field"]: selected_filter})
    allowed_sorts = {value for value, _ in page["sorts"]}
    selected_sort = request.GET.get("sort", "")
    records = records.order_by(selected_sort if selected_sort in allowed_sorts else page["ordering"][0])
    page_obj = Paginator(records, 15).get_page(request.GET.get("page"))
    return render(
        request,
        "billing/operations.html",
        {"title": title, "form": form, "formset": formset, "records": page_obj, "page_obj": page_obj, "model_name": model_name, "query": query, "filter_choices": page["filter_choices"], "selected_filter": selected_filter, "sort_choices": page["sorts"], "selected_sort": selected_sort, "can_create": can_create, "can_edit": can_edit, "can_archive": can_archive, "can_import": model_name in IMPORT_SCHEMAS and (request.user.is_superuser or request.user.role == User.Role.BUSINESS_OWNER)},
    )


@login_required
def edit_record(request, model_name, record_id):
    business, page = _management_page(request, model_name)
    if business is None or page is None or page["model"] is Payment:
        return HttpResponseForbidden("This record cannot be edited here.")
    if not _action_permissions(request, model_name)[1]:
        return HttpResponseForbidden("Your role cannot edit this record type.")
    record = get_object_or_404(_scoped_records(page, business, request), pk=record_id)
    form = _build_management_form(page, request, business, data=request.POST or None, instance=record)
    formset = InvoiceItemFormSet(request.POST or None, instance=record, prefix="items") if page["model"] is Invoice else None
    if request.method == "POST" and form.is_valid() and (formset is None or formset.is_valid()):
        try:
            with transaction.atomic():
                _save_management_form(form, page["model"], business, formset)
        except (ValidationError, RouterConnectionError) as exc:
            form.add_error(None, str(exc))
        else:
            return redirect("billing:operations", model_name=model_name)
    return render(request, "billing/edit_record.html", {"form": form, "formset": formset, "record": record, "title": page["title"], "model_name": model_name})


@login_required
def archive_record(request, model_name, record_id):
    business, page = _management_page(request, model_name)
    if business is None or page is None or page["model"] is Payment or request.method != "POST":
        return HttpResponseForbidden("This record cannot be archived here.")
    if not _action_permissions(request, model_name)[2]:
        return HttpResponseForbidden("Your role cannot archive records.")
    record = get_object_or_404(_scoped_records(page, business, request), pk=record_id)
    if isinstance(record, Invoice):
        return render(request, "billing/invoice_detail.html", {"invoice": record, "refund_form": RefundForm(invoice=record), "model_name": model_name})
    if isinstance(record, User) and record.pk == request.user.pk:
        return HttpResponseForbidden("You cannot archive your own account.")
    _archive_management_record(record)
    return redirect("billing:operations", model_name=model_name)


def _archive_management_record(record):
    if isinstance(record, (Customer, ServicePlan, Location, Router, User)):
        record.is_active = False
        record.save(update_fields=["is_active"])
    elif isinstance(record, Subscription):
        if record.router_id and record.router.access_accounts.filter(username=record.customer.account_number).exists():
            suspend_subscription(record)
        record.status = Subscription.Status.CANCELLED
        record.save(update_fields=["status"])
    elif isinstance(record, Invoice):
        record.status = Invoice.Status.CANCELLED
        record.save(update_fields=["status"])


@login_required
def bulk_archive_records(request, model_name):
    business, page = _management_page(request, model_name)
    if (
        request.method != "POST" or business is None or page is None or page["model"] is Payment
        or not _action_permissions(request, model_name)[2]
    ):
        return HttpResponseForbidden("Bulk archive is not allowed.")
    selected = request.POST.getlist("selected")
    records = _scoped_records(page, business, request).filter(pk__in=selected)
    for record in records:
        if not isinstance(record, User) or record.pk != request.user.pk:
            _archive_management_record(record)
    return redirect("billing:operations", model_name=model_name)


@login_required
def record_detail(request, model_name, record_id):
    business, page = _management_page(request, model_name)
    if business is None or page is None:
        return HttpResponseForbidden("You cannot view this record.")
    record = get_object_or_404(_scoped_records(page, business, request), pk=record_id)
    hidden = {"password", "password_hash"}
    details = []
    for field in record._meta.fields:
        if field.name not in hidden:
            value = getattr(record, f"get_{field.name}_display", lambda: getattr(record, field.name))()
            details.append((field.verbose_name, value))
    return render(request, "billing/record_detail.html", {"record": record, "details": details, "title": page["title"], "model_name": model_name})


@login_required
def export_records(request, model_name):
    business, page = _management_page(request, model_name)
    if business is None or page is None:
        return HttpResponseForbidden("You cannot export these records.")
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="{model_name}.csv"'
    writer = csv.writer(response)
    fields = [field for field in page["model"]._meta.fields if field.name not in {"password", "password_hash"}]
    writer.writerow([field.verbose_name for field in fields])
    for record in _scoped_records(page, business, request).order_by(*page["ordering"]):
        writer.writerow([getattr(record, field.name) for field in fields])
    return response


def _business_invoice(request, invoice_id):
    business = _dashboard_business(request)
    if business is None:
        return None
    return get_object_or_404(Invoice.objects.select_related("business", "customer", "subscription").prefetch_related("items", "payments__refunds"), pk=invoice_id, business=business)


@login_required
def print_invoice(request, invoice_id):
    invoice = _business_invoice(request, invoice_id)
    if invoice is None:
        return HttpResponseForbidden("You cannot view this invoice.")
    return render(request, "billing/invoice_print.html", {"invoice": invoice})


@login_required
def invoice_pdf(request, invoice_id):
    invoice = _business_invoice(request, invoice_id)
    if invoice is None:
        return HttpResponseForbidden("You cannot download this invoice.")
    response = HttpResponse(build_invoice_pdf(invoice), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{invoice.invoice_number}.pdf"'
    return response


@login_required
def email_invoice(request, invoice_id):
    invoice = _business_invoice(request, invoice_id)
    if invoice is None or request.method != "POST":
        return HttpResponseForbidden("You cannot email this invoice.")
    if not invoice.customer.email:
        return HttpResponse("Customer has no email address.", status=400)
    pdf = build_invoice_pdf(invoice)
    message = EmailMessage(
        subject=f"Invoice {invoice.invoice_number} from {invoice.business.name}",
        body=f"Hello {invoice.customer.full_name},\n\nPlease find your invoice attached. Balance due: TZS {invoice.balance_due}.",
        to=[invoice.customer.email],
    )
    message.attach(f"{invoice.invoice_number}.pdf", pdf, "application/pdf")
    message.send()
    return redirect("billing:record_detail", model_name="invoices", record_id=invoice.pk)


@login_required
def create_refund(request, invoice_id):
    invoice = _business_invoice(request, invoice_id)
    if invoice is None or request.method != "POST" or (not request.user.is_superuser and request.user.role != User.Role.BUSINESS_OWNER):
        return HttpResponseForbidden("You cannot issue this refund.")
    form = RefundForm(request.POST, invoice=invoice)
    if form.is_valid():
        form.save()
        return redirect("billing:record_detail", model_name="invoices", record_id=invoice.pk)
    return render(request, "billing/invoice_detail.html", {"invoice": invoice, "refund_form": form, "model_name": "invoices"}, status=400)


@login_required
def import_template(request, model_name):
    business, page = _management_page(request, model_name)
    if business is None or page is None or model_name not in IMPORT_SCHEMAS:
        return HttpResponseForbidden("Import is not available for this record type.")
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="{model_name}-import-template.csv"'
    writer = csv.writer(response)
    schema = IMPORT_SCHEMAS[model_name]
    writer.writerow(schema["headers"])
    writer.writerow(schema["sample"])
    return response


@login_required
def import_records(request, model_name):
    business, page = _management_page(request, model_name)
    allowed_role = request.user.is_superuser or request.user.role == User.Role.BUSINESS_OWNER
    if model_name == "users":
        allowed_role = request.user.is_superuser or request.user.role == User.Role.BUSINESS_OWNER
    if business is None or page is None or model_name not in IMPORT_SCHEMAS or not allowed_role:
        return HttpResponseForbidden("You cannot import this record type.")

    preview_rows = None
    errors = []
    token = request.POST.get("token", "")
    if request.method == "POST" and "csv_file" in request.FILES:
        upload = request.FILES["csv_file"]
        if upload.size > 1024 * 1024:
            errors = ["The CSV file cannot exceed 1 MB."]
        else:
            try:
                text = upload.read().decode("utf-8-sig")
            except UnicodeDecodeError:
                errors = ["The CSV file must use UTF-8 encoding."]
            else:
                preview_rows, errors = validate_import(model_name, text, business=business, actor=request.user)
                if not errors:
                    token = uuid.uuid4().hex
                    request.session[f"csv_import_{token}"] = {
                        "model_name": model_name, "text": text, "file_name": upload.name,
                    }
    elif request.method == "POST" and token:
        payload = request.session.get(f"csv_import_{token}")
        if not payload or payload.get("model_name") != model_name:
            errors = ["This import preview has expired. Upload the file again."]
        else:
            preview_rows, errors = validate_import(model_name, payload["text"], business=business, actor=request.user)
            if not errors:
                with transaction.atomic():
                    for row in preview_rows:
                        form = build_form(model_name, row, business=business, actor=request.user)
                        if not form.is_valid():
                            raise ValidationError("The import changed after preview and could not be committed.")
                        _save_management_form(form, page["model"], business)
                    ImportBatch.objects.create(
                        business=business,
                        imported_by=request.user,
                        model_name=model_name,
                        file_name=payload["file_name"],
                        total_rows=len(preview_rows),
                        imported_rows=len(preview_rows),
                        status=ImportBatch.Status.COMPLETED,
                    )
                del request.session[f"csv_import_{token}"]
                return redirect("billing:operations", model_name=model_name)

    history = ImportBatch.objects.filter(business=business, model_name=model_name)[:10]
    preview_table = None
    if preview_rows is not None:
        preview_table = [[row.get(header, "") for header in IMPORT_SCHEMAS[model_name]["headers"]] for row in preview_rows]
    return render(
        request,
        "billing/import_records.html",
        {
            "model_name": model_name, "title": page["title"], "schema": IMPORT_SCHEMAS[model_name],
            "preview_rows": preview_rows, "preview_table": preview_table, "errors": errors, "token": token, "history": history,
        },
    )


@login_required
def reports(request):
    business = _dashboard_business(request)
    if business is None or (not request.user.is_superuser and request.user.role not in {User.Role.BUSINESS_OWNER, User.Role.MANAGER}):
        return HttpResponseForbidden("Only a business owner or manager assigned to a business can view reports.")

    invoice_items = InvoiceItem.objects.filter(invoice__business=business)
    payments = Payment.objects.filter(invoice__business=business)
    subscriptions = Subscription.objects.filter(customer__business=business)
    if not request.user.is_superuser and request.user.role == User.Role.MANAGER:
        locations = request.user.assigned_locations.filter(business=business)
        invoice_items = invoice_items.filter(invoice__customer__location__in=locations)
        payments = payments.filter(invoice__customer__location__in=locations)
        subscriptions = subscriptions.filter(customer__location__in=locations)
    totals = {
        "invoiced": invoice_items.aggregate(total=Sum("line_total"))["total"] or 0,
        "collected": payments.aggregate(total=Sum("amount"))["total"] or 0,
    }
    totals["outstanding"] = totals["invoiced"] - totals["collected"]

    payment_methods = (
        payments.values("method")
        .annotate(total=Sum("amount"), count=Count("id"))
        .order_by("method")
    )
    plan_performance = (
        subscriptions
        .values("service_plan__name", "service_plan__billing_period", "service_plan__price")
        .annotate(
            subscriptions=Count("id"),
            active_subscriptions=Count("id", filter=Q(status=Subscription.Status.ACTIVE)),
        )
        .order_by("service_plan__billing_period", "service_plan__price")
    )
    monthly_collections = (
        payments.annotate(month=TruncMonth("payment_date"))
        .values("month")
        .annotate(total=Sum("amount"))
        .order_by("-month")[:12]
    )

    method_labels = dict(Payment.Method.choices)
    for item in payment_methods:
        item["label"] = method_labels[item["method"]]
    period_labels = dict(ServicePlan.BillingPeriod.choices)
    for item in plan_performance:
        item["period_label"] = period_labels[item["service_plan__billing_period"]]

    return render(
        request,
        "billing/reports.html",
        {
            "business": business,
            "totals": totals,
            "payment_methods": payment_methods,
            "plan_performance": plan_performance,
            "monthly_collections": monthly_collections,
        },
    )
