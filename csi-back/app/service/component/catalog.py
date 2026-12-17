"""仅读取发布账户原子切换的本机目录，不加载组件代码。"""

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.core.config import settings
from app.db.mongodb import get_mongodb
from app.models.action.action import ActionInstanceNodeModel
from app.schemas.constants import ActionExecutionDriverEnum, COLLECTOR_COMPONENT_ID, LOCAL_BACKEND
from app.utils.dict_helper import unpack_dict

# 迁移期仅允许旧入口已经实现的站点和模式整组回退。
_LEGACY_KEYWORD = {"anwangxia", "ifeng_news", "javbus", "thepaper", "twitter", "wforum"}
LEGACY_DEFAULT = _LEGACY_KEYWORD | {"bearblog", "huanqiu_news", "nytimes_cn_news", "sdm_bbs"}


def select_collectors(
    node: ActionInstanceNodeModel, catalog: dict[str, dict[str, str] | None]
) -> dict[str, dict[str, str]]:
    """输入就绪后按冻结能力选择整组站点，只有兼容模式允许返回空字典。

    Args:
        node: 已完成上游输入绑定的节点。
        catalog: 行动编译时冻结的站点版本和能力。
    """
    options = unpack_dict(node.configs) or {}
    options = {
        key: val.get("value") if isinstance(val, dict) and "type" in val else val
        for key, val in options.items()
    }
    inputs = {item.key: item.value for item in node.inputs.values() if item.type == "value"}
    options.update(inputs)
    platforms = options.get("platforms")
    if isinstance(platforms, str):
        platforms = platforms.split(",")
    if (
        not isinstance(platforms, list)
        or not platforms
        or not all(isinstance(name, str) and name.strip() for name in platforms)
    ):
        raise ValueError("未提供有效的采集站点列表")
    selected = list(dict.fromkeys(name.strip() for name in platforms))
    mode = options.get("crawler_type") or "default"
    resources = options.get("resources_config") or {}
    if not isinstance(resources, dict):
        raise ValueError("采集资源配置无效")
    frozen = {}
    for name in selected:
        if name not in catalog:
            if not settings.CRAWLAB_ENABLED:
                raise ValueError(f"当前执行快照缺少已发布采集器 {name}，请发布后从蓝图新建行动")
            continue
        release = catalog[name]
        if release is None:
            raise ValueError(f"采集器已停用 {name}")
        if not settings.CRAWLAB_ENABLED:
            validate_site_release(name, release)
        resource = resources.get(name) or {}
        if not isinstance(resource, dict):
            raise ValueError(f"站点资源无效 {name}")
        if name == "twitter" and mode == "keyword":
            # 旧入口内置网页客户端授权头，新制品仅使用平台注入的配置。
            headers = resource.get("headers") or {}
            if not isinstance(headers, dict) or not any(
                str(k).lower() == "authorization" and isinstance(v, str) and v.strip()
                for k, v in headers.items()
            ):
                if not settings.CRAWLAB_ENABLED:
                    raise ValueError("Twitter 关键词采集缺少 Authorization，请核对站点资源和登录状态")
                continue
            if not settings.CRAWLAB_ENABLED:
                # 与 SDK 的会话解析顺序一致，仅核对必要的登录项，不记录任何值。
                cookies = resource.get("cookies")
                session = {}
                header = next((v for k, v in headers.items() if str(k).lower() == "cookie"), None)
                for raw in (header, cookies):
                    if isinstance(raw, str):
                        for part in raw.split(";"):
                            key, sep, value = part.strip().partition("=")
                            if sep and key:
                                session[key] = value
                if isinstance(cookies, dict):
                    session.update(cookies)
                if not all(str(session.get(k) or "").strip() for k in ("auth_token", "ct0")):
                    raise ValueError("Twitter 关键词采集缺少登录信息，请核对站点资源中的 Cookie")
        if mode not in release["capabilities"].split(","):
            if not settings.CRAWLAB_ENABLED:
                raise ValueError(f"站点 {name} 的已发布版本不支持当前采集模式")
            continue
        if settings.CRAWLAB_ENABLED and resource.get("proxy"):
            continue
        frozen[name] = {key: value for key, value in release.items() if key != "capabilities"}
    if not settings.CRAWLAB_ENABLED:
        if len(frozen) != len(selected):
            raise ValueError("采集站点未全部就绪，已拦截整组任务")
        return frozen
    if len(frozen) == len(selected) and not options.get("output") and not options.get("proxy_url"):
        return frozen
    legacy = {"default": LEGACY_DEFAULT, "keyword": _LEGACY_KEYWORD}.get(mode, set())
    if set(selected) <= legacy:
        return {}
    raise ValueError("当前站点组合或采集模式无法由同一平台完整执行，请拆分采集任务")


