from django.contrib import admin

from .models import ProformaInvoice, ProformaInvoiceItem


class ProformaInvoiceItemInline(admin.TabularInline):
    model = ProformaInvoiceItem
    extra = 0


@admin.register(ProformaInvoice)
class ProformaInvoiceAdmin(admin.ModelAdmin):
    list_display = ('pi_number', 'kind', 'reference_no', 'pi_date', 'buyer', 'supplier', 'status')
    list_filter = ('kind', 'status')
    search_fields = ('pi_number', 'reference_no')
    inlines = [ProformaInvoiceItemInline]
