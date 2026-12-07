"""
Create (or update) a Commercial user: a member of the "Commercial" group who
can use the Commercial module (proforma invoices, LC documents) and raise
expense vouchers, but not Accounting's money screens, HR or Django admin.

Usage:
    python manage.py create_commercial_user <username>

You'll be asked for the password, so it never ends up in shell history.
"""
from apps.inventory.management.commands.create_warehouse_user import Command as RoleUserCommand


class Command(RoleUserCommand):
    help = "Create a user who can only use the Commercial module."
    group_name = 'Commercial'
    area = "the Commercial module (PIs and LC documents)"
