from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Max, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.models import Buyer, Project, Supplier

from .access import (admin_required, can_edit_order, can_see_prices, creator_name, merchandising_required,
                     owner_required)
from .forms import BOMItemForm, CostExtraForm, MerchOrderForm, OrderLineForm, QuickSupplierForm, SupplierPOForm
from .models import (MATERIAL_TYPES, SIZE_COUNT, SIZE_SETS, STAGE_ASSORTMENT, STAGE_BOM, STAGE_FINAL, STAGE_ORDER,
                     STAGE_STYLES, ZERO, AssortmentRow, BOMItem, BOMRow, CostExtra, OrderLine, SupplierPO,
                     sync_order_totals)
from .services import generate_supplier_pos, line_costing, load_bom, merge_pos, move_po_lines, pending_items

# (key, label, stage that unlocks it, icon, admin only)
TABS = [
    ('order', 'Order', STAGE_ORDER, 'fa-clipboard', False),
    ('styles', 'Styles', STAGE_STYLES, 'fa-tshirt', False),
    ('assortment', 'Assortment', STAGE_ASSORTMENT, 'fa-th', False),
    ('bom', 'BOM', STAGE_BOM, 'fa-sitemap', False),
    ('costing', 'Costing', STAGE_FINAL, 'fa-calculator', True),
    ('po', 'Supplier PO', STAGE_FINAL, 'fa-truck', False),
]
TAB_STAGE = {key: stage for key, _, stage, _, _ in TABS}
TAB_LABEL = {key: label for key, label, _, _, _ in TABS}
ADMIN_TABS = {key for key, _, _, _, admin in TABS if admin}

DEFAULT_UNITS = ['Pcs', 'Yds', 'Mtr', 'Gross', 'Cone', 'Kg', 'Roll', 'Set', 'Dozen']
DEFAULT_COST_HEADS = ['CM', 'Washing', 'Embellishment', 'Testing', 'Commercial', 'Freight']
CLOSED_STATUSES = ('shipped', 'delivered', 'cancelled')


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def to_dec(value, default=None):
    value = (value or '').strip().replace(',', '')
    if not value:
        return default
    try:
        return Decimal(value)
    except InvalidOperation:
        return default


def to_int(value, default=0):
    value = (value or '').strip().replace(',', '')
    try:
        return max(int(Decimal(value)), 0) if value else default
    except InvalidOperation:
        return default


def order_url(order, tab, line=None):
    url = reverse('merchandising:order_detail', args=[order.pk]) + f'?tab={tab}'
    if line is not None:
        url += f'&line={line.pk}'
    return url


def tab_visible(user, key):
    return key not in ADMIN_TABS or can_see_prices(user)


def tab_unlocked(order, key):
    return order.merch_stage >= TAB_STAGE[key]


def tab_states(order, user):
    return [
        {'key': key, 'label': label, 'num': i + 1, 'icon': icon,
         'unlocked': tab_unlocked(order, key), 'done': order.merch_stage > stage}
        for i, (key, label, stage, icon, _) in enumerate(TABS) if tab_visible(user, key)
    ]


def distinct(qs, field):
    return sorted({v.strip() for v in qs.values_list(field, flat=True) if v and v.strip()}, key=str.lower)


def pick_supplier(value):
    """The Supplier for a posted id, or None for a blank choice."""
    value = (value or '').strip()
    return Supplier.objects.filter(pk=value).first() if value.isdigit() else None


def suggestions():
    """Values for the free-text fields' autocomplete lists."""
    return {
        'factories': sorted(set(distinct(Project.objects, 'factory')) | set(distinct(SupplierPO.objects, 'factory')),
                            key=str.lower),
        'materials': distinct(BOMItem.objects, 'name'),
        'placements': distinct(BOMItem.objects, 'placement'),
        'units': sorted(set(DEFAULT_UNITS) | set(distinct(BOMItem.objects, 'unit')), key=str.lower),
        'cost_heads': sorted(set(DEFAULT_COST_HEADS) | set(distinct(CostExtra.objects, 'name')), key=str.lower),
        'colors': distinct(AssortmentRow.objects, 'color'),
    }


