from .access import can_use_merchandising


def merchandising(request):
    """Sidebar: the Merchandising menu, and (for admins) how many supplier POs wait for approval."""
    user = getattr(request, 'user', None)
    if not (user and can_use_merchandising(user)):
        return {'CAN_USE_MERCH': False}
    pending = 0
    if user.is_superuser:
        from .models import SupplierPO
        pending = SupplierPO.objects.filter(approval='pending').count()
    return {'CAN_USE_MERCH': True, 'MERCH_PENDING_POS': pending}
