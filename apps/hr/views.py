from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib import messages
from django.db.models import Sum, Count, Q, Avg
from django.core.paginator import Paginator
from django.http import JsonResponse, HttpResponse, Http404
from django.urls import reverse
from decimal import InvalidOperation
from django.contrib.auth.models import User
from django.utils import timezone
from datetime import datetime, timedelta, date
from calendar import monthrange
from decimal import Decimal
import json
import csv
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment

from django.db import transaction
from django.views.decorators.http import require_POST

from .models import (
    Employee, Department, Designation, Attendance, Leave, Payroll, ProductionOutput, PieceRateSetting, Loan,
    STANDARD_WORK_HOURS,
)
from .forms import EmployeeForm, AttendanceForm, LeaveForm, PayrollForm, ProductionOutputForm, PieceRateSettingForm, LoanForm, BulkAttendanceForm

# Helper function for role-based access
def is_hr_or_admin(user):
    return user.is_superuser or user.groups.filter(name='HR').exists()


def get_attendance_summary(employee, month, year):
    """Build a day-by-day attendance picture for one employee/month,
    reconciling Attendance records with approved Leave so payroll and
    leave stay in sync:

    - A day with an approved (paid) leave covering it -> paid leave day,
      never counted as absent, even if no Attendance row exists or it
      was previously marked 'absent'.
    - A day with an approved *unpaid* leave covering it -> unpaid leave
      day, which (like an absence) attracts a payroll deduction.
    - A day with no Attendance row and no approved leave -> unexcused
      absence (per company policy: "if no leave is approved, the day
      counts as absent").
    - Future days within the month are not yet counted either way.
    """
    days_in_month = monthrange(year, month)[1]
    first_day = date(year, month, 1)
    last_day = date(year, month, days_in_month)
    today = date.today()
    last_countable_day = min(last_day, today)

    attendance_by_date = {
        a.date: a for a in Attendance.objects.filter(
            employee=employee, date__range=(first_day, last_day)
        )
    }

    leave_by_date = {}
    approved_leaves = Leave.objects.filter(
        employee=employee, status='approved',
        start_date__lte=last_day, end_date__gte=first_day,
    )
    for leave in approved_leaves:
        d = max(leave.start_date, first_day)
        end = min(leave.end_date, last_day)
        while d <= end:
            leave_by_date[d] = leave
            d += timedelta(days=1)

    days_present = 0
    days_late = 0
    days_half_day = 0
    days_paid_leave = 0
    days_unpaid_leave = 0
    days_absent = 0
    total_overtime_hours = Decimal('0')

    d = first_day
    while d <= last_countable_day:
        attendance = attendance_by_date.get(d)
        leave = leave_by_date.get(d)

        if attendance:
            total_overtime_hours += attendance.overtime_hours or 0

        if leave is not None:
            # An approved leave covering this day always wins - that's
            # the leave/payroll sync the policy requires.
            if leave.is_paid:
                days_paid_leave += 1
            else:
                days_unpaid_leave += 1
        elif attendance:
            if attendance.status == 'present':
                days_present += 1
            elif attendance.status == 'late':
                days_present += 1
                days_late += 1
            elif attendance.status == 'half_day':
                days_half_day += 1
            elif attendance.status == 'holiday':
                pass
            elif attendance.status == 'leave':
                # Marked as leave but no matching approved Leave record
                # (e.g. it was later rejected/cancelled) - treat as absent.
                days_absent += 1
            else:  # 'absent'
                days_absent += 1
        else:
            # No attendance recorded and no approved leave -> absent.
            days_absent += 1

        d += timedelta(days=1)

    return {
        'days_in_month': days_in_month,
        'days_present': days_present,
        'days_late': days_late,
        'days_half_day': days_half_day,
        'days_paid_leave': days_paid_leave,
        'days_unpaid_leave': days_unpaid_leave,
        'days_absent': days_absent,
        'deduction_days': days_absent + days_unpaid_leave,
        'total_overtime_hours': total_overtime_hours,
    }


@login_required
@user_passes_test(is_hr_or_admin)
def hr_dashboard(request):
    """HR Dashboard Overview"""
    context = {
        'active': 'hr',
        'page_title': 'HR Dashboard',
    }

    # Employee Statistics
    context['total_employees'] = Employee.objects.filter(is_active=True).count()
    context['total_departments'] = Department.objects.count()
    context['total_designations'] = Designation.objects.count()

    # Employee by category
    context['production_staff'] = Employee.objects.filter(
        is_active=True,
        skill_category__in=['cutting', 'stitching', 'finishing', 'washing', 'qc']
    ).count()
    context['supervisors'] = Employee.objects.filter(skill_category='supervisor', is_active=True).count()
    context['management'] = Employee.objects.filter(skill_category='management', is_active=True).count()

    # Gender distribution
    context['male_employees'] = Employee.objects.filter(gender='male', is_active=True).count()
    context['female_employees'] = Employee.objects.filter(gender='female', is_active=True).count()

    # Today's attendance
    today = date.today()
    context['today_attendance'] = Attendance.objects.filter(date=today).count()
    context['today_present'] = Attendance.objects.filter(date=today, status='present').count()
    context['today_absent'] = Attendance.objects.filter(date=today, status='absent').count()
    context['today_late'] = Attendance.objects.filter(date=today, is_late=True).count()

    # Leave Statistics
    context['pending_leaves'] = Leave.objects.filter(status='pending').count()
    context['approved_leaves'] = Leave.objects.filter(status='approved').count()

    # Monthly Payroll Summary (anything generated for this month, whatever its stage)
    current_month = date.today().month
    current_year = date.today().year
    payrolls = Payroll.objects.filter(month=current_month, year=current_year).exclude(status='cancelled')
    context['monthly_payroll_total'] = payrolls.aggregate(total=Sum('net_payable'))['total'] or 0
    context['monthly_payroll_count'] = payrolls.count()

    # Recent Activities
    context['recent_employees'] = Employee.objects.order_by('-created_at')[:5]
    context['recent_leaves'] = Leave.objects.order_by('-created_at')[:5]
    context['recent_attendances'] = Attendance.objects.order_by('-date')[:5]

    # Chart Data - Monthly Hiring, last 6 months (wrapping into last year in Jan-May)
    monthly_hiring, months = [], []
    for i in range(5, -1, -1):
        month = date.today().month - i
        year = date.today().year
        if month <= 0:
            month += 12
            year -= 1
        monthly_hiring.append(Employee.objects.filter(joining_date__month=month, joining_date__year=year).count())
        months.append(date(year, month, 1).strftime('%B'))
    context['monthly_hiring'] = monthly_hiring
    context['months'] = json.dumps(months)

    # Chart Data - Attendance Rate Last 7 Days
    attendance_rate = []
    for i in range(6, -1, -1):
        day = date.today() - timedelta(days=i)
        total = Employee.objects.filter(is_active=True).count()
        present = Attendance.objects.filter(date=day, status='present').count()
        rate = (present / total * 100) if total > 0 else 0
        attendance_rate.append(rate)
    context['attendance_rate'] = attendance_rate
    context['attendance_days'] = [(date.today() - timedelta(days=i)).strftime('%a') for i in range(6, -1, -1)]

    return render(request, 'hr/dashboard.html', context)

