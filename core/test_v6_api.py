from django.contrib.auth.models import User, Permission
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from core.models import Book, BookCopy, Loan, Publisher, SavedBook, LoanEvent


@override_settings(REQUIRE_VERIFIED_MEMBERSHIP=False, BLOCK_BORROWING_ON_OVERDUE=False, BLOCK_BORROWING_ON_OUTSTANDING=False)
class V6APITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.pub = Publisher.objects.create(name='Example')
        cls.book = Book.objects.create(title='Space Atlas', author='Reader', publisher=cls.pub, genre='Science', description='Astronomy and planets')
        cls.related = Book.objects.create(title='Cosmos', author='Author', publisher=cls.pub, genre='Science', description='Space astronomy planets')
        cls.other = Book.objects.create(title='Cooking', author='Cook', publisher=cls.pub, genre='Non-Fiction', description='Recipes and bread')
        cls.copy = BookCopy.objects.create(book=cls.book, barcode='v6-test', location='Shelf')
        cls.reader = User.objects.create_user('reader6', password='demo-safe-password-2026', first_name='First', last_name='Last')
        cls.other_reader = User.objects.create_user('reader7', password='another-safe-password-2026')

    def setUp(self):
        cache.clear()
        self.api = APIClient()

    def tearDown(self):
        cache.clear()

    def test_public_catalogue_and_stock(self):
        r = self.api.get(reverse('api-books'), {'q': 'Atlas'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['count'], 1)
        book = r.data['results'][0]
        self.assertEqual(book['available_copies'], 1)
        self.assertNotIn('barcode', book)
        self.assertEqual(self.api.get(reverse('api-book', args=[self.book.pk])).status_code, 200)

    def test_anonymous_cannot_access_private_data(self):
        for name in ('api-loans', 'api-saved', 'api-recommendations'):
            self.assertIn(self.api.get(reverse(name)).status_code, (401, 403))

    def test_anonymous_cannot_write(self):
        self.assertIn(self.api.put(reverse('api-save', args=[self.book.pk])).status_code, (401, 403))
        self.assertEqual(SavedBook.objects.count(), 0)

    def test_saved_idempotent_and_private(self):
        self.api.force_authenticate(self.reader)
        url = reverse('api-save', args=[self.book.pk])
        for _ in range(2):
            self.assertEqual(self.api.put(url).status_code, 200)
        self.assertEqual(SavedBook.objects.filter(member=self.reader).count(), 1)
        self.api.force_authenticate(self.other_reader)
        self.assertEqual(self.api.get(reverse('api-saved')).data['count'], 0)
        self.api.delete(url)
        self.assertEqual(SavedBook.objects.filter(member=self.reader).count(), 1)
        self.api.force_authenticate(self.reader)
        self.assertEqual(self.api.delete(url).status_code, 200)
        self.assertEqual(SavedBook.objects.count(), 0)

    def reserve(self):
        self.api.force_authenticate(self.reader)
        return self.api.post(reverse('api-reserve', args=[self.book.pk]), {'first_name': 'First', 'last_name': 'Last', 'phone': '+37410123456'}, format='json')

    def test_reserve_uses_circulation_and_audit(self):
        result = self.reserve()
        self.assertEqual(result.status_code, 201, result.data)
        self.copy.refresh_from_db()
        self.assertEqual(self.copy.status, 'reserved')
        self.assertTrue(LoanEvent.objects.filter(loan_id=result.data['id'], action=LoanEvent.RESERVED).exists())
        self.assertEqual(self.reserve().status_code, 409)
        self.assertEqual(Loan.objects.active().count(), 1)

    def test_validation(self):
        self.api.force_authenticate(self.reader)
        result = self.api.post(reverse('api-reserve', args=[self.book.pk]), {'first_name': 'First', 'last_name': 'Last', 'phone': 'bad'}, format='json')
        self.assertEqual(result.status_code, 400)
        self.assertEqual(Loan.objects.count(), 0)

    def test_object_level_authorization_and_cancel(self):
        pk = self.reserve().data['id']
        self.api.force_authenticate(self.other_reader)
        self.assertEqual(self.api.get(reverse('api-loan', args=[pk])).status_code, 404)
        self.assertEqual(self.api.post(reverse('api-cancel-hold', args=[pk])).status_code, 404)
        self.api.force_authenticate(self.reader)
        result = self.api.get(reverse('api-loan', args=[pk]))
        self.assertEqual(result.status_code, 200)
        self.assertNotIn('borrower_phone', result.data)
        self.assertNotIn('borrow_token', result.data)
        self.assertIn('no-store', result.headers['Cache-Control'])
        self.assertEqual(self.api.post(reverse('api-cancel-hold', args=[pk])).status_code, 200)
        self.copy.refresh_from_db()
        self.assertEqual(self.copy.status, 'available')
        self.assertEqual(self.api.post(reverse('api-cancel-hold', args=[pk])).status_code, 409)

    def test_csrf_is_required_for_session_writes(self):
        api = APIClient(enforce_csrf_checks=True)
        api.force_login(self.reader)
        result = api.put(reverse('api-save', args=[self.book.pk]))
        self.assertEqual(result.status_code, 403)
        self.assertEqual(SavedBook.objects.count(), 0)

    def test_smart_search_and_recommendations(self):
        result = self.api.get(reverse('api-smart-search'), {'q': 'astronomy', 'mode': 'fulltext'})
        self.assertEqual(result.status_code, 200)
        self.assertIn(self.book.pk, [b['id'] for b in result.data])
        self.api.force_authenticate(self.reader)
        self.api.put(reverse('api-save', args=[self.book.pk]))
        result = self.api.get(reverse('api-recommendations'))
        self.assertEqual(result.data['mode'], 'personalized')
        self.assertNotIn(self.book.pk, [b['id'] for b in result.data['books']])
        self.assertIn(self.related.pk, [b['id'] for b in result.data['books']])

    def test_schema_public(self):
        response = self.api.get(reverse('api-schema'), HTTP_ACCEPT='application/vnd.oai.openapi+json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('/api/v1/books/', response.data['paths'])

    def test_analytics_requires_staff_and_both_permissions(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(reverse('staff_analytics')).status_code, 302)
        self.reader.is_staff = True
        self.reader.save(update_fields=['is_staff'])
        self.reader.user_permissions.add(Permission.objects.get(codename='view_loan'))
        self.assertEqual(self.client.get(reverse('staff_analytics')).status_code, 403)
        self.reader.user_permissions.add(Permission.objects.get(codename='view_bookcopy'))
        response = self.client.get(reverse('staff_analytics'), {'days': '7'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context['trend']), 7)
        self.assertEqual(response.context['kpis']['titles'], 3)
        self.assertNotContains(response, self.other_reader.username)

    def test_recommendation_page_private_and_smart_page(self):
        self.assertEqual(self.client.get(reverse('smart_recommendations')).status_code, 302)
        response = self.client.get(reverse('smart_search'), {'q': 'astronomy', 'mode': 'semantic'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Space Atlas')

    def test_analytics_aggregate_checkout(self):
        from core.analytics import snapshot
        Loan.objects.create(copy=self.copy, member=self.reader, due_date=timezone.localdate(), picked_up_at=timezone.now())
        data = snapshot(7)
        self.assertEqual(data['kpis']['checkouts'], 1)
        self.assertEqual(data['trend'][-1]['count'], 1)
        self.assertEqual(data['top'][0]['copy__book_id'], self.book.pk)

    @override_settings(PUBLIC_DEMO_READ_ONLY=True)
    def test_public_demo_blocks_writes_and_private_routes(self):
        self.assertEqual(self.client.get(reverse('api-books')).status_code, 200)
        self.assertEqual(self.client.get(reverse('account')).status_code, 403)
        self.assertEqual(self.client.get(reverse('admin:index')).status_code, 403)
        self.assertEqual(self.client.post(reverse('api-reserve', args=[self.book.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('register')).status_code, 403)
        self.assertEqual(Loan.objects.count(), 0)

    def test_queue_ownership_and_removal(self):
        from core.models import WaitEntry
        self.assertEqual(self.reserve().status_code, 201)
        self.api.force_authenticate(self.other_reader)
        url = reverse('api-book-queue', args=[self.book.pk])
        response = self.api.post(url, {'first_name': 'Other', 'last_name': 'Reader', 'phone': '+37410123457'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.api.get(reverse('api-queue')).data['count'], 1)
        self.api.force_authenticate(self.reader)
        self.assertEqual(self.api.get(reverse('api-queue')).data['count'], 0)
        self.api.delete(url)
        self.assertEqual(WaitEntry.objects.filter(member=self.other_reader).count(), 1)
        self.api.force_authenticate(self.other_reader)
        self.assertEqual(self.api.delete(url).status_code, 204)
        self.assertEqual(WaitEntry.objects.count(), 0)

    def test_renew_preserves_rules_and_ownership(self):
        from datetime import timedelta
        loan = Loan.objects.get(pk=self.reserve().data['id'])
        self.assertTrue(loan.confirm_pickup())
        before = loan.due_date
        url = reverse('api-renew-loan', args=[loan.pk])
        self.api.force_authenticate(self.other_reader)
        self.assertEqual(self.api.post(url).status_code, 404)
        self.api.force_authenticate(self.reader)
        self.assertEqual(self.api.post(url).status_code, 200)
        loan.refresh_from_db()
        self.assertGreaterEqual(loan.due_date, before + timedelta(days=1))
        self.assertEqual(self.api.post(url).status_code, 409)

    @override_settings(DEMO_MODE=False)
    def test_demo_seed_cannot_write_to_real_library(self):
        from django.core.management import call_command
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command('seed_demo', reset=True)
        self.assertEqual(Book.objects.count(), 3)
