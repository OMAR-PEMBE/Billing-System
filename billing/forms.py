from django import forms

from accounts.models import User
from network.models import Location, Router

from .models import Customer, CustomerAccount, Invoice, InvoiceItem, Payment, Refund, ServicePlan, Subscription


class CustomerRegistrationForm(forms.Form):
    account_number = forms.CharField(max_length=50)
    phone = forms.CharField(max_length=20)
    email = forms.EmailField(help_text="Must match the email held on your customer record.")
    password1 = forms.CharField(min_length=8, widget=forms.PasswordInput, label="Password")
    password2 = forms.CharField(widget=forms.PasswordInput, label="Confirm password")

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("password1") != cleaned.get("password2"):
            self.add_error("password2", "Passwords do not match.")
        account = cleaned.get("account_number", "").strip()
        phone = cleaned.get("phone", "").strip()
        email = cleaned.get("email", "").strip()
        customer = Customer.objects.filter(account_number__iexact=account, phone=phone, email__iexact=email, is_active=True).first()
        if not customer:
            raise forms.ValidationError("Those details do not match an active customer record.")
        if CustomerAccount.objects.filter(customer=customer).exists():
            raise forms.ValidationError("This customer already has an account. Sign in or reset the password.")
        cleaned["customer"] = customer
        return cleaned


class CustomerLoginForm(forms.Form):
    account_number = forms.CharField(max_length=50)
    password = forms.CharField(widget=forms.PasswordInput)


class CustomerProfileForm(forms.ModelForm):
    class Meta:
        model = Customer
        fields = ("full_name", "phone", "email", "address")


class CustomerRenewalForm(forms.Form):
    payment_method = forms.ChoiceField(choices=Payment.Method.choices)
    phone = forms.CharField(max_length=20, label="Mobile-money number")


class CaptivePortalForm(forms.Form):
    full_name = forms.CharField(max_length=150, label="Your name")
    phone = forms.CharField(max_length=20, label="Mobile-money number")
    service_plan = forms.ModelChoiceField(queryset=ServicePlan.objects.none(), empty_label="Choose a package")
    payment_method = forms.ChoiceField(choices=Payment.Method.choices, label="Pay with")

    def __init__(self, *args, router, **kwargs):
        super().__init__(*args, **kwargs)
        self.router = router
        self.fields["service_plan"].queryset = ServicePlan.objects.filter(
            business=router.location.business,
            is_active=True,
        )

    def clean_service_plan(self):
        plan = self.cleaned_data["service_plan"]
        if plan.business_id != self.router.location.business_id:
            raise forms.ValidationError("This package is not available at this location.")
        return plan


class WiFiLoginForm(forms.Form):
    username = forms.CharField(max_length=100, label="Account number")
    access_code = forms.CharField(max_length=100, label="Access code", widget=forms.PasswordInput)
    client_mac = forms.CharField(max_length=17, required=False, label="Device MAC address")


class BusinessScopedModelForm(forms.ModelForm):
    def __init__(self, *args, business, **kwargs):
        super().__init__(*args, **kwargs)
        self.business = business


class CustomerForm(BusinessScopedModelForm):
    class Meta:
        model = Customer
        fields = ("full_name", "phone", "email", "location", "address", "account_number", "is_active")

    def __init__(self, *args, business, **kwargs):
        super().__init__(*args, business=business, **kwargs)
        self.fields["location"].queryset = self.fields["location"].queryset.filter(business=business)


class ServicePlanForm(BusinessScopedModelForm):
    class Meta:
        model = ServicePlan
        fields = (
            "name",
            "billing_period",
            "download_speed_mbps",
            "upload_speed_mbps",
            "price",
            "description",
            "is_active",
        )


class SubscriptionForm(BusinessScopedModelForm):
    class Meta:
        model = Subscription
        fields = ("customer", "service_plan", "router", "status", "started_on", "ended_on")
        widgets = {"started_on": forms.DateInput(attrs={"type": "date"}), "ended_on": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, business, **kwargs):
        super().__init__(*args, business=business, **kwargs)
        self.fields["customer"].queryset = self.fields["customer"].queryset.filter(business=business)
        self.fields["service_plan"].queryset = self.fields["service_plan"].queryset.filter(business=business)
        self.fields["router"].queryset = self.fields["router"].queryset.filter(location__business=business)


