"""Permission vocabulary shared by models, permissions and the settings UI.

This module must stay free of model imports: ``models.py`` and
``permissions.py`` both import it, and ``permissions`` already imports models.

Only actions listed here can be adjusted per organization. Anything else keeps
the built-in matrix, so an unknown action can never be granted by accident.
"""
from collections import OrderedDict

BASE_ACTIONS = ('view', 'export', 'create', 'edit')

MODULE_TITLES = OrderedDict([
    ('customers', '客户与线索'),
    ('measurements', '量尺任务'),
    ('designs', '设计方案'),
    ('quotes', '报价管理'),
    ('orders', '合同与订单'),
    ('breakdowns', '拆单与 BOM'),
    ('materials', '物料档案'),
    ('production', '生产工单'),
    ('purchases', '采购管理'),
    ('receipts', '采购收货凭证'),
    ('suppliers', '供应商档案'),
    ('inventory', '库存查询与调整'),
    ('movements', '库存流水'),
    ('warehouses', '仓库管理'),
    ('deliveries', '物流配送'),
    ('installations', '安装派工'),
    ('aftersales', '售后工单'),
    ('finance', '收付款与对账'),
    ('changes', '变更审批'),
    ('handoffs', '门厂交接'),
    ('followups', '客户跟进'),
    ('audit', '操作日志'),
])

ACTIONS = {
    'customers': BASE_ACTIONS + ('contact', 'measure', 'design', 'quote', 'win', 'close'),
    'measurements': BASE_ACTIONS + ('assign', 'start', 'complete', 'fail'),
    'designs': BASE_ACTIONS + ('submit', 'approve', 'reject'),
    'quotes': BASE_ACTIONS + ('submit', 'approve', 'reject', 'accept'),
    'orders': BASE_ACTIONS + ('confirm', 'cancel'),
    'breakdowns': BASE_ACTIONS + ('submit', 'release'),
    'materials': BASE_ACTIONS,
    'production': BASE_ACTIONS + ('plan', 'reserve', 'issue', 'start', 'complete'),
    'purchases': BASE_ACTIONS + ('submit', 'approve', 'reject', 'order', 'receive'),
    'receipts': ('view', 'export'),
    'suppliers': BASE_ACTIONS,
    'inventory': BASE_ACTIONS + ('adjust',),
    'movements': ('view', 'export'),
    'warehouses': BASE_ACTIONS,
    'deliveries': BASE_ACTIONS + ('assign', 'ship', 'deliver'),
    'installations': BASE_ACTIONS + ('assign', 'start', 'complete', 'fail'),
    'aftersales': BASE_ACTIONS + ('start', 'resolve', 'close'),
    'finance': ('view', 'export', 'create', 'edit'),
    'changes': BASE_ACTIONS + ('approve', 'reject', 'withdraw'),
    'handoffs': ('view', 'export', 'edit', 'accept', 'reject', 'withdraw', 'stop_share'),
    'followups': BASE_ACTIONS,
    'audit': ('view', 'export'),
}

ACTION_LABELS = {
    'view': '查看', 'export': '导出', 'create': '新增', 'edit': '编辑',
    'approve': '批准', 'reject': '驳回', 'submit': '提交审核', 'release': '释放',
    'order': '采购下单', 'receive': '收货', 'reserve': '预留', 'issue': '领料',
    'adjust': '库存调整', 'plan': '排产', 'start': '开始', 'complete': '完成',
    'fail': '登记失败', 'assign': '派工 / 分配', 'accept': '接单 / 接受',
    'confirm': '确认', 'cancel': '取消', 'contact': '开始跟进',
    'measure': '进入量尺', 'design': '进入设计', 'quote': '进入报价',
    'win': '标记成交', 'close': '关闭', 'ship': '发运', 'deliver': '签收',
    'resolve': '确认解决', 'withdraw': '撤回', 'stop_share': '停止共享',
}

# Modules whose built-in matrix follows another module. Adjustments follow the
# same chain, so a purchase adjustment also reaches receipts and suppliers.
ALIASES = {'followups': 'customers', 'receipts': 'purchases', 'suppliers': 'purchases'}

MODULE_KEYS = frozenset(MODULE_TITLES)

# Retained for callers that imported the module set from permissions.py.
ALL_MODULES = MODULE_KEYS


def actions_for(module):
    return ACTIONS.get(module, ())


def labels_for(module):
    return [(action, ACTION_LABELS.get(action, action)) for action in actions_for(module)]


def override_chain(module):
    """Keys consulted when resolving an adjustment for ``module``."""
    alias = ALIASES.get(module)
    return (module, alias) if alias else (module,)
