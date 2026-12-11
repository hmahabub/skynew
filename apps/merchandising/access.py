"""Who may use Merchandising, change an order, and see prices."""
from functools import wraps

from django.contrib.auth.decorators import user_passes_test
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404

from apps.accounts.models import Project

MERCHANDISING_GROUP = 'Merchandising'


def can_use_merchandising(user):
    return user.is_authenticated and (user.is_superuser or user.groups.filter(name=MERCHANDISING_GROUP).exists())


merchandising_required = user_passes_test(can_use_merchandising)


def can_see_prices(user):
    """Material prices, costing, margins and PO amounts are for admins only."""
    return user.is_superuser


def can_edit_order(user, order):
    """The merchandiser who created the order, or an admin. An order entered
    in Accounts (no creator) can be worked on by any merchandiser."""
    if user.is_superuser:
        return True
    if not can_use_merchandising(user):
        return False
    return order.created_by_id is None or order.created_by_id == user.id


def creator_name(order):
    user = order.created_by
    return (user.get_full_name() or user.username) if user else ''


def owner_required(view):
    """For views under orders/<pk>/ that change something."""
    @wraps(view)
    def wrapper(request, pk, *args, **kwargs):
        order = get_object_or_404(Project, pk=pk)
        if not can_edit_order(request.user, order):
            raise PermissionDenied(f'{order.project_number} belongs to {creator_name(order) or "another user"}; '
                                   'only they or an admin can change it.')
        return view(request, pk, *args, **kwargs)
    return wrapper


def admin_required(user):
    if not user.is_superuser:
        raise PermissionDenied('Only an admin can do this.')
