"""
Tests for the CRM update:
  * 403 Access Denied for Staff Management / Leads URLs a role may not open
  * name fields: letters only, at most 20 characters
  * recent lists limited to the top five records
  * student dashboard counts + photo/payment indications + receipt preview

Run:  python manage.py test csc_crm.apps.staff.tests_access_and_names
"""
from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from csc_crm.apps.admissions.models import Payment
from csc_crm.apps.leads.forms import LeadCaptureForm
from csc_crm.apps.leads.models import LeadCapture
from csc_crm.apps.staff.tests import (
    PLAIN_STATIC, enroll, make_batch, make_course, make_lead, make_staff,
    make_student,
)
from csc_crm.apps.staff.validators import (
    clean_person_name, get_name_error, validate_person_name,
)


def login(client, staff):
    assert client.login(username=staff.employee_id, password='pass12345')


# ----------------------------------------------------------------------------
# name rule
# ----------------------------------------------------------------------------
class NameRuleTests(TestCase):

    def test_valid_names(self):
        for name in ('Ravi', 'Mary Ann', 'A', 'a' * 20):
            validate_person_name(name)
            self.assertEqual(clean_person_name(f'  {name}  '), name)

    def test_invalid_names(self):
        for name in ('', '   ', 'Ravi1', 'Ravi_K', 'Ravi.K', 'a' * 21,
                     'Mary  Ann', "O'Neil", 'Ravi\u0b95'):
            self.assertIsNotNone(get_name_error(name), repr(name))
            with self.assertRaises(ValidationError):
                validate_person_name(name)

    def test_lead_form_enforces_name_rule(self):
        base = dict(
            lead_name='Valid Name', email='n@x.com', phone_no='9876543210',
            course_interested='python', lead_source='walk_in',
            enquiry_date=date.today(), initial_status='new',
        )
        form = LeadCaptureForm(dict(base, lead_name='x' * 21))
        self.assertIn('lead_name', form.errors)
        form = LeadCaptureForm(dict(base, lead_name='Bad123'))
        self.assertIn('lead_name', form.errors)
        form = LeadCaptureForm(base)
        self.assertNotIn('lead_name', form.errors)

    def test_lead_widget_has_maxlength(self):
        self.assertEqual(LeadCaptureForm().fields['lead_name'].widget.attrs['maxlength'], '20')