@login_required
@user_passes_test(is_hr_or_admin)
def employee_list(request):
    """List all employees"""
    employees = Employee.objects.select_related('department', 'designation').all()

    # Filter by department
    department = request.GET.get('department')
    if department:
        employees = employees.filter(department_id=department)

    # Filter by skill
    skill = request.GET.get('skill')
    if skill:
        employees = employees.filter(skill_category=skill)

    # Search
    search = request.GET.get('search')
    if search:
        employees = employees.filter(
            Q(full_name__icontains=search) |
            Q(employee_id__icontains=search) |
            Q(phone_number__icontains=search)
        )

    # Pagination
    paginator = Paginator(employees, 20)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    context = {
        'active': 'hr',
        'page_title': 'Employee List',
        'employees': page_obj,
        'departments': Department.objects.all(),
        'skill_categories': Employee.SKILL_CATEGORIES,
        'current_department': department,
        'current_skill': skill,
        'search': search,
    }
    return render(request, 'hr/employee_list.html', context)

@login_required
@user_passes_test(is_hr_or_admin)
def employee_detail(request, pk):
    """Employee details view"""
    employee = get_object_or_404(Employee, pk=pk)

    # Get attendance for last 30 days
    last_30_days = date.today() - timedelta(days=30)
    recent_attendance = Attendance.objects.filter(employee=employee, date__gte=last_30_days).order_by('-date')[:30]

    # Get leaves
    leaves = Leave.objects.filter(employee=employee).order_by('-start_date')[:10]

    # Get payroll history
    payrolls = Payroll.objects.filter(employee=employee).order_by('-year', '-month')[:6]

    # Get production outputs
    productions = ProductionOutput.objects.filter(employee=employee).order_by('-date')[:10]

    context = {
        'active': 'hr',
        'page_title': f'Employee Details - {employee.full_name}',
        'employee': employee,
        'recent_attendance': recent_attendance,
        'leaves': leaves,
        'payrolls': payrolls,
        'productions': productions,
    }
    return render(request, 'hr/employee_detail.html', context)

@login_required
@user_passes_test(is_hr_or_admin)
def add_employee(request):
    """Add new employee"""
    if request.method == 'POST':
        form = EmployeeForm(request.POST, request.FILES)
        if form.is_valid():
            employee = form.save(commit=False)
            employee.created_by = request.user
            employee.save()

            # Optional login account - only with a password that's actually
            # been entered (never a built-in default).
            password = request.POST.get('password', '')
            if request.POST.get('create_user'):
                if len(password) < 8 or password != request.POST.get('confirm_password', ''):
                    messages.warning(request, "Employee saved, but no login was created: enter the same password "
                                              "(at least 8 characters) twice to create one.")
                else:
                    user = User.objects.create_user(username=employee.employee_id.lower(), password=password,
                                                    email=employee.email)
                    employee.user = user
                    employee.save(update_fields=['user'])

            messages.success(request, f'Employee {employee.full_name} added successfully!')
            return redirect('hr:employee_detail', pk=employee.pk)
    else:
        form = EmployeeForm()

    context = {
        'active': 'hr',
        'page_title': 'Add Employee',
        'form': form,
    }
    return render(request, 'hr/employee_form.html', context)

@login_required
@user_passes_test(is_hr_or_admin)
def edit_employee(request, pk):
    """Edit employee"""
    employee = get_object_or_404(Employee, pk=pk)
    if request.method == 'POST':
        form = EmployeeForm(request.POST, request.FILES, instance=employee)
        if form.is_valid():
            form.save()
            messages.success(request, f'Employee {employee.full_name} updated successfully!')
            return redirect('hr:employee_detail', pk=employee.pk)
    else:
        form = EmployeeForm(instance=employee)

    context = {
        'active': 'hr',
        'page_title': 'Edit Employee',
        'form': form,
        'employee': employee,
    }
    return render(request, 'hr/employee_form.html', context)

@login_required
@user_passes_test(is_hr_or_admin)
def delete_employee(request, pk):
    """Delete employee (soft delete)"""
    employee = get_object_or_404(Employee, pk=pk)
    if request.method == 'POST':
        employee.is_active = False
        employee.save()
        messages.success(request, f'Employee {employee.full_name} deactivated successfully!')
        return redirect('hr:employee_list')

    context = {
        'employee': employee,
    }
    return render(request, 'hr/employee_confirm_delete.html', context)
