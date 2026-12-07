from django.db import DatabaseError

from .models import CompanyProfile


def company(request):
    """Makes {{ COMPANY }} (name, addresses, software name) available in every template."""
    try:
        profile = CompanyProfile.load()
    except DatabaseError:  # table not created yet (before migrate)
        profile = CompanyProfile()
    return {'COMPANY': profile}
