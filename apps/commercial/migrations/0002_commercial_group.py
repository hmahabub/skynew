from django.db import migrations


def create_group(apps, schema_editor):
    # Users in this group get the Commercial menu (PIs, LC documents) but not
    # Accounting's money screens.
    apps.get_model('auth', 'Group').objects.get_or_create(name='Commercial')


class Migration(migrations.Migration):

    dependencies = [
        ('auth', '0012_alter_user_first_name_max_length'),
        ('commercial', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(create_group, migrations.RunPython.noop),
    ]
