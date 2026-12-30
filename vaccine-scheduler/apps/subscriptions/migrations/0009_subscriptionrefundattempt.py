import uuid
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('subscriptions', '0008_paypalcheckoutattempt'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='SubscriptionRefundAttempt',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('provider', models.CharField(max_length=20)),
                ('provider_subscription_id', models.CharField(max_length=255)),
                ('target_kind', models.CharField(max_length=20)),
                ('target_id', models.CharField(max_length=255)),
                ('expected_amount', models.DecimalField(max_digits=7, decimal_places=2)),
                ('request_key', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('provider_refund_id', models.CharField(blank=True, max_length=255)),
                ('status', models.CharField(default='submitted', max_length=20)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('provider', 'provider_subscription_id'), name='one_refund_per_provider_subscription')],
            },
        ),
    ]
