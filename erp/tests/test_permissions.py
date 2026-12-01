from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from erp import models as m
from erp import permissions
from erp.permission_catalog import MODULE_TITLES, actions_for
from erp.permissions import base_allows
from erp.services import access
from .base import ERPTestCase


class PermissionMatrixTests(ERPTestCase):
    def granted_role(self, role):
        return [f'{module}.{action}' for module in MODULE_TITLES for action in actions_for(module)
                if base_allows(role, module, action)]

    def post_matrix(self, role, perms, organization=None, reset=False):
        data = {'organization': (organization or self.org).pk, 'role': role, 'perm': perms}
        if reset:
            data['reset'] = '1'
        self.client.force_login(self.manager)
        return self.client.post(reverse('permission_matrix'), data)

    def test_default_matrix_applies_without_adjustments(self):
        self.assertTrue(permissions.can(self.sales, 'customers', 'create', self.org))
        self.assertFalse(permissions.can(self.sales, 'finance', 'view', self.org))
        self.assertTrue(permissions.can(self.finance, 'finance', 'create', self.org))
        self.assertFalse(permissions.can(self.sales, 'finance', 'create', self.org))
        self.assertTrue(permissions.can(self.manager, 'quotes', 'approve', self.org))
        self.assertEqual(m.RolePermissionOverride.objects.count(), 0)

    def test_organization_adjustment_grants_and_denies(self):
        m.RolePermissionOverride.objects.create(organization=self.org, role='sales', module='finance', action='view', allowed=True)
        self.assertTrue(permissions.can(self.sales, 'finance', 'view', self.org))
        self.assertTrue(permissions.scoped(self.sales, m.Payment, self.org).exists() is False)  # no rows yet
        order = self.order(status='confirmed')
        m.Payment.objects.create(organization=self.org, owner=self.sales, direction='in', order=order,
                                 amount=100, paid_date='2026-11-01', reference='PAY-1')
        self.assertTrue(permissions.scoped(self.sales, m.Payment, self.org).exists())
        m.RolePermissionOverride.objects.create(organization=self.org, role='sales', module='customers', action='create', allowed=False)
        permissions.invalidate_overrides()
        self.assertFalse(permissions.can(self.sales, 'customers', 'create', self.org))
        self.assertTrue(permissions.can(self.sales, 'customers', 'view', self.org))

    def test_adjustment_is_scoped_to_one_organization(self):
        other = m.Organization.objects.create(name='宁波门店')
        m.Membership.objects.create(user=self.sales, organization=other, role='sales', scope='org')
        m.RolePermissionOverride.objects.create(organization=self.org, role='sales', module='finance', action='view', allowed=True)
        self.assertTrue(permissions.can(self.sales, 'finance', 'view', self.org))
        self.assertFalse(permissions.can(self.sales, 'finance', 'view', other))

    def test_alias_modules_follow_the_adjusted_main_module(self):
        m.RolePermissionOverride.objects.create(organization=self.org, role='sales', module='customers', action='view', allowed=False)
        permissions.invalidate_overrides()
        self.assertFalse(permissions.can(self.sales, 'customers', 'view', self.org))
        self.assertFalse(permissions.can(self.sales, 'followups', 'view', self.org))
        self.assertTrue(permissions.can(self.sales, 'quotes', 'view', self.org))

    def test_denial_removes_rows_from_list_and_detail(self):
        m.RolePermissionOverride.objects.create(organization=self.org, role='sales', module='customers', action='view', allowed=False)
        permissions.invalidate_overrides()
        self.assertFalse(permissions.scoped(self.sales, m.Customer, self.org).exists())
        self.client.force_login(self.sales)
        self.assertEqual(self.client.get(f'/modules/customers/{self.customer.pk}/').status_code, 404)

    def test_tree_scope_adjustment_only_affects_the_child_organization(self):
        child = m.Organization.objects.create(name='杭州二店', parent=self.org)
        membership = m.Membership.objects.get(user=self.manager, organization=self.org)
        membership.scope = 'tree'
        membership.save()
        m.Customer.objects.create(organization=child, owner=self.manager, name='子店客户', phone='13900139000')
        m.RolePermissionOverride.objects.create(organization=child, role='manager', module='customers', action='view', allowed=False)
        permissions.invalidate_overrides()
        self.assertEqual(permissions.scoped(self.manager, m.Customer, child).count(), 0)
        self.assertEqual(permissions.scoped(self.manager, m.Customer, self.org).count(), 1)

    def test_permission_settings_module_cannot_be_adjusted(self):
        row = m.RolePermissionOverride(organization=self.org, role='sales', module='permissions', action='edit', allowed=True)
        with self.assertRaises(ValidationError):
            row.full_clean()
        self.assertTrue(permissions.can(self.manager, 'permissions', 'edit', self.org))
        self.assertFalse(permissions.can(self.sales, 'permissions', 'edit', self.org))
        self.assertTrue(permissions.can(self.sales, 'permissions', 'view', self.org))

    def test_inactive_account_loses_every_grant(self):
        self.sales.is_active = False
        self.sales.save()
        self.assertFalse(permissions.can(self.sales, 'customers', 'view', self.org))
        self.assertFalse(permissions.scoped(self.sales, m.Customer, self.org).exists())

    def test_cached_request_still_sees_a_saved_adjustment(self):
        permissions.begin_request()
        self.assertFalse(permissions.can(self.sales, 'finance', 'view', self.org))
        access.save_matrix(self.manager, self.org, 'sales', {**{key: True for key in self.granted_role('sales')},
                                                             'finance.view': True})
        self.assertTrue(permissions.can(self.sales, 'finance', 'view', self.org))
        permissions.begin_request()