def ship_status(order):
    """green / amber (ships within 14 days) / red (past ship date)."""
    if order.status in CLOSED_STATUSES or not order.delivery_date:
        return 'green'
    days = (order.delivery_date - timezone.localdate()).days
    if days < 0:
        return 'red'
    return 'amber' if days <= 14 else 'green'


# --------------------------------------------------------------------------
# pages
# --------------------------------------------------------------------------

@login_required
@merchandising_required
def order_list(request):
    """Running orders first - the merchandiser's home page."""
    show = request.GET.get('show', 'running')
    q = request.GET.get('q', '').strip()

    orders = Project.objects.select_related('buyer', 'created_by').prefetch_related('style_lines')
    if show == 'running':
        orders = orders.exclude(status__in=CLOSED_STATUSES)
    elif show == 'closed':
        orders = orders.filter(status__in=CLOSED_STATUSES)
    if q:
        orders = orders.filter(
            Q(project_number__icontains=q) | Q(buyer_ref__icontains=q) | Q(style_no__icontains=q)
            | Q(buyer__buyer_name__icontains=q) | Q(factory__icontains=q)
            | Q(style_lines__style__icontains=q) | Q(style_lines__description__icontains=q)
        ).distinct()
    orders = list(orders.order_by('delivery_date', '-created_at'))
    for order in orders:
        order.ship_flag = ship_status(order)
        order.step_label = next((label for key, label, stage, _, _ in reversed(TABS)
                                 if order.merch_stage >= stage and tab_visible(request.user, key)), 'Order')

    running = Project.objects.exclude(status__in=CLOSED_STATUSES)
    kpis = {
        'count': running.count(),
        'qty': sum(o.order_quantity for o in running),
        'due_soon': sum(1 for o in running if ship_status(o) == 'amber'),
        'overdue': sum(1 for o in running if ship_status(o) == 'red'),
    }
    return render(request, 'merchandising/order_list.html', {
        'active': 'merchandising', 'orders': orders, 'show': show, 'q': q, 'kpis': kpis,
    })


@login_required
@merchandising_required
def order_create(request):
    form = MerchOrderForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        order = form.save(commit=False)
        order.created_by = request.user
        order.order_quantity = 0
        order.total_value = ZERO
        order.merch_stage = STAGE_STYLES
        order.save()
        messages.success(request, f'Order {order.project_number} created. Now add its styles.')
        return redirect(order_url(order, 'styles'))
    return render(request, 'merchandising/order_new.html', {
        'active': 'merchandising', 'form': form, 'sg': suggestions(),
        'no_buyers': not Buyer.objects.filter(is_active=True).exists(),
    })


