from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .models import CompanyProfile


class CompanySettingsTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('boss', 'boss@example.com', 'x-test-pass-1')

    def test_defaults_match_the_original_company(self):
        c = CompanyProfile.load()
        self.assertEqual(c.company_name, 'Skytex Apparel Limited')
        self.assertEqual(c.erp_name, 'NOORSYS GMT ERP')
        self.assertIn('Pahartali', c.document_address)
        self.assertEqual(len(c.factory_address_lines), 2)

    def test_only_one_settings_row(self):
        CompanyProfile.load()
        CompanyProfile(company_name='Other').save()
        self.assertEqual(CompanyProfile.objects.count(), 1)
        self.assertEqual(CompanyProfile.load().company_name, 'Other')

    def test_saving_changes_name_everywhere(self):
        self.client.force_login(self.admin)
        r = self.client.post(reverse('dashboard:company_settings'), {
            'company_name': 'Acme Knit Ltd', 'tagline': '', 'factory_address': 'Plot 9, EPZ\nSavar, Dhaka',
            'office_address': '', 'phone': '01700000000', 'email': '', 'erp_name': 'ACME ERP'})
        self.assertEqual(r.status_code, 302)
        c = CompanyProfile.load()
        self.assertEqual(c.document_address, 'Plot 9, EPZ\nSavar, Dhaka')  # falls back to factory address
        page = self.client.get(reverse('inventory:fabric_list'))
        self.assertContains(page, 'ACME ERP')
        self.assertContains(page, 'Acme Knit Ltd')  # table-print letterhead
        self.assertNotContains(page, 'NOORSYS')
        self.client.logout()
        login = self.client.get(reverse('login'))
        self.assertContains(login, 'Acme Knit Ltd')
        self.assertContains(login, 'Savar, Dhaka')

    def test_only_admins_can_edit(self):
        user = User.objects.create_user('clerk', password='x-test-pass-2')
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('dashboard:company_settings')).status_code, 403)
