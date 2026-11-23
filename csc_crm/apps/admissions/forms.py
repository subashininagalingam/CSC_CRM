import os
from django import forms
from django.db.models import Count, F, Q
from .models import *
from datetime import date
from django.core.exceptions import ValidationError
from csc_crm.apps.student_attendance.models import Batch

# Email maximum length (same limit as the Student Register page JS)
EMAIL_MAX_LENGTH = 40

#==============================Form Validations=======================================
def validate_image(file):
    ext = os.path.splitext(file.name)[1].lower()
    if ext not in ['.jpg', '.jpeg', '.png']:
        raise ValidationError("Only JPG, JPEG, PNG allowed")

    if file.size > 2 * 1024 * 1024:
        raise ValidationError("Image must be under 2MB")
#==============================Document Validations=======================================

def validate_document(file):
    ext = os.path.splitext(file.name)[1].lower()
    if ext not in ['.pdf', '.doc', '.docx']:
        raise ValidationError("Only PDF, DOC, and DOCX files allowed")

    if file.size > 5 * 1024 * 1024:
        raise ValidationError("File must be under 5MB")
    #=============================Student Form=======================================

class StudentForm(forms.ModelForm):

    photo = forms.FileField(validators=[validate_image], required=False)
    id_proof = forms.FileField(validators=[validate_document], required=False)
    certificate = forms.FileField(validators=[validate_document], required=False)

    class Meta:
        model = Student
        fields = '__all__'

        widgets = {
            'first_name': forms.TextInput(attrs={'placeholder': 'Enter first name', 'required': True}),
            'last_name': forms.TextInput(attrs={'placeholder': 'Enter last name', 'required': True}),
            'email': forms.EmailInput(attrs={'placeholder': 'Enter email', 'required': True}),
            'phone_no': forms.TextInput(attrs={'placeholder': 'Enter phone number', 'required': True}),
            'dob': forms.DateInput(attrs={'type': 'date', 'required': True}),
            'guardian_name': forms.TextInput(attrs={'placeholder': 'Enter guardian name', 'required': True}),
            'guardian_phone_no': forms.TextInput(attrs={'placeholder': 'Enter guardian phone', 'required': True}),
            'educational_qualification': forms.TextInput(attrs={'placeholder': 'Enter educational qualification', 'required': True}),
            'address': forms.Textarea(attrs={'placeholder': 'Enter address', 'rows': 2, 'cols': 30, 'style': 'font-size:14px; padding:5px;', 'required': True}),
            'photo': forms.FileInput(attrs={'accept': '.jpg,.jpeg,.png'}),
            'id_proof': forms.FileInput(attrs={ 'accept': '.pdf,doc,.docx'}),
            'certificate': forms.FileInput(attrs={ 'accept': '.pdf,doc,.docx'}),

        }
#==============================Form Validations=======================================
    def clean_first_name(self):
        value = self.cleaned_data.get('first_name')

        if not value.replace(" ", "").isalpha():
            raise forms.ValidationError("Only letters allowed")

        return value

    def clean_last_name(self):
        value = self.cleaned_data.get('last_name')

        if not value.replace(" ", "").isalpha():
            raise forms.ValidationError("Only letters allowed (no numbers/symbols)")

        return value
    
    def clean_phone_no(self):
        phone = self.cleaned_data.get('phone_no')
        
        if Student.objects.filter(phone_no=phone).exists():

            raise forms.ValidationError(
                "Phone number already exists"
            )

        return phone

    def clean_dob(self):
        dob = self.cleaned_data['dob']
        
        if dob >= date.today():
            raise forms.ValidationError("DOB must be a past date!")

        return dob
    
    def clean_email(self):

        email = self.cleaned_data.get('email')

        if email and len(email) > EMAIL_MAX_LENGTH:
            raise forms.ValidationError(
                f"Email must not exceed {EMAIL_MAX_LENGTH} characters."
            )

        if Student.objects.filter(email=email).exists():

            raise forms.ValidationError(
                "Email already exists"
            )

        return email
    
    def clean_guardian_phone_no(self):
        phone = self.cleaned_data.get('guardian_phone_no')

        if Student.objects.filter(phone_no=phone).exists():

            raise forms.ValidationError(
                "Phone number already exists"
            )
        
        return phone
    #==============================COURSE FORM=======================================
