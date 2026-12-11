from django import forms

from django.db.models import Q

from apps.accounts.models import Buyer, Project, Supplier

from .models import BOMItem, CostExtra, OrderLine, SupplierPO


class BootstrapMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.Select):
                widget.attrs.setdefault('class', 'form-select')
            elif not isinstance(widget, (forms.CheckboxInput, forms.RadioSelect)):
                widget.attrs.setdefault('class', 'form-control')


class DateInput(forms.DateInput):
    input_type = 'date'

    def __init__(self, attrs=None):
        super().__init__(attrs, format='%Y-%m-%d')


class MerchOrderForm(BootstrapMixin, forms.ModelForm):
    """The order header. Quantity and value come from the styles."""
    CURRENCIES = [('USD', 'USD'), ('BDT', 'BDT'), ('EUR', 'EUR'), ('GBP', 'GBP')]
    currency = forms.ChoiceField(choices=CURRENCIES, initial='USD')

    class Meta:
        model = Project
        fields = ['buyer', 'buyer_ref', 'style_no', 'factory', 'factory_location', 'delivery_date', 'currency',
                  'status', 'remarks']
        labels = {'buyer_ref': 'Buyer PO / Ref.', 'delivery_date': 'Ship date', 'remarks': 'Notes'}
        widgets = {
            'delivery_date': DateInput(),
            'remarks': forms.Textarea(attrs={'rows': 2}),
            'factory': forms.TextInput(attrs={'list': 'dl-factories', 'autocomplete': 'off'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        buyers = Buyer.objects.filter(is_active=True)
        if self.instance.pk and self.instance.buyer_id:
            buyers = buyers | Buyer.objects.filter(pk=self.instance.buyer_id)
        self.fields['buyer'].queryset = buyers.distinct()
        self.fields['buyer_ref'].required = True


class OrderLineForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = OrderLine
        fields = ['style', 'description', 'qty', 'unit_price']
        widgets = {'unit_price': forms.NumberInput(attrs={'step': '0.0001', 'min': '0'}),
                   'qty': forms.NumberInput(attrs={'min': '1'})}

    def clean_qty(self):
        qty = self.cleaned_data['qty']
        if not qty:
            raise forms.ValidationError('Quantity must be more than 0.')
        return qty


class BOMItemForm(BootstrapMixin, forms.ModelForm):
    """The one-line 'add material' row at the bottom of a style's BOM sheet.
    Type either consumption / pc or the total requirement."""
    total_req = forms.DecimalField(label='Total req.', required=False, min_value=0,
                                   widget=forms.NumberInput(attrs={'step': 'any', 'placeholder': 'or total'}))

    class Meta:
        model = BOMItem
        fields = ['category', 'name', 'placement', 'allocation', 'color_combo', 'spec', 'consumption', 'unit',
                  'supplier']
        widgets = {
            'name': forms.TextInput(attrs={'list': 'dl-materials', 'autocomplete': 'off', 'placeholder': 'New material'}),
            'placement': forms.TextInput(attrs={'list': 'dl-placements', 'autocomplete': 'off'}),
            'unit': forms.TextInput(attrs={'list': 'dl-units', 'autocomplete': 'off'}),
            'color_combo': forms.TextInput(attrs={'list': 'dl-colors', 'autocomplete': 'off',
                                                  'placeholder': 'Body color'}),
            'consumption': forms.NumberInput(attrs={'step': 'any', 'min': '0', 'placeholder': 'per pc'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['consumption'].required = False
        self.fields['supplier'].queryset = Supplier.objects.filter(is_active=True).order_by('supplier_name')
        self.fields['supplier'].empty_label = '- Supplier -'
        for field in self.fields.values():
            # Rendered as spreadsheet cells in the BOM sheet's last row, outside the <form>.
            field.widget.attrs.update({'form': 'addForm', 'class': ''})

    def clean_consumption(self):
        return self.cleaned_data.get('consumption') or 0


class CostExtraForm(forms.ModelForm):
    class Meta:
        model = CostExtra
        fields = ['name', 'cost_per_pc']


class SupplierPOForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = SupplierPO
        fields = ['supplier', 'material_type', 'status', 'po_date', 'delivery_date', 'pi_no', 'lc_no', 'factory',
                  'factory_location', 'destination', 'etd', 'eta', 'notes']
        widgets = {
            'po_date': DateInput(), 'delivery_date': DateInput(), 'etd': DateInput(), 'eta': DateInput(),
            'notes': forms.Textarea(attrs={'rows': 2}),
            'factory': forms.TextInput(attrs={'list': 'dl-factories', 'autocomplete': 'off'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        order = self.instance.order if self.instance.pk else None
        if order is not None:
            for name, value in (('factory', order.factory), ('factory_location', order.factory_location)):
                self.fields[name].widget.attrs['placeholder'] = f'From order: {value}' if value else 'From order'
        self.fields['material_type'].choices = [('', 'Mixed')] + list(self.fields['material_type'].choices)[1:]
        current = self.instance.supplier_id if self.instance.pk else None
        self.fields['supplier'].queryset = Supplier.objects.filter(
            Q(is_active=True) | Q(pk=current)).order_by('supplier_name')
        if self.instance.pk and self.instance.is_approved:
            self.fields['supplier'].disabled = True  # fixed once approved


SUPPLIER_TYPES = Supplier.SUPPLIER_TYPES


class QuickSupplierForm(BootstrapMixin, forms.ModelForm):
    """Lets a merchandiser add a supplier to the list without leaving the order;
    Accounts can fill in the rest later."""
    class Meta:
        model = Supplier
        fields = ['supplier_name', 'supplier_type', 'phone', 'email']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['phone'].required = False
        self.fields['email'].required = False

    def clean_supplier_name(self):
        name = ' '.join(self.cleaned_data['supplier_name'].split())
        existing = Supplier.objects.filter(supplier_name__iexact=name).first()
        if existing:
            raise forms.ValidationError(f'{existing.supplier_name} is already on the list ({existing.supplier_code}).')
        return name
