import math

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Count, Q
from django.db.models.functions import Coalesce
from django.contrib.auth.models import User
from django.utils import timezone
from django.utils.functional import cached_property
from ..staff.models import Staff

# Lead Model
class LeadCapture(models.Model):

    SOURCE_CHOICES = [
        ('walk_in', 'Walk-in'),
        ('referral', 'Referral'),
        ('social_media', 'Social Media'),
        ('advertisement', 'Advertisement'),
        ('phone_enquiry', 'Phone Enquiry'),
        ('website', 'Website'),
    ]

    STATUS_CHOICES = [
        ('new', 'New'),
        ('contacted', 'Contacted'),
        ('interested', 'Interested'),
        ('demo_scheduled', 'Demo_Scheduled'),
        ('enrolled', 'Enrolled'),
        ('lost', 'Lost')
    ]

    lead_id = models.CharField(max_length=10, unique=True)
    lead_name = models.CharField(max_length=100,)
    email = models.EmailField(blank=True, null=True, unique=True)
    phone_no = models.CharField(unique=True, max_length=13,)

    # Courses come from the Course model (admissions app)
    course_interested = models.ForeignKey(
        'admissions.Course',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='leads',
    )

    lead_source = models.CharField(max_length=100, choices=SOURCE_CHOICES)
    assigned_to = models.ForeignKey(Staff, on_delete=models.SET_NULL, null=True, blank=True)

    # When the lead was (last) assigned to its current staff. Drives Sales Targets.
    # Old rows are NULL -> targets fall back to created_at for them.
    assigned_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)    
    initial_notes = models.TextField(null=True, blank=True)
    enquiry_date = models.DateField()
    next_followup_date = models.DateField()
    followup_completed = models.BooleanField(default=False)
    followup_completed_at = models.DateTimeField(null=True, blank=True)
    initial_status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='new')
    
    
    def __str__(self):
        return self.lead_name

    def save(self, *args, **kwargs):
        # Keep assigned_at in step with assigned_to.
        # Skipped for partial saves (update_fields), e.g. status / follow-up updates.
        if kwargs.get('update_fields') is None:
            old_assignee = None

            if self.pk:
                old_assignee = (
                    LeadCapture.objects
                    .filter(pk=self.pk)
                    .values_list('assigned_to_id', flat=True)
                    .first()
                )

            if not self.assigned_to_id:
                self.assigned_at = None
            elif self.assigned_to_id != old_assignee:
                self.assigned_at = timezone.now()

        super().save(*args, **kwargs)
    
# Call-Log model
class CallLog(models.Model):
    LEAD_STATUS_CHOICES = [
        ('Interested', 'Interested'),
        ('Not Reachable', 'Not Reachable'),
        ('Demo Scheduled', 'Demo Scheduled'),
        ('Not Interested', 'Not Interested'),
    ]
    def __str__(self):
        return self.lead_name

    CALL_TYPE_CHOICES = [
        ('outgoing', 'Outgoing'),
        ('answered', 'Answered'),
        ('did_not_connect', 'Did not connect'),
    ]

    lead = models.ForeignKey(
        'LeadCapture', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='calls'
    )

    lead_name = models.CharField(max_length=100,null=True, blank= True)

    call_type = models.CharField(
        max_length=20, choices=CALL_TYPE_CHOICES, default='outgoing'
    )

    call_date = models.DateField(max_length=100,null=True, blank= True)
    call_time = models.TimeField(max_length=100,null=True, blank= True)

    duration = models.IntegerField(null=True, blank= True)  # minutes
    duration_seconds = models.PositiveSmallIntegerField(default=0)  # extra seconds (0-59)

    call_outcome = models.CharField(max_length=50, choices=LEAD_STATUS_CHOICES)


    notes = models.TextField(blank=True, null=True)

    next_followup_date = models.DateField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    # ---- mobile call-log style helpers ----
    @property
    def total_seconds(self):
        return (self.duration or 0) * 60 + (self.duration_seconds or 0)

    @property
    def is_connected(self):
        return self.call_type != 'did_not_connect'

    @property
    def duration_display(self):
        """e.g. '2 min 44 s', '9 sec', '' (when not connected)"""
        if not self.is_connected:
            return ''
        mins, secs = divmod(self.total_seconds, 60)
        if mins:
            return f'{mins} min {secs} s'
        return f'{secs} sec'

    @property
    def log_label(self):
        """e.g. 'Outgoing 2 min 44 s' / 'Answered 3 min 9 s' / 'Did not connect'"""
        label = self.get_call_type_display()
        return f'{label} {self.duration_display}'.strip()

    @property
    def timestamp_display(self):
        if self.call_date:
            t = self.call_time.strftime('%H:%M') if self.call_time else ''
            return f'{self.call_date.strftime("%Y/%m/%d")} {t}'.strip()
        return timezone.localtime(self.created_at).strftime('%Y/%m/%d %H:%M')