@login_required
@merchandising_required
def order_detail(request, pk):
    order = get_object_or_404(Project.objects.select_related('buyer', 'created_by'), pk=pk)
    user = request.user

    tab = request.GET.get('tab')
    if tab not in TAB_STAGE or not tab_unlocked(order, tab) or not tab_visible(user, tab):
        # Land on the furthest step unlocked so far (Costing is skipped for non-admins).
        tab = next(k for k, _, s, _, _ in reversed(TABS) if order.merch_stage >= s and tab_visible(user, k))

    lines = list(order.style_lines.prefetch_related('assortment'))
    line = None
    if lines:
        line_id = request.GET.get('line')
        line = next((ln for ln in lines if str(ln.pk) == line_id), lines[0])

    ctx = {
        'active': 'merchandising', 'order': order, 'tab': tab, 'tabs': tab_states(order, user),
        'lines': lines, 'line': line, 'sg': suggestions(), 'size_count': range(SIZE_COUNT),
        'can_edit': can_edit_order(user, order), 'show_prices': can_see_prices(user),
        'creator': creator_name(order), 'ship_flag': ship_status(order),
        'total_qty': sum(ln.qty for ln in lines),
        'total_amount': sum((ln.amount for ln in lines), ZERO),
        # Active suppliers, plus any inactive one this order's BOM still points at.
        'supplier_list': Supplier.objects.filter(Q(is_active=True) | Q(bom_items__line__order=order))
                                         .distinct().order_by('supplier_name'),
        'supplier_form': QuickSupplierForm(prefix='ns'),
    }

    if tab == 'order':
        ctx['form'] = MerchOrderForm(instance=order)
    elif tab == 'styles':
        ctx['new_line_form'] = OrderLineForm()
        ctx['line_forms'] = [(ln, OrderLineForm(instance=ln, prefix=f'ln{ln.pk}')) for ln in lines]
        ctx['can_continue'] = bool(lines)
    elif tab == 'assortment' and line:
        ctx.update({
            'rows': list(line.assortment.all()),
            'size_types': OrderLine.SIZE_TYPE_CHOICES,
            'can_continue': all(ln.assortment_complete for ln in lines),
            'size_sets': SIZE_SETS,
        })
    elif tab in ('bom', 'costing') and line:
        items = load_bom(line)
        ctx['items'] = items
        if tab == 'bom':
            ctx['new_item_form'] = BOMItemForm()
            ctx['allocations'] = BOMItem.ALLOCATION_CHOICES
            ctx['material_types'] = MATERIAL_TYPES
            ctx['lines_without_bom'] = [ln for ln in lines if not ln.bom_items.exists()]
            ctx['can_continue'] = not ctx['lines_without_bom']
        else:
            ctx['costing'] = line_costing(line, items)
            ctx['all_costing'] = [line_costing(ln) for ln in lines]
    elif tab == 'po':
        pos = list(order.supplier_pos.select_related('supplier', 'created_by', 'approved_by')
                   .prefetch_related('lines'))
        for po in pos:
            po.can_edit = ctx['can_edit'] and not po.is_approved
        ctx['pos'] = [(po, SupplierPOForm(instance=po, prefix=f'po{po.pk}')) for po in pos]
        ctx['movable_targets'] = [po for po in pos if po.can_edit]
        ctx['pending'] = pending_items(order)

    return render(request, 'merchandising/order_detail.html', ctx)


# --------------------------------------------------------------------------
# step 1 - order
# --------------------------------------------------------------------------

@login_required
@require_POST
@owner_required
def order_update(request, pk):
    order = get_object_or_404(Project, pk=pk)
    form = MerchOrderForm(request.POST, instance=order)
    if form.is_valid():
        form.save()
        messages.success(request, 'Order saved.')
    else:
        messages.error(request, 'Order not saved: ' + '; '.join(
            f'{form.fields[f].label if f in form.fields else f}: {", ".join(e)}' for f, e in form.errors.items()))
    return redirect(order_url(order, 'order'))


@login_required
@require_POST
@owner_required
def advance(request, pk, stage):
    """'Complete & continue' - unlock the next step once the current one is complete."""
    order = get_object_or_404(Project, pk=pk)
    lines = list(order.style_lines.prefetch_related('assortment'))
    problem = None
    if stage == STAGE_ASSORTMENT and not lines:
        problem = 'Add at least one style first.'
    elif stage == STAGE_BOM:
        bad = [ln.style for ln in lines if not ln.assortment_complete]
        if bad or not lines:
            problem = 'The assortment must add up to the style quantity for: ' + ', '.join(bad)
    elif stage == STAGE_FINAL:
        bad = [ln.style for ln in lines if not ln.bom_items.exists()]
        if bad or not lines:
            problem = 'Add BOM materials for: ' + ', '.join(bad)
    elif stage not in (STAGE_ASSORTMENT, STAGE_BOM, STAGE_FINAL):
        problem = 'Unknown step.'

    if problem:
        messages.error(request, problem)
        back = {STAGE_ASSORTMENT: 'styles', STAGE_BOM: 'assortment', STAGE_FINAL: 'bom'}.get(stage, 'order')
        return redirect(order_url(order, back))

    if stage > order.merch_stage:
        order.merch_stage = stage
        order.save(update_fields=['merch_stage', 'updated_at'])
    next_tab = {STAGE_ASSORTMENT: 'assortment', STAGE_BOM: 'bom', STAGE_FINAL: 'po'}[stage]
    if stage == STAGE_FINAL:
        messages.success(request, 'BOM complete - supplier POs can now be raised'
                         + (', and Costing is open.' if can_see_prices(request.user) else
                            '. An admin will add prices on the Costing step.'))
    else:
        messages.success(request, f'Step complete - {TAB_LABEL[next_tab]} unlocked.')
    return redirect(order_url(order, next_tab))


