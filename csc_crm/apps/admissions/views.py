import os
import uuid
from django.http import HttpResponse, JsonResponse, Http404
from django.shortcuts import redirect, render, get_object_or_404
from django.core.paginator import Paginator
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.utils import timezone
from django.conf import settings
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.contrib.staticfiles import finders
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from playwright.async_api import async_playwright
from asgiref.sync import async_to_sync

from .forms import StudentForm, AdmissionForm, EnrollmentForm
from .models import *
from .filters import StudentFilter
from .services import get_fee_summary
from csc_crm.apps.student_attendance.models import Batch
from csc_crm.apps.admissions.models import Payment
from django.db.models import Prefetch, Sum, Count
from django.db.models import Q
from django.core.exceptions import PermissionDenied
from csc_crm.apps.leads.models import LeadCapture

def get_role(request):
    staff = getattr(request.user, 'staff_profile', None)
    return staff.role.role_name if staff and staff.role else None


def is_admin_manager(request):
    return get_role(request) in ['Admin', 'Manager']


def is_sales_team(request):
    return get_role(request) in ['Sales Exec Lead', 'Sales Exec']


def is_hr(request):
    return get_role(request) == 'HR'


def is_trainer(request):
    return get_role(request) == 'Trainer'

def get_safe_next(request):
    """
    Returns the ?next= / posted next URL (e.g. the filtered batch page the user
    came from) only if it points back to this site; otherwise None.
    """
    nxt = request.POST.get('next') or request.GET.get('next')
    if nxt and url_has_allowed_host_and_scheme(
        nxt,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return nxt
    return None


def student_list_url_for(student_obj):
    """
    Fallback when no ?next= is available: the student list filtered to the
    batch this student belongs to (or the plain list if they have no batch).
    """
    batch_id = (
        Enrollment.objects
        .filter(admission__student=student_obj, batch__isnull=False)
        .values_list('batch_id', flat=True)
        .first()
    )
    url = reverse('student_list')
    return f"{url}?batch={batch_id}" if batch_id else url



def get_selected_batch(request):
    """
    Validates ?batch=<id>.
      - no batch param            -> None (normal list)
      - invalid / missing batch   -> 404
      - Trainer, someone else's   -> 403
    """
    batch_param = request.GET.get('batch')

    if not batch_param:
        return None

    if not batch_param.isdigit():
        raise Http404("Batch not found")

    batch = (
        Batch.objects.select_related('course')
        .filter(id=batch_param)
        .first()
    )

    if not batch:
        raise Http404("Batch not found")

    if get_role(request) == 'Trainer':
        my_staff = getattr(request.user, 'staff_profile', None)
        if not my_staff or batch.trainer_id != my_staff.pk:
            raise PermissionDenied

    return batch


def _is_completed_batch(batch):                                         # NEW
    """A batch is completed once its end date is before today."""
    if batch is None:
        return False

    end_date = getattr(batch, 'end_date', None)
    if end_date and end_date < timezone.localdate():
        return True

    status = getattr(batch, 'display_status', '') or ''
    if callable(status):
        status = status()

    return str(status).lower() == 'completed'


def _available_batches():
    """Batches that are NOT completed (the only ones a student can join)."""
    return [
        b for b in Batch.objects.order_by('batch_name')
        if not _is_completed_batch(b)
    ]


def _available_batch_ids():
    return [b.id for b in _available_batches()]


def _own_leads(request):
    """
    Leads the logged-in user may use for an admission.
      - Sales Exec / Sales Exec Lead -> ONLY leads assigned to themselves
      - Admin / Manager              -> all leads
    """
    if is_sales_team(request):
        staff = getattr(request.user, 'staff_profile', None)

        if not staff:
            return LeadCapture.objects.none()

        return LeadCapture.objects.filter(assigned_to=staff)

    return LeadCapture.objects.all()


def _sales_exec_owns_lead(request, student_data):
    """
    Sales Exec may register an admission ONLY for one of their own leads:
    the posted lead_id (autofill) or a lead with the same phone / email.
    """
    own = _own_leads(request)

    posted = request.POST.get('lead_id', '').strip()
    if posted.isdigit() and own.filter(id=int(posted)).exists():
        return True

    phone = str(student_data.get('phone_no') or '').strip()
    email = str(student_data.get('email') or '').strip()

    match = Q()
    if phone:
        match |= Q(phone_no__endswith=phone[-10:])
    if email:
        match |= Q(email__iexact=email)

    if not match:
        return False

    return own.filter(match).exists()


@login_required
def search_lead_for_admission(request):
    """
    Lead lookup for the Student Register 'First Name' autofill.
      - Sales Exec sees ONLY their own leads (no other lead is ever returned)
      - enrolled leads are hidden
      - ?batches=1 -> list of NON-completed batches for the Batch dropdown
    """

    if not (is_admin_manager(request) or is_sales_team(request)):
        return JsonResponse({'leads': [], 'batches': []}, status=403)

    # ---------- batches mode (used by register.js) ----------
    if request.GET.get('batches'):
        return JsonResponse({
            'batches': [
                {
                    'id': b.id,
                    'batch_name': b.batch_name,
                    'course_id': b.course_id,
                }
                for b in _available_batches()
            ]
        })

    query = request.GET.get('q', '').strip()

    results = []

    if len(query) >= 2:
        leads = (
            _own_leads(request)
            .select_related('course_interested')
            .filter(lead_name__icontains=query)
            .exclude(initial_status='enrolled')
            .order_by('lead_name')[:10]
        )

        results = [
            {
                'id': lead.id,
                'lead_name': lead.lead_name,
                'email': lead.email,
                'phone_no': lead.phone_no,
                'initial_status': lead.initial_status,
                # Course id: matches the Course dropdown option value directly
                'course_interested': lead.course_interested_id,
                'course_interested_label': (
                    lead.course_interested.course_name
                    if lead.course_interested else ''
                ),
            }
            for lead in leads
        ]

    return JsonResponse({'leads': results})


def _mark_lead_enrolled(request, student_obj):
    """
    Once a student is registered, the matching lead becomes 'Enrolled'.
    Matches: the lead picked in the autofill (posted lead_id) and any lead
    with the same phone number or email as the new student.
    """
    lead_ids = set()

    posted = request.POST.get('lead_id', '').strip()
    if posted.isdigit():
        lead_ids.add(int(posted))

    match = Q(phone_no__endswith=student_obj.phone_no)
    if student_obj.email:
        match |= Q(email__iexact=student_obj.email)

    lead_ids.update(
        LeadCapture.objects.filter(match).values_list('id', flat=True)
    )

    if not lead_ids:
        return

    leads = (
        LeadCapture.objects
        .filter(id__in=lead_ids)
        .exclude(initial_status='enrolled')
    )

    for lead in leads:
        lead.initial_status = 'enrolled'
        lead.save(update_fields=['initial_status', 'updated_at'])



@login_required
def student(request):
    if not (is_admin_manager(request) or is_sales_team(request)):
        messages.error(
            request,
            "You do not have permission to access this page."
        )
        return redirect('staff_dashboard')

    student_form = StudentForm()
    admission_form = AdmissionForm()
    enrollment_form = EnrollmentForm()
    enrollment_form.fields['batch'].queryset = Batch.objects.filter(id__in=_available_batch_ids())

    courses = Course.objects.all()
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'

    locked_batch = None
    batch_param = request.GET.get('batch')

    if batch_param and batch_param.isdigit():
        locked_batch = (
            Batch.objects
            .select_related('course')
            .filter(id=batch_param)
            .first()
        )

    if request.method == "POST":

        student_form = StudentForm(request.POST, request.FILES)
        admission_form = AdmissionForm(request.POST)
        enrollment_form = EnrollmentForm(request.POST, request.FILES)
        enrollment_form.fields['batch'].queryset = Batch.objects.filter(id__in=_available_batch_ids())

        # Validate each form separately for accurate debugging
        student_valid = student_form.is_valid()
        admission_valid = admission_form.is_valid()
        enrollment_valid = enrollment_form.is_valid()

        print("\n========== STUDENT REGISTRATION DEBUG ==========")

        print("STUDENT VALID:", student_valid)
        print("STUDENT ERRORS:", student_form.errors.as_json())

        print("ADMISSION VALID:", admission_valid)
        print("ADMISSION ERRORS:", admission_form.errors.as_json())

        print("ENROLLMENT VALID:", enrollment_valid)
        print("ENROLLMENT ERRORS:", enrollment_form.errors.as_json())

        print("================================================\n")

        if student_valid and admission_valid and enrollment_valid:

            enrollment_preview = enrollment_form.save(commit=False)

            selected_course = admission_form.cleaned_data['course_name']

            # ---------- batch / lead checks ----------
            error_field = None
            error_text = None

            if (
                not enrollment_preview.batch
                or enrollment_preview.batch.course_id != selected_course.id
            ):
                error_field = 'batch'
                error_text = "Selected batch does not belong to selected course."

            elif _is_completed_batch(enrollment_preview.batch):
                error_field = 'batch'
                error_text = (
                    "Completed batches cannot be selected. "
                    "Please choose an active or upcoming batch."
                )

            elif (
                is_sales_team(request)
                and not _sales_exec_owns_lead(request, student_form.cleaned_data)
            ):
                error_field = 'first_name'
                error_text = (
                    "You can register an admission only for your own leads. "
                    "Select your lead from the First Name search."
                )

            if error_text:

                if is_ajax:
                    return JsonResponse({
                        'success': False,
                        'errors': {
                            error_field: [error_text]
                        }
                    })

                messages.error(request, error_text)

            else:
                try:
                    with transaction.atomic():

                        # Save student
                        student_obj = student_form.save()

                        print(
                            "STUDENT CREATED:",
                            student_obj.id,
                            student_obj.first_name
                        )

                        # Save ID proof documents
                        for file in request.FILES.getlist("id_proof"):
                            StudentDocument.objects.create(
                                student=student_obj,
                                document_type="id_proof",
                                document=file
                            )

                        # Save certificates
                        for file in request.FILES.getlist("certificate"):
                            StudentDocument.objects.create(
                                student=student_obj,
                                document_type="certificate",
                                document=file
                            )

                        # Create admission
                        admission = Admission.objects.create(
                            student=student_obj,
                            course_name=selected_course,
                            status="enrolled"
                        )

                        print("ADMISSION CREATED:", admission.id)

                        # Save enrollment
                        enrollment = enrollment_form.save(commit=False)
                        enrollment.admission = admission
                        enrollment.save()

                        print("ENROLLMENT CREATED:", enrollment.id)

                        # Update matching lead status
                        _mark_lead_enrolled(request, student_obj)

                    print(
                        "STUDENT REGISTRATION SUCCESS:",
                        student_obj.id
                    )

                    if is_ajax:
                        return JsonResponse({
                            'success': True,
                            'message': 'Student enrolled successfully!',
                            'redirect_url': reverse(
                                'staff_dashboard'
                                if is_sales_team(request)
                                else 'fee_dashboard'
                            )
                        })

                    messages.success(
                        request,
                        "Student enrolled successfully!"
                    )

                    if is_sales_team(request):
                        return redirect('staff_dashboard')

                    return redirect('fee_dashboard')

                except Exception as e:

                    # transaction.atomic automatically rolls back
                    # all database changes if an exception occurs.
                    print("\n========== STUDENT SAVE ERROR ==========")
                    print("ERROR TYPE:", type(e).__name__)
                    print("ERROR DETAILS:", repr(e))
                    print("========================================\n")

                    error_msg = (
                        f"Something went wrong while saving: {str(e)}"
                    )

                    if is_ajax:
                        return JsonResponse({
                            'success': False,
                            'errors': {
                                '__all__': [error_msg]
                            }
                        })

                    messages.error(request, error_msg)

        else:
            error_msg = "Form validation failed. Please check the fields."

            if is_ajax:
                errors = {
                    **student_form.errors.get_json_data(),
                    **admission_form.errors.get_json_data(),
                    **enrollment_form.errors.get_json_data(),
                }

                return JsonResponse({
                    'success': False,
                    'message': error_msg,
                    'errors': errors
                })

            messages.error(request, error_msg)

    # Only NON-completed batches go to the page. The Batch dropdown is built
    # from this list, so completed batches can never be selected.
    available_batches = [
        {
            'id': b.id,
            'batch_name': b.batch_name,
            'course_id': b.course_id,
        }
        for b in Batch.objects.order_by('batch_name')
        if not _is_completed_batch(b)
    ]

    return render(request, 'admissions/register.html', {
        'student_form': student_form,
        'admission_form': admission_form,
        'enrollment_form': enrollment_form,
        'courses': courses,
        'locked_batch': locked_batch,
        'available_batches': available_batches,
    })

def delete_student_document(request, pk):
    if not is_admin_manager(request):
        messages.error(request, "You do not have permission to delete documents.")
        return redirect('student_list')

    document = get_object_or_404(StudentDocument, pk=pk)
    student_id = document.student.id
    document_display_name = (
        os.path.basename(document.document.name)
        if document.document else "Document"
    )

    if request.method == "POST":
        if document.document:
            document.document.delete(save=False)

        document.delete()
        messages.success(
            request,
            f"Document '{document_display_name}' deleted successfully."
        )

    return redirect("edit_student", id=student_id)


def _get_summary_value(summary, key, default=0):
    if isinstance(summary, dict):
        return summary.get(key, default)
    return getattr(summary, key, default)


@login_required(login_url='staff_login')

def fee_dashboard(request):
    if not is_admin_manager(request):
        messages.error(request, "You do not have permission to access fee dashboard.")
        return redirect('staff_dashboard')

    students = (
        Student.objects
        .prefetch_related(
            Prefetch(
                'admissions',
                queryset=Admission.objects.select_related('course_name', 'enrollment__batch')
            ),
            'payments'
        )
        .annotate(total_paid_db=Sum('payments__amount'))
        .order_by('-id')
    )

    selected_batch_id = request.GET.get("batch", "")
    batches = Batch.objects.select_related('course').order_by('batch_name')

    batch_totals = {}

    fee_students = []
    student_fee_status = []

    for student in students:
        admission = student.admissions.first()

        enrollment = getattr(admission, 'enrollment', None) if admission else None
        batch = enrollment.batch if enrollment and enrollment.batch else None
        course = admission.course_name if admission and admission.course_name else None

        total_fee = (
            admission.course_name.course_fee
            if admission and admission.course_name else Decimal("0")
        )

        paid = student.total_paid_db or Decimal("0")
        pending = max(total_fee - paid, Decimal("0"))

        if batch:
            bt = batch_totals.setdefault(
                batch.id,
                {"label": batch.batch_name, "paid": 0, "pending": 0}
            )
            bt["paid"] += float(paid)
            bt["pending"] += float(pending)

        if pending > 0:
            fee_students.append(student)

        if pending <= 0:
            status = "Paid"
        elif paid == 0:
            status = "Pending"
        else:
            status = "Partial"

        if selected_batch_id and (not batch or str(batch.id) != selected_batch_id):
            continue

        student_fee_status.append({
            "student": student,
            "batch": batch,
            "course": course,
            "total_fee": total_fee,
            "paid": paid,
            "pending": pending,
            "status": status,
        })

    latest_payments = (
        Payment.objects
        .select_related('student')
        .order_by('-date', '-id')[:5]
    )

    selected_student_id = request.GET.get("student_id")
    remaining_payments = 0

    if request.method == "POST":
        student_id = request.POST.get("student")

        try:
            amount = Decimal(str(request.POST.get("amount", "")).strip())
        except (InvalidOperation, TypeError, ValueError):
            messages.error(request, "Invalid amount.")
            return redirect("fee_dashboard")

        mode = request.POST.get("mode")
        reference = request.POST.get("reference") or f"TXN{uuid.uuid4().hex[:8].upper()}"
        remarks = request.POST.get("remarks")

        student_obj = Student.objects.prefetch_related(
            Prefetch(
                'admissions',
                queryset=Admission.objects.select_related('course_name')
            ),
            'payments'
        ).get(id=student_id)

        admission = student_obj.admissions.first()

        total_fee = (
            admission.course_name.course_fee
            if admission and admission.course_name else Decimal("0")
        )

        paid_amount = sum((p.amount for p in student_obj.payments.all()), Decimal("0"))
        pending_amount = max(total_fee - paid_amount, Decimal("0"))

        if amount <= 0:
            messages.error(request, "Amount must be greater than 0.")
            return redirect("fee_dashboard")

        if amount > pending_amount:
            messages.error(
                request,
                f"Only remaining amount ₹{pending_amount} can be paid."
            )
            return redirect("fee_dashboard")

        payment_count = student_obj.payments.count()

        if payment_count >= 6:
            messages.error(request, "Only 6 payments allowed.")
            return redirect("fee_dashboard")

        if payment_count == 5 and amount != pending_amount:
            messages.error(
                request,
                f"6th payment must clear full remaining amount ₹{pending_amount}"
            )
            return redirect("fee_dashboard")

        Payment.objects.create(
            student=student_obj,
            amount=amount,
            mode=mode,
            reference_id=reference,
            remarks=remarks,
        )

        remaining_payments = 6 - (payment_count + 1)

        if pending_amount - amount <= 0:
            messages.success(request, "Payment Successful! Full fee has been paid.")
        else:
            messages.success(
                request,
                f"Payment Successful! Remaining payments: {remaining_payments}"
            )

        return redirect("fee_dashboard")

    if request.GET.get("format") == "excel":
        wb = Workbook()
        ws = wb.active
        ws.title = "Fee Payments"

        ws.append([
            "Student", "Course", "Batch",
            "Amount", "Mode", "Reference", "Date"
        ])

        header_fill = PatternFill(
            start_color="FFC000",
            end_color="FFC000",
            fill_type="solid"
        )

        for cell in ws[1]:
            cell.font = Font(bold=True)
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center")

        payments = Payment.objects.select_related(
            'student'
        ).prefetch_related(
            Prefetch(
                'student__admissions',
                queryset=Admission.objects.select_related('course_name')
            )
        ).order_by('-date', '-id')

        for payment in payments:
            admission = payment.student.admissions.first()
            enrollment = getattr(admission, "enrollment", None)

            ws.append([
                f"{payment.student.first_name} {payment.student.last_name}",
                admission.course_name.course_name if admission and admission.course_name else "-",
                enrollment.batch.batch_name if enrollment else "-",
                payment.amount,
                payment.mode,
                payment.reference_id,
                str(payment.date),
            ])

        for col, width in {
            "A": 25, "B": 25, "C": 18,
            "D": 15, "E": 15, "F": 20, "G": 18
        }.items():
            ws.column_dimensions[col].width = width

        response = HttpResponse(
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        response["Content-Disposition"] = 'attachment; filename="fee_payments.xlsx"'
        wb.save(response)
        return response

    summary = get_fee_summary()

    collected = _get_summary_value(summary, "collected", 0) or 0
    outstanding = _get_summary_value(summary, "outstanding", 0) or 0
    total_expected = collected + outstanding

    collection_percentage = (
        round((collected / total_expected) * 100)
        if total_expected else 0
    )

    chart_data = {
        "collection": {
            "collected": float(collected),
            "outstanding": float(outstanding),
        },
        "batches": list(batch_totals.values()),
    }

    return render(request, "admissions/fee_dashboard.html", {
        "students": fee_students,
        "payments": latest_payments,
        "summary": summary,
        "remaining_payments": remaining_payments,
        "student_fee_status": student_fee_status,
        "selected_student_id": selected_student_id,
        "collection_percentage": collection_percentage,
        "batches": batches,
        "selected_batch_id": selected_batch_id,
        "chart_data": chart_data,
    })

@login_required(login_url='staff_login')
def search_student_by_name(request):
    if not is_admin_manager(request):
        raise PermissionDenied

    q = request.GET.get("q", "").strip()

    if len(q) < 2:
        return JsonResponse({"students": []})

    qs = Student.objects.prefetch_related(
        Prefetch(
            'admissions',
            queryset=Admission.objects.select_related('enrollment__batch')
        )
    )

    for word in q.split():
        qs = qs.filter(Q(first_name__icontains=word) | Q(last_name__icontains=word))

    data = []
    for s in qs[:10]:
        admission = s.admissions.first()
        enrollment = getattr(admission, 'enrollment', None) if admission else None
        batch = enrollment.batch if enrollment and enrollment.batch else None

        data.append({
            "id": s.id,
            "name": f"{s.first_name} {s.last_name}".strip(),
            "batch": batch.batch_name if batch else "",
        })

    return JsonResponse({"students": data})


@login_required(login_url='staff_login')
def payment_history_all(request):
    if not is_admin_manager(request):
        messages.error(request, "You do not have permission to view payment history.")
        return redirect('staff_dashboard')

    payments = Payment.objects.select_related("student").order_by("-date", "-id")

    q = request.GET.get("q", "").strip()
    if q:
        for word in q.split():
            payments = payments.filter(
                Q(student__first_name__icontains=word) |
                Q(student__last_name__icontains=word)
            )

    total_amount = payments.aggregate(total=Sum("amount"))["total"] or 0

    return render(request, "admissions/payment_history.html", {
        "payments": payments,
        "q": q,
        "total_count": payments.count(),
        "total_amount": total_amount,
    })


@login_required(login_url='staff_login')
def student_detail(request, pk):
    if not (is_admin_manager(request) or is_hr(request)):
        messages.error(request, "You do not have permission to view student details.")
        return redirect('staff_dashboard')

    student_obj = get_object_or_404(Student, id=pk)

    payments = student_obj.payments.all()

    return render(request, 'students/detail.html', {
        'student': student_obj,
        'payments': payments,
        'total_paid': student_obj.total_paid(),
        'pending': student_obj.pending_amount(),
    })


def link_callback(uri):
    if uri.startswith(settings.STATIC_URL):
        path = finders.find(
            uri.replace(settings.STATIC_URL, "")
        )
        if path:
            return path

    return uri


async def html_to_pdf(url, cookies=None):
    """
    Opens `url` in headless Chromium and returns the PDF bytes.
    `cookies` = the logged-in user's session cookie, so that the
    login_required receipt_pdf page opens as the receipt (not the login page).
    """
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)

        try:
            context = await browser.new_context()

            if cookies:
                await context.add_cookies(cookies)

            page = await context.new_page()
            response = await page.goto(url, wait_until="networkidle")

            if response is None or response.status >= 400:
                raise RuntimeError(
                    f"Receipt page failed to load (status: "
                    f"{response.status if response else 'no response'})"
                )

            # session cookie missing/expired -> redirected to login page
            if "login" in page.url.lower():
                raise RuntimeError("Session not accepted, redirected to login page.")

            await page.wait_for_load_state("networkidle")
            await page.emulate_media(media="print")

            pdf = await page.pdf(
                format="A4",
                print_background=True,
                prefer_css_page_size=True,
                margin={
                    "top": "8mm",
                    "bottom": "8mm",
                    "left": "8mm",
                    "right": "8mm"
                },
            )

            return pdf

        finally:
            await browser.close()


def generate_receipt(request, pk):
    if not is_admin_manager(request):
        messages.error(request, "You do not have permission to generate receipts.")
        return redirect('staff_dashboard')

    payment = get_object_or_404(Payment, id=pk)

    url = request.build_absolute_uri(
        reverse("receipt_pdf", args=[pk])
    )

    # pass the logged-in user's session to the headless browser
    session_value = request.COOKIES.get(settings.SESSION_COOKIE_NAME)
    cookies = []

    if session_value:
        cookies.append({
            "name": settings.SESSION_COOKIE_NAME,
            "value": session_value,
            "url": request.build_absolute_uri("/"),
        })

    try:
        pdf = async_to_sync(html_to_pdf)(url, cookies)
    except Exception as e:
        messages.error(request, f"Could not generate receipt PDF: {e}")
        return redirect('preview_receipt', pk=pk)

    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = (
        f'attachment; filename="receipt_{pk}.pdf"'
    )

    return response


def _batch_fee_summary(batch):
    students = (
        Student.objects
        .filter(admissions__enrollment__batch=batch)
        .distinct()
        .prefetch_related(
            Prefetch(
                'admissions',
                queryset=Admission.objects.select_related('course_name')
            ),
            'payments',
        )
    )

    collected = 0
    outstanding = 0
    pending_students = 0

    for s in students:
        admission = s.admissions.first()
        total_fee = (
            admission.course_name.course_fee
            if admission and admission.course_name else 0
        )
        paid = sum(p.amount for p in s.payments.all())
        pending = max(total_fee - paid, 0)

        collected += paid
        outstanding += pending
        if pending > 0:
            pending_students += 1

    return {
        "collected": collected,
        "outstanding": outstanding,
        "pending_students": pending_students,
    }


@login_required(login_url='staff_login')
def _batch_list_response(request, *, overview_url, reset_url,
                         subtitle, show_cards, show_add):
    if not (is_admin_manager(request) or is_hr(request) or is_trainer(request)):
        messages.error(request, "You do not have permission to access this page.")
        return redirect('staff_dashboard')

    my_staff = getattr(request.user, 'staff_profile', None)
    my_role = get_role(request)

    batches_qs = Batch.objects.select_related('course').order_by('batch_name')
    students_qs = Student.objects.all()
    active_qs = Admission.objects.filter(status="enrolled")

    if my_role == 'Trainer':
        batches_qs = batches_qs.filter(trainer=my_staff)
        students_qs = students_qs.filter(
            admissions__enrollment__batch__trainer=my_staff
        ).distinct()
        active_qs = active_qs.filter(enrollment__batch__trainer=my_staff)

    q = request.GET.get('q', '').strip()
    course_id = request.GET.get('course', '')

    if q:
        batches_qs = batches_qs.filter(batch_name__icontains=q)

    if course_id.isdigit():
        batches_qs = batches_qs.filter(course_id=course_id)

    counts = {
        r['batch_id']: r['c']
        for r in Enrollment.objects.values('batch_id').annotate(c=Count('id'))
    }

    batch_rows = [
        {"batch": b, "total_students": counts.get(b.id, 0)}
        for b in batches_qs
    ]

    context = {
        'batch_rows': batch_rows,
        'courses': Course.objects.all(),
        'q': q,
        'selected_course': course_id,
        'overview_url': overview_url,
        'reset_url': reset_url,
        'subtitle': subtitle,
        'show_cards': show_cards,
        'show_add': show_add,
    }

    if show_cards:
        context.update({
            'total_students': students_qs.count(),
            'active_students': active_qs.count(),
            'summary': get_fee_summary(),
        })

    return render(request, 'admissions/batch_list.html', context)


@login_required(login_url='staff_login')
def batch_list(request):
    return _batch_list_response(
        request,
        overview_url='student_list',
        reset_url='batch_list',
        subtitle='Select a batch to view its students',
        show_cards=True,
        show_add=True,
    )


@login_required(login_url='staff_login')
def search_batch_list(request):
    return _batch_list_response(
        request,
        overview_url='search_students',
        reset_url='search_batch_list',
        subtitle='Select a batch to search and filter its students',
        show_cards=False,
        show_add=False,
    )


@login_required(login_url='staff_login')
def student_list(request):
    if not (is_admin_manager(request) or is_hr(request) or is_trainer(request)):
        messages.error(request, "You do not have permission to access student list.")
        return redirect('staff_dashboard')

    my_staff = getattr(request.user, 'staff_profile', None)
    my_role = get_role(request)

    selected_batch = get_selected_batch(request)

    students = Student.objects.prefetch_related(
        'payments',
        'admissions__enrollment',
        'admissions__course_name',
    ).all()

    if my_role == 'Trainer':
        students = students.filter(
            admissions__enrollment__batch__trainer=my_staff
        ).distinct()

    student_filter = StudentFilter(request.GET, queryset=students)
    filtered_students = student_filter.qs.distinct().order_by('-id')

    paginator = Paginator(filtered_students, 10)
    page_obj = paginator.get_page(request.GET.get("page"))

    active_students_qs = Admission.objects.filter(status="enrolled")

    if my_role == 'Trainer':
        active_students_qs = active_students_qs.filter(
            enrollment__batch__trainer=my_staff
        )

    if selected_batch:
        active_students = active_students_qs.filter(
            enrollment__batch=selected_batch
        ).count()
        summary = _batch_fee_summary(selected_batch)
        courses_ctx = Course.objects.filter(id=selected_batch.course_id)
    else:
        active_students = active_students_qs.count()
        summary = get_fee_summary()
        courses_ctx = Course.objects.all()

    format = request.GET.get('format')

    if format == 'excel':
        wb = Workbook()
        ws = wb.active
        ws.title = "Students"

        headers = [
            "Student", "Course", "Batch",
            "Phone", "Payment Status", "Joined"
        ]

        ws.append(headers)

        header_fill = PatternFill(
            start_color="FFC000",
            end_color="FFC000",
            fill_type="solid"
        )

        for cell in ws[1]:
            cell.font = Font(bold=True)
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center")

        for s in filtered_students:
            for admission in s.admissions.all():
                enrollment = getattr(admission, 'enrollment', None)

                ws.append([
                    f"{s.first_name} {s.last_name}",
                    str(admission.course_name) if admission else "-",
                    str(enrollment.batch)
                    if enrollment and enrollment.batch else "-",
                    s.phone_no,
                    enrollment.payment_status if enrollment else "-",
                    str(enrollment.start_date) if enrollment else "-"
                ])

        for col, width in {
            'A': 25, 'B': 20, 'C': 15,
            'D': 18, 'E': 18, 'F': 18
        }.items():
            ws.column_dimensions[col].width = width

        response = HttpResponse(
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        response['Content-Disposition'] = 'attachment; filename=students.xlsx'
        wb.save(response)
        return response

    if format == 'pdf':
        response = HttpResponse(content_type='application/pdf')
        response['Content-Disposition'] = 'attachment; filename="students.pdf"'

        data = [[
            "Student", "Course", "Batch",
            "Phone", "Payment Status", "Joined"
        ]]

        for s in filtered_students:
            for admission in s.admissions.all():
                enrollment = getattr(admission, 'enrollment', None)

                data.append([
                    f"{s.first_name} {s.last_name}",
                    str(admission.course_name) if admission else "-",
                    str(enrollment.batch)
                    if enrollment and enrollment.batch else "-",
                    s.phone_no,
                    enrollment.payment_status if enrollment else "-",
                    str(enrollment.start_date) if enrollment else "-"
                ])

        doc = SimpleDocTemplate(response)
        styles = getSampleStyleSheet()

        title = Paragraph("Student Report", styles['Title'])
        table = Table(data)

        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.gold),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.black),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 10),
            ('BACKGROUND', (0, 1), (-1, -1), colors.whitesmoke),
            ('GRID', (0, 0), (-1, -1), 1, colors.grey),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ]))

        doc.build([
            title,
            Spacer(1, 12),
            table
        ])

        return response

    batches_qs = Batch.objects.all()

    if my_role == 'Trainer':
        batches_qs = batches_qs.filter(trainer=my_staff)

    return render(request, 'admissions/student_list.html', {
        'page_obj': page_obj,
        'filter': student_filter,
        'courses': courses_ctx,
        'selected_batch': selected_batch,
        'batches': batches_qs,
        'total_students': filtered_students.count(),
        'active_students': active_students,
        'summary': summary
    })


