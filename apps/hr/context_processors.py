def hr(request):
    """Lets the sidebar show Human Resources only to admins and the HR group."""
    user = getattr(request, 'user', None)
    allowed = bool(user and user.is_authenticated and (user.is_superuser or user.groups.filter(name='HR').exists()))
    return {'CAN_USE_HR': allowed}
