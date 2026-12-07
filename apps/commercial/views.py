from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.accounts import services
from apps.accounts.amounts import format_usd, usd_in_words, format_taka, taka_in_words
from apps.accounts.forms import LCCompleteForm
from apps.accounts.models import Buyer, LetterOfCredit, Supplier

from .forms import BuyerPIForm, CommercialLCForm, PIItemFormSet, SupplierPIForm
from .models import ProformaInvoice

COMMERCIAL_GROUP = 'Commercial'


def can_use_commercial(user):
    return user.is_authenticated and (user.is_superuser or user.groups.filter(name=COMMERCIAL_GROUP).exists())


commercial_required = user_passes_test(can_use_commercial)


# ------------------------------------------------------------------ proforma invoices

@login_required
@commercial_required
def pi_list(request):
    """Buyer and supplier PIs together, with tabs and filters."""
    pis = ProformaInvoice.objects.select_related('buyer', 'supplier', 'order', 'lc').prefetch_related('items')

    kind = request.GET.get('kind', '')
    if kind in ('buyer', 'supplier'):
        pis = pis.filter(kind=kind)
    status = request.GET.get('status', '')
    if status:
        pis = pis.filter(status=status)
    buyer = request.GET.get('buyer', '')
    if buyer:
        pis = pis.filter(buyer_id=buyer)
    supplier = request.GET.get('supplier', '')
    if supplier:
        pis = pis.filter(supplier_id=supplier)
    date_from, date_to = request.GET.get('from', ''), request.GET.get('to', '')
    if date_from:
        pis = pis.filter(pi_date__gte=date_from)
    if date_to:
        pis = pis.filter(pi_date__lte=date_to)

    context = {
        'active': 'commercial',
        'page_title': 'Proforma Invoices',
        'pis': pis,
        'current_kind': kind,
        'current_status': status,
        'current_buyer': buyer,
        'current_supplier': supplier,
        'date_from': date_from,
        'date_to': date_to,
        'statuses': ProformaInvoice.STATUS_CHOICES,
        'buyers': Buyer.objects.filter(is_active=True),
        'suppliers': Supplier.objects.filter(is_active=True),
    }
    return render(request, 'commercial/pi_list.html', context)


def _pi_form_class(kind):
    return BuyerPIForm if kind == 'buyer' else SupplierPIForm


def _save_pi(request, form, formset, kind):
    with transaction.atomic():
        pi = form.save(commit=False)
        pi.kind = kind
        if not pi.pk:
            pi.created_by = request.user
        pi.save()
        formset.instance = pi
        formset.save()
    return pi


@login_required
@commercial_required
def add_pi(request, kind):
    if kind not in ('buyer', 'supplier'):
        raise Http404
    form_class = _pi_form_class(kind)
    if request.method == 'POST':
        form = form_class(request.POST)
        formset = PIItemFormSet(request.POST, prefix='items')
        if form.is_valid() and formset.is_valid():
            pi = _save_pi(request, form, formset, kind)
            messages.success(request, f'{pi.get_kind_display()} {pi.pi_number} saved - total {pi.currency} {pi.total:,.2f}.')
            return redirect('commercial:pi_detail', pk=pi.pk)
    else:
        initial = {}
        if request.GET.get('order'):
            initial['order'] = request.GET['order']
        form = form_class(initial=initial)
        formset = PIItemFormSet(prefix='items')

    context = {
        'active': 'commercial',
        'page_title': f"New {dict(ProformaInvoice.KIND_CHOICES)[kind]}",
        'form': form,
        'formset': formset,
        'kind': kind,
    }
    return render(request, 'commercial/pi_form.html', context)


@login_required
@commercial_required
def edit_pi(request, pk):
    pi = get_object_or_404(ProformaInvoice, pk=pk)
    if pi.status == 'cancelled':
        messages.error(request, f"{pi.pi_number} is cancelled - reopen it before editing.")
        return redirect('commercial:pi_detail', pk=pi.pk)
    form_class = _pi_form_class(pi.kind)
    if request.method == 'POST':
        form = form_class(request.POST, instance=pi)
        formset = PIItemFormSet(request.POST, instance=pi, prefix='items')
        if form.is_valid() and formset.is_valid():
            _save_pi(request, form, formset, pi.kind)
            messages.success(request, f'{pi.pi_number} updated.')
            return redirect('commercial:pi_detail', pk=pi.pk)
    else:
        form = form_class(instance=pi)
        formset = PIItemFormSet(instance=pi, prefix='items')

    context = {
        'active': 'commercial',
        'page_title': f'Edit {pi.pi_number}',
        'form': form,
        'formset': formset,
        'kind': pi.kind,
        'pi': pi,
    }
    return render(request, 'commercial/pi_form.html', context)


