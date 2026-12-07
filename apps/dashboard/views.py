from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect

@login_required
def dashboard(request):
    """
    Warehouse/Inventory is the main module in use, so '/' goes straight
    there - except for Commercial-only users, who start at their PIs.
    """
    user = request.user
    groups = set(user.groups.values_list('name', flat=True))
    if not user.is_superuser and 'Commercial' in groups and 'Inventory' not in groups:
        return redirect('commercial:pi_list')
    return redirect('inventory:inventory_dashboard')


@login_required
def company_settings(request):
    """Edit the company name / addresses used on every page and printout (admins only)."""
    from django.contrib import messages
    from django.core.exceptions import PermissionDenied
    from django.shortcuts import render

    from .forms import CompanyProfileForm
    from .models import CompanyProfile

    if not request.user.is_superuser:
        raise PermissionDenied
    profile = CompanyProfile.load()
    form = CompanyProfileForm(request.POST or None, instance=profile)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Company settings saved - every page and printout now uses the new details.')
        return redirect('dashboard:company_settings')
    return render(request, 'dashboard/company_settings.html', {'form': form, 'page_title': 'Company Settings'})
