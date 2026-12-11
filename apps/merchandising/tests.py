from datetime import date
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import Buyer, Project, Supplier

from .models import BOMItem, BOMRow, OrderLine, SupplierPO


class MerchandisingFlowTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('boss', 'boss@example.com', 'x-test-pass-1')
        self.merch = User.objects.create_user('merch', password='x-test-pass-2')
        self.merch.groups.add(Group.objects.get_or_create(name='Merchandising')[0])
        self.other = User.objects.create_user('merch2', password='x-test-pass-3')
        self.other.groups.add(Group.objects.get(name='Merchandising'))
        self.buyer = Buyer.objects.create(buyer_code='B1', buyer_name='Acme Retail', country='UK',
                                          email='', phone='', address='')
        self.client.force_login(self.merch)

    # ---- helpers
    def supplier(self, name, kind='trim'):
        return Supplier.objects.get_or_create(supplier_name=name, defaults=dict(
            supplier_type=kind, email='', phone='', address=''))[0].pk

    def url(self, name, *args):
        return reverse(f'merchandising:{name}', args=args)

    def make_order(self):
        r = self.client.post(self.url('order_create'), {
            'buyer': self.buyer.pk, 'buyer_ref': 'PO-778', 'style_no': 'ST-1', 'factory': 'Unit 1',
            'factory_location': 'Sitakund', 'delivery_date': '2027-03-01', 'currency': 'USD', 'status': 'order',
            'remarks': ''})
        self.assertEqual(r.status_code, 302, r.content[:400])
        return Project.objects.get(buyer_ref='PO-778')

    def build_to_bom(self):
        order = self.make_order()
        self.client.post(self.url('line_add', order.pk), {'style': 'TS-01', 'description': 'Tee', 'qty': 300,
                                                          'unit_price': '4.50'})
        line = order.style_lines.get()
        self.client.post(self.url('advance', order.pk, 3))
        self.client.post(self.url('assortment_save', order.pk, line.pk), {
            'size_type': 'letter',
            'color-0': 'Black', 'q-0-0': 50, 'q-0-1': 100,
            'color-1': 'White', 'q-1-0': 50, 'q-1-1': 100,
        })
        self.client.post(self.url('advance', order.pk, 4))
        order.refresh_from_db()
        return order, OrderLine.objects.get(pk=line.pk)

    # ---- tests --------------------------------------------------------------
    def test_order_uses_accounts_order_and_follows_styles(self):
        order = self.make_order()
        self.assertTrue(order.project_number.endswith(f'ORD{order.pk:05d}'))
        self.assertEqual(order.created_by, self.merch)
        self.client.post(self.url('line_add', order.pk), {'style': 'A', 'qty': 100, 'unit_price': '5'})
        self.client.post(self.url('line_add', order.pk), {'style': 'B', 'qty': 50, 'unit_price': '2'})
        order.refresh_from_db()
        self.assertEqual(order.order_quantity, 150)
        self.assertEqual(order.total_value, Decimal('600.00'))

    def test_assortment_must_match_before_bom(self):
        order = self.make_order()
        self.client.post(self.url('line_add', order.pk), {'style': 'A', 'qty': 100, 'unit_price': '5'})
        line = order.style_lines.get()
        self.client.post(self.url('advance', order.pk, 3))
        self.client.post(self.url('assortment_save', order.pk, line.pk),
                         {'size_type': 'number', 'color-0': 'Navy', 'q-0-0': 40})
        self.client.post(self.url('advance', order.pk, 4))
        order.refresh_from_db()
        self.assertEqual(order.merch_stage, 3)  # 40 of 100 - still locked

    def test_bom_rows_follow_allocation_and_requirement(self):
        order, line = self.build_to_bom()
        self.client.post(self.url('bom_item_add', order.pk, line.pk), {
            'category': 'fabric', 'name': 'Single jersey', 'allocation': 'color', 'unit': 'Kg',
            'consumption': '0.25', 'supplier': self.supplier('Fab Mills', 'fabric')})
        item = BOMItem.objects.get(name='Single jersey')
        rows = list(item.rows.all())
        self.assertEqual([r.body_color for r in rows], ['Black', 'White'])
        self.assertEqual(rows[0].requirement, Decimal('37.5'))  # 150 pcs x 0.25

        # Typing a total requirement works out the consumption.
        r0 = rows[0]
        self.client.post(self.url('bom_save', order.pk, line.pk), {
            f'i-{item.pk}-name': 'Single jersey', f'i-{item.pk}-allocation': 'color', f'i-{item.pk}-unit': 'Kg',
            f'i-{item.pk}-category': 'fabric', f'i-{item.pk}-supplier': self.supplier('Fab Mills', 'fabric'),
            f'r-{r0.pk}-cons': '0', f'r-{r0.pk}-req': '75', f'r-{r0.pk}-src': 'req', f'r-{r0.pk}-qty': ''})
        r0.refresh_from_db()
        self.assertEqual(r0.consumption, Decimal('0.5'))

    def test_full_flow_raise_price_approve(self):
        order, line = self.build_to_bom()
        self.client.post(self.url('bom_item_add', order.pk, line.pk), {
            'category': 'trims', 'name': 'Main label', 'allocation': 'all', 'unit': 'Pcs',
            'consumption': '1', 'supplier': self.supplier('New Label Co')})
        self.client.post(self.url('advance', order.pk, 5))
        order.refresh_from_db()
        self.assertEqual(order.merch_stage, 5)

        # Merchandiser can't cost.
        rows = BOMRow.objects.filter(item__line=line)
        r = self.client.post(self.url('costing_save', order.pk, line.pk), {f'r-{rows[0].pk}-price': '0.05'})
        self.assertEqual(r.status_code, 403)

        # One PO per supplier and type, linked to the supplier list.
        self.client.post(self.url('po_assign', order.pk), {'action': 'generate'})
        po = SupplierPO.objects.get()
        self.assertTrue(po.po_number.endswith(f'SPO{po.pk:05d}'))
        self.assertEqual(po.supplier.supplier_name, 'New Label Co')
        self.assertTrue(po.supplier.supplier_code.startswith('S-'))
        self.assertEqual(po.lines.get().qty, Decimal('300'))
        self.assertEqual(po.approval, 'pending')

        # Merchandiser sees the PO without prices.
        page = self.client.get(self.url('order_detail', order.pk) + '?tab=po')
        self.assertNotContains(page, 'Amount')
        self.assertEqual(self.client.get(self.url('order_detail', order.pk) + '?tab=costing').context['tab'], 'po')

        # Admin: approval needs prices.
        self.client.force_login(self.admin)
        self.client.post(self.url('po_approve', order.pk, po.pk))
        po.refresh_from_db()
        self.assertEqual(po.approval, 'pending')
        po_line = po.lines.get()
        self.client.post(self.url('po_lines_save', order.pk, po.pk), {f'l-{po_line.pk}-qty': '300',
                                                                       f'l-{po_line.pk}-price': '0.04'})
        self.client.post(self.url('po_approve', order.pk, po.pk))
        po.refresh_from_db()
        self.assertEqual((po.approval, po.status), ('approved', 'issued'))
        self.assertEqual(po.total_amount, Decimal('12.00'))

        # Approved PO is locked.
        self.client.force_login(self.merch)
        r = self.client.post(self.url('po_delete', order.pk, po.pk))
        self.assertEqual(r.status_code, 403)

    def test_costing_prices_flow_onto_new_pos(self):
        order, line = self.build_to_bom()
        self.client.post(self.url('bom_item_add', order.pk, line.pk), {
            'category': 'trims', 'name': 'Hangtag', 'allocation': 'all', 'unit': 'Pcs', 'consumption': '1',
            'supplier': self.supplier('Tag House')})
        self.client.post(self.url('advance', order.pk, 5))
        self.client.force_login(self.admin)
        row = BOMRow.objects.get(item__name='Hangtag')
        self.client.post(self.url('costing_save', order.pk, line.pk), {f'r-{row.pk}-price': '0.02'})
        page = self.client.get(self.url('order_detail', order.pk) + f'?tab=costing&line={line.pk}')
        self.assertEqual(page.context['costing']['material_total'], Decimal('6.00'))
        self.client.post(self.url('po_assign', order.pk), {'action': 'generate'})
        self.assertEqual(SupplierPO.objects.get().lines.get().price, Decimal('0.02'))

    def test_only_owner_or_admin_can_change(self):
        order = self.make_order()
        self.client.force_login(self.other)
        r = self.client.post(self.url('line_add', order.pk), {'style': 'X', 'qty': 1, 'unit_price': '1'})
        self.assertEqual(r.status_code, 403)
        page = self.client.get(self.url('order_detail', order.pk))
        self.assertContains(page, 'View only')
        # An order entered in Accounts (no creator) is open to any merchandiser.
        order.created_by = None
        order.save()
        r = self.client.post(self.url('line_add', order.pk), {'style': 'X', 'qty': 1, 'unit_price': '1'})
        self.assertEqual(r.status_code, 302)

    def test_move_and_merge_po_lines(self):
        order, line = self.build_to_bom()
        for name in ('Main label', 'Care label'):
            self.client.post(self.url('bom_item_add', order.pk, line.pk), {
                'category': 'labels', 'name': name, 'allocation': 'all', 'unit': 'Pcs', 'consumption': '1',
                'supplier': self.supplier('Label Co')})
        self.client.post(self.url('advance', order.pk, 5))
        self.client.post(self.url('po_assign', order.pk), {'action': 'generate'})
        po = SupplierPO.objects.get()
        first = po.lines.first()
        self.client.post(self.url('po_move', order.pk, po.pk), {'line': [first.pk], 'target': 'new'})
        self.assertEqual(SupplierPO.objects.count(), 2)
        self.client.post(self.url('po_merge', order.pk), {'po': list(SupplierPO.objects.values_list('pk', flat=True))})
        self.assertEqual(SupplierPO.objects.count(), 1)
        self.assertEqual(SupplierPO.objects.get().lines.count(), 2)

    def test_pages_render_and_access(self):
        order, line = self.build_to_bom()
        for tab in ('order', 'styles', 'assortment', 'bom'):
            self.assertEqual(self.client.get(self.url('order_detail', order.pk) + f'?tab={tab}').status_code, 200)
        for name, args in [('order_list', ()), ('po_list', ()), ('order_create', ()),
                           ('bom_print', (order.pk, line.pk))]:
            self.assertEqual(self.client.get(self.url(name, *args)).status_code, 200, name)
        self.assertEqual(self.client.get(self.url('approvals')).status_code, 403)
        outsider = User.objects.create_user('clerk', password='x-test-pass-4')
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(self.url('order_list')).status_code, 302)  # sent to login

    def test_accounts_order_form_locks_qty_once_styles_exist(self):
        from apps.accounts.forms import OrderForm
        order = self.make_order()
        self.assertFalse(OrderForm(instance=order).fields['order_quantity'].disabled)
        OrderLine.objects.create(order=order, style='A', qty=10, unit_price=Decimal('1'))
        self.assertTrue(OrderForm(instance=order).fields['order_quantity'].disabled)

    def test_supplier_chosen_on_po_step_and_quick_add(self):
        order, line = self.build_to_bom()
        self.client.post(self.url('bom_item_add', order.pk, line.pk), {
            'category': 'trims', 'name': 'Button', 'allocation': 'all', 'unit': 'Pcs', 'consumption': '4'})
        item = BOMItem.objects.get(name='Button')
        self.assertIsNone(item.supplier)
        self.client.post(self.url('advance', order.pk, 5))

        # A merchandiser adds a new supplier; it gets an S- code. Duplicates are refused.
        self.client.post(self.url('supplier_quick_add'), {'ns-supplier_name': 'Button  World', 'ns-supplier_type': 'trim',
                                                          'next': '/merchandising/'})
        new = Supplier.objects.get(supplier_name='Button World')
        self.assertEqual(new.supplier_code, f'S-{new.pk:05d}')
        self.client.post(self.url('supplier_quick_add'), {'ns-supplier_name': 'button world', 'ns-supplier_type': 'trim'})
        self.assertEqual(Supplier.objects.filter(supplier_name__iexact='button world').count(), 1)

        # Nothing raised without a supplier; choosing one on the PO step raises it.
        self.client.post(self.url('po_assign', order.pk), {'action': 'generate', f's-{item.pk}': ''})
        self.assertFalse(SupplierPO.objects.exists())
        self.client.post(self.url('po_assign', order.pk), {'action': 'generate', f's-{item.pk}': new.pk})
        po = SupplierPO.objects.get()
        self.assertEqual(po.supplier, new)
        self.assertEqual(po.lines.get().qty, Decimal('1200'))

        # The PO's supplier can be changed until it is approved.
        other = Supplier.objects.get(pk=self.supplier('Other Trims'))
        self.client.post(self.url('po_update', order.pk, po.pk), {
            f'po{po.pk}-supplier': other.pk, f'po{po.pk}-material_type': 'trims', f'po{po.pk}-status': 'draft',
            f'po{po.pk}-po_date': '2026-12-11'})
        po.refresh_from_db()
        self.assertEqual(po.supplier, other)
        page = self.client.get(self.url('po_list') + f'?supplier={other.pk}')
        self.assertContains(page, po.po_number)
