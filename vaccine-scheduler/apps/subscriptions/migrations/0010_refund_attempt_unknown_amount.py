from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('subscriptions', '0009_subscriptionrefundattempt')]

    operations = [
        migrations.AlterField(
            model_name='subscriptionrefundattempt',
            name='expected_amount',
            field=models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True),
        ),
    ]