@login_required
@commercial_required
def pi_detail(request, pk):
    pi = get_object_or_404(
        ProformaInvoice.objects.select_related('buyer', 'supplier', 'order', 'lc', 'created_by'), pk=pk)
    context = {
        'active': 'commercial',
        'page_title': pi.pi_number,
        'pi': pi,
        'items': pi.items.all(),
        'costs': pi.costs.select_related('project').order_by('-cost_date') if pi.kind == 'supplier' else [],
        'vouchers': pi.vouchers.filter(status='pending') if pi.kind == 'supplier' else [],
    }
    return render(request, 'commercial/pi_detail.html', context)


@login_required
@commercial_required
@require_POST
def set_pi_status(request, pk):
    pi = get_object_or_404(ProformaInvoice, pk=pk)
    status = request.POST.get('status')
    if status not in dict(ProformaInvoice.STATUS_CHOICES):
        messages.error(request, "Invalid status.")
    elif pi.lc_id and status != 'accepted':
        messages.error(request, f"{pi.pi_number} is covered by LC {pi.lc.lc_number} - take it off that LC first.")
    else:
        pi.status = status
        pi.save(update_fields=['status', 'updated_at'])
        messages.success(request, f'{pi.pi_number} marked {pi.get_status_display().lower()}.')
    return redirect('commercial:pi_detail', pk=pi.pk)


@login_required
@commercial_required
def print_pi(request, pk):
    """A buyer PI as a printable A4 document."""
    pi = get_object_or_404(ProformaInvoice.objects.select_related('buyer', 'order'), pk=pk, kind='buyer')
    total = pi.total
    context = {
        'pi': pi,
        'items': pi.items.all(),
        'total': format_usd(total) if pi.currency == 'USD' else format_taka(total),
        'total_in_words': usd_in_words(total) if pi.currency == 'USD' else taka_in_words(total),
    }
    return render(request, 'commercial/pi_print.html', context)


# ------------------------------------------------------------------ letters of credit

@login_required
@commercial_required
def lc_list(request):
    lcs = LetterOfCredit.objects.select_related('project', 'project__buyer').all()
    status = request.GET.get('status')
    if status:
        lcs = lcs.filter(status=status)
    context = {
        'active': 'commercial',
        'page_title': 'Letters of Credit',
        'lcs': lcs,
        'statuses': LetterOfCredit.STATUS_CHOICES,
        'current_status': status,
    }
    return render(request, 'commercial/lc_list.html', context)


def _lc_form_view(request, lc=None):
    if request.method == 'POST':
        form = CommercialLCForm(request.POST, instance=lc)
        if form.is_valid():
            with transaction.atomic():
                saved = form.save(commit=False)
                if not saved.pk:
                    saved.created_by = request.user
                saved.save()
                form.save_pis(saved)
            messages.success(request, f'Letter of Credit "{saved.lc_number}" saved.')
            return redirect('commercial:lc_detail', pk=saved.pk)
    else:
        form = CommercialLCForm(instance=lc)
    context = {
        'active': 'commercial',
        'page_title': f'Edit LC {lc.lc_number}' if lc else 'Add Letter of Credit',
        'form': form,
        'lc': lc,
    }
    return render(request, 'commercial/lc_form.html', context)


@login_required
@commercial_required
def add_lc(request):
    return _lc_form_view(request)


@login_required
@commercial_required
def edit_lc(request, pk):
    lc = get_object_or_404(LetterOfCredit, pk=pk)
    if not lc.is_open:
        messages.error(request, f'LC "{lc.lc_number}" is {lc.get_status_display().lower()} and can no longer be edited.')
        return redirect('commercial:lc_detail', pk=lc.pk)
    return _lc_form_view(request, lc)


@login_required
@commercial_required
def lc_detail(request, pk):
    """
    The LC's documents (Commercial) - and, for admins, its money side
    (Accounting): receipts, loans and Complete LC.
    """
    lc = get_object_or_404(LetterOfCredit.objects.select_related('project', 'project__buyer'), pk=pk)
    loans = lc.lc_loans.prefetch_related('repayments')
    context = {
        'active': 'commercial',
        'page_title': f'LC - {lc.lc_number}',
        'lc': lc,
        'pis': lc.proforma_invoices.prefetch_related('items'),
        'payments': lc.lc_payments.all(),
        'loans': loans,
        'loans_outstanding': sum((loan.outstanding for loan in loans), Decimal('0')),
        'complete_form': LCCompleteForm(initial={
            'completion_date': date.today(),
            'realized_amount': max(lc.lc_outstanding, Decimal('0')),
            'exchange_rate': services.last_exchange_rate(),
            'bank_name': lc.bank_name,
        }),
    }
    return render(request, 'commercial/lc_detail.html', context)
