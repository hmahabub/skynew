from datetime import date, time, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import Cost

from .models import Attendance, Department, Designation, Employee, Leave, Payroll


def make_employee(n=1, shift='day', department=None):
    return Employee.objects.create(
        employee_id=f'EMP{n:03d}', full_name=f'Worker {n}', father_name='F', mother_name='M',
        date_of_birth=date(1995, 1, 1), gender='male', national_id=f'NID{n}', joining_date=date(2024, 1, 1),
        department=department, skill_category='cutting', employment_type='permanent', shift=shift,
        phone_number='0170000000', emergency_contact='0170000001', present_address='Dhaka',
        permanent_address='Dhaka', basic_salary=Decimal('10000'),
    )


class AttendanceModelTests(TestCase):
    def test_late_uses_employee_shift_and_grace(self):
        emp = make_employee(shift='morning')  # starts 08:00
        on_time = Attendance.objects.create(employee=emp, date=date(2026, 3, 2), status='present',
                                            check_in_time=time(8, 9), check_out_time=time(16, 0))
        self.assertFalse(on_time.is_late)
        self.assertEqual(on_time.status, 'present')
        late = Attendance.objects.create(employee=emp, date=date(2026, 3, 3), status='present',
                                         check_in_time=time(8, 30), check_out_time=time(16, 0))
        self.assertTrue(late.is_late)
        self.assertEqual(late.late_minutes, 30)
        self.assertEqual(late.status, 'late')

    def test_night_shift_hours_cross_midnight(self):
        emp = make_employee(shift='night')
        a = Attendance.objects.create(employee=emp, date=date(2026, 3, 2), status='present',
                                      check_in_time=time(22, 0), check_out_time=time(7, 0))
        self.assertEqual(a.working_hours, Decimal('9'))
        self.assertFalse(a.is_late)


class HRViewTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('boss', 'boss@example.com', 'x-test-pass-1')
        self.client.force_login(self.admin)
        self.dept = Department.objects.create(name='Cutting', code='CUT')
        self.emp = make_employee(1, department=self.dept)
        self.emp2 = make_employee(2, department=self.dept)

    # -- attendance register ------------------------------------------------
    def test_register_saves_status_times_and_suggests_overtime(self):
        day = date(2026, 3, 2)
        r = self.client.post(reverse('hr:attendance_view'), {
            'date': day.isoformat(),
            f'status_{self.emp.pk}': 'present', f'in_{self.emp.pk}': '10:00', f'out_{self.emp.pk}': '20:00',
            f'status_{self.emp2.pk}': 'absent',
        })
        self.assertEqual(r.status_code, 302)
        a = Attendance.objects.get(employee=self.emp, date=day)
        self.assertEqual(a.working_hours, Decimal('10'))
        self.assertEqual(a.overtime_hours, Decimal('2'))
        self.assertEqual(Attendance.objects.get(employee=self.emp2, date=day).status, 'absent')

    def test_register_leaves_unmarked_rows_and_skips_approved_leave(self):
        day = date(2026, 3, 2)
        Leave.objects.create(employee=self.emp2, leave_type='casual', start_date=day, end_date=day,
                             reason='x', status='approved')
        self.client.post(reverse('hr:attendance_view'), {'date': day.isoformat(),
                                                         f'status_{self.emp2.pk}': 'absent'})
        self.assertFalse(Attendance.objects.filter(employee=self.emp2, date=day).exists())
        r = self.client.get(reverse('hr:attendance_view'), {'date': day.isoformat()})
        self.assertEqual(r.context['counts']['leave'], 1)
        self.assertEqual(r.context['counts']['unmarked'], 1)

    # -- leave --------------------------------------------------------------
    def test_approve_leave_inline_and_blocks_over_balance(self):
        start = date(2026, 4, 1)
        ok = Leave.objects.create(employee=self.emp, leave_type='sick', start_date=start,
                                  end_date=start + timedelta(days=1), reason='flu')
        r = self.client.post(reverse('hr:approve_leave', args=[ok.pk]),
                             {'action': 'approve', 'return_status': 'pending'})
        self.assertRedirects(r, reverse('hr:leave_requests') + '?status=pending', fetch_redirect_response=False)
        ok.refresh_from_db()
        self.assertEqual(ok.status, 'approved')
        self.assertEqual(Attendance.objects.filter(employee=self.emp, status='leave').count(), 2)

        too_long = Leave.objects.create(employee=self.emp, leave_type='sick', start_date=date(2026, 5, 1),
                                        end_date=date(2026, 5, 10), reason='long')  # 10 days, only 8 left
        self.client.post(reverse('hr:approve_leave', args=[too_long.pk]), {'action': 'approve'})
        too_long.refresh_from_db()
        self.assertEqual(too_long.status, 'pending')

    def test_leave_list_defaults_to_pending(self):
        Leave.objects.create(employee=self.emp, leave_type='casual', start_date=date(2026, 4, 1),
                             end_date=date(2026, 4, 1), reason='a')
        Leave.objects.create(employee=self.emp, leave_type='casual', start_date=date(2026, 4, 5),
                             end_date=date(2026, 4, 5), reason='b', status='rejected')
        r = self.client.get(reverse('hr:leave_requests'))
        self.assertEqual([l.reason for l in r.context['leaves']], ['a'])

    # -- payroll ------------------------------------------------------------
    def _payroll(self, emp, status='processed', net='9000'):
        return Payroll.objects.create(employee=emp, month=3, year=2026, basic_pay=Decimal(net),
                                      total_earnings=Decimal(net), net_payable=Decimal(net), status=status)

    def test_approve_then_pay_month_records_one_salary_cost(self):
        p1, p2 = self._payroll(self.emp), self._payroll(self.emp2, net='8000')
        self.client.post(reverse('hr:approve_payroll_month'), {'month': 3, 'year': 2026})
        p1.refresh_from_db()
        self.assertEqual(p1.status, 'approved')
        self.client.post(reverse('hr:pay_payroll_month'), {
            'month': 3, 'year': 2026, 'paid_by': 'cash', 'payment_date': '2026-04-01'})
        cost = Cost.objects.get(cost_type='salaries')
        self.assertEqual(cost.amount, Decimal('17000'))
        for p in (p1, p2):
            p.refresh_from_db()
            self.assertEqual(p.status, 'paid')
            self.assertEqual(p.salary_cost, cost)
        # paying again does nothing
        self.client.post(reverse('hr:pay_payroll_month'), {'month': 3, 'year': 2026, 'paid_by': 'cash'})
        self.assertEqual(Cost.objects.filter(cost_type='salaries').count(), 1)

    def test_pay_needs_superuser(self):
        self._payroll(self.emp, status='approved')
        hr_user = User.objects.create_user('hruser', password='x-test-pass-2')
        from django.contrib.auth.models import Group
        hr_user.groups.add(Group.objects.get_or_create(name='HR')[0])
        self.client.force_login(hr_user)
        self.client.post(reverse('hr:pay_payroll_month'), {'month': 3, 'year': 2026, 'paid_by': 'cash'})
        self.assertFalse(Cost.objects.exists())

    def test_payroll_list_and_payslips_render(self):
        self._payroll(self.emp)
        r = self.client.get(reverse('hr:payroll_list'))
        self.assertEqual(r.context['period_label'], 'March 2026')
        self.assertTrue(r.context['can_approve'])
        r = self.client.get(reverse('hr:payslips'), {'month': 3, 'year': 2026})
        self.assertContains(r, 'Worker 1')
        self.assertContains(r, 'PAYSLIP')

    # -- setup pages / previously broken pages -------------------------------
    def test_department_edit_and_delete_rules(self):
        r = self.client.post(reverse('hr:edit_department', args=[self.dept.pk]),
                             {'name': 'Cutting Floor', 'code': 'cut'})
        self.dept.refresh_from_db()
        self.assertEqual((self.dept.name, self.dept.code), ('Cutting Floor', 'CUT'))
        self.client.post(reverse('hr:delete_department', args=[self.dept.pk]))
        self.assertTrue(Department.objects.filter(pk=self.dept.pk).exists())  # still has employees
        empty = Department.objects.create(name='Spare', code='SPR')
        self.client.post(reverse('hr:delete_department', args=[empty.pk]))
        self.assertFalse(Department.objects.filter(pk=empty.pk).exists())

    def test_previously_crashing_pages_load(self):
        des = Designation.objects.create(name='Operator', department=self.dept, grade='G1')
        for url in [reverse('hr:hr_dashboard'), reverse('hr:production_tracking'),
                    reverse('hr:designation_detail', args=[des.pk]), reverse('hr:add_department')]:
            self.assertEqual(self.client.get(url).status_code, 200, url)
