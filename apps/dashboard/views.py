from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db.models import F, Sum
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone


def _in_group(user, name):
    return user.is_superuser or user.groups.filter(name=name).exists()


def _merchandising():
    from apps.accounts.models import Project
    from apps.merchandising.models import SupplierPO

    closed = ('shipped', 'delivered', 'cancelled')
    today = date.today()
    running = Project.objects.exclude(status__in=closed)
    next_shipments = list(running.filter(delivery_date__isnull=False).select_related('buyer').order_by('delivery_date')[:6])
    for order in next_shipments:
        days = (order.delivery_date - today).days
        order.flag = 'red' if days < 0 else 'amber' if days <= 14 else 'green'
    return {
        'running_orders': running.count(),
        'pieces': running.aggregate(t=Sum('order_quantity'))['t'] or 0,
        'ship_soon': running.filter(delivery_date__range=(today, today + timedelta(days=14))).count(),
        'overdue': running.filter(delivery_date__lt=today).count(),
        'draft_pos': SupplierPO.objects.filter(approval='pending').count(),
        'sent_back_pos': SupplierPO.objects.filter(approval='rejected').count(),
        'next_shipments': next_shipments,
    }


def _commercial():
    from apps.accounts.models import LetterOfCredit
    from apps.commercial.models import ProformaInvoice

    today = date.today()
    active_lcs = LetterOfCredit.objects.filter(status='active')
    return {
        'open_buyer_pis': ProformaInvoice.objects.filter(kind='buyer', status='open').count(),
        'open_supplier_pis': ProformaInvoice.objects.filter(kind='supplier', status='open').count(),
        'active_lcs': active_lcs.count(),
        'lcs_expiring': active_lcs.filter(expiry_date__range=(today, today + timedelta(days=30))).count(),
    }


def _warehouse():
    from apps.inventory.models import Dispatch, Fabric, FinishedGoods, SparePart, StationeryItem, Trim

    return {
        'fabric_stock': Fabric.objects.filter(is_active=True).aggregate(t=Sum('current_stock'))['t'] or 0,
        'trim_stock': Trim.objects.filter(is_active=True).aggregate(t=Sum('current_stock'))['t'] or 0,
        'finished_stock': FinishedGoods.objects.filter(is_active=True).aggregate(t=Sum('quantity_in_stock'))['t'] or 0,
        'out_of_stock': (Fabric.objects.filter(is_active=True, current_stock__lte=0).count()
                         + Trim.objects.filter(is_active=True, current_stock__lte=0).count()),
        'low_supplies': (SparePart.objects.filter(is_active=True, current_stock__lte=F('min_stock')).count()
                         + StationeryItem.objects.filter(is_active=True, current_stock__lte=F('min_stock')).count()),
        'open_dispatches': Dispatch.objects.exclude(status='dispatched').count(),
    }


def _accounting():
    from apps.accounts.models import CashBookEntry, LCLoan, Project
    from apps.accounts.views import _received_bdt

    today = date.today()
    return {
        'received_month': _received_bdt(payment_date__month=today.month, payment_date__year=today.year),
        'receivables': sum((o.receivable_usd for o in Project.objects.filter(is_active=True).exclude(status='cancelled')),
                           Decimal('0')),
        'cash_balance': CashBookEntry.balance(),
        'loans_outstanding': sum((loan.outstanding for loan in LCLoan.objects.all()), Decimal('0')),
    }


def _hr():
    from apps.hr.models import Attendance, Employee, Leave, Payroll

    today = date.today()
    return {
        'employees': Employee.objects.filter(is_active=True).count(),
        'present': Attendance.objects.filter(date=today, status='present').count(),
        'absent': Attendance.objects.filter(date=today, status='absent').count(),
        'marked': Attendance.objects.filter(date=today).count(),
        'pending_leaves': Leave.objects.filter(status='pending').count(),
        'payroll_month': Payroll.objects.filter(month=today.month, year=today.year).exclude(status='cancelled')
                                .aggregate(t=Sum('net_payable'))['t'] or 0,
    }


def _attention(user, sections):
    """Things waiting on this person, each with a link. Only non-zero ones are shown."""
    items = []
    if user.is_superuser:
        from apps.accounts.models import CostVoucher
        from apps.inventory.models import Dispatch, MachineEvent, StockTransfer, SupplyAdjustment

        items += [
            ('Supplier POs to approve', sections['merch']['draft_pos'], reverse('merchandising:approvals'), 'fa-truck'),
            ('Expense vouchers to approve', CostVoucher.objects.filter(status='pending').count(),
             reverse('inventory:pending_approvals'), 'fa-file-signature'),
            ('Warehouse requests to approve',
             StockTransfer.objects.filter(status='pending').count()
             + Dispatch.objects.filter(dispatch_approval='pending').count()
             + MachineEvent.objects.filter(status='pending').count()
             + SupplyAdjustment.objects.filter(status='pending').count(),
             reverse('inventory:pending_approvals'), 'fa-clock'),
        ]
    if 'merch' in sections:
        items.append(('Supplier POs sent back', sections['merch']['sent_back_pos'],
                      reverse('merchandising:po_list') + '?approval=rejected', 'fa-undo'))
        items.append(('Orders past their ship date', sections['merch']['overdue'],
                      reverse('merchandising:order_list'), 'fa-exclamation-triangle'))
    if 'hr' in sections:
        items.append(('Leave requests waiting', sections['hr']['pending_leaves'], reverse('hr:leave_requests'),
                      'fa-calendar-minus'))
    if 'commercial' in sections:
        items.append(('LCs expiring within 30 days', sections['commercial']['lcs_expiring'],
                      reverse('commercial:lc_list'), 'fa-hourglass-end'))
    if not user.is_superuser:
        from apps.accounts.models import CostVoucher
        items.append(('My expense vouchers waiting', CostVoucher.objects.filter(
            status='pending', requested_by=user).count(), reverse('accounts:voucher_list'), 'fa-file-signature'))
    return [dict(label=label, count=count, url=url, icon=icon) for label, count, url, icon in items if count]


@login_required
def dashboard(request):
    """The home page: one overview card per module this person works in,
    plus whatever is waiting on them."""
    user = request.user
    sections = {}
    if _in_group(user, 'Merchandising'):
        sections['merch'] = _merchandising()
    if _in_group(user, 'Commercial'):
        sections['commercial'] = _commercial()
    if _in_group(user, 'Inventory') or not sections and not _in_group(user, 'HR'):
        sections['warehouse'] = _warehouse()
    if user.is_superuser:
        sections['accounting'] = _accounting()
    if _in_group(user, 'HR'):
        sections['hr'] = _hr()

    hour = timezone.localtime().hour
    greeting = 'Good morning' if hour < 12 else 'Good afternoon' if hour < 17 else 'Good evening'
    return render(request, 'dashboard/index.html', {
        'active': 'dashboard', 'page_title': 'Dashboard',
        'greeting': greeting, 'today': date.today(),
        's': sections, 'attention': _attention(user, sections),
    })


@login_required
def company_settings(request):
    """Edit the company name / addresses used on every page and printout (admins only)."""
    from django.contrib import messages
    from django.core.exceptions import PermissionDenied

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
