# Generated manually to preserve existing service-plan prices.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0001_initial"),
    ]

    operations = [
        migrations.RenameField(
            model_name="serviceplan",
            old_name="monthly_price",
            new_name="price",
        ),
        migrations.AddField(
            model_name="serviceplan",
            name="billing_period",
            field=models.CharField(
                choices=[("DAILY", "Daily"), ("MONTHLY", "Monthly")],
                default="MONTHLY",
                max_length=10,
            ),
        ),
        migrations.AlterModelOptions(
            name="serviceplan",
            options={"ordering": ["business__name", "billing_period", "price", "name"]},
        ),
    ]
