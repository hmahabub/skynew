from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts import services
from apps.accounts.models import Buyer, CashBookEntry, Cost, CostVoucher, LCLoan, LetterOfCredit, Project, Supplier

from .models import ProformaInvoice, ProformaInvoiceItem


@override_settings(MERCHANDISING_ENABLED=False)
class CommercialTestCase(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'admin@example.com', 'pw')
        self.client.force_login(self.admin)
        self.buyer = Buyer.objects.create(buyer_code='B1', buyer_name='Northstar', country='UK',
                                          email='b@example.com', phone='1', address='1 High St')
        self.other_buyer = Buyer.objects.create(buyer_code='B2', buyer_name='Other Buyer', country='DE',
                                                email='o@example.com', phone='1', address='x')
        self.supplier = Supplier.objects.create(supplier_code='S1', supplier_name='Padma Textile',
                                                supplier_type=Supplier.SUPPLIER_TYPES[0][0], email='s@example.com', phone='1')
        self.order = Project.objects.create(buyer=self.buyer, buyer_ref='NS-77', order_quantity=1000,
                                            total_value=Decimal('5000'), delivery_date=date.today() + timedelta(days=30))

    def user_in(self, group, username='staff'):
        user = User.objects.create_user(username, password='pw')
        user.groups.add(Group.objects.get_or_create(name=group)[0])
        return user

    def pi_post(self, kind, items, **header):
        data = {
            'items-TOTAL_FORMS': str(len(items)), 'items-INITIAL_FORMS': '0',
            'items-MIN_NUM_FORMS': '1', 'items-MAX_NUM_FORMS': '1000',
            'pi_date': date.today().isoformat(), 'currency': 'USD',
        }
        for i, (desc, qty, price) in enumerate(items):
            data.update({f'items-{i}-description': desc, f'items-{i}-quantity': qty,
                         f'items-{i}-unit': 'pcs', f'items-{i}-unit_price': price})
        data.update(header)
        return self.client.post(reverse('commercial:add_pi', args=[kind]), data)

    def make_buyer_pi(self, buyer=None, order=None):
        pi = ProformaInvoice.objects.create(kind='buyer', buyer=buyer or self.buyer, order=order, created_by=self.admin)
        ProformaInvoiceItem.objects.create(pi=pi, description='T-shirt', quantity=Decimal('1000'), unit_price=Decimal('5'))
        return pi

    def make_supplier_pi(self, order=None):
        pi = ProformaInvoice.objects.create(kind='supplier', supplier=self.supplier, order=order, currency='BDT',
                                            reference_no='PT-PI-9', created_by=self.admin)
        ProformaInvoiceItem.objects.create(pi=pi, description='Fabric', quantity=Decimal('100'), unit_price=Decimal('500'))
        return pi

    def lc_post(self, pis=(), lc=None, **extra):
        data = {'lc_number': 'LC-1', 'project': self.order.pk, 'lc_date': date.today().isoformat(),
                'bank_name': 'Prime Bank', 'lc_amount': '5000', 'currency': 'USD',
                'expiry_date': (date.today() + timedelta(days=60)).isoformat(), 'status': 'active',
                'proforma_invoices': [pi.pk for pi in pis]}
        data.update(extra)
        url = reverse('commercial:edit_lc', args=[lc.pk]) if lc else reverse('commercial:add_lc')
        return self.client.post(url, data)


