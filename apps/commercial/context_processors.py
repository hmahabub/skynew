from .views import can_use_commercial


def commercial(request):
    """Lets the sidebar show the Commercial menu to admins and the Commercial group."""
    user = getattr(request, 'user', None)
    return {'CAN_USE_COMMERCIAL': bool(user and can_use_commercial(user))}