class CourseForm(forms.ModelForm):
    class Meta:
        model = Course
        fields = '__all__'
        widgets = {
            'course_name': forms.TextInput(attrs={'placeholder': 'Enter course name', 'required': True}),
            'duration': forms.TextInput(attrs={'placeholder': 'Enter course duration', 'required': True}),      
            'course_fee': forms.NumberInput(attrs={'placeholder': 'Enter course fee', 'required': True}),
        }
#==============================AdMISSION FORM=======================================

class AdmissionForm(forms.ModelForm):
    class Meta:
        model = Admission
        fields = ['course_name']
        widgets = {
            'status': forms.RadioSelect()
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['course_name'].empty_label = "Select Course"

#===========================BATCH DROPDOWN (course tag + seats label)=======================================

class BatchSelect(forms.Select):
    """Adds data-course to every <option> so the browser can filter batches by course."""

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(
            name, value, label, selected, index, subindex=subindex, attrs=attrs
        )

        instance = getattr(value, 'instance', None)

        if instance is not None:
            option['attrs']['data-course'] = instance.course_id

        return option


class BatchChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        enrolled = getattr(obj, 'enrolled', None)

        if enrolled is None:
            enrolled = obj.student_count

        seats_left = obj.max_students - enrolled
        plural = '' if seats_left == 1 else 's'

        return f"{obj.batch_name} · {obj.timing} · {seats_left} seat{plural} left"

#===========================ENROLLMENT FORM=======================================

class EnrollmentForm(forms.ModelForm):

    batch = BatchChoiceField(
        queryset=Batch.objects.none(),
        required=True,
        empty_label="Select Batch",
        widget=BatchSelect(),
    )

    start_date = forms.DateField(
        widget=forms.DateInput(
            attrs={
                'type': 'date'
            }
        )
    )

    def clean_batch(self):
        batch = self.cleaned_data.get('batch')

        if not batch:
            return batch

        if batch.enrollments.exclude(pk=self.instance.pk).count() >= batch.max_students:
            raise forms.ValidationError(
                f"This batch is full. Maximum {batch.max_students} students allowed."
            )

        return batch

    def clean_start_date(self):
        start_date = self.cleaned_data.get('start_date')

        if not start_date:
            raise forms.ValidationError(
                "Start date is required."
            )

        today = date.today()

        # Previous 1 month date
        if today.month == 1:
            previous_month = 12
            previous_month_year = today.year - 1
        else:
            previous_month = today.month - 1
            previous_month_year = today.year

        # Handle different number of days in months
        import calendar

        last_day_of_previous_month = calendar.monthrange(
            previous_month_year,
            previous_month
        )[1]

        previous_month_same_day = min(
            today.day,
            last_day_of_previous_month
        )

        min_date = date(
            previous_month_year,
            previous_month,
            previous_month_same_day
        )

        # Allow only:
        # previous 1 month date <= start_date <= today

        if start_date < min_date:
            raise forms.ValidationError(
                f"Start date cannot be earlier than {min_date.strftime('%d-%b-%Y')}."
            )

        if start_date > today:
            raise forms.ValidationError(
                "Start date cannot be a future date."
            )

        return start_date

    class Meta:
        model = Enrollment
        fields = ['batch', 'start_date']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Only batches a new student can actually join:
        # active, not completed/cancelled, not ended, seats available
        today = date.today()

        self.fields['batch'].queryset = (
            Batch.objects
            .select_related('course')
            .filter(is_active=True)
            .exclude(status__in=['Completed', 'Cancelled'])
            .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))
            .annotate(enrolled=Count('enrollments'))
            .filter(enrolled__lt=F('max_students'))
            .order_by('batch_name')
        )

        self.fields['batch'].widget.attrs.update({
            'id': 'id_batch'
        })