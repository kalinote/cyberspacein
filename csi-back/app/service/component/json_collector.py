"""JSON 文章列表模板。模型只能选择字段编号，不能提供代码、域名或请求参数。"""

import hashlib
import json
import re
from typing import Literal
from urllib.parse import unquote_plus, urldefrag, urlencode, urljoin, urlsplit

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr


class FixedParam(BaseModel):
    """公开的列表查询参数，接受未编码的文本值。"""

    model_config = ConfigDict(extra="forbid")
    name: str
    value: str
    location: Literal["query", "body"] = "query"


def public_name(name: str) -> bool:
    """校验将写入源码的公开参数名，排除凭据及跳转字段。"""
    normalized = name.lower().replace("_", "").replace("-", "")
    return (
        valid_field(name)
        and valid_field(normalized)
        and not re.search(
            r"accesskey|privatekey|appkey|authkey|passwd|signature|signkey|credential|jwt|csrf|xsrf|bearer|redirect|callback|^(x?auth(?!or)|oauth)|(?:url|uri)$|^(key|pwd|sig|sign|apisign|sid)$",
            normalized,
        )
    )


def public_value(value: str) -> bool:
    """固定参数及初始游标仅接受未经编码的公开短文本。"""
    return (
        bool(value.strip())
        and len(value) <= 128
        and value.isprintable()
        and not re.search(
            r"://|^\s*//|^\s*(?:basic|bearer)\s|(?:^|[?&;\s])(?:token|cookie|authorization|api[_-]?key|password|signature)\s*[:=]|^eyJ[\w-]+\.[\w-]+\.|%[0-9a-f]{2}",
            value,
            re.I,
        )
    )


def fixed_address(url: str, fixed: dict[str, str]) -> str:
    """在列表地址前置固定参数，保留其余查询项的原始编码和顺序。

    Args:
        url: 已核验的同站地址。
        fixed: 管理员提供的公开参数。
    Raises:
        ValueError: 下一页改写固定条件或地址过长。
    """
    if not fixed:
        return url
    path, _, query = url.partition("?")
    values = {name.lower(): value for name, value in fixed.items()}
    parts = [urlencode(fixed)]
    for part in query.split("&") if query else ():
        key, _, value = part.partition("=")
        name = unquote_plus(key).lower()
        if name not in values:
            parts.append(part)
        elif unquote_plus(value) != values[name]:
            raise ValueError("翻页地址与固定查询参数冲突")
    result = path + "?" + "&".join(parts)
    if len(result) > 2048:
        raise ValueError("固定参数合并后列表地址超过 2048 个字符")
    return result