# --------------------------------------------------------------------------
# step 2 - styles
# --------------------------------------------------------------------------

@login_required
@require_POST
@owner_required
def line_add(request, pk):
    order = get_object_or_404(Project, pk=pk)
    form = OrderLineForm(request.POST)
    if form.is_valid():
        line = form.save(commit=False)
        line.order = order
        line.save()
        sync_order_totals(order)
        messages.success(request, f'Style {line.style} added.')
    else:
        messages.error(request, 'Style not added - style, quantity and FOB price are required.')
    return redirect(order_url(order, 'styles'))


@login_required
@require_POST
@owner_required
def line_update(request, pk, line_id):
    line = get_object_or_404(OrderLine, pk=line_id, order_id=pk)
    form = OrderLineForm(request.POST, instance=line, prefix=f'ln{line.pk}')
    if form.is_valid():
        form.save()
        sync_order_totals(line.order)
        messages.success(request, f'Style {line.style} saved.')
    else:
        messages.error(request, 'Style not saved - check the quantity and price.')
    return redirect(order_url(line.order, 'styles'))


@login_required
@require_POST
@owner_required
def line_delete(request, pk, line_id):
    line = get_object_or_404(OrderLine, pk=line_id, order_id=pk)
    if BOMRow.objects.filter(item__line=line, po_lines__isnull=False).exists():
        messages.error(request, f'{line.style} has materials on supplier POs - remove them from the POs first.')
        return redirect(order_url(line.order, 'styles'))
    order = line.order
    line.delete()
    sync_order_totals(order)
    messages.success(request, f'Style {line.style} deleted.')
    return redirect(order_url(order, 'styles'))


# --------------------------------------------------------------------------
# step 3 - assortment
# --------------------------------------------------------------------------

@login_required
@require_POST
@owner_required
def assortment_save(request, pk, line_id):
    line = get_object_or_404(OrderLine, pk=line_id, order_id=pk)
    post = request.POST
    size_type = post.get('size_type', '')
    if size_type not in dict(OrderLine.SIZE_TYPE_CHOICES):
        messages.error(request, 'Choose a size type: letter sizes or number sizes.')
        return redirect(order_url(line.order, 'assortment', line))

    indexes = sorted(int(k.split('-')[1]) for k in post if k.startswith('color-') and k.split('-')[1].isdigit())
    new_rows, seen = [], set()
    for n in indexes:
        color = post.get(f'color-{n}', '').strip()
        qtys = [to_int(post.get(f'q-{n}-{j}')) for j in range(SIZE_COUNT)]
        if not color and not any(qtys):
            continue
        if not color:
            messages.error(request, 'Every row with quantities needs a color name.')
            return redirect(order_url(line.order, 'assortment', line))
        if color.lower() in seen:
            messages.error(request, f'Color "{color}" is entered twice.')
            return redirect(order_url(line.order, 'assortment', line))
        seen.add(color.lower())
        new_rows.append(AssortmentRow(line=line, color=color, qtys=qtys, position=len(new_rows)))

    with transaction.atomic():
        line.size_type = size_type
        line.save(update_fields=['size_type'])
        line.assortment.all().delete()
        AssortmentRow.objects.bulk_create(new_rows)
        for item in line.bom_items.all():
            item.sync_rows()

    line = OrderLine.objects.get(pk=line.pk)
    if line.assortment_total == line.qty:
        messages.success(request, f'Assortment for {line.style} saved - total matches {line.qty:,} pcs.')
    else:
        messages.warning(request, f'Assortment saved, but the total {line.assortment_total:,} is not the style '
                                  f'quantity {line.qty:,}.')
    return redirect(order_url(line.order, 'assortment', line))


