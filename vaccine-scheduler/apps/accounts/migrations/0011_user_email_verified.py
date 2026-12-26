from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('accounts', '0010_pendingregistration_referral_code_user_referral_code_and_more')]

    operations = [
        migrations.AddField(
            model_name='user',
            name='email_verified',
            field=models.BooleanField(default=True),
        ),
    ]
