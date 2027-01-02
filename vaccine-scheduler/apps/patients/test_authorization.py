"""Security regression tests with synthetic users and private data only."""
from datetime import date, timedelta
from io import StringIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.dashboard.models import ReminderPreference
from apps.patients.models import Dog, DogDocument
from apps.subscriptions.models import Subscription
from apps.vaccinations.models import Vaccine, VaccinationRecord

User = get_user_model()


class AuthorizationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        storage = override_settings(MEDIA_ROOT=self.tmp.name, STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        })
        storage.enable()
        self.addCleanup(storage.disable)
        # Synthetic isolated storage only; production never falls back locally.
        from django.core.files.storage import FileSystemStorage
        local = patch.object(DogDocument._meta.get_field('file'), 'storage',
                             FileSystemStorage(location=self.tmp.name))
        local.start()
        self.addCleanup(local.stop)
        self.owner = User.objects.create_user(email='owner@example.test', username='Owner', password='Test!Password123')
        self.other = User.objects.create_user(email='other@example.test', username='Other', password='Test!Password123')
        self.dog = Dog.objects.create(owner=self.owner, name='Owner Dog', birth_date=date(2024, 1, 1))
        self.other_dog = Dog.objects.create(owner=self.other, name='Other Dog', birth_date=date(2024, 1, 1))
        self.vaccine = Vaccine.objects.create(vaccine_id='security_test', name='Test Vaccine', vaccine_type='core', rules_json={})
        self.record = VaccinationRecord.objects.create(dog=self.dog, vaccine=self.vaccine, date_administered=date(2025, 1, 1))
        self.doc = DogDocument.objects.create(dog=self.dog, file=SimpleUploadedFile('record.pdf', b'%PDF-1.4 test', content_type='application/pdf'),
                                              original_filename='record.pdf', file_size=13, content_type='application/pdf')

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user=User.objects.get(pk=user.pk))
        return client

    def pro(self, user, **kwargs):
        fields = {'plan': 'pro', 'billing_cycle': 'monthly', 'status': 'active', 'payment_provider': 'promo',
                  'current_period_end': timezone.now() + timedelta(days=30)}
        fields.update(kwargs)
        return Subscription.objects.update_or_create(user=user, defaults=fields)[0]

    def test_dogs_cannot_be_read_changed_or_deleted_by_other_user(self):
        client = self.client_for(self.other)
        url = f'/api/dogs/{self.dog.pk}/'
        self.assertEqual(client.get(url).status_code, 404)
        self.assertEqual(client.patch(url, {'name': 'wrong'}, format='json').status_code, 404)
        self.assertEqual(client.delete(url).status_code, 404)
        self.dog.refresh_from_db()
        self.assertEqual(self.dog.name, 'Owner Dog')
        listed = client.get('/api/dogs/').data
        self.assertEqual([row['id'] for row in listed['results']], [self.other_dog.pk])

    def test_nested_vaccination_ids_are_scoped_to_both_dog_and_owner(self):
        client = self.client_for(self.other)
        for dog_id in (self.dog.pk, self.other_dog.pk):
            url = f'/api/dogs/{dog_id}/vaccinations/{self.record.pk}/'
            self.assertEqual(client.get(url).status_code, 404)
            self.assertEqual(client.patch(url, {'notes': 'wrong'}, format='json').status_code, 404)
            self.assertEqual(client.delete(url).status_code, 404)
        self.assertTrue(VaccinationRecord.objects.filter(pk=self.record.pk, dog=self.dog).exists())

    def test_schedule_and_extraction_mutation_reject_foreign_dog(self):
        client = self.client_for(self.other)
        for suffix in ('schedule/', 'schedule/pdf/', 'apply-extraction/'):
            self.assertEqual(client.post(f'/api/dogs/{self.dog.pk}/{suffix}', {}, format='json').status_code, 404)
        self.assertEqual(client.get(f'/api/dogs/{self.dog.pk}/schedule/history-analysis/').status_code, 404)

    def test_apply_extraction_rolls_back_profile_on_match_failure(self):
        client = self.client_for(self.owner)
        with patch('apps.ai_analysis.views.vaccine_matcher_ai.match_vaccine',
                   side_effect=RuntimeError('synthetic provider failure')):
            with self.assertRaises(RuntimeError):
                client.post(f'/api/dogs/{self.dog.pk}/apply-extraction/', {
                    'dog_info': {'name': 'Changed'},
                    'vaccinations': [{'vaccine_name': 'Test Vaccine',
                                      'date_administered': '2025-02-01'}],
                }, format='json')
        self.dog.refresh_from_db()
        self.assertEqual(self.dog.name, 'Owner Dog')
        self.assertEqual(VaccinationRecord.objects.filter(dog=self.dog).count(), 1)

    def test_document_metadata_and_file_access_reject_foreign_user_even_if_paid(self):
        self.pro(self.other)
        client = self.client_for(self.other)
        for dog_id in (self.dog.pk, self.other_dog.pk):
            base = f'/api/dogs/{dog_id}/documents/{self.doc.pk}/'
            self.assertEqual(client.get(base).status_code, 404)
            self.assertEqual(client.get(base + 'file/').status_code, 404)
            self.assertEqual(client.delete(base).status_code, 404)
        self.assertEqual(client.get(f'/api/dogs/{self.dog.pk}/documents/download-all/').status_code, 404)

    def test_document_download_is_authorized_and_downgrade_revokes_access(self):
        self.pro(self.owner)
        client = self.client_for(self.owner)
        response = client.get(f'/api/dogs/{self.dog.pk}/')
        self.assertEqual(response.status_code, 200)
        url = f'/api/dogs/{self.dog.pk}/documents/{self.doc.pk}/file/'
        self.assertTrue(response.data['documents'][0]['download_url'].endswith(url))
        download = client.get(url)
        self.assertEqual(download.status_code, 200)
        self.assertEqual(b''.join(download.streaming_content), b'%PDF-1.4 test')
        self.assertEqual(download['Cache-Control'], 'private, no-store')
        download.close()
        Subscription.objects.filter(user=self.owner).update(status='cancelled')
        client = self.client_for(self.owner)
        self.assertEqual(client.get(url).status_code, 403)
        self.assertEqual(client.get(f'/api/dogs/{self.dog.pk}/').data['documents'], [])

    def test_free_user_cannot_access_hidden_dog_after_downgrade(self):
        newer = Dog.objects.create(owner=self.owner, name='Newer', birth_date=date(2024, 1, 1))
        client = self.client_for(self.owner)
        self.assertEqual(client.get(f'/api/dogs/{newer.pk}/').status_code, 200)
        self.assertEqual(client.get(f'/api/dogs/{self.dog.pk}/').status_code, 404)
        self.assertEqual(client.post(f'/api/dogs/{self.dog.pk}/apply-extraction/', {}, format='json').status_code, 404)
        self.assertEqual(client.post(f'/api/dogs/{self.dog.pk}/extract-document/', {}, format='multipart').status_code, 404)

    def test_free_paid_features_and_one_dog_limit(self):
        client = self.client_for(self.owner)
        for url in ('/api/ai/query/', '/api/ai/chat/', f'/api/dogs/{self.dog.pk}/ai-analysis/', '/api/email/send-schedule/'):
            self.assertEqual(client.post(url, {}, format='json').status_code, 403)
        self.assertEqual(client.put('/api/dashboard/reminders/', {'reminders_enabled': True}, format='json').status_code, 403)
        self.assertEqual(client.post('/api/dogs/', {'name': 'Second', 'birth_date': '2024-01-01'}, format='json').status_code, 403)

    def test_pending_expired_and_unverified_accounts_cannot_use_pro(self):
        for state in ('pending', 'expired', 'suspended', 'cancelled'):
            self.pro(self.owner, status=state)
            self.assertEqual(self.client_for(self.owner).get(f'/api/dogs/{self.dog.pk}/documents/').status_code, 403)
        self.pro(self.owner, current_period_end=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client_for(self.owner).get(f'/api/dogs/{self.dog.pk}/documents/').status_code, 403)
        self.pro(self.owner)
        User.objects.filter(pk=self.owner.pk).update(email_verified=False)
        self.assertEqual(self.client_for(self.owner).post('/api/ai/query/', {}, format='json').status_code, 403)

    def test_pro_chat_rejects_foreign_context_without_calling_model(self):
        self.pro(self.owner)
        client = self.client_for(self.owner)
        with patch('apps.ai_analysis.views.rag_service') as rag:
            rag.is_available.return_value = True
            for payload in ({'dog_id': self.other_dog.pk}, {'dog_ids': [self.dog.pk, self.other_dog.pk]}):
                response = client.post('/api/ai/chat/', {'message': 'test', **payload}, format='json')
                self.assertEqual(response.status_code, 404, response.data)
            rag.query.assert_not_called()

    def test_reminder_worker_skips_free_and_cancelled_accounts(self):
        ReminderPreference.objects.create(user=self.owner, reminders_enabled=True)
        ReminderPreference.objects.create(user=self.other, reminders_enabled=True)
        self.pro(self.other, status='cancelled')
        with patch('apps.dashboard.management.commands.send_reminders.scheduler_service') as scheduler:
            call_command('send_reminders', dry_run=True, force=True, stdout=StringIO())
            scheduler.calculate_schedule_for_dog.assert_not_called()
        self.pro(self.owner)
        with patch('apps.dashboard.management.commands.send_reminders.scheduler_service') as scheduler:
            scheduler.calculate_schedule_for_dog.return_value = {'overdue': [], 'upcoming': [], 'future': []}
            call_command('send_reminders', dry_run=True, force=True, stdout=StringIO())
            scheduler.calculate_schedule_for_dog.assert_called_once()

    def test_client_cannot_grant_admin_or_reset_quota(self):
        self.owner.pdf_exports_used = 1
        self.owner.save(update_fields=['pdf_exports_used'])
        client = self.client_for(self.owner)
        response = client.patch('/api/auth/me/', {'is_staff': True, 'is_superuser': True, 'pdf_exports_used': 0,
                                                'subscription': {'status': 'active', 'plan': 'pro'}}, format='json')
        self.assertEqual(response.status_code, 200)
        self.owner.refresh_from_db()
        self.assertFalse(self.owner.is_staff)
        self.assertFalse(self.owner.is_superuser)
        self.assertEqual(self.owner.pdf_exports_used, 1)
        self.assertFalse(Subscription.objects.filter(user=self.owner).exists())

    def test_nonstaff_admin_routes_blocked(self):
        client = self.client_for(self.owner)
        paths = ('stats/', 'users/', 'users/export/', 'dogs/', 'vaccinations/', 'contacts/', 'graphs/',
                 'token-usage/', 'token-usage/stats/', 'ai-analytics/', 'ai-models/', 'referrals/',
                 'promo-codes/', 'landing-videos/', 'advertisements/', 'blogs/', 'help-videos/')
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(client.get('/api/admin-panel/' + path).status_code, 403)
        self.assertEqual(client.delete(f'/api/admin-panel/users/{self.other.pk}/').status_code, 403)
        self.assertEqual(client.patch(f'/api/admin-panel/users/{self.other.pk}/toggle-active/', {}, format='json').status_code, 403)

    def test_free_pdf_quota_enforced_across_record_and_download_endpoints(self):
        client = self.client_for(self.owner)
        self.assertEqual(client.post('/api/subscriptions/pdf-export/record/', {}, format='json').status_code, 200)
        self.assertEqual(client.post('/api/subscriptions/pdf-export/record/', {}, format='json').status_code, 403)
        self.assertEqual(client.post(f'/api/dogs/{self.dog.pk}/schedule/pdf/', {}, format='json').status_code, 403)
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.pdf_exports_used, 1)

    def test_anonymous_private_routes_require_authentication(self):
        client = APIClient()
        for url in ('/api/dogs/', '/api/dashboard/', f'/api/dogs/{self.dog.pk}/documents/{self.doc.pk}/file/',
                    '/api/admin-panel/users/', '/api/subscriptions/status/'):
            self.assertEqual(client.get(url).status_code, 401)

    def test_verified_pro_retains_reminder_and_multi_pet_access(self):
        self.pro(self.owner)
        client = self.client_for(self.owner)
        response = client.put('/api/dashboard/reminders/', {'reminders_enabled': True}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(ReminderPreference.objects.get(user=self.owner).reminders_enabled)
        with patch('apps.patients.serializers.DogSerializer.get_vaccination_summary', return_value={}):
            response = client.post('/api/dogs/', {'name': 'Second', 'birth_date': '2024-01-01'}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Dog.objects.filter(owner=self.owner).count(), 2)

    def test_free_extraction_onboarding_still_accepts_requests(self):
        client = self.client_for(self.owner)
        self.assertEqual(client.post('/api/ai/extract-document-new/', {}, format='multipart').status_code, 400)
        self.assertEqual(client.post(f'/api/dogs/{self.dog.pk}/extract-document/', {}, format='multipart').status_code, 400)