# --------------------------------------------------------------------------
# step 4 - BOM
# --------------------------------------------------------------------------

def cons_from_req(req, qty):
    return req / qty if qty else ZERO


@login_required
@require_POST
@owner_required
def bom_item_add(request, pk, line_id):
    line = get_object_or_404(OrderLine, pk=line_id, order_id=pk)
    form = BOMItemForm(request.POST)
    if form.is_valid():
        item = form.save(commit=False)
        item.line = line
        item.position = (line.bom_items.aggregate(m=Max('position'))['m'] or 0) + 1
        item.save()
        item.sync_rows()
        total_req = form.cleaned_data.get('total_req')
        if total_req:
            rows = list(item.rows.all())
            item.consumption = cons_from_req(total_req, sum(r.order_qty for r in rows))
            item.save(update_fields=['consumption'])
            for row in rows:
                row.consumption = item.consumption
                row.save(update_fields=['consumption'])
        messages.success(request, f'{item.name} added with {item.rows.count()} row(s).')
    else:
        messages.error(request, 'Material not added: ' + '; '.join(
            f'{form.fields[f].label if f in form.fields else f}: {", ".join(e)}' for f, e in form.errors.items()))
    return redirect(order_url(line.order, 'bom', line))


@login_required
@require_POST
@owner_required
def bom_item_delete(request, pk, item_id):
    item = get_object_or_404(BOMItem.objects.select_related('line__order'), pk=item_id, line__order_id=pk)
    if item.rows.filter(po_lines__isnull=False).exists():
        messages.error(request, f'{item.name} is on a supplier PO - take it off the PO first.')
    else:
        item.delete()
        messages.success(request, f'{item.name} removed from the BOM.')
    return redirect(order_url(item.line.order, 'bom', item.line))


@login_required
@require_POST
@owner_required
def bom_save(request, pk, line_id):
    """Saves a style's whole BOM sheet in one go. Per row, whichever of
    consumption / total req. was typed last wins (`src`)."""
    line = get_object_or_404(OrderLine, pk=line_id, order_id=pk)
    post = request.POST
    allocations = dict(BOMItem.ALLOCATION_CHOICES)
    with transaction.atomic():
        for item in line.bom_items.all():
            key = f'i-{item.pk}-'
            if key + 'name' not in post:
                continue
            old_allocation = item.allocation
            item.name = post.get(key + 'name', '').strip() or item.name
            item.placement = post.get(key + 'placement', '').strip()
            item.unit = post.get(key + 'unit', '').strip()
            if key + 'supplier' in post:
                item.supplier = pick_supplier(post[key + 'supplier'])
            if post.get(key + 'category') in dict(MATERIAL_TYPES):
                item.category = post[key + 'category']
            if post.get(key + 'allocation') in allocations:
                item.allocation = post[key + 'allocation']
            item.save()
            if item.allocation != old_allocation:
                item.sync_rows()
        line = OrderLine.objects.get(pk=line.pk)
        for row in BOMRow.objects.filter(item__line=line).select_related('item'):
            key = f'r-{row.pk}-'
            if key + 'cons' not in post:
                continue
            row.item.line = line
            row.color_combo = post.get(key + 'combo', row.color_combo).strip()
            row.spec = post.get(key + 'spec', row.spec).strip()
            qty = post.get(key + 'qty', '').strip()
            row.qty_override = to_int(qty) if qty else None
            src = post.get(key + 'src')
            if src == 'req':
                row.consumption = cons_from_req(to_dec(post.get(key + 'req'), ZERO), row.order_qty)
            elif src == 'cons':
                row.consumption = to_dec(post.get(key + 'cons'), ZERO)
            row.save()
    messages.success(request, 'BOM saved.')
    return redirect(order_url(line.order, 'bom', line))


@login_required
@merchandising_required
def bom_print(request, pk, line_id):
    """A style's BOM as a printable sheet (no prices)."""
    order = get_object_or_404(Project.objects.select_related('buyer'), pk=pk)
    line = get_object_or_404(order.style_lines.prefetch_related('assortment'), pk=line_id)
    return render(request, 'merchandising/bom_print.html', {
        'order': order, 'line': line, 'items': load_bom(line), 'prepared_by': creator_name(order),
    })


