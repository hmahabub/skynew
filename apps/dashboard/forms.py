from django import forms

from .models import CompanyProfile


class CompanyProfileForm(forms.ModelForm):
    class Meta:
        model = CompanyProfile
        fields = ['company_name', 'tagline', 'factory_address', 'office_address', 'phone', 'email', 'erp_name']
        widgets = {
            'company_name': forms.TextInput(attrs={'class': 'form-control'}),
            'tagline': forms.TextInput(attrs={'class': 'form-control'}),
            'factory_address': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'office_address': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'phone': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'erp_name': forms.TextInput(attrs={'class': 'form-control'}),
        }
