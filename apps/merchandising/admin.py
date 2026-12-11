from django.contrib import admin

from .models import AssortmentRow, BOMItem, BOMRow, CostExtra, OrderLine, SupplierPO, SupplierPOLine


class AssortmentInline(admin.TabularInline):
    model = AssortmentRow
    extra = 0


@admin.register(OrderLine)
class OrderLineAdmin(admin.ModelAdmin):
    list_display = ['style', 'description', 'order', 'qty', 'unit_price', 'size_type']
    search_fields = ['style', 'description', 'order__project_number']
    inlines = [AssortmentInline]


class BOMRowInline(admin.TabularInline):
    model = BOMRow
    extra = 0


@admin.register(BOMItem)
class BOMItemAdmin(admin.ModelAdmin):
    list_display = ['name', 'category', 'line', 'allocation', 'supplier']
    list_filter = ['category']
    inlines = [BOMRowInline]


class POLineInline(admin.TabularInline):
    model = SupplierPOLine
    extra = 0
    exclude = ['bom_rows']


@admin.register(SupplierPO)
class SupplierPOAdmin(admin.ModelAdmin):
    list_display = ['po_number', 'supplier', 'order', 'material_type', 'status', 'approval', 'po_date']
    list_filter = ['status', 'approval', 'material_type']
    search_fields = ['po_number', 'supplier__supplier_name', 'order__project_number']
    inlines = [POLineInline]


admin.site.register(CostExtra)