@login_required(login_url='staff_login')
def edit_student(request, id):
    if not is_admin_manager(request):
        messages.error(request, "You do not have permission to edit students.")
        return redirect('student_list')

    student_obj = get_object_or_404(Student, id=id)
    admission = get_object_or_404(Admission, student=student_obj)
    enrollment = get_object_or_404(Enrollment, admission=admission)

    courses = Course.objects.all()

    batches = (
        Batch.objects.filter(course_id=admission.course_name_id)
        if admission.course_name_id
        else Batch.objects.none()
    )

    if request.method == 'POST':
        student_obj.first_name = request.POST.get('first_name')
        student_obj.last_name = request.POST.get('last_name')
        student_obj.email = request.POST.get('email')
        student_obj.phone_no = request.POST.get('phone_no')
        student_obj.dob = request.POST.get('dob')
        student_obj.gender = request.POST.get('gender')
        student_obj.guardian_name = request.POST.get('guardian_name')
        student_obj.guardian_phone_no = request.POST.get('guardian_phone_no')

        educational_qualification = request.POST.get('educational_qualification')

        if educational_qualification:
            student_obj.educational_qualification = educational_qualification

        student_obj.address = request.POST.get('address')

        if request.FILES.get('photo'):
            student_obj.photo = request.FILES.get('photo')

        if request.FILES.get('id_proof'):
            student_obj.id_proof = request.FILES.get('id_proof')

        if request.FILES.get('certificate'):
            student_obj.certificate = request.FILES.get('certificate')

        student_obj.save()

        course_id = request.POST.get('course_name')

        if course_id:
            admission.course_name_id = course_id

        admission.status = "enrolled"
        admission.save()

        batch_id = request.POST.get('batch')
        old_batch_id = enrollment.batch_id

        if batch_id:
            enrollment.batch_id = batch_id

        enrollment.start_date = request.POST.get('start_date')
        enrollment.save()

        messages.success(
            request,
            " Student details updated successfully"
        )

        # Return to the exact page the user came from (same batch, filters and
        # page number). If the student was moved to a different batch they no
        # longer appear in the old one, so show the new batch instead.
        batch_changed = (
            batch_id and str(old_batch_id) != str(batch_id)
        )
        next_url = get_safe_next(request)

        if next_url and not batch_changed:
            return redirect(next_url)

        return redirect(student_list_url_for(student_obj))

    return render(request, "admissions/edit_student.html", {
        'student': student_obj,
        'admission': admission,
        'enrollment': enrollment,
        'courses': courses,
        'batches': batches,
        'back_url': get_safe_next(request) or student_list_url_for(student_obj),
    })