class ProformaInvoiceTests(CommercialTestCase):
    def test_buyer_pi_with_items_and_auto_number(self):
        response = self.pi_post('buyer', [('Polo shirt', '1000', '6.5'), ('Tee', '500', '3')],
                                buyer=self.buyer.pk, order=self.order.pk, reference_no='NS-PO-1')
        pi = ProformaInvoice.objects.get()
        self.assertRedirects(response, reverse('commercial:pi_detail', args=[pi.pk]))
        self.assertEqual(pi.pi_number, f"{pi.created_at:%y}PI{pi.pk:05d}")
        self.assertEqual(pi.total, Decimal('8000.00'))
        self.assertEqual(pi.status, 'open')

    def test_supplier_pi_numbered_separately(self):
        self.pi_post('supplier', [('Fabric', '100', '500')], supplier=self.supplier.pk, reference_no='PT-1', currency='BDT')
        pi = ProformaInvoice.objects.get()
        self.assertTrue(pi.pi_number.endswith(f"SPI{pi.pk:05d}"))
        self.assertEqual(pi.party_name, 'Padma Textile')

    def test_order_must_belong_to_buyer(self):
        self.pi_post('buyer', [('Tee', '10', '1')], buyer=self.other_buyer.pk, order=self.order.pk)
        self.assertFalse(ProformaInvoice.objects.exists())

    def test_needs_at_least_one_item(self):
        self.pi_post('buyer', [('', '', '')], buyer=self.buyer.pk)
        self.assertFalse(ProformaInvoice.objects.exists())

    def test_edit_replaces_items(self):
        pi = self.make_buyer_pi()
        item = pi.items.get()
        self.client.post(reverse('commercial:edit_pi', args=[pi.pk]), {
            'buyer': self.buyer.pk, 'pi_date': date.today().isoformat(), 'currency': 'USD',
            'items-TOTAL_FORMS': '2', 'items-INITIAL_FORMS': '1', 'items-MIN_NUM_FORMS': '1', 'items-MAX_NUM_FORMS': '1000',
            'items-0-id': item.pk, 'items-0-description': 'T-shirt', 'items-0-quantity': '1000',
            'items-0-unit': 'pcs', 'items-0-unit_price': '5', 'items-0-DELETE': 'on',
            'items-1-description': 'Hoodie', 'items-1-quantity': '200', 'items-1-unit': 'pcs', 'items-1-unit_price': '12',
        })
        pi.refresh_from_db()
        self.assertEqual([i.description for i in pi.items.all()], ['Hoodie'])
        self.assertEqual(pi.total, Decimal('2400.00'))

    def test_status_changes(self):
        pi = self.make_buyer_pi()
        url = reverse('commercial:set_pi_status', args=[pi.pk])
        self.client.post(url, {'status': 'cancelled'})
        pi.refresh_from_db()
        self.assertEqual(pi.status, 'cancelled')
        self.client.post(url, {'status': 'open'})
        pi.refresh_from_db()
        self.assertEqual(pi.status, 'open')

    def test_print_buyer_pi(self):
        pi = self.make_buyer_pi(order=self.order)
        response = self.client.get(reverse('commercial:print_pi', args=[pi.pk]))
        self.assertContains(response, 'PROFORMA INVOICE')
        self.assertContains(response, pi.pi_number)
        self.assertContains(response, '5,000.00')
        self.assertContains(response, 'US Dollars Five Thousand Only')
        self.assertContains(response, '1 High St')
        # Supplier PIs aren't printed - they're the supplier's document.
        spi = self.make_supplier_pi()
        self.assertEqual(self.client.get(reverse('commercial:print_pi', args=[spi.pk])).status_code, 404)

    def test_list_tabs(self):
        self.make_buyer_pi()
        self.make_supplier_pi()
        url = reverse('commercial:pi_list')
        self.assertEqual(len(self.client.get(url).context['pis']), 2)
        self.assertEqual(len(self.client.get(url, {'kind': 'buyer'}).context['pis']), 1)
        self.assertEqual(len(self.client.get(url, {'kind': 'supplier'}).context['pis']), 1)

    def test_order_page_lists_its_pis(self):
        pi = self.make_buyer_pi(order=self.order)
        self.assertContains(self.client.get(reverse('accounts:project_detail', args=[self.order.pk])), pi.pi_number)


class LCTests(CommercialTestCase):
    def test_lc_covers_pis_and_accepts_them(self):
        pi = self.make_buyer_pi(order=self.order)
        response = self.lc_post(pis=[pi])
        lc = LetterOfCredit.objects.get()
        self.assertRedirects(response, reverse('commercial:lc_detail', args=[lc.pk]))
        pi.refresh_from_db()
        self.assertEqual((pi.lc, pi.status), (lc, 'accepted'))
        self.assertContains(self.client.get(reverse('commercial:lc_detail', args=[lc.pk])), pi.pi_number)

    def test_editing_lc_releases_removed_pis(self):
        pi = self.make_buyer_pi()
        self.lc_post(pis=[pi])
        lc = LetterOfCredit.objects.get()
        self.lc_post(pis=[], lc=lc)
        pi.refresh_from_db()
        self.assertEqual((pi.lc, pi.status), (None, 'open'))

    def test_pi_of_another_buyer_is_refused(self):
        pi = self.make_buyer_pi(buyer=self.other_buyer)
        self.lc_post(pis=[pi])
        self.assertFalse(LetterOfCredit.objects.exists())

    def test_covered_pi_cant_be_cancelled_directly(self):
        pi = self.make_buyer_pi()
        self.lc_post(pis=[pi])
        self.client.post(reverse('commercial:set_pi_status', args=[pi.pk]), {'status': 'cancelled'})
        pi.refresh_from_db()
        self.assertEqual(pi.status, 'accepted')

    def test_completed_lc_cant_be_edited(self):
        self.lc_post()
        lc = LetterOfCredit.objects.get()
        services.complete_lc(lc, Decimal('5000'), Decimal('120'), user=self.admin)
        response = self.client.get(reverse('commercial:edit_lc', args=[lc.pk]))
        self.assertRedirects(response, reverse('commercial:lc_detail', args=[lc.pk]))

    def test_money_actions_still_reach_accounts(self):
        self.lc_post()
        lc = LetterOfCredit.objects.get()
        self.client.post(reverse('accounts:add_lc_loan', args=[lc.pk]), {
            'loan_date': date.today().isoformat(), 'loan_amount': '100000', 'interest': '0', 'other_charges': '0',
        })
        self.assertEqual(CashBookEntry.objects.get(source='loan').amount, Decimal('100000'))
        response = self.client.get(reverse('accounts:lc_loans'))
        self.assertEqual(response.context['total_outstanding'], Decimal('100000'))
        self.assertContains(response, 'LC-1')


