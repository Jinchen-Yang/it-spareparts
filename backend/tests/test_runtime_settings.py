"""主站环境配置的兼容入口、启动检查和维保加速开关。"""

import pytest
from pydantic import ValidationError

from app import config
from app.runtime_settings import Settings


def test_existing_imports_share_one_settings_type_and_cached_instance():
    from app.main import get_settings

    assert config.Settings is Settings
    settings = get_settings()
    assert config.get_settings() is settings
    assert isinstance(settings, Settings)


def test_startup_checks_keep_default_warnings_in_order():
    fields = Settings.model_fields
    defaults = {
        key: fields[key].default
        for key in (
            "admin_password", "secret_key", "maintenance_manifest_active_hmac_key",
            "maintenance_manifest_previous_hmac_keys_json", "database_url",
        )
    }
    settings = config.Settings(_env_file=None, environment="prod", **defaults)
    warnings = config.check_security(settings)
    expected = ("ADMIN_PASSWORD", "SECRET_KEY", "维保 manifest", "数据库使用默认弱口令")
    assert len(warnings) == len(expected)
    for message, prefix in zip(warnings, expected, strict=True):
        assert message.startswith(prefix)


def test_environment_can_override_acceleration_without_mutating_the_cache(monkeypatch):
    cached = config.get_settings()
    before = cached.maintenance_read_concurrency
    monkeypatch.setenv("MAINTENANCE_READ_CONCURRENCY", "8")
    monkeypatch.setenv("MAINTENANCE_BOARD_REFRESH_SECONDS", "1.5")
    monkeypatch.setenv("MAINTENANCE_BOARD_PRECOMPUTE", "true")
    monkeypatch.setenv("MAINTENANCE_READ_ACCELERATION", "true")
    settings = config.Settings(_env_file=None)
    assert settings.maintenance_read_concurrency == 8
    assert settings.maintenance_board_refresh_seconds == 1.5
    assert settings.maintenance_board_precompute is True
    assert settings.maintenance_read_acceleration is True
    assert config.get_settings().maintenance_read_concurrency == before


@pytest.mark.parametrize(("refresh", "concurrency"), [(0, 0), (3601, 9)])
def test_acceleration_bounds_report_both_invalid_fields_in_declaration_order(refresh, concurrency):
    with pytest.raises(ValidationError) as exc:
        config.Settings(
            _env_file=None,
            maintenance_read_concurrency=concurrency,
            maintenance_board_refresh_seconds=refresh,
        )
    assert [item["loc"] for item in exc.value.errors()] == [
        ("maintenance_board_refresh_seconds",), ("maintenance_read_concurrency",),
    ]