# --------------------------------------------------------------------------
# step 5a - costing (admins only)
# --------------------------------------------------------------------------

@login_required
@require_POST
def costing_save(request, pk, line_id):
    admin_required(request.user)
    line = get_object_or_404(OrderLine, pk=line_id, order_id=pk)
    for row in BOMRow.objects.filter(item__line=line):
        field = f'r-{row.pk}-price'
        if field in request.POST:
            row.price = to_dec(request.POST[field])
            row.save(update_fields=['price'])
    messages.success(request, f'Prices for {line.style} saved.')
    return redirect(order_url(line.order, 'costing', line))


@login_required
@require_POST
def extra_add(request, pk, line_id):
    admin_required(request.user)
    line = get_object_or_404(OrderLine, pk=line_id, order_id=pk)
    form = CostExtraForm(request.POST)
    if form.is_valid():
        extra = form.save(commit=False)
        extra.line = line
        extra.save()
    else:
        messages.error(request, 'A cost head needs a name and a cost per piece.')
    return redirect(order_url(line.order, 'costing', line))


@login_required
@require_POST
def extra_delete(request, pk, extra_id):
    admin_required(request.user)
    extra = get_object_or_404(CostExtra.objects.select_related('line__order'), pk=extra_id, line__order_id=pk)
    extra.delete()
    return redirect(order_url(extra.line.order, 'costing', extra.line))


# --------------------------------------------------------------------------
# step 5b - supplier POs
# --------------------------------------------------------------------------

def _require_unlocked(po):
    if po.is_approved:
        raise PermissionDenied(f'{po.po_number} is approved and locked.')


@login_required
@require_POST
@owner_required
def po_assign(request, pk):
    """Saves the supplier typed against each not-yet-ordered material, then
    (with the Generate button) raises the POs, pending approval."""
    order = get_object_or_404(Project, pk=pk)
    if order.merch_stage < STAGE_FINAL:
        raise PermissionDenied
    for item in BOMItem.objects.filter(line__order=order):
        field = f's-{item.pk}'
        if field in request.POST:
            supplier = pick_supplier(request.POST[field])
            if supplier != item.supplier:
                item.supplier = supplier
                item.save(update_fields=['supplier'])
    if request.POST.get('action') != 'generate':
        messages.success(request, 'Suppliers saved.')
        return redirect(order_url(order, 'po'))
    created = generate_supplier_pos(order, request.user)
    if created:
        messages.success(request, f'{len(created)} supplier PO(s) raised and sent for approval: ' + ', '.join(
            f'{po.supplier.supplier_name} ({po.type_label})' for po in created))
    else:
        messages.warning(request, 'Nothing raised - choose a supplier for the materials first.')
    return redirect(order_url(order, 'po'))


@login_required
@require_POST
@owner_required
def po_move(request, pk, po_id):
    po = get_object_or_404(SupplierPO, pk=po_id, order_id=pk)
    _require_unlocked(po)
    order, po_no = po.order, po.po_number
    line_ids = [int(v) for v in request.POST.getlist('line') if v.isdigit()]
    target = request.POST.get('target', '')
    valid = target in ('new', 'pending') or (
        target.isdigit() and int(target) != po.pk and order.supplier_pos.filter(pk=target).exists())
    if not line_ids or not valid:
        messages.error(request, 'Tick the lines to move and choose where they should go.')
        return redirect(order_url(order, 'po'))
    if target.isdigit():
        _require_unlocked(order.supplier_pos.get(pk=target))
    dest = move_po_lines(po, line_ids, target, request.user)
    where = 'back to the not-ordered list' if dest is None else f'to {dest.po_number}'
    messages.success(request, f'{len(line_ids)} line(s) moved from {po_no} {where}.')
    return redirect(order_url(order, 'po'))


