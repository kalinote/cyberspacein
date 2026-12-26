"""消息采集的批次协议。组件间只传经过裁剪的业务对象。"""

import hashlib
import json
import re
from datetime import datetime

from .context import ComponentFailure

SCHEMA = "csi.messaging.v1"


class MessageFailure(ComponentFailure):
    """可向执行人展示的固定分类，不包含外部响应或真实登录资料。"""


def part_digest(part: dict) -> str:
    """计算分项内容摘要，消费者以此核对服务端暂存的原始分项。"""
    data = {key: part[key] for key in ("kind", "payload", "part_key")}
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def validate_part(item: dict, conversation: str) -> None:
    """按记录角色核对平台、会话归属、主键与业务字段。

    Args:
        item: 待投递或已收到的单条消息协议记录。
        conversation: 受本轮任务约束的带符号会话 ID。
    """
    kind = item["kind"]
    doc = item["payload"]
    if item.get("schema") != SCHEMA or doc.get("platform") != "Telegram" or not re.fullmatch(r"-[1-9]\d{0,18}", conversation):
        raise ValueError("消息协议或平台无效")
    if not datetime.fromisoformat(doc["crawled_at"].replace("Z", "+00:00")).tzinfo:
        raise ValueError("采集时间必须带时区")
    if kind != "user" and doc.get("conversation_id") != conversation:
        raise ValueError("消息会话不匹配")
    if kind == "message":
        if doc.get("entity_type") != kind or doc.get("spider_name") != "telegram" or doc.get("data_version") != 1:
            raise ValueError("消息来源无效")
        if doc["record_type"] == "conversation":
            source = f"telegram:conversation:{conversation}"
            if doc.get("message_id") or not doc.get("conversation_name") or doc.get("conversation_type") not in {"group", "supergroup", "channel"}:
                raise ValueError("会话资料不完整")
        elif doc["record_type"] == "message":
            seq = doc["sequence"]
            source = f"telegram:{conversation}:{seq}"
            if (type(seq) is not int or seq <= 0 or doc.get("message_id") != str(seq)
                    or not doc.get("message_type") or not doc.get("publish_at")
                    or not isinstance(doc.get("clean_content"), str)):
                raise ValueError("消息编号或类型无效")
            for key in ("content_blocks", "media_resources", "reactions"):
                if not isinstance(doc.get(key, []), list) or not all(isinstance(v, dict) for v in doc.get(key, [])):
                    raise ValueError("消息嵌套字段无效")
        else:
            raise ValueError("消息记录角色无效")
        if hashlib.md5(("message:" + source).encode()).hexdigest() != doc.get("uuid"):
            raise ValueError("消息标识不一致")
    elif kind in {"user", "membership"} and re.fullmatch(r"[1-9]\d{0,18}", doc["user_id"]):
        user = doc["user_id"]
        if kind == "user":
            source = f"telegram:user:{user}"
            if doc.get("entity_type") != "user" or doc.get("uuid") != hashlib.md5(f"user:telegram:{user}".encode()).hexdigest():
                raise ValueError("用户标识不一致")
        else:
            source = f"telegram:membership:{conversation}:{user}"
            if doc.get("status") not in {"active", "left", "banned"}:
                raise ValueError("成员状态无效")
    else:
        raise ValueError("未知消息分项")
    if doc.get("source_id") != source or item.get("part_key") != f"{kind}:{source}":
        raise ValueError("消息业务键不一致")


def collect_page(ctx, site, module):
    """每轮只暂存一个有界业务页，重跑时优先发送未确认分项。

    Args:
        ctx: 运行器组件上下文。
        site: 单站点上下文，不对站点暴露组件令牌。
        module: 已审核的消息采集模块。
    """
    params = site.params
    media = params.get("telegram_mode") == "media_backfill"
    if media and (site.offline or "candidates" not in ctx.files.operations):
        raise MessageFailure("当前运行没有在线媒体能力")
    target = params.get("conversation_id")
    offline = site.offline
    state = {} if offline else ctx.message_batch("open")
    failure = {}
    try:
        if media:
            if state != {"media": True}:
                raise MessageFailure("媒体任务不能重放消息页")
            site.media = ctx.files.telegram
        if "pending" in state:
            parts = state["pending"]
            site.messaging_stats["replayed"] = len(parts)
        else:
            site.cursor = state.get("cursor") or {}
            if params.get("telegram_mode") == "recheck" and not offline:
                if not isinstance(state.get("selection"), list):
                    raise MessageFailure("复查需要后端核对已入库的目标")
                site.selection = state["selection"]
            if not offline:
                site._confirm_identity = lambda uid: ctx.message_batch("identity", user_id=uid)
            parts = []
            for row in module.collect(site):
                site.raise_if_cancelled()
                if len(parts) >= 1200:
                    raise MessageFailure("消息分项超过单页预算")
                key = row["kind"] + ":" + row["payload"]["source_id"]
                part = dict(schema=SCHEMA, part_key=key, kind=row["kind"], payload=row["payload"])
                validate_part(part, target)
                parts.append(part)
            if not offline and not site.messaging_stats.get("verified"):
                raise MessageFailure("Telegram 未完成身份核验")
            if params.get("telegram_mode") in {"verify", "media_backfill"}:
                if parts:
                    raise MessageFailure("核验和补采不能输出业务数据")
                return
            if not isinstance(site.next_cursor, dict):
                raise MessageFailure("消息页未正常结束，保留原进度")
            if len({p["part_key"] for p in parts}) != len(parts):
                raise MessageFailure("同一页存在重复分项")
            if offline:
                page = "offline"
            else:
                if len(json.dumps(parts, ensure_ascii=False, allow_nan=False).encode()) > 8_000_000:
                    raise MessageFailure("单页过大，请降低消息或成员预算后重试")
                receipt = ctx.message_batch(
                    "stage", revision=state["revision"], cursor=site.next_cursor, parts=parts,
                )
                page = receipt["page"]
                if suppressed := receipt.get("suppressed"):
                    parts = [part for part in parts if part_digest(part) not in suppressed]
                    site.messaging_stats["withheld"] = len(suppressed)
                site.messaging_stats["received"] = len(parts)
            for part in parts:
                part["event_key"] = page + ":" + part_digest(part)
        for part in parts:
            validate_part(part, target)
            yield part
    except Exception:
        failure = {"reason": site.messaging_stats.get("reason", "interrupted")}
        raise
    finally:
        if not offline:
            if site.messaging_stats.get("feedback_failed"):
                failure["feedback_failed"] = True
            ctx.message_batch("close", **failure)
