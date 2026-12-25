from app.service.action.account.alerts import AccountAlertSource
from app.service.action.alert_source import ActionInstanceAlertSource
from app.service.alert.registry import alert_source_registry
from app.service.files.maintenance import FileAlertSource
from app.service.component_signal.bootstrap import register_component_signal_sources


def register_builtin_alert_sources() -> None:
    """幂等注册当前应用内置业务模块的告警源。"""
    alert_source_registry.register_or_replace(ActionInstanceAlertSource())
    alert_source_registry.register_or_replace(AccountAlertSource())
    alert_source_registry.register_or_replace(FileAlertSource())
    register_component_signal_sources()
