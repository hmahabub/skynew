"""
Commercial module: proforma invoices (PIs). Letters of Credit also belong to
Commercial on screen, but their model stays in apps.accounts because the
money side (receipts, loans, realisation) is Accounting's.
"""
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone

from apps.accounts.models import save_with_number

CURRENCY_CHOICES = [
    ('USD', 'USD'),
    ('BDT', 'BDT'),
]


class ProformaInvoice(models.Model):
    """
    A proforma invoice - either one we issue to a buyer before their LC
    arrives (kind='buyer'), or one a supplier sends us before we buy
    (kind='supplier'). Buyer PIs are covered by an LC once it's opened;
    supplier PIs are paid through Costs / Expense Vouchers that reference them.
    """
    KIND_CHOICES = [
        ('buyer', 'Buyer PI'),
        ('supplier', 'Supplier PI'),
    ]

    STATUS_CHOICES = [
        ('open', 'Open'),
        ('accepted', 'Accepted'),
        ('cancelled', 'Cancelled'),
    ]

    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    # Our number, generated on first save: YY + PI / SPI + id, e.g. 26PI00004.
    pi_number = models.CharField(max_length=50, unique=True, editable=False)
    reference_no = models.CharField(
        max_length=100, blank=True,
        help_text="Supplier PIs: the supplier's own PI number. Buyer PIs: the buyer's PO / reference.",
    )
    pi_date = models.DateField(default=timezone.localdate)
    buyer = models.ForeignKey('accounts.Buyer', on_delete=models.PROTECT, null=True, blank=True,
                              related_name='proforma_invoices')
    supplier = models.ForeignKey('accounts.Supplier', on_delete=models.PROTECT, null=True, blank=True,
                                 related_name='proforma_invoices')
    order = models.ForeignKey('accounts.Project', on_delete=models.SET_NULL, null=True, blank=True,
                              related_name='proforma_invoices')
    # Buyer PIs: the export LC that covers this PI, once opened.
    lc = models.ForeignKey('accounts.LetterOfCredit', on_delete=models.SET_NULL, null=True, blank=True,
                           related_name='proforma_invoices')
    currency = models.CharField(max_length=3, choices=CURRENCY_CHOICES, default='USD')
    valid_until = models.DateField(null=True, blank=True)
    delivery_date = models.DateField(null=True, blank=True)
    payment_terms = models.CharField(max_length=200, blank=True, help_text="e.g. Irrevocable LC at sight")
    remarks = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='open')
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='proforma_invoices')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        save_with_number(self, 'pi_number', 'PI' if self.kind == 'buyer' else 'SPI', *args, **kwargs)

    @property
    def party(self):
        return self.buyer if self.kind == 'buyer' else self.supplier

    @property
    def party_name(self):
        if self.kind == 'buyer':
            return self.buyer.buyer_name if self.buyer else '-'
        return self.supplier.supplier_name if self.supplier else '-'

    @property
    def total(self):
        return sum((item.amount for item in self.items.all()), Decimal('0'))

    @property
    def total_quantity(self):
        return sum((item.quantity for item in self.items.all()), Decimal('0'))

    @property
    def paid_bdt(self):
        """Supplier PIs: BDT paid so far through Costs that reference this PI."""
        return self.costs.aggregate(total=models.Sum('amount'))['total'] or Decimal('0')

    def __str__(self):
        ref = f" ({self.reference_no})" if self.reference_no else ""
        return f"{self.pi_number}{ref} - {self.party_name}"

    class Meta:
        ordering = ['-pi_date', '-created_at']
        verbose_name = 'proforma invoice'


class ProformaInvoiceItem(models.Model):
    pi = models.ForeignKey(ProformaInvoice, on_delete=models.CASCADE, related_name='items')
    description = models.CharField(max_length=255)
    quantity = models.DecimalField(max_digits=12, decimal_places=2)
    unit = models.CharField(max_length=20, default='pcs')
    unit_price = models.DecimalField(max_digits=12, decimal_places=4)

    @property
    def amount(self):
        return (self.quantity * self.unit_price).quantize(Decimal('0.01'))

    def __str__(self):
        return f"{self.pi.pi_number} - {self.description}"

    class Meta:
        ordering = ['pk']
