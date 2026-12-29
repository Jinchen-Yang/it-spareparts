"""配置拆分的调用契约与多组字段遮罩。"""

import pytest

from app import config, permissions, security
from app.config_rules import catalog, field_groups, imports, maintenance, pricing, purchasing


def test_domain_defaults_are_shared_through_original_config_entry():
    seen = set()
    for domain in (catalog, field_groups, imports, maintenance, pricing, purchasing):
        for name, default in vars(domain).items():
            if name.isupper() and not name.startswith("_"):
                assert name not in seen
                seen.add(name)
                assert getattr(config, name) is default, name
    assert config.MAINTENANCE_WAREHOUSE_APPROVED_HEADER_CONTRACTS == {}
    assert config.MAINTENANCE_WAREHOUSE_APPROVED_CONTRACT_METADATA == {}
    assert set(config.FIELD_GROUPS) == {
        group for groups in permissions.DATA_GROUPS.values() for group in groups
    }


@pytest.mark.parametrize(
    ("permission", "sensitive"),
    [
        ("data_supplier", "source_channel"),
        ("data_customer", "customer_name"),
        ("data_purchase_cost", "unit_cost"),
        ("data_profit", "contribution_margin_inc"),
        ("data_pool_price_governance", "purchase_ceiling_ex_tax"),
        ("data_reconciliation", "reconciled_amount"),
        ("data_purchase_cost", "manual_limit_delta"),
        ("data_pool_price_governance", "manual_limit_delta"),
        ("data_profit", "budget"),
        ("data_purchase_cost", "budget"),
    ],
)
def test_revoke_one_permission_hides_even_shared_fields(permission, sensitive):
    assert config.ENABLE_RBAC
    graph = permissions.effective("admin", None)
    ctx = security.UserContext(user_id="review", role="readonly", permissions=graph)
    payload = {"items": [{"pn": "PN", sensitive: 42}]}
    assert security.apply_field_visibility(payload, ctx) == payload
    graph[permission] = False
    assert security.apply_field_visibility(payload, ctx) == {
        "items": [{"pn": "PN", sensitive: None}]
    }


def test_legacy_config_override_reaches_authorization_consumer(monkeypatch):
    ctx = security.UserContext(user_id="review", role="readonly", permissions={})
    groups = {**config.FIELD_GROUPS, "purchase_cost": ["test_cost"]}
    monkeypatch.setattr(config, "FIELD_GROUPS", groups)
    assert security.is_field_hidden(ctx, "test_cost")
    assert "test_cost" not in field_groups.FIELD_GROUPS["purchase_cost"]