class CollectionPolicy(BaseModel):
    """多页 JSON 采集的逻辑请求预算与附加终止条件。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    max_pages: int = Field(default=100, strict=True, ge=2, le=100)
    request_budget: int = Field(default=2000, strict=True, ge=2, le=2000)
    stop: Literal["default", "short", "has_more", "is_end"] = "default"
    flag_path: str = Field(default="", max_length=195)
    short_size: int | None = Field(default=None, strict=True, ge=1, le=100)

    def check_samples(self, documents, paging, following):
        """核对两页样本能否按指定策略翻页。

        Args:
            documents: 已解析的首页和第二页。
            paging: 可选的显式 GET 分页参数。
            following: 默认下一页地址路径。
        """
        if self.stop != "short" and self.short_size is not None:
            raise ValueError("仅短页停止模式可填写短页条数")
        if self.stop not in ("has_more", "is_end"):
            if self.flag_path:
                raise ValueError("仅布尔标志模式可填写结束字段")
            if self.stop == "short":
                if self.short_size is None or (paging and paging.size and paging.size != self.short_size):
                    raise ValueError("请填写短页条数，并与接口每页条数保持一致")
                if len(documents[0][2]) < self.short_size:
                    raise ValueError("首页已是短页，无法验证第二页，请提供完整首页")
            return
        keys = tuple(self.flag_path.split("."))
        if len(keys) > 4 or not all(map(valid_field, keys)):
            raise ValueError("请填写一至四层布尔标志路径")
        other = tuple(paging.cursor_path.split(".")) if paging and paging.cursor_path else following
        for index, (value, path, _) in enumerate(documents):
            for reserved in [path, other] if other else [path]:
                if keys[: len(reserved)] == reserved or reserved[: len(keys)] == keys:
                    raise ValueError("结束字段不能与数组或翻页字段重叠")
            for key in keys:
                value = value.get(key) if isinstance(value, dict) else None
            if type(value) is not bool:
                raise ValueError("两页样本的结束字段都必须是布尔值")
            if not index and value == (self.stop == "is_end"):
                raise ValueError("首页结束标志与第二页样本冲突")


class Pagination(BaseModel):
    """显式列表分页配置。偏移量按请求的每页条数递增。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Literal["page", "offset", "cursor"]
    param: str
    start: int | None = Field(default=None, strict=True, ge=0, le=1000000)
    size_param: str = ""
    size: int | None = Field(default=None, strict=True, ge=1, le=100)
    initial_cursor: StrictStr | StrictInt | None = None
    page_param: str = ""
    cursor_path: str = Field(default="", max_length=195)

    def check_samples(self, documents):
        """在请求模型前核对参数组合和响应中的游标。

        Args:
            documents: 已解析的两页列表响应。
        Raises:
            ValueError: 参数不匹配或无法从首页提取有效游标。
        """
        if not valid_field(self.param) or (self.size_param and not valid_field(self.size_param)):
            raise ValueError("分页参数需为普通字段名，不能包含凭据")
        if bool(self.size_param) != (self.size is not None) or self.size_param.lower() == self.param.lower():
            raise ValueError("每页条数和参数名需成对填写，参数名不能重复")
        if self.mode != "cursor":
            if (
                self.initial_cursor is not None
                or self.page_param
                or self.start is None
                or self.cursor_path
                or (self.mode == "offset" and not self.size)
            ):
                raise ValueError("请填写分页起始值，偏移量还需指定每页条数，不能设置游标路径")
            return
        keys = self.cursor_path.split(".")
        if len(keys) > 4 or not all(map(valid_field, keys)):
            raise ValueError("游标模式仅允许一至四层普通字段路径")
        if bool(self.page_param) != (self.start is not None) or (
            self.page_param
            and (
                not public_name(self.page_param)
                or self.page_param.lower() in {self.param.lower(), self.size_param.lower()}
            )
        ):
            raise ValueError("联动页码须同时指定独立参数名和起始页码")
        initial = self.initial_cursor
        if initial is not None and (
            not public_name(self.param) or (initial != "" and not public_value(str(initial)))
        ):
            raise ValueError("首请求游标仅支持公开短文本、整数或空串")
        for index, (value, path, _) in enumerate(documents):
            if not path or tuple(keys[: len(path)]) == path or path[: len(keys)] == tuple(keys):
                raise ValueError("游标应位于文章数组之外")
            for key in keys:
                if value is None:
                    break
                if not isinstance(value, dict):
                    raise ValueError("游标路径的上级必须是对象")
                value = value.get(key)
            if value in (None, ""):
                if not index:
                    raise ValueError("首页缺少下一页游标")
            elif not index and initial is not None and str(initial) == str(value):
                raise ValueError("首页返回游标与首请求游标重复")
            elif type(value) not in (str, int) or not str(value).strip() or len(str(value)) > 512:
                raise ValueError("游标须为不超过 512 个字符的非空字符串或整数")


def parse_feed(raw: str):
    """从根数组或最多两层对象中定位唯一的文章数组。

    Args:
        raw: 管理员提供的脱敏接口响应。
    Returns:
        原始文档、数组路径和记录列表。
    """
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ValueError("请输入有效的 JSON 响应") from exc
    pending = [((), doc)]
    arrays = []
    while pending:
        path, value = pending.pop()
        if isinstance(value, list) and value and all(isinstance(row, dict) for row in value):
            arrays.append((path, value))
        elif isinstance(value, dict) and len(path) < 2:
            pending.extend(((*path, key), v) for key, v in value.items() if valid_field(key))
    if len(arrays) != 1 or len(arrays[0][1]) > 100:
        raise ValueError("每页请保留一个含 1 至 100 篇文章的对象数组，最多嵌套两层")
    return doc, *arrays[0]


