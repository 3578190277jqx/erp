"""Organization permission administration: role matrix, memberships, audit.

The matrix never replaces the built-in rules; a stored adjustment only wins for
the single (organization, role, module, action) it names. The settings module
itself cannot be adjusted, so nobody can grant themselves this screen.
"""
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from erp import models as m
from erp.permission_catalog import ACTION_LABELS, ALIASES, MODULE_TITLES, actions_for
from erp.permissions import (accessible_organizations, base_allows, can, invalidate_overrides,
                             member_orgs, memberships, override_chain, override_value, role_allows)

SENSITIVE_ROLES = frozenset({'boss', 'manager'})
ROLE_VALUES = tuple(value for value, _ in m.ROLES)
SCOPE_VALUES = tuple(value for value, _ in m.Membership._meta.get_field('scope').choices)
MANAGED_ACTIONS = ('edit', 'manage')


def role_label(role):
    return dict(m.ROLES).get(role, role)


def scope_label(scope):
    return dict(m.Membership._meta.get_field('scope').choices).get(scope, scope)


def privileged(user, organization_id):
    """The organization's own boss, or a superuser."""
    if user.is_superuser:
        return True
    return any(member.role == 'boss' and organization_id in member_orgs(member) for member in memberships(user))


def manageable_organizations(user):
    return accessible_organizations(user, 'permissions', 'edit')


def require_manage(user, organization_id):
    if not can(user, 'permissions', 'edit', organization_id):
        raise PermissionDenied('没有该组织的权限管理授权。')


def matrix(role, organization_id):
    """Every adjustable cell for one role, with default, current and origin."""
    rows = []
    for module, title in MODULE_TITLES.items():
        cells = []
        for action in actions_for(module):
            default = base_allows(role, module, action)
            override = override_value(role, module, action, organization_id)
            cells.append({
                'action': action,
                'label': ACTION_LABELS.get(action, action),
                'default': default,
                'allowed': override[1] if override is not None else default,
                'adjusted': override is not None,
                'inherited_from': override[0] if override and override[0] != module else '',
            })
        rows.append({'key': module, 'title': title, 'cells': cells,
                     'adjusted': any(cell['adjusted'] for cell in cells)})
    return rows


def _audit(user, organization, code, action, before, after, object_id=None):
    return m.AuditEvent.objects.create(organization=organization, owner=user, object_type='permissions',
                                       object_id=object_id or organization.pk, code=code,
                                       action=action, before=before, after=after)


def lock_organization(organization_id):
    """Serialize every membership / matrix change of one organization.

    Member changes race on the "at least one boss" rule, so they must share one
    lock. PostgreSQL row locking makes the re-check after acquisition authoritative;
    SQLite ignores ``FOR UPDATE`` but serializes writers anyway.
    """
    return m.Organization.objects.select_for_update().get(pk=organization_id)


def _inherited(role, module, action, stored):
    """What the chain would grant without this module's own row."""
    for key in override_chain(module)[1:]:
        if (key, action) in stored:
            return stored[(key, action)]
    return base_allows(role, module, action)


@transaction.atomic
def save_matrix(user, organization, role, desired, reset=False):
    """Persist one role's adjustments; cells equal to the inherited value drop their row.

    A main module is processed before its aliases so a child module's row is only
    written when the intent really differs from what the parent now grants.
    """
    organization_id = organization.pk
    require_manage(user, organization_id)
    if role not in ROLE_VALUES:
        raise ValidationError('请选择有效的角色。')
    if role in SENSITIVE_ROLES and not privileged(user, organization_id):
        raise PermissionDenied('只有该组织的老板或系统管理员可以调整老板与店长的权限。')
    lock_organization(organization_id)
    rows = {(row.module, row.action): row
            for row in m.RolePermissionOverride.objects.filter(organization_id=organization_id, role=role)}
    stored = {key: row.allowed for key, row in rows.items()}
    changes = []
    if reset:
        for (module, action), row in rows.items():
            changes.append({'module': module, 'action': action, 'before': row.allowed, 'after': None})
            row.delete()
    else:
        for module in sorted(MODULE_TITLES, key=lambda key: key in ALIASES):
            for action in actions_for(module):
                target = f'{module}.{action}' in desired
                inherited = _inherited(role, module, action, stored)
                row = rows.get((module, action))
                if target == inherited:
                    if row is not None:
                        changes.append({'module': module, 'action': action, 'before': row.allowed, 'after': None})
                        row.delete()
                        stored.pop((module, action), None)
                    continue
                if row is not None and row.allowed == target:
                    continue
                changes.append({'module': module, 'action': action,
                                'before': None if row is None else row.allowed, 'after': target})
                if row is None:
                    m.RolePermissionOverride.objects.create(organization=organization, role=role, module=module,
                                                            action=action, allowed=target, updated_by=user)
                else:
                    row.allowed, row.updated_by = target, user
                    row.full_clean()
                    row.save()
                stored[(module, action)] = target
    if changes:
        invalidate_overrides()
        _audit(user, organization, f'PERM-{role}', 'permission_override',
               {'role': role, 'role_label': role_label(role)},
               {'role': role, 'role_label': role_label(role), 'changes': changes})
    return changes