@login_required(login_url='staff_login')
def delete_student(request, id):
    if not is_admin_manager(request):
        messages.error(request, "You do not have permission to delete students.")
        return redirect('student_list')

    student_obj = get_object_or_404(Student, id=id)
    back_url = get_safe_next(request) or student_list_url_for(student_obj)
    student_obj.delete()

    messages.success(request, "Student deleted successfully")

    return redirect(back_url)


@login_required(login_url='staff_login')
def search_students(request):
    if not (is_admin_manager(request) or is_hr(request) or is_trainer(request)):
        messages.error(request, "You do not have permission to search students.")
        return redirect('staff_dashboard')

    my_staff = getattr(request.user, 'staff_profile', None)
    my_role = get_role(request)

    selected_batch = get_selected_batch(request)

    students = Student.objects.prefetch_related(
        'admissions__course_name',
        'admissions__enrollment'
    )

    if my_role == 'Trainer':
        students = students.filter(
            admissions__enrollment__batch__trainer=my_staff
        )

    student_filter = StudentFilter(
        request.GET,
        queryset=students
    )

    filtered_students = student_filter.qs.distinct().order_by('-id')
    format = request.GET.get('format')

    if format == 'excel':
        wb = Workbook()
        ws = wb.active
        ws.title = "Search Results"

        headers = [
            "Student", "Student ID", "Course",
            "Status", "Fee", "Joined"
        ]

        ws.append(headers)

        header_fill = PatternFill(
            start_color="FFC000",
            end_color="FFC000",
            fill_type="solid"
        )

        for cell in ws[1]:
            cell.font = Font(bold=True)
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center")

        ids_param = request.GET.get('ids')

        if ids_param:
            selected_ids = [
                i for i in ids_param.split(',')
                if i.strip().isdigit()
            ]
            export_students = filtered_students.filter(
                id__in=selected_ids
            )
        else:
            export_students = filtered_students

        for student_obj in export_students:
            for admission in student_obj.admissions.all():
                enrollment = getattr(admission, 'enrollment', None)

                if student_obj.pending_amount() <= 0:
                    fee_status = "Paid"
                elif student_obj.total_paid() > 0:
                    fee_status = "Partial"
                else:
                    fee_status = "Pending"

                ws.append([
                    f"{student_obj.first_name} {student_obj.last_name}",
                    f"STU{student_obj.id}",
                    str(admission.course_name)
                    if admission.course_name else "-",
                    admission.status,
                    fee_status,
                    str(enrollment.start_date)
                    if enrollment else "-",
                ])

        for col, width in {
            'A': 25, 'B': 12, 'C': 20,
            'D': 15, 'E': 12, 'F': 15
        }.items():
            ws.column_dimensions[col].width = width

        response = HttpResponse(
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )

        response['Content-Disposition'] = (
            'attachment; filename=search_results.xlsx'
        )

        wb.save(response)
        return response

    try:
        per_page = int(request.GET.get('per_page', 10))

        if per_page not in (10, 25, 50, 100):
            per_page = 10

    except (TypeError, ValueError):
        per_page = 10

    paginator = Paginator(filtered_students, per_page)

    page_obj = paginator.get_page(
        request.GET.get('page', 1)
    )

    querydict = request.GET.copy()
    querydict.pop('page', None)
    querydict.pop('format', None)

    base_query = querydict.urlencode()

    batches_qs = Batch.objects.all()

    if my_role == 'Trainer':
        batches_qs = batches_qs.filter(trainer=my_staff)

    return render(request, "admissions/search_students.html", {
        'filter': student_filter,
        'page_obj': page_obj,
        'courses': Course.objects.all(),
        'batches': batches_qs,
        'per_page': per_page,
        'base_query': base_query,
        'selected_batch': selected_batch,
    })


