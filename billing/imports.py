import csv
import io

from .forms import BusinessUserForm, CustomerForm, LocationForm, ServicePlanForm


IMPORT_SCHEMAS = {
    "customers": {
        "headers": ["full_name", "phone", "email", "location", "address", "account_number", "is_active"],
        "sample": ["Jane Customer", "0712345678", "jane@example.com", "Main", "Street 1", "ACC-1001", "true"],
        "form": CustomerForm,
        "unique": "account_number",
    },
    "plans": {
        "headers": ["name", "billing_period", "download_speed_mbps", "upload_speed_mbps", "price", "description", "is_active"],
        "sample": ["Home 10", "MONTHLY", "10", "5", "25000", "Home package", "true"],
        "form": ServicePlanForm,
        "unique": "name",
    },
    "locations": {
        "headers": ["name", "address", "is_active"],
        "sample": ["Main", "Town centre", "true"],
        "form": LocationForm,
        "unique": "name",
    },
    "users": {
        "headers": ["username", "first_name", "last_name", "email", "role", "password", "is_active"],
        "sample": ["field-agent", "Field", "Agent", "agent@example.com", "AGENT", "change-me-123", "true"],
        "form": BusinessUserForm,
        "unique": "username",
    },
}


def parse_csv(text, schema):
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames != schema["headers"]:
        return [], [f"Headers must be exactly: {', '.join(schema['headers'])}."]
    rows = list(reader)
    if not rows:
        return [], ["The file contains no data rows."]
    if len(rows) > 1000:
        return [], ["A single import cannot exceed 1,000 rows."]
    return rows, []


def _boolean(value):
    normalized = str(value).strip().lower()
    if normalized in {"true", "1", "yes", "active"}:
        return True
    if normalized in {"false", "0", "no", "inactive"}:
        return False
    return value


def build_form(model_name, row, *, business, actor):
    data = dict(row)
    if "is_active" in data:
        data["is_active"] = _boolean(data["is_active"])
    if model_name == "customers":
        location = business.locations.filter(name__iexact=data.pop("location", "").strip()).first()
        data["location"] = location.pk if location else ""
    if model_name == "users":
        data["new_password"] = data.pop("password", "")
        return BusinessUserForm(data=data, business=business, actor=actor)
    return IMPORT_SCHEMAS[model_name]["form"](data=data, business=business)


def validate_import(model_name, text, *, business, actor):
    schema = IMPORT_SCHEMAS[model_name]
    rows, errors = parse_csv(text, schema)
    if errors:
        return rows, errors
    seen = set()
    for number, row in enumerate(rows, start=2):
        key = row.get(schema["unique"], "").strip().lower()
        if key in seen:
            errors.append(f"Row {number}: duplicate {schema['unique']} in this file.")
            continue
        seen.add(key)
        form = build_form(model_name, row, business=business, actor=actor)
        if not form.is_valid():
            for field, messages in form.errors.items():
                for message in messages:
                    errors.append(f"Row {number}, {field}: {message}")
    return rows, errors
