"""Remove private objects only after their database deletion commits."""
import logging

from django.db import transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver

from apps.storage.private import is_private_key
from .models import DogDocument

logger = logging.getLogger(__name__)


@receiver(post_delete, sender=DogDocument)
def remove_private_document(sender, instance, using, **kwargs):
    name = instance.file.name
    if not is_private_key(name):
        return  # No legacy/public object deletion, including on cascades.
    storage = instance.file.storage

    def cleanup():
        try:
            if not DogDocument.objects.using(using).filter(file=name).exists():
                storage.delete(name)
        except Exception:
            logger.warning('Private document object cleanup failed; review private orphan inventory.')

    transaction.on_commit(cleanup, using=using)
