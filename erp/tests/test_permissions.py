from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from erp import models as m
from erp import permissions
from erp.permission_catalog import MODULE_TITLES, actions_for
from erp.permissions import base_allows
from erp.services import access
from .base import ERPTestCase


class PermissionMatrixTests(ERPTestCase):
    def test_warehouse_uses_the_inventory_permission_row(self):
        rows = {row['key']: row for row in access.matrix('warehouse', self.org.pk)}
        self.assertIn('仓库', rows[m.Warehouse.module]['title'])
        self.assertNotIn('warehouses', rows)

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
    def test_removed_membership_is_a_validation_error_on_stale_update(self):
        membership = m.Membership.objects.get(user=self.peer, organization=self.org)
        m.Membership.objects.filter(pk=membership.pk).delete()
        with self.assertRaisesMessage(ValidationError, '授权记录已不存在'):
            access.amend_membership(self.manager, membership, 'sales', 'own')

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
        # 跟进默认沿用客户；客户“新增”取消后，跟进仍按本次提交的勾选保留，
        # 因此显式写入一条子模块例外，重新打开矩阵时与提交意图一致。
        self.assertEqual(rows, {('customers', 'create'): False, ('followups', 'create'): True,
                                ('finance', 'view'): True})
        self.assertTrue(self.permissions_events('permission_override').exists())
        self.assertFalse(permissions.can(self.sales, 'customers', 'create', self.org))
        self.assertTrue(permissions.can(self.sales, 'followups', 'create', self.org))
        self.assertTrue(permissions.can(self.sales, 'finance', 'view', self.org))

    def test_saving_the_effective_matrix_is_idempotent_for_child_modules(self):
        m.RolePermissionOverride.objects.create(organization=self.org, role='sales', module='customers',
                                                action='create', allowed=False)
        permissions.invalidate_overrides()

        def effective_perms():
            return [f'{module}.{action}' for module in MODULE_TITLES for action in actions_for(module)
                    if permissions.role_allows('sales', module, action, self.org.pk)]

        self.client.force_login(self.manager)
        self.client.post(reverse('permission_matrix'),
                         {'organization': self.org.pk, 'role': 'sales', 'perm': effective_perms()})
        self.assertEqual([(row.module, row.action, row.allowed) for row in m.RolePermissionOverride.objects.all()],
                         [('customers', 'create', False)])
        self.client.post(reverse('permission_matrix'),
                         {'organization': self.org.pk, 'role': 'sales', 'perm': effective_perms()})
        self.assertEqual(m.RolePermissionOverride.objects.count(), 1)

    def test_child_module_can_stay_allowed_while_the_parent_is_denied(self):
        perms = [f'{module}.{action}' for module in MODULE_TITLES for action in actions_for(module)
                 if base_allows('sales', module, action)]
        perms.remove('customers.create')
        self.client.force_login(self.manager)
        self.client.post(reverse('permission_matrix'),
                         {'organization': self.org.pk, 'role': 'sales', 'perm': perms})
        rows = {(row.module, row.action): row.allowed for row in m.RolePermissionOverride.objects.all()}
        self.assertEqual(rows, {('customers', 'create'): False, ('followups', 'create'): True})
        self.assertFalse(permissions.can(self.sales, 'customers', 'create', self.org))
        self.assertTrue(permissions.can(self.sales, 'followups', 'create', self.org))
        # 重新打开矩阵时，子模块显示的就是保存意图。
        response = self.client.get(reverse('organizations') + '?role=sales')
        row = next(item for item in response.context['matrix'] if item['key'] == 'followups')
        cell = next(cell for cell in row['cells'] if cell['action'] == 'create')
        self.assertTrue(cell['allowed'])
        self.assertTrue(cell['adjusted'])
        denied = next(item for item in response.context['matrix'] if item['key'] == 'customers')
        self.assertFalse(next(cell for cell in denied['cells'] if cell['action'] == 'create')['allowed'])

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

    def test_add_member_appends_a_second_role_to_an_existing_member(self):
        membership = m.Membership.objects.get(user=self.peer, organization=self.org)
        self.client.force_login(self.manager)
        response = self.client.post(reverse('permission_member_add'),
                                    {'organization': self.org.pk, 'account': self.peer.pk,
                                     'role': 'designer', 'scope': 'org'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(sorted(m.Membership.objects.filter(user=self.peer, organization=self.org)
                                .values_list('role', flat=True)), ['designer', 'sales'])
        self.assertTrue(self.permissions_events('membership_added').exists())
        # 同一角色不能重复追加
        self.client.post(reverse('permission_member_add'),
                         {'organization': self.org.pk, 'account': self.peer.pk, 'role': 'designer', 'scope': 'org'})
        self.assertEqual(m.Membership.objects.filter(user=self.peer, organization=self.org, role='designer').count(), 1)
        self.assertTrue(membership.pk)
        response = self.client.get(reverse('organizations'))
        labels = dict(response.context['accounts'])
        self.assertIn('已拥有：导购、设计师', labels[self.peer.pk])

    def test_membership_audit_shares_one_grant_id(self):
        membership = m.Membership.objects.get(user=self.peer, organization=self.org)
        self.client.force_login(self.manager)
        self.client.post(reverse('permission_member', args=[membership.pk]), {'role': 'designer', 'scope': 'org'})
        self.client.post(reverse('permission_member_remove', args=[membership.pk]))
        events = list(m.AuditEvent.objects.filter(object_type='permissions').order_by('pk'))
        self.assertEqual({event.code for event in events}, {f'MEM-{membership.pk}'})
        self.assertEqual({event.object_id for event in events}, {membership.pk})
        self.assertEqual([event.action for event in events], ['membership_updated', 'membership_removed'])
        self.assertEqual(events[1].before['membership'], membership.pk)

    def test_service_guards_reject_invalid_roles_and_scopes(self):
        membership = m.Membership.objects.get(user=self.peer, organization=self.org)
        with self.assertRaises(ValidationError):
            access.amend_membership(self.manager, membership, 'unknown-role', 'org')
        with self.assertRaises(ValidationError):
            access.amend_membership(self.manager, membership, 'sales', 'galaxy')
        with self.assertRaises(PermissionDenied):
            access.save_matrix(self.sales, self.org, 'sales', {})


class ExportAdjustmentTests(ERPTestCase):
    def factory_handoff(self):
        from django.contrib.auth.models import User
        from erp.services import collaboration
        factory = m.Organization.objects.create(name='接单工厂', kind='factory')
        receiver = User.objects.create_user('factory-engineer', password='test-pass-2026')
        m.Membership.objects.create(user=receiver, organization=factory, role='engineer', scope='org')
        m.CollaborationRoute.objects.create(source=self.org, target=factory)
        order = self.order(status='confirmed')
        m.OrderLine.objects.create(order=order, name='柜体', quantity=1, unit_price=1000, line_total=1000)
        return factory, receiver, collaboration.send_handoff(self.admin, order, factory, order.version)

    def test_export_follows_the_per_organization_export_permission(self):
        other = m.Organization.objects.create(name='宁波门店')
        m.Membership.objects.create(user=self.sales, organization=other, role='sales', scope='org')
        m.Customer.objects.create(organization=other, owner=self.sales, name='宁波客户', phone='13900000000')
        m.RolePermissionOverride.objects.create(organization=other, role='sales', module='customers',
                                                action='export', allowed=False)
        permissions.invalidate_overrides()
        self.client.force_login(self.sales)
        exported = self.client.get('/modules/customers/export/').content.decode('utf-8-sig')
        self.assertIn('林女士', exported)
        self.assertNotIn('宁波客户', exported)
        self.assertContains(self.client.get('/modules/customers/'), '宁波客户')

    def test_incoming_handoff_export_respects_the_factory_adjustment(self):
        factory, receiver, handoff = self.factory_handoff()
        self.client.force_login(receiver)
        self.assertIn(handoff.code, self.client.get('/modules/handoffs/export/').content.decode('utf-8-sig'))
        m.RolePermissionOverride.objects.create(organization=factory, role='engineer', module='handoffs',
                                               action='export', allowed=False)
        permissions.invalidate_overrides()
        exported = self.client.get('/modules/handoffs/export/').content.decode('utf-8-sig')
        self.assertNotIn(handoff.code, exported)
        self.assertContains(self.client.get('/modules/handoffs/'), handoff.code)


class StopSharingAdjustmentTests(ERPTestCase):
    def setUp(self):
        super().setUp()
        from django.contrib.auth.models import User
        from erp.services import collaboration
        self.factory = m.Organization.objects.create(name='接单工厂', kind='factory')
        self.receiver = User.objects.create_user('factory-planner', password='test-pass-2026')
        self.agent = User.objects.create_user('factory-agent', password='test-pass-2026')
        for user in (self.receiver, self.agent):
            m.Membership.objects.create(user=user, organization=self.factory, role='planner', scope='org')
        m.CollaborationRoute.objects.create(source=self.org, target=self.factory)
        self.source = self.order(status='confirmed', owner=self.sales)
        m.OrderLine.objects.create(order=self.source, name='柜体', quantity=1, unit_price=1000, line_total=1000)
        self.handoff = collaboration.send_handoff(self.admin, self.source, self.factory, self.source.version)

    def upload(self, user, name):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from erp.services import evidence
        return evidence.upload_attachment(user, self.handoff,
                                          SimpleUploadedFile(name, b'%PDF-1.7 stop-sharing fixture'), 'drawing',
                                          share_confirmed=True, parent_version=self.handoff.version,
                                          target_id=self.factory.pk)

    def test_source_stop_sharing_follows_the_organization_matrix(self):
        from tempfile import TemporaryDirectory
        from django.test import override_settings
        from erp.services import evidence
        with TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder):
            item = self.upload(self.sales, '门店图纸.pdf')
            self.assertTrue(evidence.evidence_permissions(self.manager, self.handoff).manage_sharing)
            m.RolePermissionOverride.objects.create(organization=self.org, role='manager', module='handoffs',
                                                    action='stop_share', allowed=False)
            permissions.invalidate_overrides()
            self.assertFalse(evidence.evidence_permissions(self.manager, self.handoff).manage_sharing)
            self.assertFalse(evidence.can_stop_sharing(self.manager, self.handoff, item))
            self.client.force_login(self.manager)
            response = self.client.get(f'/modules/handoffs/{self.handoff.pk}/')
            self.assertNotContains(response, f'data-url="/attachments/{item.pk}/stop-sharing/"')
            with self.assertRaises(PermissionDenied):
                evidence.stop_sharing_attachment(self.manager, item, item.version, self.handoff.version, '配置停用')

    def test_factory_stop_sharing_needs_the_matrix_grant(self):
        from tempfile import TemporaryDirectory
        from django.test import override_settings
        from erp.services import evidence
        with TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder):
            item = self.upload(self.receiver, '工厂照片.pdf')
            self.assertFalse(evidence.can_stop_sharing(self.agent, self.handoff, item))
            self.assertFalse(evidence.evidence_permissions(self.agent, self.handoff).manage_factory_sharing)
            m.RolePermissionOverride.objects.create(organization=self.factory, role='planner', module='handoffs',
                                                    action='stop_share', allowed=True)
            permissions.invalidate_overrides()
            self.assertTrue(evidence.evidence_permissions(self.agent, self.handoff).manage_factory_sharing)
            self.assertTrue(evidence.can_stop_sharing(self.agent, self.handoff, item))
            evidence.stop_sharing_attachment(self.agent, item, item.version, self.handoff.version, '工厂停产换料')
            item.refresh_from_db()
            self.assertIsNotNone(item.archived_at)
