from csc_crm.apps.staff.validators import clean_person_name
import re
from django import forms
from django.db.models import Q
from csc_crm.apps.admissions.models import Course
from .models import *
from .permissions import ROLE_GROUPS, group_of_user


EMAIL_MAX_LENGTH = 40


class LeadCaptureForm(forms.ModelForm):

    class Meta:
        model = LeadCapture
        fields = '__all__'
        exclude = ['lead_id', 'created_at', 'updated_at', 'assigned_at']
        widgets = {
            'enquiry_date': forms.DateInput(attrs={
                'type': 'date',
                'id': 'enquiryDate',
            }),
            'next_followup_date': forms.DateInput(attrs={
                'type': 'date',
                'id': 'nextFollowUpDate',
            }),
            'phone_no': forms.TextInput(attrs={
                'id': 'phone_no',
                'placeholder': 'Enter 10-digit mobile number',
                'maxlength': '10',
                'inputmode': 'numeric',
                'autocomplete': 'off',
                'class': 'phone-input',
            }),
            'lead_name': forms.TextInput(attrs={
                'placeholder': 'Enter lead name',
                'id': 'id_lead_name',
                'maxlength': '20',
            }),
            'email': forms.TextInput(attrs={
                'id': 'email',
                'placeholder': 'Enter email address'
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Name rule: letters only, 20 characters max (the model column is wider
        # for old records, so the limit is applied here, on the form).
        self.fields['lead_name'].max_length = 20
        self.fields['lead_name'].widget.attrs['maxlength'] = '20'

        # Email rule: 40 characters max (same limit as lead_form JS).
        # The widget attribute works even if the JS does not load.
        self.fields['email'].widget.attrs['maxlength'] = str(EMAIL_MAX_LENGTH)

        # Course list comes from the Course model (managed on the Courses page)
        self.fields['course_interested'].queryset = Course.objects.order_by('course_name')
        self.fields['course_interested'].empty_label = 'Select Course'
        self.fields['course_interested'].required = True
        self.fields['course_interested'].label = 'Course Interested'

        # Only active staff in these roles (BDE, Telecalling, Sales Executive,
        # Sales Lead). Matching is case-insensitive and covers the role-name
        # spellings used in the Staff model / admin.
        assignable_roles = [
            'BDE',
            'Telecalling', 'Telecall', 'Telecaller',
            'Sales Exec', 'Sales Executive',
            'Sales Exec Lead', 'Sales Lead',
        ]
        role_filter = Q()
        for role_name in assignable_roles:
            role_filter |= Q(role__role_name__iexact=role_name)

        self.fields['assigned_to'].queryset = Staff.objects.filter(
            role_filter,
            status='active'
        )

        # Show only the 10 digits in the input (the +91 is a fixed prefix in the UI)
        phone = self.initial.get('phone_no') or getattr(self.instance, 'phone_no', '')
        if phone and not self.is_bound:
            self.initial['phone_no'] = phone[-10:]

    def clean_email(self):
        email = (self.cleaned_data.get('email') or '').strip()

        if len(email) > EMAIL_MAX_LENGTH:
            raise forms.ValidationError(
                f'Email must not exceed {EMAIL_MAX_LENGTH} characters.'
            )

        # empty stays NULL, because the column is unique
        return email or None

    def clean_lead_name(self):
        return clean_person_name(self.cleaned_data.get('lead_name'))

    def clean_phone_no(self):
        phone = (self.cleaned_data.get('phone_no') or '').strip().replace(' ', '')

        # Tolerate the legacy "+91" prefix, but the number itself must be
        # exactly 10 digits starting with 6, 7, 8 or 9.
        
        if not re.fullmatch(r'[6-9]\d{9}', phone):
            raise forms.ValidationError(
                'Enter a valid 10-digit Indian mobile number starting with 6, 7, 8 or 9.'
            )

        # Stored in the existing "93XXXXXXXX" format
        return f'{phone}'


# Call-log form
class CallLogForm(forms.ModelForm):
    class Meta:
        model = CallLog
        fields = [
            'lead', 'lead_name', 'call_type', 'call_date', 'call_time',
            'duration', 'duration_seconds', 'call_outcome', 'notes',
            'next_followup_date',
        ]

    def clean(self):
        cleaned = super().clean()

        # Link the call to a lead: use the selected one, otherwise try an exact name match
        name = (cleaned.get('lead_name') or '').strip()
        if not cleaned.get('lead') and name:
            matches = list(LeadCapture.objects.filter(lead_name__iexact=name)[:2])
            if len(matches) == 1:
                cleaned['lead'] = matches[0]

        if cleaned.get('lead'):
            cleaned['lead_name'] = cleaned['lead'].lead_name

        # A call that did not connect has no talk time
        if cleaned.get('call_type') == 'did_not_connect':
            cleaned['duration'] = 0
            cleaned['duration_seconds'] = 0
        else:
            cleaned['duration'] = cleaned.get('duration') or 0
            cleaned['duration_seconds'] = cleaned.get('duration_seconds') or 0
            if cleaned['duration_seconds'] > 59:
                self.add_error('duration_seconds', 'Seconds must be between 0 and 59.')

        return cleaned


# ================================ LEAD CAPTURE TARGET (MARKETING) ================================
def _lead_target_overlaps(staff, start, end, exclude_pk=None):
    """True when the staff already has a lead capture target touching [start, end]."""
    qs = LeadCaptureTarget.objects.filter(
        assigned_to=staff,
        start_date__lte=end,
        end_date__gte=start,
    )

    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)

    return qs.exists()


def lead_target_assignable_roles(user):
    """
    Who may receive a Lead Capture Target, by the role of the person assigning:

        Admin / Manager  -> Marketing Lead + Digital Marketing
        Marketing Lead   -> Digital Marketing only
        anyone else      -> Digital Marketing only (they cannot assign anyway,
                            the view blocks them)
    """
    if user and group_of_user(user) == 'admin':
        return ['marketing lead', 'digital marketing']

    return ['digital marketing']


# Lead Capture Target Form (Marketing)
class LeadCaptureTargetForm(forms.ModelForm):

    class Meta:
        model = LeadCaptureTarget
        fields = ['assigned_to', 'target_count', 'end_date']
        widgets = {
            'assigned_to': forms.Select(attrs={
                'id': 'id_target_assigned_to',
            }),
            'target_count': forms.NumberInput(attrs={
                'id': 'id_target_count',
                'placeholder': 'Enter lead target count',
                'min': 1,
            }),
            'end_date': forms.DateInput(attrs={
                'type': 'date',
                'id': 'id_target_end_date',
            }),
        }
        labels = {
            'assigned_to': 'Team Member',
            'target_count': 'Lead Target Count',
            'end_date': 'End Date',
        }

    def __init__(self, *args, **kwargs):
        user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)

        role_filter = Q()
        for role_name in lead_target_assignable_roles(user):
            role_filter |= Q(role__role_name__iexact=role_name)

        queryset = Staff.objects.filter(role_filter, status='active')

        # Don't show the logged-in user's own name
        if user:
            staff = getattr(user, 'staff_profile', None)

            if staff:
                queryset = queryset.exclude(id=staff.id)

        # A staff outside this list is rejected on save as well
        # ("Select a valid choice"), even if the POST is edited by hand.
        self.fields['assigned_to'].queryset = queryset.order_by('first_name', 'last_name')
        self.fields['assigned_to'].empty_label = 'Select Team Member'

    def clean_end_date(self):
        end_date = self.cleaned_data.get('end_date')
        today = timezone.localdate()

        if end_date and end_date < today:
            raise forms.ValidationError(
                'End date cannot be in the past.'
            )

        return end_date

    def clean_target_count(self):
        target_count = self.cleaned_data.get('target_count')

        if target_count is not None and target_count <= 0:
            raise forms.ValidationError(
                'Lead target count must be greater than 0.'
            )

        return target_count

    def clean(self):
        cleaned = super().clean()

        staff = cleaned.get('assigned_to')
        end = cleaned.get('end_date')
        start = timezone.localdate()    # a new target always starts today

        if staff and end and end >= start and _lead_target_overlaps(staff, start, end):
            raise forms.ValidationError(
                'This staff already has a lead capture target in this period.'
            )

        return cleaned


# Lead Capture Target UPDATE Form (Marketing)
# Assignee cannot be changed here - only the target count and end date,
# since "achieved" progress is auto-calculated from captured leads.
class LeadCaptureTargetUpdateForm(forms.ModelForm):

    class Meta:
        model = LeadCaptureTarget
        fields = ['target_count', 'end_date']
        widgets = {
            'target_count': forms.NumberInput(attrs={
                'id': 'id_edit_target_count',
                'placeholder': 'Enter lead target count',
                'min': 1,
            }),
            'end_date': forms.DateInput(attrs={
                'type': 'date',
                'id': 'id_edit_target_end_date',
            }),
        }
        labels = {
            'target_count': 'Lead Target Count',
            'end_date': 'End Date',
        }

    def clean_target_count(self):
        target_count = self.cleaned_data.get('target_count')

        if target_count is not None and target_count <= 0:
            raise forms.ValidationError('Lead target count must be greater than 0.')

        return target_count

    def clean(self):
        cleaned = super().clean()

        end = cleaned.get('end_date')
        start = self.instance.start_date

        if end:
            if end < start:
                self.add_error('end_date', 'End date cannot be before the start date.')
            elif _lead_target_overlaps(
                self.instance.assigned_to, start, end, exclude_pk=self.instance.pk
            ):
                raise forms.ValidationError(
                    'This staff already has another lead capture target in this period.'
                )

        return cleaned


class LeadCaptureTargetProgressForm(forms.Form):
    """Team member self-reports how many leads they captured — no access
    to the full Lead Management page needed."""

    captured_count = forms.IntegerField(
        min_value=1,
        label='Leads Captured',
        widget=forms.NumberInput(attrs={
            'id': 'id_progress_count',
            'placeholder': 'How many leads did you capture?',
            'min': 1,
        }),
    )


# ================================ SALES EXEC: LIMITED LEAD EDIT ================================
# Sales Exec may change ONLY these two fields of their own lead.
STATUS_EDIT_FIELDS = ('next_followup_date', 'initial_status')


class LeadStatusForm(forms.ModelForm):
    """Used to SAVE a Sales Exec edit. Only follow-up date and status are
    accepted, anything else in the POST is ignored."""

    class Meta:
        model = LeadCapture
        fields = list(STATUS_EDIT_FIELDS)
        widgets = {
            'next_followup_date': forms.DateInput(attrs={
                'type': 'date',
                'id': 'nextFollowUpDate',
            }),
        }


def lock_form_for_status_edit(form):
    """Used to DISPLAY the full lead form: every field except follow-up date
    and status is shown prefilled and disabled."""
    for name, field in form.fields.items():
        if name not in STATUS_EDIT_FIELDS:
            field.disabled = True


# ================================ SALES TARGET (SALES TEAM) ================================
def _sales_target_overlaps(staff, start, end, exclude_pk=None):
    """True when the staff already has a sales target touching [start, end].
    Overlaps are blocked so one lead is never counted in two targets."""
    qs = SalesTarget.objects.filter(
        assigned_to=staff,
        start_date__lte=end,
        end_date__gte=start,
    )

    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)

    return qs.exists()


def sales_target_assignable_groups(user):
    """
    Who may receive a Sales Target, by the role of the person assigning:

        Admin / Manager  -> Sales Lead + Sales Exec
        Sales Lead       -> Sales Exec only
        anyone else      -> Sales Exec only (they cannot assign anyway,
                            the view blocks them)
    """
    if group_of_user(user) == 'admin':
        return {'sales_lead', 'sales_exec'}

    return {'sales_exec'}


class SalesTargetForm(forms.ModelForm):

    class Meta:
        model = SalesTarget
        fields = ['assigned_to', 'required_percent', 'start_date', 'end_date']
        widgets = {
            'assigned_to': forms.Select(attrs={
                'id': 'id_sales_assigned_to',
            }),
            'required_percent': forms.NumberInput(attrs={
                'id': 'id_sales_percent',
                'placeholder': 'e.g. 50',
                'min': 1,
                'max': 100,
            }),
            'start_date': forms.DateInput(attrs={
                'type': 'date',
                'id': 'id_sales_start_date',
            }),
            'end_date': forms.DateInput(attrs={
                'type': 'date',
                'id': 'id_sales_end_date',
            }),
        }
        labels = {
            'assigned_to': 'Team Member',
            'required_percent': 'Required Enrollment % (of assigned leads)',
            'start_date': 'Start Date',
            'end_date': 'End Date',
        }

    def __init__(self, *args, **kwargs):
        user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)

        # Roles the logged-in user is allowed to assign to,
        # taken from permissions.ROLE_GROUPS
        allowed_groups = sales_target_assignable_groups(user) if user else {'sales_exec'}

        allowed_roles = [
            role for role, group in ROLE_GROUPS.items()
            if group in allowed_groups
        ]

        role_filter = Q()
        for role_name in allowed_roles:
            role_filter |= Q(role__role_name__iexact=role_name)

        queryset = Staff.objects.filter(role_filter, status='active')

        # Don't show the logged-in user's own name
        if user:
            staff = getattr(user, 'staff_profile', None)

            if staff:
                queryset = queryset.exclude(id=staff.id)

        # A staff outside this list is rejected on save as well
        # ("Select a valid choice"), even if the POST is edited by hand.
        self.fields['assigned_to'].queryset = queryset.order_by('first_name', 'last_name')
        self.fields['assigned_to'].empty_label = 'Select Team Member'

    def clean_end_date(self):
        end_date = self.cleaned_data.get('end_date')

        if end_date and end_date < timezone.localdate():
            raise forms.ValidationError('End date cannot be in the past.')

        return end_date

    def clean(self):
        cleaned = super().clean()

        staff = cleaned.get('assigned_to')
        start = cleaned.get('start_date')
        end = cleaned.get('end_date')

        if start and end:
            if end < start:
                self.add_error('end_date', 'End date cannot be before the start date.')
            elif staff and _sales_target_overlaps(staff, start, end):
                raise forms.ValidationError(
                    'This staff already has a sales target in this period.'
                )

        return cleaned


# Sales target UPDATE form: assignee and start date stay fixed
class SalesTargetUpdateForm(forms.ModelForm):

    class Meta:
        model = SalesTarget
        fields = ['required_percent', 'end_date']
        widgets = {
            'required_percent': forms.NumberInput(attrs={
                'id': 'id_edit_sales_percent',
                'min': 1,
                'max': 100,
            }),
            'end_date': forms.DateInput(attrs={
                'type': 'date',
                'id': 'id_edit_sales_end_date',
            }),
        }
        labels = {
            'required_percent': 'Required Enrollment %',
            'end_date': 'End Date',
        }

    def clean(self):
        cleaned = super().clean()

        end = cleaned.get('end_date')
        start = self.instance.start_date

        if end:
            if end < start:
                self.add_error('end_date', 'End date cannot be before the start date.')
            elif _sales_target_overlaps(
                self.instance.assigned_to, start, end, exclude_pk=self.instance.pk
            ):
                raise forms.ValidationError(
                    'This staff already has another sales target in this period.'
                )

        return cleaned