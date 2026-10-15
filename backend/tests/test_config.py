import pytest
from pydantic import ValidationError

from app.config import Settings


def test_settings_read_environment_and_hide_secrets(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://shop:hidden-db@localhost/shop_test")
    monkeypatch.setenv("OSS_ACCESS_KEY_SECRET", "hidden-oss")
    monkeypatch.setenv("VISION_MODEL_API_KEY", "hidden-model")
    monkeypatch.setenv("AI_CONFIDENCE_THRESHOLD", "0.8")

    settings = Settings()

    assert settings.app_env == "test"
    assert settings.ai_confidence_threshold == 0.8
    assert settings.oss_access_key_secret.get_secret_value() == "hidden-oss"
    for secret in ("hidden-db", "hidden-oss", "hidden-model"):
        assert secret not in repr(settings)
        assert secret not in settings.model_dump_json()


@pytest.mark.parametrize(
    "value", ["bad-hidden-db", "sqlite:///hidden-db.sqlite", "postgresql+psycopg://localhost"]
)
def test_database_url_rejects_invalid_driver_or_missing_database(value):
    with pytest.raises(ValidationError) as error:
        Settings(database_url=value)
    assert "DATABASE_URL" in str(error.value)
    assert value not in str(error.value)


@pytest.mark.parametrize("threshold", [-0.01, 1.01])
def test_confidence_threshold_rejects_values_outside_probability_range(threshold):
    with pytest.raises(ValidationError):
        Settings(ai_confidence_threshold=threshold)


def test_research_concurrency_defaults_to_two_and_reads_environment(monkeypatch):
    monkeypatch.delenv("AI_WORKER_CONCURRENCY", raising=False)
    assert Settings().ai_worker_concurrency == 2
    monkeypatch.setenv("AI_WORKER_CONCURRENCY", "3")
    assert Settings().ai_worker_concurrency == 3


@pytest.mark.parametrize("concurrency", [0, -1, 11, 20, 1000])
def test_research_concurrency_cannot_exceed_glm_budget(concurrency):
    with pytest.raises(ValidationError):
        Settings(ai_worker_concurrency=concurrency)


def test_research_budget_defaults_and_environment(monkeypatch):
    monkeypatch.delenv("RESEARCH_BUDGET_TOKENS", raising=False)
    assert Settings().research_budget_tokens == 24000
    monkeypatch.setenv("RESEARCH_BUDGET_TOKENS", "48000")
    assert Settings().research_budget_tokens == 48000


@pytest.mark.parametrize("budget", [0, -1, 2147483648])
def test_research_budget_must_fit_positive_database_integer(budget):
    with pytest.raises(ValidationError):
        Settings(research_budget_tokens=budget)


def test_unknown_image_reservation_can_be_increased_by_server(monkeypatch):
    monkeypatch.delenv("RESEARCH_UNKNOWN_IMAGE_TOKENS", raising=False)
    assert Settings().research_unknown_image_tokens == 16386
    monkeypatch.setenv("RESEARCH_UNKNOWN_IMAGE_TOKENS", "24000")
    assert Settings().research_unknown_image_tokens == 24000


@pytest.mark.parametrize("tokens", [0, 16385, 2147483648])
def test_unknown_image_reservation_cannot_lower_conservative_default(tokens):
    with pytest.raises(ValidationError):
        Settings(research_unknown_image_tokens=tokens)
