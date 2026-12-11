"""
Create (or update) a Merchandising user: a member of the "Merchandising"
group who can use the Merchandising module (orders, styles, assortment, BOM,
supplier POs - without prices or costing) and raise expense vouchers.

Usage:
    python manage.py create_merchandising_user <username>

You'll be asked for the password, so it never ends up in shell history.
"""
from apps.inventory.management.commands.create_warehouse_user import Command as RoleUserCommand


class Command(RoleUserCommand):
    help = "Create a user who can only use the Merchandising module."
    group_name = 'Merchandising'
    area = "the Merchandising module (orders, BOM and supplier POs - no prices)"
