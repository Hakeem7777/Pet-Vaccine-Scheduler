"""Synthetic data only: no real R2, no network, no production credentials."""
import io
from datetime import date, timedelta
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command, CommandError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.patients.models import Dog, DogDocument
from apps.storage.private import PrivateDocumentStorage, PrivateStorageError, CACHE_CONTROL
from apps.subscriptions.models import Subscription

DATA = b'%PDF-1.4 synthetic'
SOURCE = 'dogs/1/documents/record.pdf'


class FakeR2:
    def __init__(self):
        self.objects = {}
        self.writes = []
        self.deletes = []

    def put_object(self, Bucket, Key, Body, IfNoneMatch, ContentLength, **headers):
        assert IfNoneMatch == '*'
        if (Bucket, Key) in self.objects:
            raise ClientError({'Error': {'Code': 'PreconditionFailed'}}, 'PutObject')
        assert ContentLength == len(Body)
        self.objects[Bucket, Key] = bytes(Body), headers
        self.writes.append((Bucket, Key))

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise ClientError({'Error': {'Code': 'NoSuchKey'}}, 'GetObject')
        body, headers = self.objects[Bucket, Key]
        return {'ContentLength': len(body), 'Body': io.BytesIO(body), **headers}

    def delete_object(self, Bucket, Key):
        self.deletes.append((Bucket, Key))
        self.objects.pop((Bucket, Key), None)


@override_settings(R2_PRIVATE_BUCKET_NAME='private-test', R2_BUCKET_NAME='public-test',
                   R2_MIGRATION_SOURCE_BUCKET_NAME='source-test')
class PrivateDocumentTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = get_user_model().objects.create_user(email='owner@example.test', username='owner')
        self.other = get_user_model().objects.create_user(email='other@example.test', username='other')
        for user in (self.owner, self.other):
            user.email_verified = True
            user.save()
            Subscription.objects.create(user=user, plan='pro', status='active', payment_provider='promo',
                                        billing_cycle='monthly', current_period_end=timezone.now() + timedelta(days=30))
        self.dog = Dog.objects.create(owner=self.owner, name='Test', birth_date=date(2024, 1, 1))
        self.r2 = FakeR2()
        self.source = FakeR2()
        self.addCleanup(patch.stopall)
        patch('apps.storage.private.private_client', return_value=self.r2).start()
        patch('apps.storage.management.commands.migrate_private_documents.private_client', return_value=self.r2).start()
        patch('apps.storage.management.commands.migrate_private_documents.source_client', return_value=self.source).start()

    def client_for(self, user=None):
        client = APIClient()
        if user:
            client.force_authenticate(user=user)
        return client

    def upload(self, client=None):
        return (client or self.client_for(self.owner)).post(
            f'/api/dogs/{self.dog.pk}/documents/',
            {'document': SimpleUploadedFile('record.pdf', DATA, content_type='application/pdf')},
            format='multipart')

    def legacy(self, key=SOURCE):
        self.source.objects['source-test', key] = DATA, {
            'ContentType': 'application/pdf', 'Metadata': {'example': 'test'}, 'CacheControl': 'public',
        }
        return DogDocument.objects.create(dog=self.dog, file=key, original_filename='record.pdf',
                                          file_size=len(DATA), content_type='application/pdf')

    def command(self, **kwargs):
        output = io.StringIO()
        call_command('migrate_private_documents', stdout=output, **kwargs)
        self.assertNotIn(SOURCE, output.getvalue())
        return output.getvalue()

    def test_upload_private_unique_and_no_public_dedup(self):
        with patch('apps.storage.backends.R2MediaStorage._save') as public:
            first, second = self.upload(), self.upload()
        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(second.status_code, 201, second.data)
        self.assertEqual(len(set(self.r2.writes)), 2)
        public.assert_not_called()
        self.assertTrue(all(bucket == 'private-test' and key.startswith('private-documents/')
                            for bucket, key in self.r2.writes))
        for _, headers in self.r2.objects.values():
            self.assertEqual(headers['CacheControl'], CACHE_CONTROL)

    def test_ai_extraction_uses_private_storage_and_reports_failure(self):
        path = f'/api/dogs/{self.dog.pk}/extract-document/'
        with patch('apps.ai_analysis.views.document_extraction_service.extract_from_bytes',
                   return_value={'confidence': {'overall': 'high'}, 'vaccinations': []}):
            response = self.client_for(self.owner).post(
                path, {'document': SimpleUploadedFile('record.pdf', DATA, content_type='application/pdf')},
                format='multipart')
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.data['document_saved'])
            with patch('apps.storage.private.private_client', side_effect=PrivateStorageError('unavailable')):
                response = self.client_for(self.owner).post(
                    path, {'document': SimpleUploadedFile('record.pdf', DATA, content_type='application/pdf')},
                    format='multipart')
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.data['document_saved'])
        self.assertEqual(DogDocument.objects.count(), 1)
        self.assertEqual(len(self.r2.writes), 1)

    def test_upload_fails_closed_when_private_unavailable(self):
        with patch('apps.storage.private.private_client', side_effect=PrivateStorageError('not configured')):
            with patch('apps.storage.backends.R2MediaStorage._save') as public:
                response = self.upload()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(DogDocument.objects.count(), 0)
        public.assert_not_called()

    def test_owner_download_signs_server_side_and_no_cache(self):
        self.assertEqual(self.upload().status_code, 201)
        doc = DogDocument.objects.get()
        with patch.object(self.r2, 'generate_presigned_url', create=True, return_value='https://example.test/signed?secret=synthetic') as sign:
            response = MagicMock(status_code=200)
            response.__enter__.return_value = response
            response.iter_content.return_value = [DATA]
            with patch('apps.storage.private.requests.get', return_value=response):
                download = self.client_for(self.owner).get(f'/api/dogs/{self.dog.pk}/documents/{doc.pk}/file/')
            self.assertEqual(download.status_code, 200)
            self.assertEqual(b''.join(download.streaming_content), DATA)
            download.close()
            sign.assert_called_once_with('get_object', Params={'Bucket': 'private-test', 'Key': doc.file.name},
                                         ExpiresIn=300, HttpMethod='GET')
            self.assertEqual(download['Cache-Control'], CACHE_CONTROL)
            self.assertNotIn('Location', download)
            with self.assertRaises(PrivateStorageError):
                doc.file.url

    def test_cross_account_and_anonymous_never_sign(self):
        self.assertEqual(self.upload().status_code, 201)
        doc = DogDocument.objects.get()
        with patch('apps.storage.private.private_client') as signer:
            path = f'/api/dogs/{self.dog.pk}/documents/{doc.pk}/file/'
            self.assertEqual(self.client_for(self.other).get(path).status_code, 404)
            self.assertEqual(self.client_for().get(path).status_code, 401)
            signer.assert_not_called()

    def test_legacy_access_fails_without_public_fallback(self):
        doc = self.legacy()
        with patch('apps.storage.private.private_client') as signer:
            response = self.client_for(self.owner).get(f'/api/dogs/{self.dog.pk}/documents/{doc.pk}/file/')
            self.assertEqual(response.status_code, 404)
            signer.assert_not_called()

    def test_dry_run_copy_integrity_and_repeat(self):
        doc = self.legacy()
        self.assertIn('would_migrate: 1', self.command())
        doc.refresh_from_db()
        self.assertEqual(doc.file.name, SOURCE)
        self.assertFalse(self.r2.writes)
        self.assertIn('migrated: 1', self.command(execute=True))
        doc.refresh_from_db()
        self.assertEqual(doc.legacy_public_key, SOURCE)
        self.assertTrue(doc.file.name.startswith('private-documents/migrated/'))
        data, headers = self.r2.objects['private-test', doc.file.name]
        self.assertEqual(data, DATA)
        self.assertEqual(headers['Metadata'], {'example': 'test'})
        self.assertEqual(headers['CacheControl'], CACHE_CONTROL)
        self.assertIn('verified: 1', self.command(execute=True))
        self.assertEqual(len(self.r2.writes), 1)
        self.assertFalse(self.source.deletes)
        self.assertIn(('source-test', SOURCE), self.source.objects)

    def test_failed_verification_does_not_update_reference_or_overwrite(self):
        import hashlib
        doc = self.legacy()
        key = f'private-documents/migrated/{doc.pk}/{hashlib.sha256(DATA).hexdigest()}'
        self.r2.objects['private-test', key] = b'corrupt', {'CacheControl': CACHE_CONTROL}
        with self.assertRaises(CommandError):
            self.command(execute=True)
        doc.refresh_from_db()
        self.assertEqual(doc.file.name, SOURCE)
        self.assertEqual(self.r2.objects['private-test', key][0], b'corrupt')
        self.assertFalse(self.r2.writes)
        self.assertFalse(self.source.deletes)

    def test_retry_after_copy_before_database_update(self):
        doc = self.legacy()
        with patch.object(DogDocument, 'save', side_effect=RuntimeError('synthetic failure')):
            with self.assertRaises(CommandError):
                self.command(execute=True)
        doc.refresh_from_db()
        self.assertEqual(doc.file.name, SOURCE)
        self.assertEqual(len(self.r2.writes), 1)
        self.assertIn('resumed_copy: 1', self.command(execute=True))
        doc.refresh_from_db()
        self.assertEqual(doc.legacy_public_key, SOURCE)
        self.assertEqual(len(self.r2.writes), 1)

    def test_migration_flags_aliases_outside_waf_and_shared_public_references(self):
        key = 'blog/media/legacy.pdf'
        doc = self.legacy(key)
        self.dog.image.name = key
        self.dog.save(update_fields=['image'])
        output = self.command()
        self.assertIn('outside_blocked_prefix: 1', output)
        self.assertIn('shared_public_reference: 1', output)
        self.assertNotIn(key, output)
        doc.refresh_from_db()
        self.assertEqual(doc.file.name, key)

    def test_private_delete_only_after_commit(self):
        self.assertEqual(self.upload().status_code, 201)
        doc = DogDocument.objects.get()
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client_for(self.owner).delete(f'/api/dogs/{self.dog.pk}/documents/{doc.pk}/')
            self.assertEqual(response.status_code, 204)
            self.assertFalse(self.r2.deletes)
        self.assertEqual(self.r2.deletes, [('private-test', doc.file.name)])

    def test_public_media_storage_unchanged(self):
        from django.core.files.storage import default_storage
        from apps.storage import get_file_url
        self.assertNotIsInstance(default_storage, PrivateDocumentStorage)
        self.dog.image.name = 'dogs/images/test.png'
        with override_settings(MEDIA_PUBLIC_URL='https://media.example.test'):
            self.assertEqual(get_file_url(self.dog.image, prefer_public=True),
                             'https://media.example.test/dogs/images/test.png')