def valid_field(key: str) -> bool:
    """仅允许普通字段名，排除可能包含凭据的键。"""
    return bool(re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_-]{0,47}", key)) and not re.search(
        r"secret|password|token|cookie|session|api_?key|authorization", key, re.I
    )


def same_site(base: str, value: str) -> str:
    """检查样本链接并去除片段，仅用于本地映射。"""
    if (
        not isinstance(value, str)
        or not value.strip()
        or not value.strip().startswith(("https://", "/", "./", "../", "?"))
    ):
        raise ValueError("文章或分页地址为空")
    if any(ch.isspace() or ch == chr(92) for ch in value.strip()):
        raise ValueError("链接包含非法字符")
    url = urldefrag(urljoin(base, value.strip())).url
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != urlsplit(base).netloc:
        raise ValueError("文章和下一页链接必须与接口同站")
    return url


def describe_feed(doc, path, rows, paged, *, hybrid=False):
    """收集匿名统计和本地字段映射，禁止将字段名与原始值发给模型。

    Args:
        doc: 首次响应。
        path: 文章列表在响应中的路径。
        rows: 首屏记录。
        paged: 是否需要下一页地址。
        hybrid: 从 HTML 详情提取标题和正文时只要求链接。
    """
    keys = [
        k
        for k in rows[0]
        if valid_field(k) and all(isinstance(row.get(k), str) and row[k].strip() for row in rows)
    ]
    if hybrid:
        if not 1 <= len(keys) <= 60:
            raise ValueError("列表需要 1 至 60 个公共非空文本字段，至少包含详情链接")
    elif not 3 <= len(keys) <= 60:
        raise ValueError("文章需要 3 至 60 个公共非空文本字段，包含链接、标题和正文")
    fields = []
    for key in keys:
        values = [row[key].strip() for row in rows]
        fields.append(
            {
                "hints": sorted(
                    set(
                        re.findall(
                            "url|link|href|title|headline|body|content|text|summary|description", key.lower()
                        )
                    )
                ),
                "length": max(len(v) for v in values).bit_length(),
                "link": all(v.startswith(("https://", "/", "./", "../")) for v in values),
            }
        )
    following = []
    if paged:
        parent = doc
        for depth, name in enumerate(path):
            following.extend(
                (*path[:depth], k)
                for k, v in parent.items()
                if valid_field(k) and "next" in k.lower() and isinstance(v, str) and v.strip()
            )
            parent = parent[name]
        if len(following) != 1:
            raise ValueError("分页接口需在数组外层提供唯一含 next 的下一页地址字段")
    return keys, fields, following[0] if following else ()


