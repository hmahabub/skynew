from datetime import date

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


class HomeDashboardTests(TestCase):
    def user_in(self, *groups):
        from django.contrib.auth.models import Group
        user = User.objects.create_user('u-' + '-'.join(groups or ('none',)), password='x-test-pass-2')
        for name in groups:
            user.groups.add(Group.objects.get_or_create(name=name)[0])
        return user

    def test_home_is_the_main_dashboard_with_every_module_for_admins(self):
        self.client.force_login(User.objects.create_superuser('boss', 'boss@example.com', 'x-test-pass-1'))
        page = self.client.get('/')
        self.assertEqual(page.status_code, 200)
        self.assertTemplateUsed(page, 'dashboard/index.html')
        for heading in ('Merchandising', 'Commercial', 'Warehouse', 'Accounting', 'Human Resources'):
            self.assertContains(page, f'</i> {heading}</h6>')
        self.assertContains(page, 'All caught up')

    def test_each_person_sees_only_their_modules(self):
        cases = {
            ('Merchandising',): ['Merchandising'],
            ('HR',): ['Human Resources'],
            ('Inventory',): ['Warehouse'],
            (): ['Warehouse'],  # no module group: the warehouse overview
        }
        everything = ['Merchandising', 'Commercial', 'Warehouse', 'Accounting', 'Human Resources']
        for groups, shown in cases.items():
            self.client.force_login(self.user_in(*groups))
            page = self.client.get('/')
            for heading in everything:
                (self.assertContains if heading in shown else self.assertNotContains)(
                    page, f'</i> {heading}</h6>', msg_prefix=f'{groups}: ')

    def test_attention_lists_waiting_supplier_pos(self):
        from apps.accounts.models import Buyer, Project, Supplier
        from apps.merchandising.models import SupplierPO
        buyer = Buyer.objects.create(buyer_name='B', country='UK', email='', phone='', address='')
        order = Project.objects.create(buyer=buyer, buyer_ref='X', order_quantity=0, total_value=0,
                                       delivery_date=date.today())
        supplier = Supplier.objects.create(supplier_name='S', supplier_type='trim', email='', phone='', address='')
        SupplierPO.objects.create(order=order, supplier=supplier)
        self.client.force_login(User.objects.create_superuser('boss', 'boss@example.com', 'x-test-pass-1'))
        page = self.client.get('/')
        self.assertContains(page, 'Supplier POs to approve')
        self.assertContains(page, reverse('merchandising:approvals'))
