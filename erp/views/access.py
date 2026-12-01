"""Permission settings: role matrix, membership changes, audit."""
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from erp import models as m
from erp.services import access

ACCESS_ERRORS = (ValidationError,)


def target_organization(request):
    """The organization named by the POST, limited to what this user may edit."""
    value = (request.POST.get('organization') or '').strip()
    organization = access.manageable_organizations(request.user).filter(pk=value).first() if value.isdigit() else None
    if organization is None:
        raise PermissionDenied('没有该组织的权限管理授权。')
    return organization


def console_url(organization, role=None):
    query = f'?org={organization.pk}'
    if role:
        query += f'&role={role}'
    return redirect(f'{reverse("organizations")}{query}')


def manageable_membership(request, pk):
    memberships = m.Membership.objects.select_related('organization', 'user').filter(
        organization__in=access.manageable_organizations(request.user),
    )
    return get_object_or_404(memberships, pk=pk)


def error_text(exc):
    return '；'.join(exc.messages) if isinstance(exc, ValidationError) else str(exc)


@login_required
@require_POST
def save_matrix(request):
    organization = target_organization(request)
    role = request.POST.get('role', '')
    desired = {key: True for key in request.POST.getlist('perm')}
    try:
        changes = access.save_matrix(request.user, organization, role,
                                     desired, reset=request.POST.get('reset') == '1')
    except ACCESS_ERRORS as exc:
        messages.error(request, error_text(exc))
    else:
        if changes:
            messages.success(request, f'已保存 {len(changes)} 项权限调整，新设置对下一次请求立即生效。')
        else:
            messages.success(request, '当前勾选与默认矩阵一致，未写入额外调整。')
    return console_url(organization, role if role in access.ROLE_VALUES else None)


@login_required
@require_POST
def update_member(request, pk):
    membership = manageable_membership(request, pk)
    role = request.POST.get('role', membership.role)
    scope = request.POST.get('scope', membership.scope)
    try:
        changed = access.amend_membership(request.user, membership, role, scope)
    except ACCESS_ERRORS as exc:
        messages.error(request, error_text(exc))
    else:
        messages.success(request, '组织授权已更新。' if changed else '授权没有变化。')
    return console_url(membership.organization)


@login_required
@require_POST
def remove_member(request, pk):
    membership = manageable_membership(request, pk)
    organization = membership.organization
    try:
        access.remove_membership(request.user, membership)
    except ACCESS_ERRORS as exc:
        messages.error(request, error_text(exc))
    else:
        messages.success(request, '已移除该组织授权。')
    return console_url(organization)


@login_required
@require_POST
def add_member(request):
    organization = target_organization(request)
    value = (request.POST.get('account') or '').strip()
    account = get_user_model().objects.filter(pk=value, is_active=True).first() if value.isdigit() else None
    if account is None:
        messages.error(request, '请选择启用状态的账号。')
        return console_url(organization)
    try:
        access.add_membership(request.user, organization, account,
                              request.POST.get('role', ''), request.POST.get('scope', ''))
    except ACCESS_ERRORS as exc:
        messages.error(request, error_text(exc))
    else:
        messages.success(request, '已为该账号添加组织授权。')
    return console_url(organization)