@login_required
@require_POST
@owner_required
def po_merge(request, pk):
    order = get_object_or_404(Project, pk=pk)
    ids = [int(v) for v in request.POST.getlist('po') if v.isdigit()]
    pos = list(order.supplier_pos.filter(pk__in=ids))
    for po in pos:
        _require_unlocked(po)
    if len(pos) < 2:
        messages.error(request, 'Tick at least two POs to merge.')
    elif len({po.supplier_id for po in pos}) > 1:
        messages.error(request, 'Only POs to the same supplier can be merged.')
    else:
        merged = [po.po_number for po in pos]
        target = merge_pos(pos)
        messages.success(request, f'{", ".join(merged)} merged into {target.po_number}.')
    return redirect(order_url(order, 'po'))


@login_required
@require_POST
@owner_required
def po_update(request, pk, po_id):
    po = get_object_or_404(SupplierPO, pk=po_id, order_id=pk)
    original_type = po.material_type
    form = SupplierPOForm(request.POST, instance=po, prefix=f'po{po.pk}')
    if form.is_valid():
        updated = form.save(commit=False)
        if updated.is_approved:
            updated.material_type = original_type  # fixed once approved
            if updated.status == 'draft':
                updated.status = 'issued'
        elif updated.status != 'draft':
            updated.status = 'draft'
            messages.warning(request, f'{po.po_number} stays a draft until an admin approves it.')
        updated.save()
        messages.success(request, f'{po.po_number} saved.')
    else:
        messages.error(request, f'{po.po_number} not saved: ' + '; '.join(
            f'{form.fields[k].label if k in form.fields else k}: {", ".join(e)}' for k, e in form.errors.items()))
    return redirect(order_url(po.order, 'po'))


@login_required
@require_POST
@owner_required
def po_lines_save(request, pk, po_id):
    """Quantities (anyone who can edit); prices (admins only)."""
    po = get_object_or_404(SupplierPO, pk=po_id, order_id=pk)
    _require_unlocked(po)
    prices = can_see_prices(request.user)
    for line in po.lines.all():
        qty = to_dec(request.POST.get(f'l-{line.pk}-qty'))
        if qty is not None:
            line.qty = qty
        if prices and f'l-{line.pk}-price' in request.POST:
            line.price = to_dec(request.POST[f'l-{line.pk}-price'])
        line.save()
    messages.success(request, f'{po.po_number} lines saved.')
    return redirect(order_url(po.order, 'po'))


@login_required
@require_POST
@owner_required
def po_delete(request, pk, po_id):
    po = get_object_or_404(SupplierPO, pk=po_id, order_id=pk)
    _require_unlocked(po)
    po_no = po.po_number
    po.delete()
    messages.success(request, f'{po_no} deleted - its materials can be raised again.')
    return redirect(order_url(po.order, 'po'))


def _back(request, po):
    nxt = request.POST.get('next', '')
    return redirect(nxt if nxt.startswith('/') and not nxt.startswith('//') else order_url(po.order, 'po'))


@login_required
@require_POST
def po_approve(request, pk, po_id):
    admin_required(request.user)
    po = get_object_or_404(SupplierPO, pk=po_id, order_id=pk)
    if not po.lines.exists():
        messages.error(request, f'{po.po_number} has no lines to approve.')
        return _back(request, po)
    if po.unpriced_count:
        messages.error(request, f'{po.po_number}: enter a price for every line before approving '
                                f'({po.unpriced_count} missing).')
        return _back(request, po)
    po.approval, po.approved_by, po.approved_at = 'approved', request.user, timezone.now()
    po.approval_note = request.POST.get('note', '').strip()
    po.status = 'issued'
    po.save(update_fields=['approval', 'approved_by', 'approved_at', 'approval_note', 'status'])
    messages.success(request, f'{po.po_number} approved and issued.')
    return _back(request, po)


@login_required
@require_POST
def po_reject(request, pk, po_id):
    admin_required(request.user)
    po = get_object_or_404(SupplierPO, pk=po_id, order_id=pk)
    note = request.POST.get('note', '').strip()
    if not note:
        messages.error(request, 'Give a reason so the PO can be corrected.')
        return _back(request, po)
    po.approval, po.approved_by, po.approved_at, po.approval_note = 'rejected', None, None, note
    po.status = 'draft'
    po.save(update_fields=['approval', 'approved_by', 'approved_at', 'approval_note', 'status'])
    messages.success(request, f'{po.po_number} sent back: {note}')
    return _back(request, po)


