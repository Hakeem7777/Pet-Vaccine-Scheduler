"""Copy database-owned legacy documents to private R2, without deleting sources."""
import hashlib
from collections import Counter
from contextlib import nullcontext

from botocore.exceptions import ClientError

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.patients.models import Dog, DogDocument
from apps.blog.models import BlogPost, BlogMedia
from apps.advertisements.models import Advertisement
from apps.dashboard.models import LandingPageVideo
from apps.help_videos.models import HelpVideo
from apps.storage.private import (
    CACHE_CONTROL, is_private_key, missing_object, private_bucket, private_client, r2_client,
)
from apps.storage.validators import MAX_DOCUMENT_SIZE


class MigrationError(Exception):
    pass


def source_bucket():
    name = settings.R2_MIGRATION_SOURCE_BUCKET_NAME
    expected = getattr(settings, 'R2_EXPECTED_MIGRATION_SOURCE_BUCKET', '')
    if not name or name == private_bucket() or (expected and name != expected):
        raise MigrationError('Invalid migration source.')
    return name


def source_client():
    return r2_client(settings.R2_MIGRATION_SOURCE_ENDPOINT_URL,
                     settings.R2_MIGRATION_SOURCE_ACCESS_KEY_ID,
                     settings.R2_MIGRATION_SOURCE_SECRET_ACCESS_KEY)


def read_object(client, bucket, key):
    obj = client.get_object(Bucket=bucket, Key=key)
    body = obj['Body']
    try:
        length = obj['ContentLength']
        if not 0 <= length <= MAX_DOCUMENT_SIZE:
            raise MigrationError('Unexpected object size.')
        data = body.read(MAX_DOCUMENT_SIZE + 1)
        if len(data) != length:
            raise MigrationError('Object length mismatch.')
    finally:
        body.close()
    return data, obj


def metadata(obj):
    # Keep user metadata and content headers; never preserve public caching.
    params = {k: obj[k] for k in (
        'Metadata', 'ContentType', 'ContentDisposition', 'ContentEncoding', 'ContentLanguage',
    ) if k in obj}
    params.setdefault('Metadata', {})
    params.setdefault('ContentType', 'application/octet-stream')
    params['CacheControl'] = CACHE_CONTROL
    return params


def digest(data):
    return hashlib.sha256(data).hexdigest()


def verify_destination(client, bucket, key, expected_hash, size, expected_meta=None):
    data, obj = read_object(client, bucket, key)
    if (len(data) != size or digest(data) != expected_hash
            or obj.get('CacheControl') != CACHE_CONTROL):
        raise MigrationError('Destination integrity mismatch.')
    if expected_meta is not None and metadata(obj) != expected_meta:
        raise MigrationError('Destination metadata mismatch.')


def public_reference_exists(key):
    # Public deduplication may have aliased a document with a non-document asset.
    return any(model.objects.filter(**{field: key}).exists() for model, field in (
        (Dog, 'image'), (BlogPost, 'featured_image'), (BlogMedia, 'file'),
        (Advertisement, 'image'), (LandingPageVideo, 'video_file'),
        (HelpVideo, 'video_file'), (HelpVideo, 'thumbnail'),
    ))


class Command(BaseCommand):
    help = 'Dry-run or copy legacy dog documents to private R2 and verify integrity. Never deletes source objects.'

    def add_arguments(self, parser):
        parser.add_argument('--execute', action='store_true',
                            help='Copy and update database references. Default is read-only dry-run.')

    def handle(self, *args, **options):
        execute = options['execute']
        counts = Counter()
        self.stdout.write('EXECUTE' if execute else 'DRY RUN (no writes)')
        try:
            destination = private_client()
            dest_bucket = private_bucket()
            # Source credentials are only required when legacy rows exist.
            src = None
            src_bucket = None
            for pk in DogDocument.objects.order_by('pk').values_list('pk', flat=True).iterator():
                counts['examined'] += 1
                try:
                    with transaction.atomic() if execute else nullcontext():
                        qs = DogDocument.objects.select_related('dog')
                        if execute:
                            qs = qs.select_for_update(of=('self',))
                        doc = qs.get(pk=pk)
                        if not doc.dog.owner_id:
                            raise MigrationError('Missing document ownership.')
                        key = doc.file.name
                        if is_private_key(key):
                            if doc.legacy_public_key:
                                # A resumed migration verifies the existing private copy.
                                expected = key.rsplit('/', 1)[-1]
                                if not key.startswith(f'private-documents/migrated/{pk}/'):
                                    raise MigrationError('Invalid migrated key.')
                                verify_destination(destination, dest_bucket, key, expected, doc.file_size)
                                counts['verified'] += 1
                                self.flag_legacy(doc.legacy_public_key, counts)
                            else:
                                counts['new_private'] += 1
                            continue
                        if not key or key.startswith('private-documents/') or doc.legacy_public_key:
                            raise MigrationError('Invalid legacy reference.')
                        if src is None:
                            src, src_bucket = source_client(), source_bucket()
                        self.flag_legacy(key, counts)
                        data, obj = read_object(src, src_bucket, key)
                        if len(data) != doc.file_size:
                            raise MigrationError('Database size mismatch.')
                        sha = digest(data)
                        dest_key = f'private-documents/migrated/{pk}/{sha}'
                        headers = metadata(obj)
                        try:
                            verify_destination(destination, dest_bucket, dest_key, sha, len(data), headers)
                            counts['resumed_copy'] += 1
                        except Exception as exc:
                            if not missing_object(exc):
                                raise
                            if execute:
                                # Atomic create-only PUT prevents concurrent overwrites.
                                destination.put_object(
                                    Bucket=dest_bucket, Key=dest_key, Body=data, ContentLength=len(data),
                                    IfNoneMatch='*', **headers,
                                )
                                verify_destination(destination, dest_bucket, dest_key, sha, len(data), headers)
                        if execute:
                            doc.file.name = dest_key
                            doc.legacy_public_key = key
                            doc.save(update_fields=['file', 'legacy_public_key'])
                            counts['migrated'] += 1
                        else:
                            counts['would_migrate'] += 1
                except Exception as exc:
                    # Never output filenames, document IDs, URLs or SDK errors.
                    counts['failed'] += 1
                    if isinstance(exc, MigrationError):
                        counts['integrity_or_reference_failure'] += 1
                    elif isinstance(exc, ClientError):
                        counts['source_or_destination_io_failure'] += 1
                    else:
                        counts['configuration_or_database_failure'] += 1
        except Exception:
            counts['failed'] += 1
        for name in ('examined', 'would_migrate', 'migrated', 'verified', 'new_private',
                     'resumed_copy', 'outside_blocked_prefix', 'shared_public_reference', 'failed',
                     'integrity_or_reference_failure', 'source_or_destination_io_failure',
                     'configuration_or_database_failure'):
            self.stdout.write(f'{name}: {counts[name]}')
        if counts['outside_blocked_prefix'] or counts['shared_public_reference']:
            self.stdout.write('WARNING: Review legacy aliases and public references before cleanup or relaxing WAF.')
        if counts['failed']:
            raise CommandError('Migration incomplete. Retain containment and investigate failed rows securely.')

    @staticmethod
    def flag_legacy(key, counts):
        if not key.startswith('dogs/'):
            counts['outside_blocked_prefix'] += 1
        if public_reference_exists(key):
            counts['shared_public_reference'] += 1