@login_required
@user_passes_test(is_hr_or_admin)
def attendance_view(request):
    """
    Daily attendance register: every active employee on one screen for the
    chosen day - status, check-in / check-out and overtime - saved in one go.
    Days covered by approved leave are shown but not editable here.
    """
    raw_date = request.GET.get('date') or request.POST.get('date')
    try:
        day = datetime.strptime(raw_date, '%Y-%m-%d').date() if raw_date else date.today()
    except ValueError:
        day = date.today()
    department_id = request.GET.get('department') or request.POST.get('department') or ''

    employees = Employee.objects.filter(is_active=True).select_related('department', 'designation')
    if department_id:
        employees = employees.filter(department_id=department_id)
    employees = list(employees.order_by('department__name', 'employee_id'))

    existing = {a.employee_id: a for a in Attendance.objects.filter(date=day, employee__in=employees)}
    on_leave = {}
    for leave in Leave.objects.filter(status='approved', start_date__lte=day, end_date__gte=day,
                                      employee__in=employees):
        on_leave[leave.employee_id] = leave

    if request.method == 'POST':
        def _time(value):
            try:
                return datetime.strptime(value, '%H:%M').time() if value else None
            except ValueError:
                return None

        saved = 0
        with transaction.atomic():
            for employee in employees:
                if employee.pk in on_leave:
                    continue  # approved leave already decides this day
                status = request.POST.get(f'status_{employee.pk}', '')
                if status not in dict(Attendance.STATUS_CHOICES):
                    continue  # left blank - not marked
                record = existing.get(employee.pk) or Attendance(employee=employee, date=day)
                record.status = status
                record.check_in_time = _time(request.POST.get(f'in_{employee.pk}', ''))
                record.check_out_time = _time(request.POST.get(f'out_{employee.pk}', ''))
                if status in ('absent', 'holiday', 'leave'):
                    record.check_in_time = record.check_out_time = None
                raw_ot = request.POST.get(f'ot_{employee.pk}', '').strip()
                try:
                    record.overtime_hours = Decimal(raw_ot) if raw_ot else Decimal('0')
                except InvalidOperation:
                    record.overtime_hours = Decimal('0')
                if not raw_ot and record.worked_hours_from_times:
                    # Suggest overtime from the times: anything past a standard day.
                    extra = record.worked_hours_from_times - STANDARD_WORK_HOURS
                    record.overtime_hours = max(Decimal('0'), (extra * 2).quantize(Decimal('1')) / 2)
                record.remarks = request.POST.get(f'remarks_{employee.pk}', '').strip()
                record.marked_by = request.user
                record.save()
                saved += 1
        messages.success(request, f'Attendance saved for {saved} employee(s) on {day:%d %b %Y}.')
        url = f"{reverse('hr:attendance_view')}?date={day:%Y-%m-%d}"
        if department_id:
            url += f"&department={department_id}"
        return redirect(url)

    rows = []
    counts = {'present': 0, 'late': 0, 'absent': 0, 'half_day': 0, 'leave': 0, 'holiday': 0, 'unmarked': 0}
    for employee in employees:
        record = existing.get(employee.pk)
        leave = on_leave.get(employee.pk)
        if leave:
            counts['leave'] += 1
        elif record:
            counts[record.status] = counts.get(record.status, 0) + 1
        else:
            counts['unmarked'] += 1
        rows.append({'employee': employee, 'record': record, 'leave': leave})

    context = {
        'active': 'hr',
        'page_title': 'Daily Attendance',
        'day': day,
        'previous_day': day - timedelta(days=1),
        'next_day': day + timedelta(days=1),
        'is_future': day > date.today(),
        'rows': rows,
        'counts': counts,
        'statuses': [s for s in Attendance.STATUS_CHOICES if s[0] != 'leave'],
        'departments': Department.objects.all(),
        'current_department': department_id,
    }
    return render(request, 'hr/attendance.html', context)
@login_required
@user_passes_test(is_hr_or_admin)
def bulk_attendance(request):
    """Bulk marking now lives on the daily register ("Mark all present")."""
    return redirect('hr:attendance_view')
@login_required
@user_passes_test(is_hr_or_admin)
def leave_requests(request):
    """Leave requests - pending first, approved / rejected from the list itself."""
    leaves = Leave.objects.select_related('employee', 'employee__department', 'approved_by').order_by('-created_at')
    status = request.GET.get('status', 'pending')
    if status:
        leaves = leaves.filter(status=status)
    leaves = list(leaves)
    for leave in leaves:
        if leave.status == 'pending':
            leave.remaining = Leave.remaining_balance(leave.employee, leave.leave_type, leave.start_date.year,
                                                      exclude_pk=leave.pk)
            leave.enough_balance = leave.remaining is None or leave.total_days <= leave.remaining

    context = {
        'active': 'hr',
        'page_title': 'Leave Requests',
        'leaves': leaves,
        'current_status': status,
        'pending_count': Leave.objects.filter(status='pending').count(),
        'statuses': Leave.STATUS_CHOICES,
    }
    return render(request, 'hr/leave_requests.html', context)

@login_required
@user_passes_test(is_hr_or_admin)
def apply_leave(request):
    """Apply for leave"""
    if request.method == 'POST':
        form = LeaveForm(request.POST)
        if form.is_valid():
            leave = form.save(commit=False)
            leave.save()
            messages.success(request, 'Leave request submitted successfully!')
            return redirect('hr:leave_requests')
    else:
        form = LeaveForm()

    current_year = date.today().year
    employee_balances = {
        str(emp.id): emp.leave_balance(current_year)
        for emp in Employee.objects.filter(is_active=True)
    }

    context = {
        'active': 'hr',
        'page_title': 'Apply for Leave',
        'form': form,
        'employee_balances_json': json.dumps(employee_balances),
        'current_year': current_year,
    }
    return render(request, 'hr/leave_form.html', context)