def _guard_role_change(user, organization_id, role, scope, current_role=None):
    if role not in ROLE_VALUES:
        raise ValidationError('请选择有效的角色。')
    if scope not in SCOPE_VALUES:
        raise ValidationError('请选择有效的数据范围。')
    if privileged(user, organization_id):
        return
    if role in SENSITIVE_ROLES or (current_role in SENSITIVE_ROLES):
        raise PermissionDenied('只有该组织的老板或系统管理员可以授予或调整老板、店长。')
    if scope == 'tree':
        raise PermissionDenied('只有该组织的老板或系统管理员可以授予“本组织及下级”数据范围。')


def _last_boss(membership):
    return not m.Membership.objects.filter(organization_id=membership.organization_id, role='boss') \
                                   .exclude(pk=membership.pk).exists()


def _guard_self(user, membership):
    if membership.user_id == user.pk and not user.is_superuser:
        raise PermissionDenied('不能修改自己的组织授权，请由其他管理人员操作。')


def _membership_payload(membership):
    return {'membership': membership.pk, 'user': membership.user_id, 'role': membership.role,
            'role_label': role_label(membership.role),
            'scope': membership.scope, 'scope_label': scope_label(membership.scope)}


def _locked_membership(membership):
    """Re-read the row under the organization lock; concurrent edits never interleave."""
    lock_organization(membership.organization_id)
    try:
        return m.Membership.objects.select_for_update().get(pk=membership.pk)
    except m.Membership.DoesNotExist as exc:
        raise ValidationError('该授权记录已不存在，请刷新页面。') from exc


@transaction.atomic
def amend_membership(user, membership, role, scope):
    require_manage(user, membership.organization_id)
    membership = _locked_membership(membership)
    organization = membership.organization
    _guard_self(user, membership)
    _guard_role_change(user, organization.pk, role, scope, current_role=membership.role)
    if membership.role == 'boss' and role != 'boss' and _last_boss(membership):
        raise ValidationError('组织必须保留至少一位老板，请先指定接替人员。')
    if m.Membership.objects.filter(user_id=membership.user_id, organization_id=organization.pk,
                                   role=role).exclude(pk=membership.pk).exists():
        raise ValidationError('该账号在此组织中已经拥有该角色。')
    before = _membership_payload(membership)
    if (membership.role, membership.scope) == (role, scope):
        return None
    membership.role, membership.scope = role, scope
    membership.full_clean()
    membership.save()
    after = _membership_payload(membership)
    _audit(user, organization, f'MEM-{membership.pk}', 'membership_updated', before, after, object_id=membership.pk)
    return membership


@transaction.atomic
def add_membership(user, organization, account, role, scope):
    require_manage(user, organization.pk)
    lock_organization(organization.pk)
    _guard_role_change(user, organization.pk, role, scope)
    if not account.is_active:
        raise ValidationError('请选择启用状态的账号。')
    if m.Membership.objects.filter(user=account, organization=organization, role=role).exists():
        raise ValidationError('该账号在此组织中已经拥有该角色。')
    membership = m.Membership(user=account, organization=organization, role=role, scope=scope)
    membership.full_clean()
    membership.save()
    _audit(user, organization, f'MEM-{membership.pk}', 'membership_added', {},
           _membership_payload(membership), object_id=membership.pk)
    return membership


@transaction.atomic
def remove_membership(user, membership):
    require_manage(user, membership.organization_id)
    membership = _locked_membership(membership)
    organization = membership.organization
    _guard_self(user, membership)
    if membership.role in SENSITIVE_ROLES and not privileged(user, organization.pk):
        raise PermissionDenied('只有该组织的老板或系统管理员可以移除老板、店长。')
    if membership.role == 'boss' and _last_boss(membership):
        raise ValidationError('组织必须保留至少一位老板。')
    before = _membership_payload(membership)
    membership_id = membership.pk
    membership.delete()
    _audit(user, organization, f'MEM-{membership_id}', 'membership_removed', before, {}, object_id=membership_id)
    return before


def account_choices(organization):
    """Every active account, annotated with the roles it already holds here.

    Existing members stay selectable so a second role can be appended; the
    duplicate (user, organization, role) check still rejects a repeat.
    """
    User = get_user_model()
    held = {}
    for user_id, role in m.Membership.objects.filter(organization=organization).values_list('user_id', 'role'):
        held.setdefault(user_id, []).append(role_label(role))
    choices = []
    for account in User.objects.filter(is_active=True).order_by('username')[:200]:
        name = account.first_name or account.username
        current = held.get(account.pk)
        suffix = f'（已拥有：{"、".join(current)}）' if current else ''
        choices.append((account.pk, f'{name} · {account.username}{suffix}'))
    return choices