@login_required(login_url='staff_login')
def view_student(request, id):
    my_staff = getattr(request.user, 'staff_profile', None)
    my_role = get_role(request)

    if not (
        is_admin_manager(request)
        or is_hr(request)
        or is_trainer(request)
    ):
        messages.error(request, "You do not have permission to view students.")
        return redirect('staff_dashboard')

    student_obj = get_object_or_404(
        Student.objects.prefetch_related(
            'payments',
            'admissions__course_name',
            'admissions__enrollment'
        ),
        id=id
    )

    if my_role == 'Trainer':
        if not student_obj.admissions.filter(
            enrollment__batch__trainer=my_staff
        ).exists():
            raise PermissionDenied

        return render(request, "admissions/view_student_trainer.html", {
            'student': student_obj,
            'back_url': get_safe_next(request) or student_list_url_for(student_obj),
        })

    admission = student_obj.admissions.first()
    enrollment = admission.enrollment if admission else None
    payments = student_obj.payments.all().order_by('-date')

    return render(request, "admissions/view_student.html", {
        'student': student_obj,
        'admission': admission,
        'enrollment': enrollment,
        'payments': payments,
        'total_paid': student_obj.total_paid(),
        'pending': student_obj.pending_amount(),
        'back_url': get_safe_next(request) or student_list_url_for(student_obj),
    })