@login_required
@user_passes_test(is_hr_or_admin)
def approve_leave(request, pk):
    """Approve or reject leave request"""
    leave = get_object_or_404(Leave, pk=pk)
    if request.method == 'POST':
        action = request.POST.get('action')
        back = redirect(f"{reverse('hr:leave_requests')}?status={request.POST.get('return_status', 'pending')}")
        if action == 'approve' and leave.status != 'pending':
            messages.error(request, f"This leave is already {leave.get_status_display().lower()}.")
            return back
        if action == 'approve':
            remaining = Leave.remaining_balance(leave.employee, leave.leave_type, leave.start_date.year,
                                                exclude_pk=leave.pk)
            if remaining is not None and leave.total_days > remaining:
                messages.error(request, f"Can't approve: {leave.employee.full_name} has only {remaining} day(s) of "
                                        f"{leave.get_leave_type_display()} left this year.")
                return back
            leave.status = 'approved'
            leave.approved_by = request.user
            leave.approved_date = date.today()
            leave.save()

            # Sync attendance for the leave period so payroll never
            # counts these days as unexcused absences.
            tag = f'leave#{leave.pk}'
            d = leave.start_date
            while d <= leave.end_date:
                Attendance.objects.update_or_create(
                    employee=leave.employee, date=d,
                    defaults={
                        'status': 'leave',
                        'remarks': f'On approved {leave.get_leave_type_display()} ({tag})',
                        'marked_by': request.user,
                    }
                )
                d += timedelta(days=1)
            messages.success(request, f'Leave approved for {leave.employee.full_name} - attendance updated for {leave.total_days} day(s).')
        elif action == 'reject':
            tag = f'leave#{leave.pk}'
            leave.status = 'rejected'
            leave.save()
            # If attendance was already synced to 'leave' for this
            # request (e.g. previously approved, now being corrected),
            # revert those days back to absent.
            Attendance.objects.filter(
                employee=leave.employee, date__range=(leave.start_date, leave.end_date),
                status='leave', remarks__icontains=f'({tag})'
            ).update(status='absent', remarks='Leave request rejected')
            messages.warning(request, f'Leave for {leave.employee.full_name} rejected.')
        return back

    context = {
        'leave': leave,
        'balance': leave.employee.leave_balance(leave.start_date.year).get(leave.leave_type),
    }
    return render(request, 'hr/approve_leave.html', context)
@login_required
@user_passes_test(is_hr_or_admin)
def payroll_list(request):
    """
    Payroll, one month at a time: who's in it, the totals, and the next
    step - Approve the month, then Mark Paid (which records the salary total
    in Accounts and takes it out of the Cash Book).
    """
    latest = Payroll.objects.order_by('-year', '-month').values('year', 'month').first()
    try:
        month = int(request.GET.get('month') or (latest['month'] if latest else date.today().month))
        year = int(request.GET.get('year') or (latest['year'] if latest else date.today().year))
    except (TypeError, ValueError):
        month, year = date.today().month, date.today().year

    payrolls = Payroll.objects.filter(month=month, year=year).select_related(
        'employee', 'employee__department', 'salary_cost').order_by('employee__employee_id')
    active = [p for p in payrolls if p.status != 'cancelled']
    statuses = {p.status for p in active}
    periods = (Payroll.objects.values_list('year', 'month').distinct().order_by('-year', '-month'))

    context = {
        'active': 'hr',
        'page_title': 'Payroll',
        'payrolls': payrolls,
        'month': month,
        'year': year,
        'period_label': date(year, month, 1).strftime('%B %Y'),
        'periods': [(y, m, date(y, m, 1).strftime('%B %Y')) for y, m in periods],
        'total_net': sum((p.net_payable for p in active), Decimal('0')),
        'total_earnings': sum((p.total_earnings for p in active), Decimal('0')),
        'total_deductions': sum((p.total_deductions for p in active), Decimal('0')),
        'count': len(active),
        'can_approve': 'processed' in statuses,
        'can_pay': 'approved' in statuses,
        'all_paid': bool(active) and statuses == {'paid'},
        'salary_cost': next((p.salary_cost for p in active if p.salary_cost_id), None),
        'today': date.today(),
    }
    return render(request, 'hr/payroll_list.html', context)


def _month_from_post(request):
    try:
        return int(request.POST['month']), int(request.POST['year'])
    except (KeyError, ValueError):
        raise Http404


@login_required
@user_passes_test(lambda u: u.is_superuser)
@require_POST
def approve_payroll_month(request):
    """Approve every processed payroll of the month - after this it can't be regenerated."""
    month, year = _month_from_post(request)
    updated = Payroll.objects.filter(month=month, year=year, status='processed').update(
        status='approved', approved_by=request.user, approved_at=timezone.now())
    messages.success(request, f'Approved payroll for {updated} employee(s) for {date(year, month, 1):%B %Y}.')
    return redirect(f"{reverse('hr:payroll_list')}?month={month}&year={year}")


@login_required
@user_passes_test(lambda u: u.is_superuser)
@require_POST
def pay_payroll_month(request):
    """
    Mark the month's approved payroll as paid. The net total is recorded in
    Accounts as one overall Cost ("Salaries & Wages"), which takes the money
    out of the Cash Book.
    """
    from apps.accounts import services as accounts_services
    from apps.accounts.models import Cost

    month, year = _month_from_post(request)
    paid_by = request.POST.get('paid_by') if request.POST.get('paid_by') in ('cash', 'bank') else 'bank'
    try:
        payment_date = datetime.strptime(request.POST.get('payment_date', ''), '%Y-%m-%d').date()
    except ValueError:
        payment_date = date.today()
    bank_name = request.POST.get('bank_name', '').strip() if paid_by == 'bank' else ''
    reference = request.POST.get('reference', '').strip()
    label = date(year, month, 1).strftime('%B %Y')
    url = f"{reverse('hr:payroll_list')}?month={month}&year={year}"

    with transaction.atomic():
        payrolls = list(Payroll.objects.select_for_update().filter(month=month, year=year, status='approved'))
        if not payrolls:
            messages.error(request, f'No approved payroll to pay for {label} - approve it first.')
            return redirect(url)
        total = sum((p.net_payable for p in payrolls), Decimal('0'))
        cost = accounts_services.record_cost(Cost(
            cost_type='salaries', cost_date=payment_date, amount=total,
            description=f"Salaries & wages - {label} ({len(payrolls)} employees)",
            paid_by=paid_by, bank_name=bank_name, reference=reference,
        ), user=request.user)
        Payroll.objects.filter(pk__in=[p.pk for p in payrolls]).update(
            status='paid', payment_date=payment_date, salary_cost=cost,
            payment_method=paid_by, bank_transaction_id=reference)
    messages.success(request, f'{label} payroll paid: {len(payrolls)} employee(s), BDT {total:,.2f} recorded in '
                              f'Accounts (Salaries) and taken out of the Cash Book.')
    return redirect(url)


