"""app.core.config 配置与 Settings 行为测试。"""

import pytest

from app.core.config import Settings
from tests.conftest import apply_minimal_settings_env


def test_local_executor_requires_dedicated_token(monkeypatch):
    """默认关闭本机执行，显式启用时拒绝空凭证。"""
    apply_minimal_settings_env(monkeypatch)
    settings = Settings(_env_file=None)
    assert not settings.LOCAL_COMPONENT_CATALOG
    settings.LOCAL_COMPONENT_CATALOG = "catalog.json"
    settings.LOCAL_EXECUTOR_TOKEN = ""
    with pytest.raises(RuntimeError, match="本机执行"):
        settings.validate_auth_security()


def test_settings_api_base_url_uses_server_host_and_port(monkeypatch: pytest.MonkeyPatch) -> None:
    # 显式配置 SERVER_HOST / SERVER_PORT 时，api_base_url 应拼接为 http://host:port + API_V1_STR
    apply_minimal_settings_env(monkeypatch)
    monkeypatch.setenv("SERVER_HOST", "192.168.1.10")
    monkeypatch.setenv("SERVER_PORT", "9000")
    monkeypatch.setenv("API_V1_STR", "/api/v1")
    s = Settings()
    assert s.api_base_url == "http://192.168.1.10:9000/api/v1"


def test_settings_api_base_url_fallback_local_ip_and_default_port(monkeypatch: pytest.MonkeyPatch) -> None:
    # 未配置有效 SERVER_HOST / SERVER_PORT 时，主机使用 get_local_ip，端口默认为 8080（覆盖 .env）
    apply_minimal_settings_env(monkeypatch)
    monkeypatch.setenv("SERVER_HOST", "")
    monkeypatch.setenv("SERVER_PORT", "0")
    monkeypatch.setattr("app.core.config.get_local_ip", lambda: "10.0.0.5")
    s = Settings()
    assert s.api_base_url == "http://10.0.0.5:8080/api/v1"


def test_settings_optional_defaults_and_extra_env_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    # 可选字段有合理默认值；extra=ignore 时未知环境变量不导致加载失败
    apply_minimal_settings_env(monkeypatch)
    monkeypatch.setenv("UNKNOWN_TEST_ENV_FOR_SETTINGS", "should_be_ignored")
    s = Settings()
    assert s.RABBITMQ_VHOST == "/"
    assert s.REFERENCE_CONSUMER_ACK_TIMEOUT_SECONDS == 21600
    assert s.REFERENCE_CONSUMER_ACK_SAFETY_MARGIN_SECONDS == 300
    assert s.HYBRID_TOTAL_CAP == 10000


def test_reference_ack_safety_margin_must_be_less_than_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    apply_minimal_settings_env(monkeypatch)
    monkeypatch.setenv("REFERENCE_CONSUMER_ACK_TIMEOUT_SECONDS", "300")
    monkeypatch.setenv("REFERENCE_CONSUMER_ACK_SAFETY_MARGIN_SECONDS", "300")

    with pytest.raises(RuntimeError, match="安全余量必须小于"):
        Settings().validate_auth_security()


def test_native_only_requires_no_crawlab_settings(monkeypatch):
    """在干净环境中，只有显式开启旧平台才需要旧平台凭证。"""
    apply_minimal_settings_env(monkeypatch)
    for key in ("CRAWLAB_TOKEN", "CRAWLAB_BASE_URL", "CRAWLAB_ENABLED"):
        monkeypatch.delenv(key, raising=False)
    config = Settings(_env_file=None)
    assert not config.CRAWLAB_ENABLED and not config.CRAWLAB_BASE_URL and not config.CRAWLAB_TOKEN
    config.validate_auth_security()
    config.CRAWLAB_ENABLED = True
    with pytest.raises(RuntimeError, match="旧平台"):
        config.validate_auth_security()