def check_email(request):
    email = request.GET.get('email')
    exclude_id = request.GET.get('exclude_id')

    qs = Student.objects.filter(email=email)

    if exclude_id:
        qs = qs.exclude(pk=exclude_id)

    return JsonResponse({
        'exists': qs.exists()
    })


def check_phone(request):
    phone = request.GET.get('phone')
    exclude_id = request.GET.get('exclude_id')

    qs = Student.objects.filter(phone_no=phone)
    guardian_qs = Student.objects.filter(guardian_phone_no=phone)

    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
        guardian_qs = guardian_qs.exclude(pk=exclude_id)

    return JsonResponse({
        'exists': qs.exists(),
        'guardian_exists': guardian_qs.exists()
    })


@login_required(login_url='staff_login')
def preview_receipt(request, pk):
    if not is_admin_manager(request):
        messages.error(request, "You do not have permission to view receipts.")
        return redirect('staff_dashboard')

    payment = get_object_or_404(Payment, id=pk)
    admission = payment.student.admissions.first()

    enrollment = (
        admission.enrollment
        if admission and hasattr(admission, 'enrollment')
        else None
    )

    return render(request, "admissions/preview_receipt.html", {
        'payment': payment,
        'student_name': (
            f"{payment.student.first_name} "
            f"{payment.student.last_name}"
        ),
        'phone': payment.student.phone_no,
        'email': payment.student.email,
        'course': admission.course_name if admission else "-",
        'batch': enrollment.batch if enrollment else "-",
        'total_fee': payment.student.total_fee(),
        'total_paid': payment.student.total_paid(),
        'pending': payment.student.pending_amount(),
        'today': timezone.localdate(),
    })


@login_required(login_url='staff_login')
def receipt_pdf(request, pk):
    if not is_admin_manager(request):
        messages.error(request, "You do not have permission to view receipts.")
        return redirect('staff_dashboard')

    payment = get_object_or_404(Payment, id=pk)
    admission = payment.student.admissions.first()

    enrollment = (
        admission.enrollment
        if admission and hasattr(admission, "enrollment")
        else None
    )

    return render(request, "admissions/fee_receipt.html", {
        "payment": payment,
        "student_name": (
            f"{payment.student.first_name} "
            f"{payment.student.last_name}"
        ),
        "phone": payment.student.phone_no,
        "email": payment.student.email,
        "course": admission.course_name if admission else "-",
        "batch": enrollment.batch if enrollment else "-",
        "total_fee": payment.student.total_fee(),
        "total_paid": payment.student.total_paid(),
        "pending": payment.student.pending_amount(),
        "today": timezone.localdate(),
    })