# ----------------------------------------------------------------------------
# 403 for Staff Management
# ----------------------------------------------------------------------------
@PLAIN_STATIC
class StaffManagementAccessTests(TestCase):

    def setUp(self):
        self.admin = make_staff('Admin')
        self.target = make_staff('Trainer', 'Technical')

    def test_roles_without_access_get_403(self):
        for role in ('Trainer', 'Sales Exec', 'Digital Marketing', 'Content Creator'):
            s = make_staff(role)
            login(self.client, s)
            for name in ('staff_management', 'export_staff'):
                self.assertEqual(self.client.get(reverse(name)).status_code, 403, (role, name))
            self.client.logout()

    def test_allowed_roles_open_management(self):
        for role in ('Admin', 'Manager', 'HR'):
            s = make_staff(role)
            login(self.client, s)
            self.assertEqual(self.client.get(reverse('staff_management')).status_code, 200, role)
            self.client.logout()

    def test_quick_edit_and_overview_export_are_admin_manager_only(self):
        hr = make_staff('HR')
        login(self.client, hr)
        self.assertEqual(self.client.post(reverse('quick_edit_staff', args=[self.target.id]), {}).status_code, 403)
        self.assertEqual(self.client.get(reverse('staff_export', args=[self.target.id])).status_code, 403)

    def test_cannot_open_other_staff_documents_or_attendance_export(self):
        trainer = make_staff('Trainer', 'Technical')
        login(self.client, trainer)
        self.assertEqual(self.client.get(reverse('staff_documents', args=[self.target.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse('export_attendance', args=[self.target.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse('attendance', args=[self.target.id])).status_code, 403)
        # check-in for someone else is refused as well
        self.assertEqual(self.client.post(reverse('staff_checkin', args=[self.target.id]), {}).status_code, 403)
        # ...but their own documents page works
        self.assertEqual(self.client.get(reverse('staff_documents', args=[trainer.id])).status_code, 200)

    def test_403_uses_the_access_denied_template(self):
        login(self.client, make_staff('Trainer', 'Technical'))
        response = self.client.get(reverse('staff_management'))
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, 'Access Denied', status_code=403)


# ----------------------------------------------------------------------------
# 403 for Leads
# ----------------------------------------------------------------------------
@PLAIN_STATIC
class LeadsAccessTests(TestCase):

    def setUp(self):
        self.admin = make_staff('Admin')
        self.exec_a = make_staff('Sales Exec', 'Sales')
        self.exec_b = make_staff('Sales Exec', 'Sales')
        self.lead_a = make_lead(self.exec_a)
        self.lead_b = make_lead(self.exec_b)

    def urls(self):
        return [
            reverse('leads:lead_capture_list'),
            reverse('leads:lead_pipeline_view'),
            reverse('leads:followup_shedule'),
            reverse('leads:lead_conversion_report'),
            reverse('leads:call_logs'),
            reverse('leads:lead_capture_details', args=[self.lead_a.id]),
            reverse('leads:lead_capture_update', args=[self.lead_a.id]),
            reverse('leads:lead_capture_download_pdf', args=[self.lead_a.id]),
        ]

    def test_marketing_and_other_roles_get_403_on_every_lead_page(self):
        for role in ('Digital Marketing', 'Content Creator', 'Marketing Lead', 'Trainer', 'Developer'):
            login(self.client, make_staff(role))
            for url in self.urls():
                self.assertEqual(self.client.get(url).status_code, 403, (role, url))
            self.client.logout()

    def test_admin_opens_lead_pages(self):
        login(self.client, self.admin)
        for url in self.urls():
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_sales_exec_cannot_open_a_lead_assigned_to_someone_else(self):
        login(self.client, self.exec_a)
        mine = reverse('leads:lead_capture_details', args=[self.lead_a.id])
        theirs = [
            reverse('leads:lead_capture_details', args=[self.lead_b.id]),
            reverse('leads:lead_capture_update', args=[self.lead_b.id]),
            reverse('leads:lead_capture_download_pdf', args=[self.lead_b.id]),
        ]
        self.assertEqual(self.client.get(mine).status_code, 200)
        for url in theirs:
            self.assertEqual(self.client.get(url).status_code, 403, url)

    def test_sales_exec_has_no_lead_list_page(self):
        login(self.client, self.exec_a)
        self.assertEqual(self.client.get(reverse('leads:lead_capture_list')).status_code, 403)
        self.assertEqual(self.client.get(reverse('leads:lead_pipeline_view')).status_code, 200)

    def test_target_urls_return_403_for_other_peoples_targets(self):
        login(self.client, make_staff('Trainer', 'Technical'))
        self.assertEqual(self.client.get(reverse('leads:lead_capture_target_assign')).status_code, 403)
        self.assertEqual(self.client.get(reverse('leads:my_lead_capture_target')).status_code, 403)

    def test_recent_leads_today_is_limited_to_five(self):
        for _ in range(8):
            make_lead(self.exec_a)
        login(self.client, self.admin)
        response = self.client.get(reverse('leads:lead_capture_list'))
        self.assertEqual(len(response.context['recent_leads']), 5)

    def test_recent_call_history_is_limited_to_five(self):
        from csc_crm.apps.leads.models import CallLog
        for i in range(8):
            CallLog.objects.create(
                lead_name=f'Caller {i}', call_type='outgoing',
                call_date=date.today(), call_outcome='Interested',
            )
        login(self.client, self.admin)
        response = self.client.get(reverse('leads:call_logs'))
        self.assertEqual(response.content.decode().count('class="card-link"'), 5)


# ----------------------------------------------------------------------------
# Student dashboard, recent lists, photos + payment indications, receipt preview
# ----------------------------------------------------------------------------
@PLAIN_STATIC
class DashboardAndPreviewTests(TestCase):

    def setUp(self):
        self.admin = make_staff('Admin')
        login(self.client, self.admin)
        self.course = make_course('Python', 10000)
        today = timezone.localdate()
        self.running = make_batch(self.course, 'Running', today - timedelta(days=10), today + timedelta(days=30))
        self.finished = make_batch(self.course, 'Finished', today - timedelta(days=90), today - timedelta(days=5), status='Completed')

    def test_student_counts_and_absent_label(self):
        s1, s2, s3 = make_student(), make_student(), make_student()
        enroll(s1, self.course, self.running)
        enroll(s2, self.course, self.finished)
        response = self.client.get(reverse('staff_dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['active_students'], 1)
        self.assertEqual(response.context['completed_students'], 1)
        self.assertEqual(response.context['long_absent_students'], 0)
        html = response.content.decode()
        self.assertIn('Absent <b>', html)
        self.assertNotIn('Long-Absent', html)

    def test_recent_lists_show_five_records(self):
        for _ in range(9):
            make_student()
        for _ in range(7):
            make_staff('Trainer', 'Technical')
        response = self.client.get(reverse('staff_dashboard'))
        self.assertEqual(len(response.context['recent_students']), 5)
        self.assertEqual(len(response.context['recent_staff']), 5)

    def test_recent_students_show_payment_status(self):
        s = make_student()
        enroll(s, self.course, self.running)
        Payment.objects.create(student=s, amount=4000, mode='CASH', status='SUCCESS')
        html = self.client.get(reverse('staff_dashboard')).content.decode()
        self.assertIn('pay-partial', html)

    def test_receipt_preview_renders_and_is_aligned_grid(self):
        s = make_student()
        enroll(s, self.course, self.running)
        pay = Payment.objects.create(student=s, amount=2500, mode='UPI', status='SUCCESS')
        response = self.client.get(reverse('preview_receipt', args=[pay.id]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertEqual(html.count('class="info-item"'), 5)
        self.assertIn('student-info-grid', html)

    def test_fee_pages_render_with_student_avatars(self):
        s = make_student()
        enroll(s, self.course, self.running)
        Payment.objects.create(student=s, amount=1000, mode='CASH', status='SUCCESS')
        for name in ('fee_dashboard', 'payment_history_all', 'search_students'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)

    def test_edit_student_rejects_long_name(self):
        s = make_student()
        enroll(s, self.course, self.running)
        url = reverse('edit_student', args=[s.id])
        self.client.post(url, {'first_name': 'x' * 21, 'last_name': 'Ok'})
        s.refresh_from_db()
        self.assertEqual(s.first_name, 'Stu')

@PLAIN_STATIC
class SalesLeadOverviewAccessTests(TestCase):

    def setUp(self):
        self.lead = make_staff('Sales Exec Lead', 'Sales')
        self.other_lead = make_staff('Sales Exec Lead', 'Sales')
        self.sales_exec = make_staff('Sales Exec', 'Sales')
        self.trainer = make_staff('Trainer', 'Technical')

    def test_lead_opens_sales_team_overview(self):
        login(self.client, self.lead)
        # own overview + team members: allowed
        for person in (self.lead, self.sales_exec):
            url = reverse('overview', args=[person.id])
            self.assertEqual(self.client.get(url).status_code, 200, person.id)
        # another Sales Exec Lead is NOT a team member: blocked
        url = reverse('overview', args=[self.other_lead.id])
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_lead_cannot_open_other_department_overview(self):
        login(self.client, self.lead)
        url = reverse('overview', args=[self.trainer.id])
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_sales_exec_still_cannot_open_overview(self):
        login(self.client, self.sales_exec)
        url = reverse('overview', args=[self.lead.id])
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_lead_opens_sales_team_attendance(self):
        login(self.client, self.lead)
        for person in (self.lead, self.sales_exec):
            for name in ('attendance', 'export_attendance'):
                url = reverse(name, args=[person.id])
                self.assertEqual(self.client.get(url).status_code, 200, (name, person.id))
        for name in ('attendance', 'export_attendance'):
            url = reverse(name, args=[self.other_lead.id])
            self.assertEqual(self.client.get(url).status_code, 403, name)

    def test_lead_cannot_open_other_department_attendance(self):
        login(self.client, self.lead)
        for name in ('attendance', 'export_attendance'):
            url = reverse(name, args=[self.trainer.id])
            self.assertEqual(self.client.get(url).status_code, 403, name)


@PLAIN_STATIC
class MarketingLeadAccessTests(TestCase):

    def setUp(self):
        self.lead = make_staff('Marketing Lead', 'Marketing')
        self.marketer = make_staff('Digital Marketing', 'Marketing')
        self.sales_exec = make_staff('Sales Exec', 'Sales')

    def test_lead_opens_marketing_team_pages(self):
        login(self.client, self.lead)
        for person in (self.lead, self.marketer):
            for name in ('overview', 'attendance', 'export_attendance'):
                url = reverse(name, args=[person.id])
                self.assertEqual(self.client.get(url).status_code, 200, (name, person.id))

    def test_lead_cannot_open_other_department(self):
        login(self.client, self.lead)
        for name in ('overview', 'attendance', 'export_attendance'):
            url = reverse(name, args=[self.sales_exec.id])
            self.assertEqual(self.client.get(url).status_code, 403, name)
@PLAIN_STATIC
class HrOverviewAccessTests(TestCase):

    def setUp(self):
        self.hr = make_staff('HR', 'Management')
        self.sales_exec = make_staff('Sales Exec', 'Sales')
        self.marketer = make_staff('Digital Marketing', 'Marketing')

    def test_hr_opens_any_overview(self):
        login(self.client, self.hr)
        for person in (self.sales_exec, self.marketer, self.hr):
            url = reverse('overview', args=[person.id])
            self.assertEqual(self.client.get(url).status_code, 200, person.id)

    def test_hr_still_cannot_export_overview(self):
        login(self.client, self.hr)
        url = reverse('staff_export', args=[self.sales_exec.id])
        self.assertEqual(self.client.get(url).status_code, 403)


# ----------------------------------------------------------------------------
# Team leads see their own team only + targets are counted in LEADS (no money)
# ----------------------------------------------------------------------------
@PLAIN_STATIC
class SalesLeadTeamScopeTests(TestCase):

    def setUp(self):
        self.lead = make_staff('Sales Exec Lead', 'Sales')
        self.other_lead = make_staff('Sales Exec Lead', 'Sales')
        self.sales_exec = make_staff('Sales Exec', 'Sales')
        self.marketer = make_staff('Digital Marketing', 'Marketing')
        self.team_lead_obj = make_lead(self.sales_exec)
        self.other_lead_obj = make_lead(self.marketer)

    def test_dashboard_shows_only_team_leads(self):
        login(self.client, self.lead)
        response = self.client.get(reverse('staff_dashboard'))
        ids = [l.id for l in response.context['recent_leads']]
        self.assertIn(self.team_lead_obj.id, ids)
        self.assertNotIn(self.other_lead_obj.id, ids)
        self.assertEqual(response.context['total_leads'], 1)

    def test_lead_overview_shows_team_leads(self):
        login(self.client, self.lead)
        response = self.client.get(reverse('overview', args=[self.lead.id]))
        ids = [l.id for l in response.context['recent_leads']]
        self.assertIn(self.team_lead_obj.id, ids)
        self.assertNotIn(self.other_lead_obj.id, ids)
        self.assertContains(response, 'Recent Leads')

    def test_staff_list_has_team_members_only(self):
        login(self.client, self.lead)
        response = self.client.get(reverse('staff_management'))
        listed = [st.id for st in response.context['staff_list']]
        self.assertEqual(listed, [self.sales_exec.id])      # nobody else
        self.assertNotIn(self.lead.id, listed)              # not themselves
        self.assertNotIn(self.other_lead.id, listed)        # not another lead
        self.assertNotIn(self.marketer.id, listed)          # not another department


@PLAIN_STATIC
class LeadCountTargetTests(TestCase):
    """Sales targets are a NUMBER OF LEADS: 4 of 8 converted leads = 50%."""

    def setUp(self):
        self.admin = make_staff('Admin')
        self.seller = make_staff('Sales Exec', 'Sales')
        self.seller.monthly_target = 8
        self.seller.save()
        self.course = make_course('Python', fee=10000)
        self.batch = make_batch(self.course, 'B-t', date(2024, 1, 1), date(2030, 1, 1))

    def _convert(self, n, day=3):
        today = timezone.localdate()
        for _ in range(n):
            stu = make_student()
            make_lead(self.seller, phone=stu.phone_no, status='enrolled')
            enroll(stu, self.course, self.batch, start_date=today.replace(day=day))

    def test_four_of_eight_leads_is_fifty_percent(self):
        self._convert(4)
        login(self.client, self.admin)
        response = self.client.get(reverse('overview', args=[self.seller.id]))
        self.assertEqual(response.context['performance_target'], 8)
        self.assertEqual(response.context['completed_amount'], 4)
        self.assertEqual(response.context['progress_percentage'], 50)
        self.assertEqual(response.context['week_data_this'][0], 4)

    def test_no_money_on_the_overview(self):
        self._convert(2)
        login(self.client, self.admin)
        response = self.client.get(reverse('overview', args=[self.seller.id]))
        html = response.content.decode()
        self.assertNotIn('\u20b9', html)            # no rupee sign
        self.assertIn('data-unit="leads"', html)
        self.assertContains(response, '2 leads')

    def test_progress_is_capped_at_100(self):
        self._convert(9)
        login(self.client, self.admin)
        response = self.client.get(reverse('overview', args=[self.seller.id]))
        self.assertEqual(response.context['progress_percentage'], 100)

    def test_sales_exec_lead_bar_counts_team_leads(self):
        lead = make_staff('Sales Exec Lead', 'Sales')
        lead.monthly_target = 8
        lead.save()
        self._convert(4)                               # team member's converted leads
        login(self.client, lead)
        response = self.client.get(reverse('overview', args=[lead.id]))
        self.assertEqual(response.context['completed_amount'], 4)
        self.assertEqual(response.context['progress_percentage'], 50)

    def test_one_lead_is_counted_once(self):
        stu = make_student()
        make_lead(self.seller, phone=stu.phone_no, status='enrolled')
        today = timezone.localdate()
        second = make_course('Java', fee=5000)
        second_batch = make_batch(second, 'B-j', date(2024, 1, 1), date(2030, 1, 1))
        enroll(stu, self.course, self.batch, start_date=today.replace(day=2))
        enroll(stu, second, second_batch, start_date=today.replace(day=20))
        from csc_crm.apps.staff.views import get_weekly_performance
        counts = get_weekly_performance(self.seller, today.year, today.month)
        self.assertEqual(sum(counts.values()), 1)


# ----------------------------------------------------------------------------
# Edit Staff: current password is shown masked behind the eye icon
# ----------------------------------------------------------------------------
@PLAIN_STATIC
class CurrentPasswordViewTests(TestCase):

    def setUp(self):
        from csc_crm.apps.staff.password_vault import encrypt_password
        self.admin = make_staff('Admin')
        self.staff = make_staff('Sales Exec', 'Sales')
        self.staff.first_name = 'Hari'
        self.staff.last_name = 'Krishnan'          # names must be letters only
        self.staff.emergency_contact_phone = '9876543210'
        self.staff.monthly_target = 8
        self.staff.password_copy = encrypt_password('Welcome@123')
        self.staff.save()
        login(self.client, self.admin)

    def test_password_is_encrypted_not_plain_text(self):
        from csc_crm.apps.staff.password_vault import decrypt_password, encrypt_password
        token = encrypt_password('Welcome@123')
        self.assertNotIn('Welcome', token)
        self.assertEqual(decrypt_password(token), 'Welcome@123')
        self.assertEqual(decrypt_password(''), '')
        self.assertEqual(decrypt_password('not-a-valid-token'), '')

    def test_edit_page_shows_current_password_masked(self):
        response = self.client.get(reverse('edit_staff', args=[self.staff.id]))
        html = response.content.decode()
        self.assertEqual(response.context['current_password'], 'Welcome@123')
        start = html.index('id="currentPasswordView"')
        field = html[html.rindex('<input', 0, start): html.index('>', start)]
        self.assertIn('type="password"', field)           # hidden (dots) by default
        self.assertIn('value="Welcome@123"', field)
        self.assertIn('readonly', field)
        self.assertNotIn('name=', field)                  # never submitted with the form
        self.assertIn('pw-eye', html)                     # eye icon is there

    def test_staff_without_saved_copy_shows_empty_field(self):
        self.staff.password_copy = ''
        self.staff.save()
        response = self.client.get(reverse('edit_staff', args=[self.staff.id]))
        self.assertEqual(response.context['current_password'], '')

    def test_only_admin_or_manager_can_open_edit_page(self):
        other = make_staff('Sales Exec', 'Sales')
        login(self.client, other)
        response = self.client.get(reverse('edit_staff', args=[self.staff.id]))
        self.assertEqual(response.status_code, 403)

    def test_saving_a_new_password_updates_the_viewable_copy(self):
        from csc_crm.apps.staff.password_vault import decrypt_password
        response = self.client.get(reverse('edit_staff', args=[self.staff.id]))
        data = {k: ('' if v is None else v) for k, v in response.context['form'].initial.items()}
        data.update({'password': 'NewPass@456', 'confirm_password': 'NewPass@456'})
        post = self.client.post(reverse('edit_staff', args=[self.staff.id]), data)
        self.assertEqual(post.status_code, 302, getattr(post, 'context', None) and post.context['form'].errors)
        self.staff.refresh_from_db()
        self.assertEqual(decrypt_password(self.staff.password_copy), 'NewPass@456')
        self.assertTrue(self.staff.user.check_password('NewPass@456'))

    def test_blank_password_keeps_the_old_one(self):
        from csc_crm.apps.staff.password_vault import decrypt_password
        response = self.client.get(reverse('edit_staff', args=[self.staff.id]))
        data = {k: ('' if v is None else v) for k, v in response.context['form'].initial.items()}
        data.update({'password': '', 'confirm_password': ''})
        post = self.client.post(reverse('edit_staff', args=[self.staff.id]), data)
        self.assertEqual(post.status_code, 302, getattr(post, 'context', None) and post.context['form'].errors)
        self.staff.refresh_from_db()
        self.assertEqual(decrypt_password(self.staff.password_copy), 'Welcome@123')
        self.assertTrue(self.staff.user.check_password('pass12345'))


@PLAIN_STATIC
class NewStaffPasswordViewTests(TestCase):
    """A staff member added through Add Staff has a viewable current password."""

    def test_new_staff_password_is_viewable_on_edit_page(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from csc_crm.apps.staff.models import Staff
        admin = make_staff('Admin')
        template = make_staff('Sales Exec', 'Sales')
        login(self.client, admin)

        data = {
            'employee_id': 'EMP9001', 'first_name': 'Meena', 'last_name': 'Devi',
            'email': 'meena.devi@example.com', 'phone': '9123456780',
            'role': template.role_id, 'department': template.department_id,
            'monthly_target': '8', 'performance_rating': '3', 'status': 'active',
            'date_of_joining': '2024-02-01', 'date_of_birth': '2000-05-05',
            'gender': 'female', 'blood_group': 'B+', 'address': 'Madurai',
            'emergency_contact_name': 'Raja', 'emergency_contact_phone': '9876543210',
            'password': 'Welcome@123', 'confirm_password': 'Welcome@123',
            'documents': SimpleUploadedFile('id.pdf', b'%PDF-1.4 test', content_type='application/pdf'),
        }
        from unittest import mock
        # the document upload goes to Cloudinary (no internet in tests) - stub it
        with mock.patch('csc_crm.apps.staff.views.StaffDocument.objects.create'):
            response = self.client.post(reverse('add_staff'), data)
        self.assertEqual(
            response.status_code, 302,
            response.context['form'].errors if response.context else response.content[:300],
        )

        new = Staff.objects.get(employee_id='EMP9001')
        self.assertTrue(new.user.check_password('Welcome@123'))   # can log in
        self.assertEqual(new.current_password, 'Welcome@123')     # and it is viewable

        page = self.client.get(reverse('edit_staff', args=[new.id]))
        html = page.content.decode()
        start = html.index('id="currentPasswordView"')
        field = html[html.rindex('<input', 0, start): html.index('>', start)]
        self.assertIn('type="password"', field)                   # hidden by default
        self.assertIn('value="Welcome@123"', field)               # shown with the eye icon
