from django.db import migrations, models
import apps.patients.models
import apps.storage.private
import apps.storage.validators


class Migration(migrations.Migration):
    dependencies = [('patients', '0008_dogdocument_extraction_data')]

    operations = [
        migrations.AddField(
            model_name='dogdocument', name='legacy_public_key',
            field=models.CharField(blank=True, default='', editable=False, max_length=500),
        ),
        migrations.AlterField(
            model_name='dogdocument', name='file',
            field=models.FileField(max_length=160, storage=apps.storage.private.PrivateDocumentStorage(),
                                   upload_to=apps.patients.models.dog_document_upload_path,
                                   validators=[apps.storage.validators.validate_document_file]),
        ),
    ]
