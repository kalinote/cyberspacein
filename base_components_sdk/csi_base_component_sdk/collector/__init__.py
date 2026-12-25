"""CSI 采集器协议 1.0 至 1.4。"""

import re

from .context import CollectorContext

__all__ = ["CollectorContext", "validate_manifest"]


def validate_manifest(manifest: dict) -> None:
    """静态检查代码型清单，固定入口、能力和输出版本，不接受命令和凭据。"""
    if not isinstance(manifest, dict) or set(manifest) != {
        "spec_version",
        "id",
        "name",
        "version",
        "type",
        "runtime",
        "domains",
        "capabilities",
        "output",
    }:
        raise ValueError("采集器清单字段无效")
    domains = manifest["domains"]
    modes = manifest["capabilities"]
    messaging = manifest["id"] == "telegram" or manifest["spec_version"] == "1.4"
    if messaging and (
        manifest["id"] != "telegram" or manifest["spec_version"] != "1.4" or manifest["runtime"] != "python"
        or modes != ["default"] or domains != ["telegram.org", "t.me"]
        or manifest["output"] != {"type": "message", "schema_version": "1.0"}
    ):
        raise ValueError("Telegram 需使用专用的消息采集协议")
    if (
        manifest["spec_version"] not in ("1.0", "1.1", "1.2", "1.3", "1.4")
        or manifest["type"] != "collector"
        or manifest["runtime"] not in ("python", "rules")
        or (manifest["runtime"] == "rules" and modes != ["default"])
        or not isinstance(manifest["id"], str)
        or not re.fullmatch("[a-z][a-z0-9_]{0,63}", manifest["id"])
        or not isinstance(manifest["version"], str)
        or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", manifest["version"])
        or not isinstance(manifest["name"], str)
        or not 0 < len(manifest["name"].strip()) <= 100
        or not isinstance(modes, list)
        or not modes
        or any(m not in ("default", "keyword") for m in modes)
        or len(set(modes)) != len(modes)
        or not isinstance(domains, list)
        or not 1 <= len(domains) <= 16
        or not all(
            isinstance(d, str)
            and len(d) <= 253
            and re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", d)
            for d in domains
        )
        or not (
            messaging
            or manifest["output"] == {"type": "article", "schema_version": "1.0"}
            or (
                manifest["runtime"] == "python"
                and manifest["spec_version"] == "1.3"
                and manifest["output"] == {"type": "post", "schema_version": "1.0"}
            )
            or (
                manifest["runtime"] == "python"
                and manifest["spec_version"] in ("1.2", "1.3")
                and manifest["output"] == {"type": "forum", "schema_version": "1.0"}
            )
        )
    ):
        raise ValueError("采集器协议、域名、版本或能力无效")