# ================================ LEAD CAPTURE TARGET (MARKETING) ================================
class LeadCaptureTarget(models.Model):
    """
    Lead Capture Target assigned by a Marketing Lead / Admin / Manager
    to a Marketing team member (e.g. Digital Marketing, Content Creator).
    """

    assigned_to = models.ForeignKey(
        Staff, on_delete=models.CASCADE,
        related_name='lead_capture_targets',
        help_text="Marketing team member this target is assigned to"
    )

    assigned_by = models.ForeignKey(
        Staff, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='assigned_lead_capture_targets',
        help_text="Marketing Lead / Admin / Manager who assigned this target"
    )

    target_count = models.PositiveIntegerField(
        help_text="Number of leads to be captured"
    )

    achieved_count = models.PositiveIntegerField(default=0)
    is_completed = models.BooleanField(default=False)
    completed_at = models.DateTimeField(null=True, blank=True)

    start_date = models.DateField(default=timezone.localdate)

    end_date = models.DateField()

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'lead_capture_targets'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.assigned_to.full_name()} - {self.target_count} leads by {self.end_date}"

    @property
    def progress_percent(self):
        if not self.target_count:
            return 0
        return min(round((self.achieved_count / self.target_count) * 100), 100)

    @property
    def is_expired(self):
        return timezone.localdate() > self.end_date

    @property
    def status(self):
        if self.is_completed:
            return 'completed'
        if self.is_expired:
            return 'expired'
        return 'active'


# ================================ SALES TARGET (SALES TEAM) ================================
class SalesTarget(models.Model):
    """
    Conversion target for a Sales team member.

    Leads assigned to the staff inside [start_date, end_date] are counted.
    The staff must get at least `required_percent` (default 50%) of them
    ENROLLED. Enrolling more than that is "Exceeded" (better performance).
    Everything is calculated from the leads, nothing is typed in by hand.
    """

    assigned_to = models.ForeignKey(
        Staff, on_delete=models.CASCADE,
        related_name='sales_targets',
        help_text="Sales team member this target is assigned to"
    )

    assigned_by = models.ForeignKey(
        Staff, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='assigned_sales_targets',
        help_text="Sales Lead / Admin / Manager who assigned this target"
    )

    required_percent = models.PositiveSmallIntegerField(
        default=50,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
        help_text="% of assigned leads that must be enrolled"
    )

    start_date = models.DateField(default=timezone.localdate)
    end_date = models.DateField()

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'sales_targets'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.assigned_to.full_name()} - {self.required_percent}% ({self.start_date} to {self.end_date})"

    # ---- numbers (one query, cached per instance) ----
    @cached_property
    def stats(self):
        leads = (
            LeadCapture.objects
            .filter(assigned_to_id=self.assigned_to_id)
            .annotate(
                assigned_on=Coalesce(
                    'assigned_at', 'created_at',
                    output_field=models.DateTimeField(),
                )
            )
            .filter(
                assigned_on__date__gte=self.start_date,
                assigned_on__date__lte=self.end_date,
            )
        )

        agg = leads.aggregate(
            total=Count('id'),
            enrolled=Count('id', filter=Q(initial_status='enrolled')),
        )

        total = agg['total'] or 0
        enrolled = agg['enrolled'] or 0

        # ceil(total * percent / 100) with integers
        needed = -(-(total * self.required_percent) // 100) if total else 0

        return {'total': total, 'enrolled': enrolled, 'needed': needed}

    @property
    def assigned_total(self):
        return self.stats['total']

    @property
    def enrolled_total(self):
        return self.stats['enrolled']

    @property
    def needed_count(self):
        """Enrollments required to meet the target."""
        return self.stats['needed']

    @property
    def extra_enrolled(self):
        """Enrollments above the requirement (performance bonus)."""
        return max(self.enrolled_total - self.needed_count, 0)

    @property
    def conversion_percent(self):
        total = self.assigned_total
        return round(self.enrolled_total / total * 100, 1) if total else 0

    @property
    def progress_percent(self):
        needed = self.needed_count
        if not needed:
            return 0
        return min(round(self.enrolled_total / needed * 100), 100)

    @property
    def is_ended(self):
        return timezone.localdate() > self.end_date

    @property
    def is_achieved(self):
        return self.needed_count > 0 and self.enrolled_total >= self.needed_count

    @property
    def is_exceeded(self):
        return self.is_achieved and self.enrolled_total > self.needed_count

    @property
    def status(self):
        """achieved / active / missed / no_leads"""
        if self.is_achieved:
            return 'achieved'
        if self.is_ended:
            return 'no_leads' if self.assigned_total == 0 else 'missed'
        return 'active'