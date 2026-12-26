"""从可见引用出发搜索、反查和解析文件。"""

import re

from app.core.exceptions import ForbiddenException, NotFoundException
from app.core.safe_mode import content_blocked, safe_mode
from app.schemas.files import FileQuery
from app.service.auth.service import get_user_permissions
from app.service.message import MEDIA, MEMBERS, find_rows, message_query, visible_chats
from .telegram_links import avatar_records, confirmed_links, source_binding

from .catalog import active_counts, file_type
from .extract import title_for
from .policy import ES_TYPES, PUBLIC_TYPES, Policy
from .previews import preview_id
from .sources import current_layers
from .storage import IMAGES, PLAYABLE, object_args

CATALOG = "operation:files:catalog:read"
PREVIEW = "operation:files:preview:read"
DOWNLOAD = "operation:files:download:execute"
UPLOAD = "operation:files:upload:create"
MAINTAIN = "operation:files:maintenance:read"
EXECUTE = "operation:files:maintenance:execute"
UNAVAILABLE = "文件不存在或当前不可见"
OWNER_PERMS = {kind: f"operation:content:{kind}:read" for kind in (*ES_TYPES, "platform")}
OWNER_PERMS.update(wiki="operation:target:wiki:read", manual=CATALOG)


def describe_file(doc: dict, ref: dict) -> dict:
    """仅从已获准的引用补充显示名，旧文件名不推断为存储键。"""
    source = ref["source"]
    mime = doc.get("detected_mime") or doc.get("mime_type") or source.get("mime")
    kind = doc["file_type"]
    if kind == "other":
        kind = file_type(mime, doc["extension"])
        if kind == "other" and source.get("type") in {"image", "video", "audio"}:
            kind = source["type"]
    meta = doc.get("metadata") or {}
    return {
        "id": doc["_id"],
        "is_orphan": ref["owner_type"] == "orphan",
        "name": source["name"],
        "size": doc["size"],
        "file_type": kind,
        "mime_type": mime,
        "extension": doc["extension"],
        "status": doc["status"],
        "verification_status": doc["verification_status"],
        "sha256": doc.get("sha256"),
        "sha256_candidate": doc.get("sha256_candidate"),
        "created_at": doc["created_at"],
        "verified_at": doc.get("verified_at"),
        "observed_at": doc["observed_at"],
        "metadata": {
            k: meta[k]
            for k in ("width", "height", "animated", "duration_ms", "pages", "codec", "sample_rate", "channels")
            if k in meta
        },
    }


def match_file(query: FileQuery, file: dict | None, ref: dict) -> bool:
    """检查已授权对象的物理属性，未知值不当作零值参与范围比较。"""
    if not file:
        if query.sha256 or query.status:
            return False
        source = ref["source"]
        kind = {"voice": "audio", "animation": "video", "video_note": "video"}.get(source["type"], source["type"])
        file = {
            "file_type": kind or file_type(source["mime"], ""),
            "mime_type": source["mime"],
            "size": source["size"],
            "metadata": {},
            "status": None,
        }
    if any(
        want and want != file[key]
        for key, want in (("status", query.status), ("file_type", query.file_type), ("mime_type", query.mime_type))
    ):
        return False
    meta = file["metadata"]
    for value, low, high in (
        (file["size"], query.size_min, query.size_max),
        (meta.get("duration_ms"), query.duration_min, query.duration_max),
        (meta.get("width"), query.width_min, None),
        (meta.get("height"), query.height_min, None),
    ):
        if (low or high is not None) and (value is None or value < low or high is not None and value > high):
            return False
    return not query.sha256 or query.sha256.lower() in (file["sha256"], file["sha256_candidate"])