def render_feed(data, documents, keys, following, result, *, detail, selectors, fixed=None, body=None):
    """将校验过的字段映射写入固定模板，并生成保留去重关系的离线样本。

    Args:
        data: 已确认的站点参数。
        documents: 一页或两页本地文档。
        keys: 可选文章字段。
        following: 下一页字段路径，显式分页时为空。
        result: 模型返回的字段编号。
        detail: 脱敏详情片段，纯 JSON 模板留空。
        selectors: 经候选编号校验的标题和正文选择器。
        fixed: 验证通过的固定列表参数。
        body: POST 列表固定请求体字段。
    """
    required = ("url",) if detail else ("url", "title", "body")
    if (
        not isinstance(result, dict)
        or set(result) != set(required)
        or any(type(i) is not int or not 0 <= i < len(keys) for i in result.values())
        or len(set(result.values())) != len(required)
    ):
        raise ValueError("模型返回的字段编号无效或重复")
    fields = {key: keys[result[key]] for key in required}
    aliases, samples = {}, {}
    path = documents[0][1]
    base = sample_url = fixed_address(data.start, fixed)
    paging = data.pagination
    post = data.method == "POST"
    targets = []
    placeholder = "样本 +/=&"
    if paging and paging.initial_cursor == placeholder:
        placeholder += "2"
    for index, (doc, current, rows) in enumerate(documents):
        if current != path:
            raise ValueError("两页文章列表路径不一致")
        params = dict(body or {})
        if paging:
            if paging.mode != "cursor":
                step = paging.size if paging.mode == "offset" else 1
                params[paging.param] = paging.start + index * step
            elif index or paging.initial_cursor is not None:
                params[paging.param] = placeholder if index else paging.initial_cursor
            if paging.page_param:
                params[paging.page_param] = paging.start + index
            if paging.size_param:
                params[paging.size_param] = paging.size
            if not post:
                base = sample_url = fixed_address(
                    data.start + ("?" + urlencode(params) if params else ""), fixed
                )
        articles = []
        for row in rows:
            if not all(isinstance(row.get(k), str) and row[k].strip() for k in fields.values()):
                raise ValueError("部分文章缺少所选字段，请核对两页样本")
            link = same_site(base, row[fields["url"]])
            if link in (base, data.start):
                raise ValueError("文章地址不能指向当前接口")
            number = aliases.setdefault(link, len(aliases) + 1)
            article = {fields["url"]: f"/__csi_sample_article_{number}__"}
            if not detail:
                article.update({fields["title"]: f"样本文章 {number}", fields["body"]: f"样本正文 {number}"})
            articles.append(article)
        sample = articles
        for key in reversed(path):
            sample = {key: sample}
        if paging and paging.mode == "cursor":
            target = sample
            keys_path = paging.cursor_path.split(".")
            for key in keys_path[:-1]:
                target = target.setdefault(key, {})
            target[keys_path[-1]] = None if index else placeholder
        if following:
            source, target = doc, sample
            for key in following[:-1]:
                source, target = source[key], target[key]
            next_url = urljoin(data.start, "/__csi_sample_page_2__")
            target[following[-1]] = None if index else next_url
            if not index:
                base = fixed_address(same_site(base, source[following[-1]]), fixed)
                if base in (data.start, sample_url) or base in aliases:
                    raise ValueError("下一页不能指向首页或文章")
        if data.policy and data.policy.flag_path:
            target = sample
            flag = data.policy.flag_path.split(".")
            for key in flag[:-1]:
                target = target.setdefault(key, {})
            target[flag[-1]] = bool(index) == (data.policy.stop == "is_end")
        if post:
            # 同址 POST 按真实请求体摘要区分页序，标识仅供对照，不会发给站点。
            digest = hashlib.sha256(
                json.dumps(params, ensure_ascii=False, sort_keys=True).encode()
            ).hexdigest()
            targets.append(sample_url + ("&" if fixed else "?") + "__csi_post_sha256=" + digest)
            samples.setdefault(sample_url, []).append({"request": params, "response": sample})
        else:
            targets.append(sample_url)
            samples[sample_url] = json.dumps(sample, ensure_ascii=False)
        if following:
            sample_url = fixed_address(next_url, fixed)
    config = dict(
        start=data.start, section=data.section, name=data.name, path=path, fields=fields, following=following
    )
    if post:
        config["post_body"] = body or {}
    if fixed:
        config["fixed_params"] = fixed
    if paging:
        config["pagination"] = paging.model_dump()
    if data.policy:
        config["policy"] = data.policy.model_dump()
        required_requests = len(targets) + (len(aliases) if detail else 0)
        if required_requests > data.policy.request_budget:
            raise ValueError(f"两页样本至少需要 {required_requests} 次请求，超过所设预算")
    expected = {
        "pages": targets,
        "articles": {
            urljoin(data.start, f"/__csi_sample_article_{number}__"): {
                "title": f"样本文章 {number}",
                "contains": f"样本正文 {number}",
            }
            for number in aliases.values()
        },
    }
    if detail:
        if len(detail.encode()) * len(aliases) > 900000:
            raise ValueError("详情占位样本过大，请精简列表或详情片段")
        config["selectors"] = selectors
        for url in expected["articles"]:
            samples[url] = detail
            expected["articles"][url] = {"contains": "样本文字"}
    source = TEMPLATE.replace("__EXTRACT__", HTML_EXTRACT if detail else JSON_EXTRACT)
    return source.replace("__CONFIG__", repr(config)), samples, expected