@login_required
@user_passes_test(is_hr_or_admin)
def payslips(request):
    """Printable payslips for a month - everyone, or one employee (?employee=<pk>)."""
    try:
        month, year = int(request.GET['month']), int(request.GET['year'])
    except (KeyError, ValueError):
        raise Http404
    payrolls = Payroll.objects.filter(month=month, year=year).exclude(status='cancelled').select_related(
        'employee', 'employee__department', 'employee__designation').order_by('employee__employee_id')
    if request.GET.get('employee'):
        payrolls = payrolls.filter(employee_id=request.GET['employee'])
    if not payrolls:
        raise Http404
    return render(request, 'hr/payslips.html', {
        'payrolls': payrolls,
        'period_label': date(year, month, 1).strftime('%B %Y'),
        'month': month,
        'year': year,
    })

@login_required
@user_passes_test(is_hr_or_admin)
def generate_payroll(request):
    """Generate payroll for employees - simple flow:
    1. HR picks month/year.
    2. Every active employee is listed with their default salary
       (basic + house rent + medical + transport, taken straight from
       the Employee record), plus attendance pulled from Attendance/Leave
       records: days present, days on approved (paid) leave, and days
       absent. Any day with no attendance record and no approved leave
       counts as an unexcused absence and is pre-filled as a deduction.
       Overtime (from logged overtime hours) and a bonus field are also
       editable here. HR can edit any of these before confirming.
    3. On confirm, payroll records are created. If the entered base
       salary amount differs from the default, the difference is
       recorded as an incentive (increase) or deduction (decrease) along
       with the note HR wrote explaining why; absence deduction, overtime
       amount, and bonus are stored as entered.
    """
    current_year = date.today().year
    oldest_year = Payroll.objects.order_by('year').values_list('year', flat=True).first()

    if oldest_year:
        years = range(current_year, oldest_year - 1, -1)
    else:
        years = [current_year]

    if request.method == 'POST' and request.POST.get('step') == 'confirm':
        # Step 2: save the (possibly edited) payroll for each employee
        month = int(request.POST.get('month'))
        year = int(request.POST.get('year'))
        employee_ids = request.POST.getlist('employee_id')

        def _decimal(field_name, default):
            raw = request.POST.get(field_name, '').strip()
            try:
                return Decimal(raw) if raw else default
            except Exception:
                return default

        saved_count = 0
        locked_ids = set(Payroll.objects.filter(month=month, year=year, status__in=['approved', 'paid'])
                         .values_list('employee_id', flat=True))
        skipped_locked = 0
        for emp_id in employee_ids:
            employee = get_object_or_404(Employee, pk=emp_id)
            if employee.pk in locked_ids:
                skipped_locked += 1
                continue

            default_salary = (
                employee.basic_salary + employee.house_rent +
                employee.medical_allowance + employee.transport_allowance
            )

            # Recompute attendance/leave for the month fresh from the
            # source records - this is what keeps payroll and leave in
            # sync, rather than trusting whatever was last rendered.
            summary = get_attendance_summary(employee, month, year)
            per_day_rate = (default_salary / summary['days_in_month']) if summary['days_in_month'] else Decimal('0')
            suggested_absence_deduction = (per_day_rate * summary['deduction_days']).quantize(Decimal('0.01'))
            suggested_overtime_amount = (employee.overtime_hourly_rate * summary['total_overtime_hours']).quantize(Decimal('0.01'))

            salary_amount = _decimal(f'salary_{emp_id}', default_salary)
            absence_deduction = _decimal(f'absence_deduction_{emp_id}', suggested_absence_deduction)
            overtime_amount = _decimal(f'overtime_amount_{emp_id}', suggested_overtime_amount)
            bonus = _decimal(f'bonus_{emp_id}', Decimal('0'))

            remarks = request.POST.get(f'remarks_{emp_id}', '').strip()
            difference = salary_amount - default_salary

            incentives = difference if difference > 0 else Decimal('0')
            other_deductions = abs(difference) if difference < 0 else Decimal('0')

            payroll, created = Payroll.objects.update_or_create(
                employee=employee,
                month=month,
                year=year,
                defaults={
                    'basic_pay': employee.basic_salary,
                    'house_rent': employee.house_rent,
                    'medical_allowance': employee.medical_allowance,
                    'transport_allowance': employee.transport_allowance,
                    'incentives': incentives,
                    'other_deductions': other_deductions,
                    'overtime_amount': overtime_amount,
                    'bonus': bonus,
                    'absence_deduction': absence_deduction,
                    'total_working_days': summary['days_in_month'],
                    'days_present': summary['days_present'],
                    'days_absent': summary['deduction_days'],
                    'days_late': summary['days_late'],
                    'total_overtime_hours': summary['total_overtime_hours'],
                    'remarks': remarks,
                    'status': 'processed',
                    'generated_by': request.user,
                }
            )
            payroll.calculate_totals()
            payroll.save()
            saved_count += 1

        label = date(year, month, 1).strftime('%B %Y')
        messages.success(request, f'Payroll generated for {saved_count} employee(s) for {label}.')
        if skipped_locked:
            messages.warning(request, f'{skipped_locked} employee(s) already have approved or paid payroll for '
                                      f'{label} - left unchanged.')
        return redirect(f"{reverse('hr:payroll_list')}?month={month}&year={year}")

    elif request.method == 'POST':
        # Step 1: month/year chosen - show the editable preview
        month = int(request.POST.get('month'))
        year = int(request.POST.get('year'))

        employees = Employee.objects.filter(is_active=True).select_related('department', 'designation')

        employee_rows = []
        for employee in employees:
            default_salary = (
                employee.basic_salary + employee.house_rent +
                employee.medical_allowance + employee.transport_allowance
            )
            summary = get_attendance_summary(employee, month, year)
            per_day_rate = (default_salary / summary['days_in_month']) if summary['days_in_month'] else Decimal('0')
            suggested_absence_deduction = (per_day_rate * summary['deduction_days']).quantize(Decimal('0.01'))
            suggested_overtime_amount = (employee.overtime_hourly_rate * summary['total_overtime_hours']).quantize(Decimal('0.01'))

            employee_rows.append({
                'employee': employee,
                'basic_salary': employee.basic_salary,
                'house_rent': employee.house_rent,
                'medical_allowance': employee.medical_allowance,
                'transport_allowance': employee.transport_allowance,
                'default_salary': default_salary,
                'attendance': summary,
                'absence_deduction': suggested_absence_deduction,
                'overtime_amount': suggested_overtime_amount,
                'bonus': Decimal('0'),
            })

        # Warn if payroll already exists for this month/year (draft/processed will be overwritten)
        existing_count = Payroll.objects.filter(month=month, year=year).exclude(
            status__in=['approved', 'paid']).count()
        locked_count = Payroll.objects.filter(month=month, year=year, status__in=['approved', 'paid']).count()

        context = {
            'active': 'hr',
            'page_title': 'Generate Payroll - Review',
            'month': month,
            'year': year,
            'employee_rows': employee_rows,
            'existing_count': existing_count,
            'locked_count': locked_count,
        }
        return render(request, 'hr/generate_payroll_preview.html', context)

    # GET: show the month/year selection form
    context = {
        'active': 'hr',
        'page_title': 'Generate Payroll',
        'months': range(1, 13),
        'current_year': date.today().year,
        'years': years,
    }
    return render(request, 'hr/generate_payroll.html', context)