class PermissionConsoleTests(ERPTestCase):
    def setUp(self):
        super().setUp()
        self.boss_account = self.make_user('boss-user', 'boss')
        self.peer = self.make_user('peer', 'sales')

    def make_user(self, username, role, organization=None, scope='org'):
        from django.contrib.auth.models import User
        user = User.objects.create_user(username, password='test-pass-2026')
        m.Membership.objects.create(user=user, organization=organization or self.org, role=role, scope=scope)
        return user

    def permissions_events(self, action):
        return m.AuditEvent.objects.filter(object_type='permissions', action=action)

    def test_console_shows_matrix_only_for_managers(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse('organizations'))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['can_manage'])
        self.assertTrue(response.context['matrix'])
        self.client.force_login(self.sales)
        response = self.client.get(reverse('organizations'))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context['can_manage'])
        self.assertEqual(response.context['matrix'], [])

    def test_other_organization_cannot_be_managed(self):
        other = m.Organization.objects.create(name='宁波门店')
        m.Membership.objects.create(user=self.manager, organization=other, role='manager', scope='org')
        outsider = m.Organization.objects.create(name='苏州门店')
        self.client.force_login(self.manager)
        response = self.client.post(reverse('permission_matrix'),
                                    {'organization': outsider.pk, 'role': 'sales', 'perm': ['customers.view']})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(m.RolePermissionOverride.objects.count(), 0)

    def test_matrix_saves_only_deviations_and_audits(self):
        perms = [f'{module}.{action}' for module in MODULE_TITLES for action in actions_for(module)
                 if base_allows('sales', module, action)]
        perms.remove('customers.create')
        perms.append('finance.view')
        self.client.force_login(self.manager)
        response = self.client.post(reverse('permission_matrix'),
                                    {'organization': self.org.pk, 'role': 'sales', 'perm': perms})
        self.assertEqual(response.status_code, 302)
        rows = {(row.module, row.action): row.allowed for row in m.RolePermissionOverride.objects.all()}
        self.assertEqual(rows, {('customers', 'create'): False, ('finance', 'view'): True})
        self.assertTrue(self.permissions_events('permission_override').exists())
        self.assertFalse(permissions.can(self.sales, 'customers', 'create', self.org))
        self.assertTrue(permissions.can(self.sales, 'finance', 'view', self.org))

    def test_posting_the_default_matrix_removes_adjustments(self):
        m.RolePermissionOverride.objects.create(organization=self.org, role='sales', module='customers', action='create', allowed=False)
        perms = [f'{module}.{action}' for module in MODULE_TITLES for action in actions_for(module)
                 if base_allows('sales', module, action)]
        self.client.force_login(self.manager)
        self.client.post(reverse('permission_matrix'), {'organization': self.org.pk, 'role': 'sales', 'perm': perms})
        self.assertEqual(m.RolePermissionOverride.objects.count(), 0)

    def test_reset_clears_one_role_only(self):
        m.RolePermissionOverride.objects.create(organization=self.org, role='sales', module='customers', action='create', allowed=False)
        m.RolePermissionOverride.objects.create(organization=self.org, role='finance', module='customers', action='create', allowed=True)
        self.client.force_login(self.manager)
        self.client.post(reverse('permission_matrix'), {'organization': self.org.pk, 'role': 'sales', 'reset': '1'})
        self.assertEqual([(row.role, row.action) for row in m.RolePermissionOverride.objects.all()],
                         [('finance', 'create')])

    def test_manager_cannot_adjust_boss_or_manager_rows(self):
        self.client.force_login(self.manager)
        for role in ('boss', 'manager'):
            response = self.client.post(reverse('permission_matrix'),
                                        {'organization': self.org.pk, 'role': role, 'perm': ['customers.view']})
            self.assertEqual(response.status_code, 403)
        self.assertEqual(m.RolePermissionOverride.objects.count(), 0)

    def test_boss_may_adjust_boss_rows(self):
        perms = [f'{module}.{action}' for module in MODULE_TITLES for action in actions_for(module)
                 if base_allows('manager', module, action) and f'{module}.{action}' != 'audit.view']
        self.client.force_login(self.boss_account)
        response = self.client.post(reverse('permission_matrix'),
                                    {'organization': self.org.pk, 'role': 'manager', 'perm': perms})
        self.assertEqual(response.status_code, 302)
        self.assertEqual([(row.role, row.module, row.action, row.allowed)
                          for row in m.RolePermissionOverride.objects.all()],
                         [('manager', 'audit', 'view', False)])

    def test_manager_updates_another_member_and_audits(self):
        membership = m.Membership.objects.get(user=self.peer, organization=self.org)
        self.client.force_login(self.manager)
        response = self.client.post(reverse('permission_member', args=[membership.pk]),
                                    {'role': 'designer', 'scope': 'org'})
        self.assertEqual(response.status_code, 302)
        membership.refresh_from_db()
        self.assertEqual(membership.role, 'designer')
        self.assertTrue(self.permissions_events('membership_updated').exists())

    def test_manager_cannot_edit_own_membership(self):
        membership = m.Membership.objects.get(user=self.manager, organization=self.org)
        self.client.force_login(self.manager)
        response = self.client.post(reverse('permission_member', args=[membership.pk]),
                                    {'role': 'boss', 'scope': 'tree'})
        self.assertEqual(response.status_code, 403)
        membership.refresh_from_db()
        self.assertEqual(membership.role, 'manager')

    def test_manager_cannot_grant_sensitive_role_or_tree_scope(self):
        membership = m.Membership.objects.get(user=self.peer, organization=self.org)
        self.client.force_login(self.manager)
        for data in ({'role': 'boss', 'scope': 'org'}, {'role': 'manager', 'scope': 'org'},
                     {'role': 'sales', 'scope': 'tree'}):
            response = self.client.post(reverse('permission_member', args=[membership.pk]), data)
            self.assertEqual(response.status_code, 403)
        membership.refresh_from_db()
        self.assertEqual((membership.role, membership.scope), ('sales', 'org'))

    def test_boss_can_grant_tree_scope(self):
        membership = m.Membership.objects.get(user=self.peer, organization=self.org)
        self.client.force_login(self.boss_account)
        response = self.client.post(reverse('permission_member', args=[membership.pk]),
                                    {'role': 'sales', 'scope': 'tree'})
        self.assertEqual(response.status_code, 302)
        membership.refresh_from_db()
        self.assertEqual(membership.scope, 'tree')

    def test_last_boss_cannot_be_demoted(self):
        second_boss = self.make_user('boss-two', 'boss')
        first = m.Membership.objects.get(user=self.boss_account)
        second = m.Membership.objects.get(user=second_boss)
        self.client.force_login(second_boss)
        self.client.post(reverse('permission_member', args=[first.pk]), {'role': 'sales', 'scope': 'org'})
        first.refresh_from_db()
        self.assertEqual(first.role, 'sales')  # a second boss may hand over the role
        self.client.force_login(self.admin)
        self.client.post(reverse('permission_member', args=[second.pk]), {'role': 'sales', 'scope': 'org'})
        second.refresh_from_db()
        self.assertEqual(second.role, 'boss')  # the organization keeps one boss

    def test_manager_cannot_remove_boss_membership(self):
        boss_membership = m.Membership.objects.get(user=self.boss_account)
        self.client.force_login(self.manager)
        response = self.client.post(reverse('permission_member_remove', args=[boss_membership.pk]))
        self.assertEqual(response.status_code, 403)
        self.assertTrue(m.Membership.objects.filter(pk=boss_membership.pk).exists())

    def test_manager_removes_member_and_audits(self):
        membership = m.Membership.objects.get(user=self.peer, organization=self.org)
        self.client.force_login(self.manager)
        response = self.client.post(reverse('permission_member_remove', args=[membership.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(m.Membership.objects.filter(pk=membership.pk).exists())
        self.assertTrue(self.permissions_events('membership_removed').exists())

    def test_add_member_creates_role_and_denies_duplicate(self):
        from django.contrib.auth.models import User
        account = User.objects.create_user('newcomer', password='test-pass-2026')
        self.client.force_login(self.manager)
        response = self.client.post(reverse('permission_member_add'),
                                    {'organization': self.org.pk, 'account': account.pk, 'role': 'sales', 'scope': 'org'})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(m.Membership.objects.filter(user=account, organization=self.org, role='sales').exists())
        self.assertTrue(self.permissions_events('membership_added').exists())
        self.client.post(reverse('permission_member_add'),
                         {'organization': self.org.pk, 'account': account.pk, 'role': 'sales', 'scope': 'org'})
        self.assertEqual(m.Membership.objects.filter(user=account, organization=self.org, role='sales').count(), 1)

    def test_service_guards_reject_invalid_roles_and_scopes(self):
        membership = m.Membership.objects.get(user=self.peer, organization=self.org)
        with self.assertRaises(ValidationError):
            access.amend_membership(self.manager, membership, 'unknown-role', 'org')
        with self.assertRaises(ValidationError):
            access.amend_membership(self.manager, membership, 'sales', 'galaxy')
        with self.assertRaises(PermissionDenied):
            access.save_matrix(self.sales, self.org, 'sales', {})
