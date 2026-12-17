"""按站点比较两次离线试跑，只返回差异摘要，不返回响应或预期原文。"""

import json
from urllib.parse import urlsplit


def changed(before, after) -> bool:
    """忽略对象键顺序，但区分布尔值与数字，保留数组顺序和响应原文。"""
    if type(before) is not type(after):
        return True
    if isinstance(before, (list, dict)):
        return json.dumps(before, sort_keys=True) != json.dumps(after, sort_keys=True)
    return before != after


def compare_entries(before: dict, after: dict, pages: tuple[dict, dict], *, expectations=False) -> dict:
    """按完整地址逐项对照，返回总数和前二十条脱敏明细。

    Args:
        before: 上次的响应或文章预期。
        after: 本次的响应或文章预期。
        pages: 两次列表地址对应的页序。
        expectations: 是否检查标题、正文条件的变更。
    """
    counts = {"added": 0, "removed": 0, "modified": 0}
    items = []
    for url in sorted(before.keys() | after.keys()):
        if url not in before:
            action = "added"
        elif url not in after:
            action = "removed"
        elif changed(before[url], after[url]):
            action = "modified"
        else:
            continue
        counts[action] += 1
        if len(items) >= 20:
            continue
        address = "地址已隐藏"
        try:
            parts = urlsplit(url)
            if parts.scheme == "https" and parts.hostname and parts.username is None:
                address = f"https://{parts.netloc}{parts.path}"[:256]
        except ValueError:
            pass
        entry = {"address": address, "action": action}
        if expectations and action == "modified":
            old, new = before[url], after[url]
            if isinstance(old, dict) and isinstance(new, dict):
                entry["fields"] = [
                    key for key in ("title", "contains") if changed(old.get(key), new.get(key))
                ]
        if not expectations:
            entry.update(before_page=pages[0].get(url), after_page=pages[1].get(url))
        items.append(entry)
    return {**counts, "items": items}


def compare_samples(before: dict, after: dict, manifest: dict) -> dict:
    """拆分响应、预期和其他输入，避免把放宽校验误判为采集改善。

    Args:
        before: 已核验的上次样本。
        after: 已核验的本次样本。
        manifest: 通过静态校验的采集器清单。
    """
    key = "rule_expectations" if manifest["runtime"] == "rules" else "article_expectations"
    responses, articles, pages, options = [], [], [], []
    for sample in (before, after):
        config = dict(sample.get("config") or {})
        samples = dict(config.pop("samples", {}))
        expected = config.pop(key, {})
        responses.append(samples.pop(manifest["id"], {}))
        articles.append(expected.get("articles", {}))
        pages.append(expected.get("pages", []))
        if (
            not isinstance(pages[-1], list)
            or not isinstance(articles[-1], dict)
            or not isinstance(responses[-1], dict)
        ):
            raise ValueError("样本结构无法对照")
        options.append(({k: v for k, v in sample.items() if k != "config"}, config, samples))
    positions = tuple({url: n for n, url in enumerate(order, 1)} for order in pages)
    removed_checks = 0
    for url, old in articles[0].items():
        new = articles[1].get(url, {})
        if isinstance(old, dict) and isinstance(new, dict):
            removed_checks += sum(k in old and k not in new for k in ("title", "contains"))
    return {
        "responses": compare_entries(*responses, positions),
        "expectations": compare_entries(*articles, positions, expectations=True),
        "removed_checks": removed_checks,
        "pages_changed": pages[0] != pages[1],
        "options_changed": any(changed(old, new) for old, new in zip(*options)),
    }