TEMPLATE = '''"""CSI 同站 JSON 文章采集器。"""

import hashlib
import json
from datetime import datetime
from urllib.parse import unquote_plus, urldefrag, urlencode, urljoin, urlsplit

CONFIG = __CONFIG__


def address(base, value):
    """解析文章和分页地址，只允许原接口所在的 HTTPS 主机。"""
    if not isinstance(value, str) or not value.strip() or not value.strip().startswith(("https://", "/", "./", "../", "?")):
        raise ValueError("无效的文章或分页链接")
    if any(ch.isspace() or ch == chr(92) for ch in value.strip()):
        raise ValueError("链接包含非法字符")
    url = urldefrag(urljoin(base, value.strip())).url
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != urlsplit(CONFIG["start"]).netloc:
        raise ValueError("禁止跨站链接")
    return url


def collect(ctx):
    """读取 JSON 数组，按规范化文章地址去重。

    Args:
        ctx: SDK 提供的站点上下文。
    Yields:
        含完整标题和正文的文章记录。
    """
    if ctx.mode != "default" or not set(ctx.sections) <= {"__default__", CONFIG["section"]}:
        raise ValueError("不支持该采集模式或栏目")
    if ctx.start_time or ctx.end_time:
        raise ValueError("该接口模板不支持时间过滤")
    url = CONFIG["start"]
    pages, seen = set(), set()
    fields = CONFIG["fields"]
    paging = CONFIG.get("pagination")
    cursor = paging.get("initial_cursor") if paging else None
    previous = None
    cursors = set()
    post = "post_body" in CONFIG
    fixed = CONFIG.get("fixed_params", {})
    fixed_query = urlencode(fixed)
    values = {name.lower(): value for name, value in fixed.items()}
    policy = CONFIG.get("policy", {})
    budget = policy.get("request_budget", 2000)
    ctx.request_stats["limit"] = budget
    for index in range(min(ctx.page_limit, policy.get("max_pages", 100))):
        params = CONFIG.get("post_body", {}).copy()
        if paging:
            if paging["mode"] != "cursor":
                step = paging["size"] if paging["mode"] == "offset" else 1
                params[paging["param"]] = paging["start"] + index * step
            elif cursor is not None:
                if str(cursor) in cursors:
                    break
                cursors.add(str(cursor))
                params[paging["param"]] = cursor
            if paging.get("page_param"):
                params[paging["page_param"]] = paging["start"] + index
            if paging["size_param"]:
                params[paging["size_param"]] = paging["size"]
            url = CONFIG["start"] + ("?" + urlencode(params) if params and not post else "")
        if fixed:
            path, _, query = url.partition("?")
            parts = [fixed_query]
            for part in query.split("&") if query else ():
                key, _, value = part.partition("=")
                name = unquote_plus(key).lower()
                if name not in values:
                    parts.append(part)
                elif unquote_plus(value) != values[name]:
                    raise ValueError("翻页地址与固定查询参数冲突")
            url = path + "?" + "&".join(parts)
            if len(url) > 2048:
                raise ValueError("翻页地址合并后超过长度限制")
        target = url
        if post:
            digest = hashlib.sha256(json.dumps(params, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            target += ("&" if fixed else "?") + "__csi_post_sha256=" + digest
        if (paging or fixed or post) and url in seen:
            raise ValueError("翻页地址与文章地址重叠")
        if target in pages:
            break
        used = ctx.request_stats["total"]
        if used >= budget:
            raise ValueError(f"请求预算 {budget} 次已用尽，无法读取第 {index + 1} 页")
        pages.add(target)
        if post:
            base = url
            doc = ctx.post_json(url, params)
            if ctx.article_check:
                ctx.article_check.visited.append(target)
        else:
            base, text = ctx.get(url)
            address(url, base)
            doc = json.loads(text)
        rows = doc
        for key in CONFIG["path"]:
            if not isinstance(rows, dict) or key not in rows:
                raise ValueError("文章数组路径无效")
            rows = rows[key]
        if not isinstance(rows, list) or (ctx.offline and not rows):
            raise ValueError("文章数组无效或离线样本为空")
        stop = policy.get("stop")
        ended = stop == "short" and len(rows) < policy["short_size"]
        if stop in ("has_more", "is_end"):
            flag = doc
            for key in policy["flag_path"].split("."):
                flag = flag.get(key) if isinstance(flag, dict) else None
            if type(flag) is not bool:
                raise ValueError("分页结束字段缺失或不是布尔值")
            ended = flag == (stop == "is_end")
        if paging and not rows:
            break
        links = []
        for row in rows:
            ctx.raise_if_cancelled()
            if not isinstance(row, dict) or not all(
                isinstance(row.get(k), str) and row[k].strip() for k in fields.values()
            ):
                raise ValueError("文章缺少必要字段")
            link = address(base, row[fields["url"]])
            links.append(link)
            if link == base or link in pages or ((paging or fixed or post) and link == CONFIG["start"]):
                raise ValueError("文章地址不能指向接口")
        if "selectors" in CONFIG:
            needed = len(set(links) - seen)
            remaining = budget - ctx.request_stats["total"]
            if needed > remaining:
                raise ValueError(f"第 {index + 1} 页需 {needed} 次详情请求，预算仅余 {remaining} 次")
        for row, link in zip(rows, links):
            ctx.raise_if_cancelled()
            if link in seen:
                if ctx.article_check:
                    ctx.article_check.duplicates[link] += 1
                continue
            seen.add(link)
__EXTRACT__
            source = hashlib.sha256(link.encode()).hexdigest()
            yield {
                "entity_type": "article", "data_version": 1, "platform": CONFIG["name"],
                "spider_name": ctx.site, "section": CONFIG["section"], "url": link,
                "source_id": source, "uuid": hashlib.sha256((source + raw).encode()).hexdigest(),
                "title": title, "raw_content": raw, **extra,
                "crawled_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
        if ended:
            break
        if paging:
            if paging["mode"] == "cursor":
                cursor = doc
                for key in paging["cursor_path"].split("."):
                    if cursor is None:
                        break
                    if not isinstance(cursor, dict):
                        raise ValueError("游标路径的上级必须是对象")
                    cursor = cursor.get(key)
                if cursor in (None, ""):
                    break
                if type(cursor) not in (str, int) or not str(cursor).strip() or len(str(cursor)) > 512:
                    raise ValueError("下一页游标无效")
            else:
                if links == previous:
                    break
                previous = links
            continue
        if not CONFIG["following"]:
            break
        next_page = doc
        for key in CONFIG["following"]:
            if not isinstance(next_page, dict):
                raise ValueError("翻页地址路径无效")
            next_page = next_page.get(key)
            if next_page is None:
                break
        if next_page in (None, ""):
            break
        url = address(base, next_page)
        if url in seen:
            raise ValueError("翻页地址与文章地址重叠")
'''


JSON_EXTRACT = """            raw = row[fields["body"]]
            title = row[fields["title"]].strip()
            extra = {}"""

HTML_EXTRACT = """            try:
                final, doc_detail = ctx.html(link, encoding="auto-cn", detail=True)
            except ValueError:
                if not ctx.article_check:
                    raise
                ctx.article_check.seen.add(link)
                ctx.article_check.issues.append(("详情样本缺失或无效",link))
                continue
            address(link, final)
            title_node = doc_detail.select_one(CONFIG["selectors"]["title"])
            body = doc_detail.select_one(CONFIG["selectors"]["body"])
            title = title_node.get_text(strip=True) if title_node else ""
            text_body = body.get_text("", strip=True) if body else ""
            if not title or not text_body or title_node is body:
                if not ctx.article_check:
                    raise ValueError("未匹配独立的详情标题与正文")
                ctx.article_check.seen.add(link)
                ctx.article_check.issues.append(("详情未匹配独立标题与正文", link))
                continue
            raw = str(body)
            extra = {"clean_content": text_body}"""
