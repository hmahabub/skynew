from django import forms
from django.forms import inlineformset_factory

from apps.accounts.forms import LetterOfCreditForm
from apps.accounts.models import Buyer, Project, Supplier

from .models import ProformaInvoice, ProformaInvoiceItem

_PI_WIDGETS = {
    'reference_no': forms.TextInput(attrs={'class': 'form-control'}),
    'pi_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
    'buyer': forms.Select(attrs={'class': 'form-select'}),
    'supplier': forms.Select(attrs={'class': 'form-select'}),
    'order': forms.Select(attrs={'class': 'form-select'}),
    'currency': forms.Select(attrs={'class': 'form-select'}),
    'valid_until': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
    'delivery_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
    'payment_terms': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Irrevocable LC at sight'}),
    'remarks': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
}


class _PIFormBase(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['order'].queryset = Project.objects.filter(is_active=True).exclude(
            status='cancelled').select_related('buyer')
        self.fields['order'].required = False


class BuyerPIForm(_PIFormBase):
    """A PI we issue to a buyer."""
    class Meta:
        model = ProformaInvoice
        fields = ['buyer', 'order', 'reference_no', 'pi_date', 'currency', 'valid_until',
                  'delivery_date', 'payment_terms', 'remarks']
        labels = {'order': 'Order (optional)', 'reference_no': "Buyer's PO / Ref.", 'pi_date': 'PI Date'}
        help_texts = {'reference_no': "The buyer's own PO or reference number, if any."}
        widgets = _PI_WIDGETS

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['buyer'].required = True
        self.fields['buyer'].queryset = Buyer.objects.filter(is_active=True)

    def clean(self):
        cleaned_data = super().clean()
        buyer, order = cleaned_data.get('buyer'), cleaned_data.get('order')
        if buyer and order and order.buyer_id != buyer.pk:
            self.add_error('order', f"Order {order.project_number} belongs to {order.buyer.buyer_name}.")
        return cleaned_data


class SupplierPIForm(_PIFormBase):
    """A PI a supplier sent us."""
    class Meta:
        model = ProformaInvoice
        fields = ['supplier', 'reference_no', 'order', 'pi_date', 'currency', 'valid_until',
                  'delivery_date', 'payment_terms', 'remarks']
        labels = {'order': 'For Order (optional)', 'reference_no': "Supplier's PI No.", 'pi_date': 'PI Date'}
        help_texts = {'reference_no': "The number printed on the supplier's PI."}
        widgets = _PI_WIDGETS

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['supplier'].required = True
        self.fields['supplier'].queryset = Supplier.objects.filter(is_active=True)


PIItemFormSet = inlineformset_factory(
    ProformaInvoice, ProformaInvoiceItem,
    fields=['description', 'quantity', 'unit', 'unit_price'],
    widgets={
        'description': forms.TextInput(attrs={'class': 'form-control form-control-sm'}),
        'quantity': forms.NumberInput(attrs={'class': 'form-control form-control-sm js-qty', 'step': '0.01', 'min': '0.01'}),
        'unit': forms.TextInput(attrs={'class': 'form-control form-control-sm'}),
        'unit_price': forms.NumberInput(attrs={'class': 'form-control form-control-sm js-price', 'step': '0.0001', 'min': '0'}),
    },
    extra=3, min_num=1, validate_min=True, can_delete=True,
)


class CommercialLCForm(LetterOfCreditForm):
    """The LC form, plus which buyer PIs this LC covers."""
    proforma_invoices = forms.ModelMultipleChoiceField(
        queryset=ProformaInvoice.objects.none(), required=False,
        widget=forms.SelectMultiple(attrs={'class': 'form-select', 'size': 5}),
        label='PIs covered by this LC',
        help_text="Open buyer PIs (hold Ctrl to pick more than one). They must be for the order's buyer.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        available = ProformaInvoice.objects.filter(kind='buyer').exclude(status='cancelled').filter(lc__isnull=True)
        if self.instance.pk:
            available = available | ProformaInvoice.objects.filter(lc=self.instance)
            self.fields['proforma_invoices'].initial = list(self.instance.proforma_invoices.values_list('pk', flat=True))
        self.fields['proforma_invoices'].queryset = available.select_related('buyer').distinct()

    def clean(self):
        cleaned_data = super().clean()
        order = cleaned_data.get('project')
        for pi in cleaned_data.get('proforma_invoices') or []:
            if order and pi.buyer_id != order.buyer_id:
                self.add_error('proforma_invoices', f"{pi.pi_number} is for {pi.party_name}, not this order's buyer.")
        return cleaned_data

    def save_pis(self, lc):
        """Link the chosen PIs to the LC (accepting them) and release any that were taken off."""
        chosen = set(self.cleaned_data.get('proforma_invoices') or [])
        for pi in lc.proforma_invoices.all():
            if pi not in chosen:
                pi.lc = None
                pi.status = 'open'
                pi.save(update_fields=['lc', 'status', 'updated_at'])
        for pi in chosen:
            pi.lc = lc
            pi.status = 'accepted'
            pi.save(update_fields=['lc', 'status', 'updated_at'])
