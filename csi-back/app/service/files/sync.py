"""可靠的来源发布和在线入库补偿。这里只读取权威业务源，写入限于目录。"""

from collections import Counter
from datetime import datetime, timezone

from .catalog import address, observe, publish, stage
from .extract import LAYERS, source_layers
from .policy import digest
from .sources import read_records

PENDING = ("prepared", "pending_reconcile", "retry")
FINISHED = ("committed", "superseded", "rejected", "conflict")


def payload_signatures(scope, row):
    """按 SDK 的业务和文件投影分别校验，消费者生成的更新时间不参与业务幂等。"""
    keys = {key for fields in LAYERS[scope].values() for key in fields}
    fields = {key: row[key] for key in keys if key in row}
    return (
        digest({k: v for k, v in row.items() if k not in ("update_at", "_csi_files")}),
        digest([fields, row.get("url") or "", row.get("platform")]),
    )


async def source_state(es, scope, owner):
    """读取 ES 真实版本。不存在和后端不可用必须有不同结论。"""
    result = await es.mget(index=scope, ids=[owner], realtime=True)
    docs = result["docs"]
    if len(docs) != 1 or docs[0].get("error") or docs[0].get("_id") != owner:
        raise RuntimeError("来源版本不可判定")
    doc = docs[0]
    index = doc.get("_index") or scope
    targets = await es.indices.get_settings(index=scope, name="index.uuid")
    if len(targets) != 1 or index not in targets:
        raise RuntimeError("来源索引身份发生变化")
    identity = {"index": index, "index_uuid": targets[index]["settings"]["index"]["uuid"]}
    if doc.get("found") is False:
        return None, {"create": True, **identity}
    row = doc["_source"]
    if row.get("entity_type") != scope or row.get("uuid") != owner:
        raise ValueError("来源身份不符")
    return row, {
        "seq_no": doc["_seq_no"], "primary_term": doc["_primary_term"], **identity,
    }


async def refresh(db, es, binding, scope, key, run, *, row=None, manifests=(), check=None, client=None):
    """按实际保存的字段准备引用组，重读一致后切换指针，绝不覆盖未处理层。

    Args:
        db: 文件库所在数据库。
        es: 已配置的只读业务来源客户端。
        binding: 当前目录的存储身份。
        scope: 已接入的业务来源类型。
        key: 来源记录编号，修订使用组合主键。
        run: 负责这次发布的来源或回执编号。
        row: 已读取并核验的业务文档。
        manifests: 同一次行动内来源与目的均已验证的生产清单。
        check: 发布前复核在线租约的异步回调。
        client: 补偿执行时用于按已允许的前缀检查缺少登记的实际对象。
    """
    if row is None:
        row = (await read_records(db, es, scope, [key])).get(key)
    if not row:
        return "superseded", {"missing_source": 1}
    layers = source_layers(scope, key, row, policy=binding)
    if client is not None:
        keys = {address(binding, e["key"]): e["key"] for layer in layers for e in layer.entries if e["key"]}
        if keys:
            async for known in db.files.find({"current": True, "locator": {"$in": list(keys)}}, {"locator": 1}):
                keys.pop(known["locator"], None)
            for key_name in keys.values():
                if check:
                    await check()
                head = await client.head_object(Bucket=binding.bucket, Key=key_name)
                await observe(db, binding, {**head, "Key": key_name}, run)
    previous = {r["_id"]: r async for r in db.file_sync_heads.find({"_id": {"$in": [x.key for x in layers]}})}
    candidates, totals = [], Counter()
    descriptions = {(m["layer"], m["slot"]): m for m in manifests}
    used = set()
    for layer in layers:
        if not layer.supplied or not (layer.entries or layer.explicit_empty or layer.key in previous):
            continue
        for entry in layer.entries:
            item = descriptions.get((layer.name, entry["position"]))
            if item and item.get("key", "") == entry.get("key", ""):
                used.add(item["_id"])
                if item.get("status") in {"failed", "skipped", "restricted", "metadata_only", "expired"} and not entry.get("key"):
                    entry["archive_status"] = item["status"]
                    entry["error"] = "" if item["status"] == "metadata_only" else item["status"]
                if item.get("source_hash"):
                    entry["source"]["original_fingerprint"] = item["source_hash"]
                if item.get("sha256"):
                    entry["source"].setdefault("reported_sha256", item["sha256"])
        candidate, counts = await stage(
            db, binding, layer, run, write=True, record_id=key,
            source_row=row if scope in {"message", "user"} else None,
            platform=row.get("name") if scope == "platform" else row.get("platform"),
        )
        candidate["record_id"] = key
        candidates.append(candidate)
        totals.update(counts)
    totals["not_retained"] = sum(1 for item in descriptions.values() if item["_id"] not in used and item["count"])
    if not candidates:
        return "committed", dict(totals)
    actual = (await read_records(db, es, scope, [key])).get(key)
    versions = {layer.key: layer.version for layer in source_layers(scope, key, actual, extract=False)} if actual else {}
    if any(versions.get(h["_id"]) != h["owner_version"] for h in candidates):
        return "superseded", dict(totals)
    if check:
        await check()
    for head in candidates:
        result = await publish(db, head, previous.get(head["_id"]))
        totals[result] += 1
    if totals["superseded"] or totals["matched"] < totals["archived"]:
        return "pending_reconcile", dict(totals)
    return "committed", dict(totals)