class LocalRelease(BaseModel):
    model_config = ConfigDict(extra="forbid")
    component_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,100}$")
    version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    environment: str = Field(pattern=r"^[a-f0-9]{64}$")


def validate_site_release(site: str, release: dict) -> None:
    """校验冻结的采集器身份、版本、环境和能力，拒绝残缺或错配的旧快照。"""
    if isinstance(release, dict) and isinstance(release.get("capabilities"), str):
        descriptor = {k: v for k, v in release.items() if k != "capabilities"}
        try:
            valid = LocalRelease.model_validate(descriptor)
        except ValueError:
            pass
        else:
            if valid.component_id == f"collector_{site}" and release["capabilities"]:
                return
    raise ValueError(f"采集器 {site} 缺少有效本机制品，请发布后从蓝图新建行动")


def require_local_components(config: dict) -> None:
    """在创建运行或签发凭证前核对整个节点的冻结平台和制品。

    Args:
        config: 行动计划内的组件配置，不使用最新目录补齐历史快照。
    """
    components = config.get("component_ids") if isinstance(config, dict) else None
    if (
        not isinstance(components, list)
        or not components
        or not all(isinstance(k, str) and k for k in components)
    ):
        raise ValueError("缺少组件执行快照，请从原蓝图新建行动")
    backends = config.get("execution_backends")
    releases = config.get("local_releases")
    for cid in components:
        if not isinstance(backends, dict) or backends.get(cid) != LOCAL_BACKEND:
            raise ValueError(f"组件 {cid} 使用旧平台或未发布，已拦截执行。请发布后从蓝图新建行动")
        if cid == COLLECTOR_COMPONENT_ID:
            sites = config.get("collector_catalog")
            if not isinstance(sites, dict) or not any(sites.values()):
                raise ValueError("当前执行快照没有可用采集器，请发布站点后从蓝图新建行动")
            for site, release in sites.items():
                if release is not None:
                    validate_site_release(site, release)
        else:
            release = releases.get(cid) if isinstance(releases, dict) else None
            try:
                if LocalRelease.model_validate(release).component_id != cid:
                    raise ValueError
            except ValueError:
                raise ValueError(f"组件 {cid} 缺少有效本机制品，请发布后从蓝图新建行动") from None


def check_action_platform(plan) -> None:
    """核对待启动、恢复或重放的执行计划，防止旧平台节点被意外重派。

    Args:
        plan: 已持久化的执行计划，可能来自旧版数据库。
    """
    if settings.CRAWLAB_ENABLED:
        return
    if plan is None:
        raise ValueError("缺少原行动执行计划，请从原蓝图新建行动")
    for node in plan.nodes:
        if node.execution.driver == ActionExecutionDriverEnum.COMPONENT:
            require_local_components(node.execution.config.get("component") or {})


def read_catalog() -> dict:
    """只允许从部署配置指定的只读目录加载已审核元数据。"""
    try:
        catalog = json.loads(Path(settings.LOCAL_COMPONENT_CATALOG).read_bytes())
        for component_id, versions in catalog["versions"].items():
            for version, record in versions.items():
                release = LocalRelease.model_validate(record["release"])
                if release.component_id != component_id or release.version != version:
                    raise ValueError("组件索引与版本不一致")
        return catalog["versions"]
    except (KeyError, IndexError, AttributeError, TypeError, OSError, ValueError) as exc:
        raise ValueError("本机组件目录无法读取或版本无效") from exc


async def active_releases() -> dict[str, dict[str, str] | None]:
    """新行动读取生效版本，历史重试直接复用原快照。"""
    if not settings.LOCAL_COMPONENT_CATALOG:
        return {}
    if len(settings.LOCAL_EXECUTOR_TOKEN) < 32:
        raise ValueError("本机执行服务缺少有效凭证")
    active = {}
    async for row in get_mongodb().local_components.find(
        {"mode": {"$ne": "crawlab"}}, {"mode": 1, "release": 1, "capabilities": 1}
    ):
        if row["mode"] == "disable":
            active[row["_id"]] = None
        else:
            release = LocalRelease.model_validate(row["release"])
            if release.component_id != row["_id"] or row["mode"] != "activate":
                raise ValueError("本机组件生效记录无效")
            active[row["_id"]] = release.model_dump()
            if row["_id"].startswith("collector_"):
                active[row["_id"]]["capabilities"] = ",".join(row["capabilities"])
    return active