@login_required
@user_passes_test(is_hr_or_admin)
def download_payroll_template(request):
    """Download an Excel template pre-filled with every active employee's
    default salary breakdown, attendance-based absence deduction, and
    suggested overtime for the chosen month/year. HR edits the
    'Salary Amount', 'Absence Deduction', 'Overtime Amount', 'Bonus' and
    'Note' columns and re-uploads the file."""
    month = request.GET.get('month', '')
    year = request.GET.get('year', '')

    wb = Workbook()
    sheet = wb.active
    sheet.title = 'Payroll'

    headers = ['Employee ID', 'Name', 'Department', 'Basic', 'House Rent',
               'Medical', 'Transport', 'Default Salary', 'Days Present',
               'Days Absent (incl. unpaid leave)', 'Days Paid Leave',
               'Suggested Absence Deduction', 'Salary Amount',
               'Absence Deduction', 'Overtime Amount', 'Bonus', 'Note']
    sheet.append(headers)

    header_font = Font(bold=True, color='FFFFFF')
    header_fill = PatternFill('solid', start_color='4472C4')
    for col_num in range(1, len(headers) + 1):
        cell = sheet.cell(row=1, column=col_num)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal='center')

    employees = Employee.objects.filter(is_active=True).select_related('department').order_by('employee_id')
    try:
        month_int = int(month)
        year_int = int(year)
    except (TypeError, ValueError):
        month_int = year_int = None

    for employee in employees:
        default_salary = (
            employee.basic_salary + employee.house_rent +
            employee.medical_allowance + employee.transport_allowance
        )

        if month_int and year_int:
            summary = get_attendance_summary(employee, month_int, year_int)
            per_day_rate = (default_salary / summary['days_in_month']) if summary['days_in_month'] else Decimal('0')
            suggested_absence_deduction = (per_day_rate * summary['deduction_days']).quantize(Decimal('0.01'))
            suggested_overtime_amount = (employee.overtime_hourly_rate * summary['total_overtime_hours']).quantize(Decimal('0.01'))
        else:
            summary = {'days_present': 0, 'deduction_days': 0, 'days_paid_leave': 0}
            suggested_absence_deduction = Decimal('0')
            suggested_overtime_amount = Decimal('0')

        sheet.append([
            employee.employee_id,
            employee.full_name,
            employee.department.name if employee.department else '',
            float(employee.basic_salary),
            float(employee.house_rent),
            float(employee.medical_allowance),
            float(employee.transport_allowance),
            float(default_salary),
            summary['days_present'],
            summary['deduction_days'],
            summary['days_paid_leave'],
            float(suggested_absence_deduction),
            float(default_salary),
            float(suggested_absence_deduction),
            float(suggested_overtime_amount),
            0,
            '',
        ])

    widths = {'A': 14, 'B': 22, 'C': 16, 'D': 10, 'E': 10, 'F': 10, 'G': 10,
              'H': 13, 'I': 11, 'J': 13, 'K': 11, 'L': 13, 'M': 13, 'N': 14,
              'O': 14, 'P': 10, 'Q': 32}
    for col, width in widths.items():
        sheet.column_dimensions[col].width = width

    # Lock the calculated/reference columns so HR can't accidentally edit them,
    # while leaving Salary Amount, Absence Deduction, Overtime Amount,
    # Bonus, and Note open for editing.
    sheet.protection.sheet = True
    sheet.protection.password = ''
    locked_cols = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H', 'I', 'J', 'K', 'L']
    editable_cols = ['M', 'N', 'O', 'P', 'Q']
    for row_num in range(1, sheet.max_row + 1):
        for col_letter in locked_cols:
            sheet[f'{col_letter}{row_num}'].protection = sheet[f'{col_letter}{row_num}'].protection.copy(locked=True)
        for col_letter in editable_cols:
            sheet[f'{col_letter}{row_num}'].protection = sheet[f'{col_letter}{row_num}'].protection.copy(locked=False)

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    filename = f'payroll_template_{month}_{year}.xlsx'
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    wb.save(response)
    return response