class InvoiceForm(BusinessScopedModelForm):
    class Meta:
        model = Invoice
        fields = ("customer", "subscription", "issued_on", "due_date", "billing_period_start", "billing_period_end", "tax_rate", "discount_amount", "credit_amount", "notes")
        widgets = {
            "issued_on": forms.DateInput(attrs={"type": "date"}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
            "billing_period_start": forms.DateInput(attrs={"type": "date"}),
            "billing_period_end": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, business, **kwargs):
        super().__init__(*args, business=business, **kwargs)
        self.fields["customer"].queryset = self.fields["customer"].queryset.filter(business=business)
        self.fields["subscription"].queryset = self.fields["subscription"].queryset.filter(customer__business=business)

    def clean(self):
        cleaned = super().clean()
        customer = cleaned.get("customer")
        subscription = cleaned.get("subscription")
        if customer and subscription and subscription.customer_id != customer.pk:
            self.add_error("subscription", "The subscription must belong to the selected customer.")
        return cleaned


InvoiceItemFormSet = forms.inlineformset_factory(
    Invoice,
    InvoiceItem,
    fields=("description", "quantity", "unit_price"),
    extra=2,
    min_num=1,
    validate_min=True,
    can_delete=True,
)


class PaymentForm(BusinessScopedModelForm):
    class Meta:
        model = Payment
        fields = ("invoice", "amount", "payment_date", "method", "reference_number", "notes")
        widgets = {"payment_date": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, business, **kwargs):
        super().__init__(*args, business=business, **kwargs)
        self.fields["invoice"].queryset = Invoice.objects.filter(business=business).exclude(
            status__in=[Invoice.Status.PAID, Invoice.Status.CANCELLED]
        )

    def clean(self):
        cleaned = super().clean()
        invoice = cleaned.get("invoice")
        amount = cleaned.get("amount")
        if invoice and amount and amount > invoice.balance_due:
            self.add_error("amount", f"Amount cannot exceed the outstanding balance of {invoice.balance_due}.")
        return cleaned


class RefundForm(forms.ModelForm):
    class Meta:
        model = Refund
        fields = ("payment", "amount", "refund_date", "reference_number", "notes")
        widgets = {"refund_date": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, invoice, **kwargs):
        super().__init__(*args, **kwargs)
        self.invoice = invoice
        self.fields["payment"].queryset = invoice.payments.all()


class LocationForm(BusinessScopedModelForm):
    class Meta:
        model = Location
        fields = ("name", "address", "is_active")


class RouterForm(BusinessScopedModelForm):
    class Meta:
        model = Router
        fields = (
            "location", "name", "backend", "ip_address", "api_port", "username", "password",
            "use_tls", "verify_tls_certificate", "is_active",
        )
        widgets = {"password": forms.PasswordInput(render_value=False)}

    def __init__(self, *args, business, **kwargs):
        super().__init__(*args, business=business, **kwargs)
        self.fields["location"].queryset = Location.objects.filter(business=business)

    def clean_password(self):
        password = self.cleaned_data.get("password", "")
        if not password and self.instance.pk:
            return self.instance.password
        return password


class BusinessUserForm(BusinessScopedModelForm):
    new_password = forms.CharField(
        required=False,
        min_length=8,
        widget=forms.PasswordInput,
        help_text="Required for new users; leave blank when editing to preserve the password.",
    )

    class Meta:
        model = User
        fields = ("username", "first_name", "last_name", "email", "role", "assigned_locations", "is_active")

    def __init__(self, *args, business, actor=None, **kwargs):
        super().__init__(*args, business=business, **kwargs)
        self.actor = actor
        self.fields["assigned_locations"].queryset = Location.objects.filter(business=business, is_active=True)
        if actor and actor.role == User.Role.BUSINESS_OWNER:
            self.fields["role"].choices = [choice for choice in User.Role.choices if choice[0] in {User.Role.MANAGER, User.Role.AGENT}]
        elif actor and actor.role == User.Role.MANAGER:
            self.fields["role"].choices = [choice for choice in User.Role.choices if choice[0] == User.Role.AGENT]
            self.fields["assigned_locations"].queryset = actor.assigned_locations.filter(is_active=True)

    def clean_new_password(self):
        password = self.cleaned_data.get("new_password")
        if not self.instance.pk and not password:
            raise forms.ValidationError("A password is required for a new user.")
        return password

    def save(self, commit=True):
        user = super().save(commit=False)
        user.business = self.business
        password = self.cleaned_data.get("new_password")
        if password:
            user.set_password(password)
        if commit:
            user.save()
            self.save_m2m()
        return user

    def clean(self):
        cleaned = super().clean()
        role = cleaned.get("role")
        locations = cleaned.get("assigned_locations")
        if role in {User.Role.MANAGER, User.Role.AGENT} and not locations:
            self.add_error("assigned_locations", "Assign at least one location.")
        if locations and locations.exclude(business=self.business).exists():
            self.add_error("assigned_locations", "Every assigned location must belong to this business.")
        return cleaned