class AccessTests(CommercialTestCase):
    def test_commercial_user_sees_documents_not_money(self):
        self.lc_post()
        lc = LetterOfCredit.objects.get()
        services.take_loan(LCLoan(lc=lc, loan_date=date.today(), loan_amount=Decimal('1000')), user=self.admin)
        self.client.force_login(self.user_in('Commercial'))

        response = self.client.get(reverse('commercial:lc_detail', args=[lc.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Take Loan')
        self.assertNotContains(response, 'Complete LC')
        self.assertNotContains(response, 'Owed on Loans')
        self.assertEqual(self.client.get(reverse('commercial:pi_list')).status_code, 200)
        self.assertEqual(self.client.get(reverse('commercial:add_pi', args=['buyer'])).status_code, 200)
        # Accounting's money screens stay admin-only.
        for url in [reverse('accounts:payments_list'), reverse('accounts:lc_loans'), reverse('accounts:add_lc_loan', args=[lc.pk])]:
            self.assertEqual(self.client.get(url).status_code, 302, url)
        # Sidebar: Commercial yes, Accounting no; the home dashboard shows their Commercial card.
        page = self.client.get(reverse('commercial:pi_list'))
        self.assertContains(page, 'id="commercialMenu"')
        self.assertNotContains(page, 'id="accountsMenu"')
        home = self.client.get('/')
        self.assertContains(home, 'Open buyer PIs')
        self.assertNotContains(home, 'Cash &amp; bank balance')

    def test_warehouse_user_has_no_commercial(self):
        self.client.force_login(self.user_in('Inventory'))
        self.assertEqual(self.client.get(reverse('commercial:pi_list')).status_code, 302)
        self.assertNotContains(self.client.get(reverse('inventory:fabric_list')), 'id="commercialMenu"')

    def test_create_commercial_user_command(self):
        from io import StringIO
        from unittest import mock
        from django.core.management import call_command
        with mock.patch('getpass.getpass', return_value='Comm-Strong-Pass-2026'):
            call_command('create_commercial_user', 'comm1', stdout=StringIO())
        user = User.objects.get(username='comm1')
        self.assertFalse(user.is_superuser or user.is_staff)
        self.assertEqual(list(user.groups.values_list('name', flat=True)), ['Commercial'])


class SupplierPIPaymentTests(CommercialTestCase):
    def test_cost_against_supplier_pi(self):
        pi = self.make_supplier_pi(order=self.order)
        response = self.client.get(reverse('accounts:add_cost'), {'pi': pi.pk})
        initial = response.context['form'].initial
        self.assertEqual((initial['supplier'], initial['supplier_pi'], initial['project']),
                         (self.supplier.pk, pi.pk, self.order.pk))
        # Supplier is filled in from the PI when left blank.
        self.client.post(reverse('accounts:add_cost'), {
            'project': self.order.pk, 'supplier_pi': pi.pk, 'cost_type': 'fabric',
            'cost_date': date.today().isoformat(), 'amount': '25000', 'paid_by': 'bank',
        })
        cost = Cost.objects.get()
        self.assertEqual((cost.supplier, cost.supplier_pi), (self.supplier, pi))
        self.assertEqual(pi.paid_bdt, Decimal('25000'))
        self.assertIn(pi.pi_number, CashBookEntry.objects.get(source='cost').description)
        self.assertContains(self.client.get(reverse('commercial:pi_detail', args=[pi.pk])), '25,000.00')

    def test_pi_from_another_supplier_is_refused(self):
        other = Supplier.objects.create(supplier_code='S2', supplier_name='Other Mill',
                                        supplier_type=Supplier.SUPPLIER_TYPES[0][0], email='x@example.com', phone='1')
        pi = self.make_supplier_pi()
        self.client.post(reverse('accounts:add_overall_cost'), {
            'cost_type': 'maintenance', 'supplier': other.pk, 'supplier_pi': pi.pk,
            'cost_date': date.today().isoformat(), 'amount': '100', 'paid_by': 'cash',
        })
        self.assertFalse(Cost.objects.exists())

    def test_voucher_against_pi_carries_to_cost(self):
        pi = self.make_supplier_pi(order=self.order)
        self.client.post(reverse('accounts:add_voucher'), {
            'project': self.order.pk, 'cost_type': 'fabric', 'supplier_pi': pi.pk,
            'voucher_date': date.today().isoformat(), 'description': 'Balance for fabric', 'amount': '5000', 'paid_by': 'cash',
        })
        voucher = CostVoucher.objects.get()
        self.assertEqual((voucher.supplier, voucher.supplier_pi), (self.supplier, pi))
        self.client.post(reverse('accounts:approve_voucher', args=[voucher.pk]))
        voucher.refresh_from_db()
        self.assertEqual(voucher.cost.supplier_pi, pi)
        self.assertEqual(pi.paid_bdt, Decimal('5000'))