async def settle(db, es, binding, job, *, result=None, check=None, client=None):
    """按真实来源确认已写数据。版本未变时保留准备记录，不反向执行写入。

    Args:
        db: 含持久待办的 MongoDB。
        es: 业务文档只读客户端。
        binding: 已验证存储身份。
        job: 准备时登记的实体回执。
        result: 组件提交的对应 ES 结果，后台恢复时可为空。
        check: 在线提交在激活前重新校验运行。
        client: 可选的存储头核验连接，仅用于补偿。
    """
    receipt = job["receipt_id"]
    state = job["status"]
    if state in FINISHED:
        return {"receipt_id": receipt, "status": "duplicate" if state == "committed" else state}
    source, version = await source_state(es, job["scope"], job["record_id"])
    matches = source and payload_signatures(job["scope"], source) == (job["business_hash"], job["projection_hash"])
    counts = {}
    if version["index_uuid"] != job["expected"]["index_uuid"]:
        state = "superseded"
    elif matches and (version != job["expected"] or job.get("already_present")):
        if result and result.seq_no is not None and (
            result.seq_no != version.get("seq_no") or result.primary_term != version.get("primary_term")
        ):
            state = "superseded"
        else:
            manifests = [m async for m in db.file_jobs.find({
                "kind": "file_manifest", "action_id": job["action_id"], "handle": {"$in": job["handles"]},
            })]
            if len(manifests) != job["parts"]:
                state = "pending_reconcile"
            else:
                state, counts = await refresh(
                    db, es, binding, job["scope"], job["record_id"], job["_id"],
                    row=source, manifests=manifests, check=check, client=client,
                )
    elif result and result.outcome == "rejected" and version == job["expected"]:
        state = "rejected"
    elif version != job["expected"] or result and result.outcome == "conflict":
        state = "superseded"
    else:
        state = "prepared"
    now = datetime.now(timezone.utc)
    update = {
        "status": state, "updated_at": now, "counters": counts,
        "confirmed_version": version if matches else None,
    }
    if state in FINISHED:
        update["finished_at"] = now
    saved = await db.file_jobs.update_one(
        {"_id": job["_id"], "status": {"$in": list(PENDING)}}, {"$set": update, "$inc": {"checks": 1}}
    )
    if not saved.matched_count:
        state = (await db.file_jobs.find_one({"_id": job["_id"]}))["status"]
    return {"receipt_id": receipt, "status": state, "retryable": state in PENDING}
