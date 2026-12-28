"""统一入口保留原有服务路径并支持站内商城前缀。"""
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.config import Settings


@pytest.mark.parametrize(("field", "suffix"), [
    ("shop_catalog_sync_url", "catalog/parts/sync"),
    ("shop_cycle_sell_url", "cycle/sell-intents"),
])
def test_exact_integration_routes(field, suffix):
    validate = getattr(Settings, "validate_" + field)
    for prefix in ("", "/shop"):
        endpoint = f"https://web.example{prefix}/api/integrations/{suffix}"
        assert validate(endpoint) == endpoint
        for bad in (endpoint + "/", endpoint + "?q=1", endpoint + "#frag",
                    endpoint.replace("/api/", "/shopping/api/"),
                    endpoint.replace("web.example", "name@web.example")):
            with pytest.raises(ValueError):
                validate(bad)


def test_bridge_actor_uuid_is_optional_but_must_be_valid():
    actor = uuid4()
    assert Settings(nocodb_bridge_actor_id=str(actor)).nocodb_bridge_actor_id == actor
    assert Settings(nocodb_bridge_actor_id="").nocodb_bridge_actor_id is None
    with pytest.raises(ValidationError):
        Settings(nocodb_bridge_actor_id="invalid")
