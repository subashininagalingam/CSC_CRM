from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .forms import SalesTargetForm, SalesTargetUpdateForm
from .models import SalesTarget
from .permissions import PERMISSIONS, ROLE_GROUPS, get_group, leads_permission


def _my_staff(request):
    return getattr(request.user, 'staff_profile', None)


TARGETS_PER_PAGE = 10


def _paginate(request, items):
    """Returns the context needed by partials/target_pagination.html"""
    paginator = Paginator(items, TARGETS_PER_PAGE)
    page_obj = paginator.get_page(request.GET.get('page'))

    return {
        'page_obj': page_obj,
        'page_range': list(
            paginator.get_elided_page_range(page_obj.number, on_each_side=1, on_ends=1)
        ),
    }


def _sales_exec_role_filter():
    """Q() that matches targets whose staff has a Sales Exec role
    (Sales Exec, BDE, Telecaller ...), taken from permissions.ROLE_GROUPS."""
    role_filter = Q()

    for role, group in ROLE_GROUPS.items():
        if group == 'sales_exec':
            role_filter |= Q(assigned_to__role__role_name__iexact=role)

    return role_filter


def can_manage_sales_target(request, target):
    """
    ADMIN / MANAGER -> any target
    SALES LEAD      -> only targets assigned by them
    everyone else   -> none (HR and Sales Exec are view only)
    """
    group = get_group(request)

    if group == 'admin':
        return True

    if group == 'sales_lead':
        staff = _my_staff(request)
        return bool(staff and target.assigned_by_id == staff.id)

    return False


def _flash_form_errors(request, form):
    for field, errors in form.errors.items():
        label = ''

        if field != '__all__':
            label = f"{form.fields[field].label or field}: "

        for error in errors:
            messages.error(request, f'{label}{error}')


# ==========================================================
# ENROLLMENT TARGET (TEAM PAGE)
# ADMIN / MANAGER / HR -> all targets
# SALES LEAD           -> targets of their Sales Exec team
# SALES EXEC           -> no team page, sent to "My Enrollment Target"
# ==========================================================
@leads_permission('sales_target_page')
def sales_target_list(request):

    staff = _my_staff(request)
    group = get_group(request)

    if group == 'sales_exec':
        return redirect('leads:my_sales_target')

    targets_qs = SalesTarget.objects.select_related(
        'assigned_to',
        'assigned_to__role',
        'assigned_by',
    )

    if group == 'sales_lead':
        if not staff:
            messages.error(request, 'Staff profile not found.')
            return redirect('staff_dashboard')

        # only the Sales Exec team (not their own target, not other Sales Leads)
        targets_qs = targets_qs.filter(_sales_exec_role_filter())

    targets = list(targets_qs)

    for target in targets:
        manage = can_manage_sales_target(request, target)

        target.can_edit = manage
        target.can_delete = manage

    achieved_count = sum(1 for t in targets if t.status == 'achieved')
    active_count = sum(1 for t in targets if t.status == 'active')
    missed_count = sum(1 for t in targets if t.status in ('missed', 'no_leads'))

    can_assign = group in PERMISSIONS['sales_target_manage']

    # paginate after the counts, so the summary cards cover every target
    pagination = _paginate(request, targets)

    context = {
        'targets': pagination['page_obj'],
        **pagination,

        'form': SalesTargetForm(user=request.user) if can_assign else None,
        'edit_form': SalesTargetUpdateForm() if can_assign else None,

        'can_assign': can_assign,
        'is_sales_lead': group == 'sales_lead',

        'total_count': len(targets),
        'achieved_count': achieved_count,
        'active_count': active_count,
        'missed_count': missed_count,

        'page_title': 'Enrollment Target',
    }

    return render(request, 'leads/sales_target_list.html', context)


# ==========================================================
# MY ENROLLMENT TARGET
# SALES LEAD / SALES EXEC -> only their own target(s)
# ==========================================================
@leads_permission('my_sales_target_page')
def my_sales_target(request):

    staff = _my_staff(request)

    if not staff:
        messages.error(request, 'Staff profile not found.')
        return redirect('staff_dashboard')

    today = timezone.localdate()

    targets = list(
        SalesTarget.objects
        .select_related('assigned_by')
        .filter(assigned_to=staff)
        .order_by('-start_date', '-id')
    )

    for target in targets:
        target.remaining_count = max(target.needed_count - target.enrolled_total, 0)
        target.days_left = 0 if target.is_ended else max((target.end_date - today).days, 0)

    # the target that is running today
    current = next(
        (t for t in targets if t.start_date <= today <= t.end_date),
        None
    )

    history = [t for t in targets if t is not current]

    # one table: the running target first, then the others
    rows = ([current] if current else []) + history

    context = {
        'current': current,
        'history': history,
        **_paginate(request, rows),
        'page_title': 'My Enrollment Target',
    }

    return render(request, 'leads/my_sales_target.html', context)


# ==========================================================
# ASSIGN  (ADMIN / MANAGER / SALES LEAD)
# ==========================================================
@leads_permission('sales_target_manage')
@require_POST
def sales_target_assign(request):

    staff = _my_staff(request)

    if not staff:
        messages.error(request, 'Staff profile not found for the logged-in user.')
        return redirect('leads:sales_target')

    form = SalesTargetForm(request.POST, user=request.user)

    if form.is_valid():
        target = form.save(commit=False)
        target.assigned_by = staff
        target.save()

        messages.success(
            request,
            f'Enrollment target assigned to {target.assigned_to.full_name()}.'
        )
    else:
        _flash_form_errors(request, form)

    return redirect('leads:sales_target')


# ==========================================================
# UPDATE  (percent / end date only)
# ==========================================================
@leads_permission('sales_target_manage')
@require_POST
def sales_target_update(request, pk):

    target = get_object_or_404(SalesTarget, pk=pk)

    if not can_manage_sales_target(request, target):
        raise PermissionDenied

    form = SalesTargetUpdateForm(request.POST, instance=target)

    if form.is_valid():
        form.save()

        messages.success(
            request,
            f'Enrollment target for {target.assigned_to.full_name()} updated successfully!'
        )
    else:
        _flash_form_errors(request, form)

    return redirect('leads:sales_target')


# ==========================================================
# DELETE
# ==========================================================
@leads_permission('sales_target_manage')
@require_POST
def sales_target_delete(request, pk):

    target = get_object_or_404(SalesTarget, pk=pk)

    if not can_manage_sales_target(request, target):
        raise PermissionDenied

    staff_name = target.assigned_to.full_name()
    target.delete()

    messages.success(request, f'Enrollment target for {staff_name} deleted.')

    return redirect('leads:sales_target')