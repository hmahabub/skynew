"""BOM supplier: free text -> a link to the supplier list. Typed names are
matched to a supplier (any case) or added to the list with the next S- code."""
import uuid

from django.db import migrations, models
import django.db.models.deletion

FABRIC_TYPES = {'fabric', 'lining', 'interlining', 'pocketing'}


def link_suppliers(apps, schema_editor):
    Supplier = apps.get_model('accounts', 'Supplier')
    BOMItem = apps.get_model('merchandising', 'BOMItem')
    for item in BOMItem.objects.exclude(supplier=''):
        name = ' '.join(item.supplier.split())
        supplier = Supplier.objects.filter(supplier_name__iexact=name).first()
        if supplier is None:
            supplier = Supplier.objects.create(
                supplier_code=f'TMP{uuid.uuid4().hex[:16]}', supplier_name=name,
                supplier_type='fabric' if item.category in FABRIC_TYPES else 'trim',
                email='', phone='', address='')
            Supplier.objects.filter(pk=supplier.pk).update(supplier_code=f'S-{supplier.pk:05d}')
        item.supplier_link = supplier
        item.save(update_fields=['supplier_link'])


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0014_supplier_code_auto'),
        ('merchandising', '0002_merchandising_group'),
    ]

    operations = [
        migrations.AddField(
            model_name='bomitem', name='supplier_link',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name='bom_items', to='accounts.supplier'),
        ),
        migrations.RunPython(link_suppliers, migrations.RunPython.noop),
        migrations.RemoveField(model_name='bomitem', name='supplier'),
        migrations.RenameField(model_name='bomitem', old_name='supplier_link', new_name='supplier'),
        migrations.AlterField(
            model_name='bomitem', name='supplier',
            field=models.ForeignKey(blank=True, help_text='From the supplier list.', null=True,
                                    on_delete=django.db.models.deletion.PROTECT, related_name='bom_items',
                                    to='accounts.supplier'),
        ),
    ]