@login_required
@user_passes_test(is_hr_or_admin)
def upload_payroll_excel(request):
    """Read an uploaded, filled-in payroll template and show the same
    review/confirm screen used by the manual flow, pre-populated with the
    amounts and notes from the spreadsheet."""
    if request.method != 'POST':
        return redirect('hr:generate_payroll')

    month = request.POST.get('month')
    year = request.POST.get('year')
    excel_file = request.FILES.get('excel_file')

    if not month or not year:
        messages.error(request, 'Please select month and year before uploading.')
        return redirect('hr:generate_payroll')

    if not excel_file:
        messages.error(request, 'Please choose an Excel file to upload.')
        return redirect('hr:generate_payroll')

    month = int(month)
    year = int(year)

    try:
        wb = load_workbook(excel_file, data_only=True)
        sheet = wb.active
    except Exception:
        messages.error(request, 'Could not read that file. Please upload a valid .xlsx file (use the downloaded template).')
        return redirect('hr:generate_payroll')

    employee_rows = []
    skipped_ids = []
    seen_ids = set()

    for row in sheet.iter_rows(min_row=2, values_only=True):
        if not row or row[0] in (None, ''):
            continue

        employee_id = str(row[0]).strip()
        if employee_id in seen_ids:
            continue
        seen_ids.add(employee_id)

        employee = Employee.objects.filter(
            employee_id=employee_id, is_active=True
        ).select_related('department').first()

        if not employee:
            skipped_ids.append(employee_id)
            continue

        # Always recompute the default and attendance summary from the
        # live Employee/Attendance/Leave records - never trust the
        # reference/breakdown columns in the uploaded file, only the
        # employee_id and the editable Salary Amount / Absence Deduction /
        # Overtime Amount / Bonus / Note columns.
        default_salary = (
            employee.basic_salary + employee.house_rent +
            employee.medical_allowance + employee.transport_allowance
        )
        summary = get_attendance_summary(employee, month, year)
        per_day_rate = (default_salary / summary['days_in_month']) if summary['days_in_month'] else Decimal('0')
        suggested_absence_deduction = (per_day_rate * summary['deduction_days']).quantize(Decimal('0.01'))
        suggested_overtime_amount = (employee.overtime_hourly_rate * summary['total_overtime_hours']).quantize(Decimal('0.01'))

        def _cell_decimal(index, default):
            value = row[index] if len(row) > index else None
            try:
                return Decimal(str(value)) if value not in (None, '') else default
            except Exception:
                return default

        entered_salary = _cell_decimal(12, default_salary)
        entered_absence_deduction = _cell_decimal(13, suggested_absence_deduction)
        entered_overtime_amount = _cell_decimal(14, suggested_overtime_amount)
        entered_bonus = _cell_decimal(15, Decimal('0'))

        remarks = str(row[16]).strip() if len(row) > 16 and row[16] not in (None, '') else ''

        employee_rows.append({
            'employee': employee,
            'basic_salary': employee.basic_salary,
            'house_rent': employee.house_rent,
            'medical_allowance': employee.medical_allowance,
            'transport_allowance': employee.transport_allowance,
            'default_salary': default_salary,
            'entered_salary': entered_salary,
            'attendance': summary,
            'absence_deduction': entered_absence_deduction,
            'overtime_amount': entered_overtime_amount,
            'bonus': entered_bonus,
            'remarks': remarks,
        })

    if not employee_rows:
        messages.error(request, 'No valid employee rows were found in that file.')
        return redirect('hr:generate_payroll')

    if skipped_ids:
        messages.warning(
            request,
            f"Skipped unknown or inactive employee ID(s): {', '.join(skipped_ids)}"
        )

    existing_count = Payroll.objects.filter(month=month, year=year).count()

    context = {
        'active': 'hr',
        'page_title': 'Generate Payroll - Review',
        'month': month,
        'year': year,
        'employee_rows': employee_rows,
        'existing_count': existing_count,
        'source': 'excel',
    }
    return render(request, 'hr/generate_payroll_preview.html', context)

@login_required
@user_passes_test(is_hr_or_admin)
def production_tracking(request):
    """Production output tracking"""
    productions = ProductionOutput.objects.select_related('employee').all().order_by('-date')

    # Date filter
    from_date = request.GET.get('from_date')
    to_date = request.GET.get('to_date')
    if from_date and to_date:
        productions = productions.filter(date__gte=from_date, date__lte=to_date)

    # Style filter
    style = request.GET.get('style')
    if style:
        productions = productions.filter(style_number=style)

    # Summary statistics
    totals = productions.aggregate(
        produced=Sum('quantity_produced'), defective=Sum('defective_quantity'), rejected=Sum('rejected_quantity'))
    total_quantity = totals['produced'] or 0
    total_defective = totals['defective'] or 0
    # quality_rate is calculated per row, so work the overall rate out from the totals.
    good = total_quantity - total_defective - (totals['rejected'] or 0)
    avg_quality = (good / total_quantity * 100) if total_quantity else 0

    context = {
        'active': 'hr',
        'page_title': 'Production Tracking',
        'productions': productions,
        'total_quantity': total_quantity,
        'total_defective': total_defective,
        'avg_quality': avg_quality,
        'styles': ProductionOutput.objects.values_list('style_number', flat=True).distinct(),
    }
    return render(request, 'hr/production_tracking.html', context)

@login_required
@user_passes_test(is_hr_or_admin)
def export_attendance_csv(request):
    """Export attendance data to CSV"""
    date_filter = request.GET.get('date', date.today())
    if isinstance(date_filter, str):
        date_filter = datetime.strptime(date_filter, '%Y-%m-%d').date()

    attendances = Attendance.objects.filter(date=date_filter).select_related('employee')

    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="attendance_{date_filter}.csv"'

    writer = csv.writer(response)
    writer.writerow(['Employee ID', 'Name', 'Department', 'Check In', 'Check Out', 'Status', 'Working Hours', 'Overtime'])

    for attendance in attendances:
        writer.writerow([
            attendance.employee.employee_id,
            attendance.employee.full_name,
            attendance.employee.department.name if attendance.employee.department else '',
            attendance.check_in_time,
            attendance.check_out_time,
            attendance.get_status_display(),
            attendance.working_hours,
            attendance.overtime_hours,
        ])

    return response

@login_required
@user_passes_test(is_hr_or_admin)
def department_list(request):
    """Department management"""
    departments = Department.objects.prefetch_related('designations', 'employees').all()

    context = {
        'active': 'hr',
        'page_title': 'Departments',
        'departments': departments,
    }
    return render(request, 'hr/department_list.html', context)