class Reader:
    """一次用户请求的权限快照，禁止跨用户缓存已授权对象或来源。"""

    def __init__(self, db, es, policy: Policy, user, permissions):
        """过滤账户能够读取的业务来源类型，私有分析和外部用户资料不参与普通列表。"""
        self.db, self.es, self.policy, self.user = db, es, policy, user
        self.permissions = set(permissions)
        self.chats = None
        self.kinds = [
            k for k in PUBLIC_TYPES if self.allowed(OWNER_PERMS[k]) and (k != "message" or self.allowed(MEDIA))
        ]

    @classmethod
    async def load(cls, db, es, policy, user):
        """将页面访问和后端读取权限分离，普通库任何入口均需目录权限。"""
        reader = cls(db, es, policy, user, await get_user_permissions(user))
        if not reader.allowed(CATALOG):
            raise ForbiddenException("没有文件库读取权限")
        return reader

    def allowed(self, code):
        """系统管理员沿用内置权限，普通账号仅允许显式授权。"""
        return self.user.is_system or code in self.permissions

    def row_visible(self, ref, row):
        """再次核对具体业务行，包括个人归属、平台标签和会话授权。"""
        kind = ref["owner_type"]
        if kind == "manual":
            return row.get("owner") == self.user.id and row["file_id"] == ref["file_id"]
        if kind == "platform":
            return not safe_mode.get() or not any(str(t).strip().upper() == "NSFW" for t in row.get("tags", []))
        if kind in ES_TYPES and content_blocked(row):
            return False
        if kind == "message":
            return (
                row.get("spider_name") == "telegram"
                and row.get("record_type") in {"message", "conversation"}
                and row.get("conversation_id") in self.chats
            )
        return kind in self.kinds

    async def authorized(self, batch: list, query: FileQuery | None = None) -> list:
        """先核对有效集合和业务权限，再生成展示投影。计数和分页只消费本方法的结果。"""
        keys = {ref["owner_key"] for ref in batch if ref["owner_type"] in self.kinds}
        if not keys:
            return []
        heads = {item["_id"]: item async for item in self.db.file_sync_heads.find({"_id": {"$in": list(keys)}})}
        refs = [
            r
            for r in batch
            if r["owner_type"] in self.kinds and heads.get(r["owner_key"], {}).get("set_id") == r["set_id"]
        ]
        if not refs:
            return []
        ids = {r["file_id"] for r in refs if r["file_id"]}
        docs = (
            {d["_id"]: d async for d in self.db.files.find({"_id": {"$in": list(ids)}, "current": True})}
            if ids
            else {}
        )
        # 先按技术属性缩小候选集，避免为不匹配的文件读取原文。授权仍在分页和聚合之前完成。
        if query is not None:
            refs = [
                r
                for r in refs
                if match_file(query, describe_file(docs[r["file_id"]], r) if r["file_id"] in docs else None, r)
            ]
        if not refs:
            return []
        if self.chats is None and any(ref["owner_type"] == "message" for ref in refs):
            self.chats = set(await visible_chats(self.user))
        records = await current_layers(self.db, self.es, refs)
        private = await confirmed_links(self.db, refs, records, docs)
        results = []
        for ref in refs:
            row = records.get(ref["owner_key"])
            if not row or not self.row_visible(ref, row):
                continue
            doc = docs.get(ref["file_id"])
            if (ref.get("resolution", {}).get("mode") == "telegram" or
                    doc and doc["policy_domain"] == "collected_private") and ref["_id"] not in private:
                continue
            if doc:
                if (doc["policy_domain"] == "manual") != (ref["owner_type"] == "manual"):
                    continue
                try:
                    object_args(doc, self.policy)
                except ValueError:
                    continue
                if ref["owner_type"] != "manual" and doc["locator"] != ref.get("locator"):
                    continue
                if ref["source"].get("sha256") and doc.get("sha256") and ref["source"]["sha256"] != doc["sha256"]:
                    doc = None
                    ref = {**ref, "error": "digest_mismatch"}
            results.append((ref, doc, row))
        return results

    def present(self, ref: dict, doc: dict | None, row: dict) -> dict:
        """输出公开字段，不下发原始 URL、对象键、来源账号、私有声明或签名。"""
        file = describe_file(doc, ref) if doc else None
        actions = []
        if file and file["status"] == "available" and file["verification_status"] != "mismatch":
            hinted = (
                file["mime_type"] in (None, "", "application/octet-stream")
                and file["file_type"] in ("image", "audio", "video")
                and file["extension"] not in ("svg", "mhtml", "mht", "html", "htm")
            )
            if self.allowed(PREVIEW) and (file["mime_type"] in IMAGES | PLAYABLE or hinted):
                actions.append("preview")
                if file["file_type"] == "image":
                    actions.append("thumbnail")
            if (
                self.allowed(PREVIEW) and self.policy.config.derived_previews and self.policy.config.upload_bucket
                and doc.get("detected_mime") == "application/pdf" and doc["verification_status"] == "verified"
                and doc.get("preview_id") == preview_id(self.policy, doc)
            ):
                actions.append("preview")
            if self.allowed(DOWNLOAD):
                actions.append("download")
        source = {
            k: ref[k]
            for k in (
                "owner_type",
                "owner_id",
                "layer",
                "role",
                "field",
                "slot",
                "position",
                "platform",
                "archive_status",
                "error",
                "created_at",
            )
        }
        source.update(
            id=ref["_id"],
            name=ref["source"]["name"],
            title=title_for(row),
            type=ref["source"]["type"],
            size=ref["source"]["size"],
            revision=row.get("revision"),
            topic_id=row.get("topic_id"),
            message_id=row.get("message_id"),
        )
        return {"file": file, "reference": source, "actions": actions}

    async def attach_posters(self, items: list):
        """只在同一生效引用组内按媒体标识配对，海报也要独立通过来源和缩略图授权。"""
        videos = {
            item["reference"]["id"]: item
            for item in items
            if item["file"] and item["file"]["file_type"] == "video" and "preview" in item["actions"]
        }
        if not videos:
            return
        targets = {}
        async for ref in self.db.file_references.find(
            {"_id": {"$in": list(videos)}, "group_key": {"$ne": ""}},
            {"set_id": 1, "group_key": 1},
        ):
            targets.setdefault((ref["set_id"], ref["group_key"]), []).append(videos[ref["_id"]])
        if not targets:
            return
        criteria = {
            "role": "poster",
            "file_id": {"$ne": None},
            "$or": [{"set_id": group, "group_key": key} for group, key in targets],
        }
        cursor = self.db.file_references.find(criteria).sort("position", 1)
        try:
            while targets and (batch := await cursor.to_list(64)):
                for ref, doc, row in await self.authorized(batch):
                    if "thumbnail" in self.present(ref, doc, row)["actions"]:
                        for item in targets.pop((ref["set_id"], ref["group_key"]), ()):
                            item["poster_id"] = ref["_id"]
        finally:
            await cursor.close()

    async def visible(self, query: FileQuery, *, grouped=False, file_id=None, ref_ids=None):
        """流式复核候选，按已验权的引用去重，不以全库页数推断可见范围。

        Args:
            query: 已校验的结构化筛选。
            grouped: 是否按物理对象合并相同文件。
            file_id: 反查限定的对象版本。
            ref_ids: 批量读取限定的引用编号。
        """
        criteria = {"owner_type": {"$in": self.kinds}}
        if query.owner_type:
            if query.owner_type not in self.kinds:
                return
            criteria["owner_type"] = query.owner_type
        for key in ("owner_id", "layer", "archive_status", "platform", "role"):
            if getattr(query, key):
                criteria[key] = getattr(query, key)
        if query.name:
            criteria["name_lower"] = {"$regex": "^" + re.escape(query.name.casefold())}
        physical = {}
        if query.start or query.end:
            dates = {}
            if query.start:
                dates["$gte"] = query.start
            if query.end:
                dates["$lt"] = query.end
            (physical if grouped else criteria)["created_at"] = dates
        if file_id:
            criteria["file_id"] = file_id
        elif grouped:
            criteria["file_id"] = {"$gt": query.cursor or ""}
        if ref_ids is not None:
            criteria["_id"] = {"$in": ref_ids}
        elif not grouped and query.cursor:
            criteria["_id"] = {"$gt": query.cursor}
        if query.file_type:
            # 未核验对象保留按当前可见引用补足类型的机会。
            physical["file_type"] = {"$in": [query.file_type, "other"]}
        if query.status:
            physical["status"] = query.status
        if query.mime_type:
            # MIME 可能来自对象探测、对象头或尚未核验的原位置。
            physical["$or"] = [
                {"detected_mime": query.mime_type}, {"mime_type": query.mime_type},
                {"mime_type": {"$in": ["", None]}, "detected_mime": {"$in": ["", None]}},
            ]
        for field, low, high in (
            ("size", query.size_min, query.size_max),
            ("metadata.width", query.width_min, None),
            ("metadata.height", query.height_min, None),
            ("metadata.duration_ms", query.duration_min, query.duration_max),
        ):
            if low or high is not None:
                physical[field] = {"$gte": low}
                if high is not None:
                    physical[field]["$lte"] = high
        if query.sha256:
            value = query.sha256.lower()
            physical["$and"] = [{"$or": [{"sha256": value}, {"sha256_candidate": value}]}]
        if not grouped and physical and not file_id and ref_ids is None:
            # 稀有类型先缩小对象集合。没有物理对象的外链或描述记录单独保留。
            cap = 8192
            matching = await self.db.files.find({"current": True, **physical}, {"_id": 1}).limit(cap + 1).to_list(cap + 1)
            if len(matching) <= cap:
                options = []
                if matching:
                    options.append({"file_id": {"$in": [row["_id"] for row in matching]}})
                if not (
                    query.sha256 or query.status or query.width_min or query.height_min
                    or query.duration_min or query.duration_max is not None
                ):
                    raw = {"file_id": None}
                    if query.mime_type:
                        raw["source.mime"] = query.mime_type
                    if query.file_type:
                        aliases = {"video": ["animation", "video_note"], "audio": ["voice"]}
                        raw["source.type"] = {"$in": [
                            query.file_type, *aliases.get(query.file_type, []), "", None,
                        ]}
                    if "size" in physical:
                        raw["source.size"] = physical["size"]
                    options.append(raw)
                if not options:
                    return
                criteria["$or"] = options
        if not grouped or (
            not query.start and not query.end and (
                file_id or query.owner_id or query.name or query.owner_type in {"post", "message", "platform", "wiki", "manual"}
            )
        ):
            # 已限定具体来源时按引用索引读取，物理条件仍由 match_file 逐项复核。
            physical = {}
        order = [("file_id", 1), ("_id", 1)] if grouped else [("_id", 1)]
        last_id, objects = None, None
        if physical:
            physical.update(current=True, _id={"$gt": query.cursor or ""})
            objects = self.db.files.find(physical, {"_id": 1}).sort("_id", 1).batch_size(128)
        try:
            while True:
                if objects is not None:
                    candidates = await objects.to_list(128)
                    if not candidates:
                        break
                    criteria["file_id"] = {"$in": [item["_id"] for item in candidates]}
                cursor = self.db.file_references.find(criteria).sort(order).batch_size(64)
                try:
                    while batch := await cursor.to_list(64):
                        for ref, doc, row in await self.authorized(batch, query):
                            if grouped and (doc is None or doc["_id"] == last_id):
                                continue
                            if grouped:
                                last_id = doc["_id"]
                            yield self.present(ref, doc, row)
                finally:
                    await cursor.close()
                if objects is None:
                    break
        finally:
            if objects is not None:
                await objects.close()

    @property
    def can_review_orphans(self):
        """没有业务来源可以核对权限，仅允许关闭安全模式的系统管理员复核。"""
        return self.user.is_system and not safe_mode.get()

    async def orphans(self, query: FileQuery, file_id=None):
        """只生成临时展示信息，不写入虚构的业务引用。

        Args:
            query: 文件属性筛选，来源限定不能匹配游离文件。
            file_id: 详情或预览请求指定的单一原件。
        """
        if not self.can_review_orphans or any((
            query.owner_type, query.owner_id, query.role, query.platform, query.layer, query.archive_status,
        )):
            return
        where = {
            "current": True, "policy_domain": "legacy", "is_orphan": True, "status": "available",
            "storage.storage_id": self.policy.config.storage_id, "storage.bucket": self.policy.bucket,
            "_id": file_id or {"$gt": query.cursor or ""},
        }
        if query.start or query.end:
            where["created_at"] = {k: v for k, v in (("$gte", query.start), ("$lt", query.end)) if v}
        if query.sha256:
            where["$or"] = [{key: query.sha256.lower()} for key in ("sha256", "sha256_candidate")]
        if query.status and query.status != "available":
            return
        cursor = self.db.files.find(where).sort("_id", 1).batch_size(64)
        try:
            while batch := await cursor.to_list(64):
                # 定时标记与新发布之间存在时间差，列表和每次读取均复查全部来源。
                linked = await active_counts(self.db, [doc["_id"] for doc in batch])
                for doc in batch:
                    if doc["_id"] in linked:
                        continue
                    try:
                        object_args(doc, self.policy)
                    except ValueError:
                        continue
                    name = f"游离文件 · {doc['_id'][:12]}"
                    if query.name and not name.casefold().startswith(query.name.casefold()):
                        continue
                    ref = {
                        "_id": doc["_id"], "owner_type": "orphan", "owner_id": "", "layer": "", "role": "",
                        "field": "", "slot": "", "position": 0, "platform": "", "archive_status": "archived",
                        "error": "", "created_at": doc["created_at"],
                        "source": {"name": name, "type": doc["file_type"], "size": doc["size"]},
                    }
                    item = self.present(ref, doc, {})
                    if match_file(query, item["file"], ref):
                        item["actions"] = [a for a in item["actions"] if a != "download"]
                        yield item, ref, doc
        finally:
            await cursor.close()

    async def search(self, query: FileQuery, *, grouped=False, file_id=None):
        """只使用最后一个可见对象或引用的随机标识继续翻页。"""
        visible = self.visible(query, grouped=grouped, file_id=file_id)
        loose = self.orphans(query)
        items, cursor = [], None
        try:
            linked = await anext(visible, None) if query.is_orphan is not True else None
            entry = await anext(loose, None) if grouped and not file_id and query.is_orphan is not False else None
            while linked or entry:
                if len(items) == query.limit:
                    cursor = items[-1]["file" if grouped else "reference"]["id"]
                    break
                if entry and (not linked or entry[0]["file"]["id"] < linked["file"]["id"]):
                    items.append(entry[0])
                    entry = await anext(loose, None)
                else:
                    items.append(linked)
                    if entry and entry[0]["file"]["id"] == linked["file"]["id"]:
                        entry = await anext(loose, None)
                    linked = await anext(visible, None)
        finally:
            await visible.aclose()
            await loose.aclose()
        if not file_id:
            await self.attach_posters(items)
        return {"items": items, "has_more": cursor is not None, "cursor": cursor}

    async def detail(self, file_id):
        """逐条核算当前用户可见的引用数及关联记录数。"""
        first, count, records = None, 0, set()
        async for item in self.visible(FileQuery(), file_id=file_id):
            if item["file"]:
                first = first or item
                count += 1
                ref = item["reference"]
                records.add((ref["owner_type"], ref["owner_id"]))
        if not first:
            async for item, _, _ in self.orphans(FileQuery(), file_id):
                return {**item, "reference_count": 0, "owner_count": 0}
            raise NotFoundException(UNAVAILABLE)
        await self.attach_posters([first])
        return {**first, "reference_count": count, "owner_count": len(records)}

    async def avatar(self, cid, uid):
        """按当前会话、成员和媒体交集读取头像缩略图，用户档案不加入通用文件列表。

        Args:
            cid: 会话标记编号。
            uid: 此会话内已核实的用户编号。
        """
        denied = NotFoundException(UNAVAILABLE)
        if safe_mode.get() or not all(self.allowed(code) for code in (CATALOG, MEMBERS, MEDIA, PREVIEW)):
            raise denied
        allowed = await visible_chats(self.user, cid)
        if not await find_rows(message_query(allowed, [], roles=["conversation"])):
            raise denied
        origin = await self.db.message_sources.find_one({"_id": "telegram:" + cid})
        records = await avatar_records(self.db, cid, source_binding(origin or {}), [uid])
        if not records:
            raise denied
        owner = next(iter(records))
        head = await self.db.file_sync_heads.find_one({"owner_type": "user", "owner_id": owner, "layer": "profile"})
        ref = head and await self.db.file_references.find_one({
            "owner_type": "user", "owner_id": owner, "owner_key": head["_id"], "set_id": head["set_id"],
            "field": "avatar", "role": "avatar", "resolution.mode": "telegram", "archive_status": "archived",
        })
        if not ref:
            raise denied
        doc = await self.db.files.find_one({
            "_id": ref["file_id"], "current": True, "status": "available", "verification_status": "verified",
        })
        active = await current_layers(self.db, self.es, [ref])
        if (not doc or active.get(ref["owner_key"], {}).get("avatar") != records[owner].get("avatar")
                or not await confirmed_links(self.db, [ref], active, {doc["_id"]: doc})):
            raise denied
        if "thumbnail" not in self.present(ref, doc, records[owner])["actions"]:
            raise denied
        return ref, doc

    async def access(self, ref_id, purpose):
        """每次重新验证引用、版本、用途和权限，原始对象键永远留在服务端。"""
        rows = await self.db.file_references.find({"_id": ref_id}).to_list(1)
        if not rows and purpose in {"thumbnail", "preview"}:
            async for item, ref, doc in self.orphans(FileQuery(), ref_id):
                if purpose in item["actions"]:
                    return ref, doc
        entries = await self.authorized(rows)
        if not entries:
            raise NotFoundException(UNAVAILABLE)
        ref, doc, row = entries[0]
        if not doc or purpose not in self.present(ref, doc, row)["actions"]:
            raise NotFoundException(UNAVAILABLE)
        return ref, doc