@login_required
@require_POST
def po_reopen(request, pk, po_id):
    admin_required(request.user)
    po = get_object_or_404(SupplierPO, pk=po_id, order_id=pk)
    po.approval, po.approved_by, po.approved_at, po.approval_note = 'pending', None, None, ''
    po.status = 'draft'
    po.save(update_fields=['approval', 'approved_by', 'approved_at', 'approval_note', 'status'])
    messages.success(request, f'{po.po_number} reopened for changes - approve it again when done.')
    return _back(request, po)


@login_required
@require_POST
@owner_required
def po_resubmit(request, pk, po_id):
    po = get_object_or_404(SupplierPO, pk=po_id, order_id=pk)
    _require_unlocked(po)
    po.approval = 'pending'
    po.save(update_fields=['approval'])
    messages.success(request, f'{po.po_number} sent for approval again.')
    return _back(request, po)


# --------------------------------------------------------------------------
# lists and print
# --------------------------------------------------------------------------

@login_required
@merchandising_required
def po_list(request):
    q = request.GET.get('q', '').strip()
    approval = request.GET.get('approval', '')
    supplier_id = request.GET.get('supplier', '')
    pos = SupplierPO.objects.select_related('order', 'order__buyer', 'supplier', 'created_by', 'approved_by') \
        .prefetch_related('lines')
    if supplier_id.isdigit():
        pos = pos.filter(supplier_id=supplier_id)
    if approval in dict(SupplierPO.APPROVAL_CHOICES):
        pos = pos.filter(approval=approval)
    if q:
        pos = pos.filter(Q(po_number__icontains=q) | Q(supplier__supplier_name__icontains=q)
                         | Q(order__project_number__icontains=q) | Q(order__buyer_ref__icontains=q)
                         | Q(pi_no__icontains=q) | Q(lc_no__icontains=q))
    return render(request, 'merchandising/po_list.html', {
        'active': 'merchandising', 'pos': pos, 'q': q, 'approval': approval,
        'approval_choices': SupplierPO.APPROVAL_CHOICES, 'show_prices': can_see_prices(request.user),
        'supplier_id': supplier_id,
        'suppliers': Supplier.objects.filter(merch_pos__isnull=False).distinct().order_by('supplier_name'),
    })


@login_required
@merchandising_required
@require_POST
def supplier_quick_add(request):
    """Adds a supplier to the supplier list from the BOM / Supplier PO steps."""
    form = QuickSupplierForm(request.POST, prefix='ns')
    if form.is_valid():
        supplier = form.save()
        messages.success(request, f'{supplier.supplier_name} added to the supplier list as {supplier.supplier_code}.')
    else:
        messages.error(request, 'Supplier not added: ' + '; '.join(
            f'{form.fields[k].label if k in form.fields else k}: {", ".join(e)}' for k, e in form.errors.items()))
    back = request.POST.get('next', '')
    return redirect(back if back.startswith('/') and not back.startswith('//') else reverse('merchandising:order_list'))


@login_required
def approvals(request):
    """Admin inbox: every supplier PO waiting for approval."""
    admin_required(request.user)
    pos = (SupplierPO.objects.filter(approval='pending').select_related('order', 'order__buyer', 'supplier',
                                                                         'created_by')
           .prefetch_related('lines').order_by('created_at'))
    return render(request, 'merchandising/approvals.html', {'active': 'merchandising', 'pos': pos})


@login_required
@merchandising_required
def po_print(request, po_id):
    """The supplier PO as a printable A4 document (prices for admins only)."""
    po = get_object_or_404(SupplierPO.objects.select_related('order', 'order__buyer', 'supplier', 'created_by',
                                                             'approved_by'), pk=po_id)
    lines = list(po.lines.all())
    return render(request, 'merchandising/po_print.html', {
        'po': po, 'lines': lines, 'show_prices': can_see_prices(request.user),
    })