def _department_from_post(request, department=None):
    name = request.POST.get('name', '').strip()
    code = request.POST.get('code', '').strip().upper()
    if not name or not code:
        return None, 'Name and code are required.'
    clash = Department.objects.filter(code=code)
    if department:
        clash = clash.exclude(pk=department.pk)
    if clash.exists():
        return None, f'Another department already uses code "{code}".'
    department = department or Department()
    department.name, department.code = name, code
    department.hod = request.POST.get('hod', '').strip()
    department.description = request.POST.get('description', '').strip()
    department.save()
    return department, None


@login_required
@user_passes_test(is_hr_or_admin)
def edit_department(request, pk):
    department = get_object_or_404(Department, pk=pk)
    if request.method == 'POST':
        saved, error = _department_from_post(request, department)
        if error:
            messages.error(request, error)
        else:
            messages.success(request, f'Department "{saved.name}" updated.')
            return redirect('hr:department_list')
    return render(request, 'hr/department_form.html', {
        'active': 'hr', 'page_title': 'Edit Department', 'department': department,
    })


@login_required
@user_passes_test(is_hr_or_admin)
@require_POST
def delete_department(request, pk):
    department = get_object_or_404(Department, pk=pk)
    if department.employees.exists():
        messages.error(request, f'"{department.name}" still has {department.employees.count()} employee(s) - '
                                'move them to another department first.')
    else:
        name = department.name
        department.delete()
        messages.success(request, f'Department "{name}" deleted.')
    return redirect('hr:department_list')


@login_required
@user_passes_test(is_hr_or_admin)
def add_department(request):
    """Add new department"""
    if request.method == 'POST':
        department, error = _department_from_post(request)
        if error:
            messages.error(request, error)
        else:
            messages.success(request, f'Department "{department.name}" added.')
            return redirect('hr:department_list')

    context = {
        'active': 'hr',
        'page_title': 'Add Department',
    }
    return render(request, 'hr/department_form.html', context)


@login_required
@user_passes_test(is_hr_or_admin)
def designation_list(request):
    """Designation management"""
    designations = Designation.objects.select_related('department').all().order_by('department__name', 'name')

    # Filter by department
    department_id = request.GET.get('department')
    if department_id:
        designations = designations.filter(department_id=department_id)

    context = {
        'active': 'hr',
        'page_title': 'Designations',
        'designations': designations,
        'departments': Department.objects.all(),
        'selected_department': department_id,
    }
    return render(request, 'hr/designation_list.html', context)

@login_required
@user_passes_test(is_hr_or_admin)
def add_designation(request):
    """Add new designation"""
    if request.method == 'POST':
        name = request.POST.get('name')
        department_id = request.POST.get('department')
        grade = request.POST.get('grade')
        basic_salary_min = request.POST.get('basic_salary_min') or 0
        basic_salary_max = request.POST.get('basic_salary_max') or 0

        # Validation
        if not name or not department_id:
            messages.error(request, 'Name and Department are required!')
            return redirect('hr:add_designation')

        # Check if designation already exists in the same department
        if Designation.objects.filter(name=name, department_id=department_id).exists():
            messages.error(request, f'Designation "{name}" already exists in this department!')
            return redirect('hr:add_designation')

        # Validate salary range
        if float(basic_salary_min) > float(basic_salary_max):
            messages.error(request, 'Minimum salary cannot be greater than maximum salary!')
            return redirect('hr:add_designation')

        designation = Designation.objects.create(
            name=name,
            department_id=department_id,
            grade=grade,
            basic_salary_min=basic_salary_min,
            basic_salary_max=basic_salary_max
        )
        messages.success(request, f'Designation "{name}" added successfully!')
        return redirect('hr:designation_list')

    context = {
        'active': 'hr',
        'page_title': 'Add Designation',
        'departments': Department.objects.all(),
        'is_edit': False,
    }
    return render(request, 'hr/designation_form.html', context)

@login_required
@user_passes_test(is_hr_or_admin)
def edit_designation(request, pk):
    """Edit designation"""
    designation = get_object_or_404(Designation, pk=pk)

    if request.method == 'POST':
        name = request.POST.get('name')
        department_id = request.POST.get('department')
        grade = request.POST.get('grade')
        basic_salary_min = request.POST.get('basic_salary_min') or 0
        basic_salary_max = request.POST.get('basic_salary_max') or 0

        # Validation
        if not name or not department_id:
            messages.error(request, 'Name and Department are required!')
            return redirect('hr:edit_designation', pk=pk)

        # Check if designation already exists in the same department (excluding current)
        if Designation.objects.filter(name=name, department_id=department_id).exclude(pk=pk).exists():
            messages.error(request, f'Designation "{name}" already exists in this department!')
            return redirect('hr:edit_designation', pk=pk)

        # Validate salary range
        if float(basic_salary_min) > float(basic_salary_max):
            messages.error(request, 'Minimum salary cannot be greater than maximum salary!')
            return redirect('hr:edit_designation', pk=pk)

        designation.name = name
        designation.department_id = department_id
        designation.grade = grade
        designation.basic_salary_min = basic_salary_min
        designation.basic_salary_max = basic_salary_max
        designation.save()

        messages.success(request, f'Designation "{name}" updated successfully!')
        return redirect('hr:designation_list')

    context = {
        'active': 'hr',
        'page_title': 'Edit Designation',
        'designation': designation,
        'departments': Department.objects.all(),
        'is_edit': True,
    }
    return render(request, 'hr/designation_form.html', context)

@login_required
@user_passes_test(is_hr_or_admin)
def delete_designation(request, pk):
    """Delete designation"""
    designation = get_object_or_404(Designation, pk=pk)

    if request.method == 'POST':
        designation_name = designation.name
        designation.delete()
        messages.success(request, f'Designation "{designation_name}" deleted successfully!')
        return redirect('hr:designation_list')

    context = {
        'active': 'hr',
        'page_title': 'Delete Designation',
        'designation': designation,
    }
    return render(request, 'hr/designation_delete_confirm.html', context)

@login_required
@user_passes_test(is_hr_or_admin)
def designation_detail(request, pk):
    """View designation details"""
    designation = get_object_or_404(Designation.objects.select_related('department'), pk=pk)

    context = {
        'active': 'hr',
        'page_title': 'Designation Details',
        'designation': designation,
    }
    return render(request, 'hr/designation_detail.html', context)
