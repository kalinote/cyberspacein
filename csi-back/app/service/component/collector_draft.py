"""用脱敏结构生成固定协议的文章采集器，模型没有执行或发布权限。"""

import io
import json
import re
import zipfile
from typing import Literal
from urllib.parse import urlencode, urljoin, urlsplit

import aiohttp
from lxml import etree, html
from pydantic import BaseModel, ConfigDict, Field

from .json_collector import (
    CollectionPolicy,
    FixedParam,
    Pagination,
    describe_feed,
    fixed_address,
    parse_feed,
    public_name,
    public_value,
    render_feed,
    same_site,
)


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    template: Literal["rules", "json_feed", "json_html"] = "rules"
    method: Literal["GET", "POST"] = "GET"
    fixed_params: list[FixedParam] = Field(default_factory=list, max_length=12)
    pagination: Pagination | None = None
    policy: CollectionPolicy | None = None
    site: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    name: str = Field(min_length=1, max_length=80)
    version: str = Field(pattern=r"^[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}$")
    section: str = Field(min_length=1, max_length=60)
    start: str = Field(min_length=1, max_length=512)
    listing: str = Field(min_length=1, max_length=65536)
    second_listing: str = Field(default="", max_length=65536)
    detail: str = Field(default="", max_length=65536)
    authorized: bool = Field(strict=True)


def candidates(fragment: str, listing: bool, start: str, aliases: dict[str, str]):
    """将单页片段转换为离线占位页面和可选规则。

    Args:
        fragment: 已移除个人资料及凭据的页面片段。
        listing: 列表页只接受同站文章链接。
        start: 当前页面解析相对链接使用的地址。
        aliases: 两页共用的本地地址映射，不发送至模型。

    Returns:
        脱敏页面、真实选择器、匿名结构统计及选择器匹配的节点或匿名地址。
    """
    try:
        doc = html.fragment_fromstring(fragment, create_parent="div", parser=html.HTMLParser(no_network=True))
    except (etree.LxmlError, ValueError) as exc:
        raise ValueError("无法解析 HTML，请提供完整的页面片段") from exc
    nodes = list(doc.iterdescendants())
    if len(nodes) > 1500:
        raise ValueError("页面节点过多，请只保留列表或正文片段")
    tags = set(
        "main article section div header h1 h2 h3 h4 span a p ul ol li strong em b br time figure figcaption".split()
    )
    choices = {}
    matches = {}
    for node in nodes:
        if node.tag not in tags:
            node.getparent().remove(node)
            continue
        tag = node.tag
        href = node.get("href")
        names = [
            v
            for v in node.get("class", "").split()
            if re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,31}", v)
            and not re.search("token|secret|password|cookie|session|auth", v, re.I)
        ][:4]
        node.attrib.clear()
        if names:
            node.set("class", " ".join(names))
        if tag == "a" and listing and href:
            target = urlsplit(urljoin(start, href))
            if (
                target.scheme == "https"
                and target.netloc == urlsplit(start).netloc
                and not href.startswith("#")
            ):
                original = target._replace(fragment="").geturl()
                node.set("href", aliases.setdefault(original, f"/__csi_sample_{len(aliases) + 1}__"))
        node.text = "样本文字" if (node.text or "").strip() else None
        node.tail = "样本文字" if (node.tail or "").strip() else None
    doc.text = None
    # 不向模型提供网页文本、地址、类名或管理员输入。
    for index, node in enumerate(doc.iterdescendants()):
        if listing:
            if node.tag != "a" or not node.get("href"):
                continue
        elif (
            node.tag not in ("main", "article", "section", "div", "h1", "h2", "h3", "h4", "p", "span")
            or not node.text_content().strip()
        ):
            continue
        classes = node.get("class", "").split()
        parent = node.getparent()
        selectors = [node.tag + "." + c for c in classes]
        if parent is not doc:
            selectors.extend(parent.tag + "." + c + " " + node.tag for c in parent.get("class", "").split())
        selectors.append(node.tag)
        for selector in selectors:
            if listing:
                selector += "[href]"
            if selector not in choices:
                matches[selector] = []
                choices[selector] = dict(
                    tag=node.tag,
                    parent=parent.tag,
                    scoped="." in selector,
                    paragraphs=len(node.findall(".//p")),
                    count=0,
                    hints=sorted(
                        set(
                            re.findall(
                                r"article|story|title|headline|content|body|news|next|page|menu|nav|footer|summary",
                                selector.lower(),
                            )
                        )
                    ),
                )
            matches[selector].append(node.get("href") if listing else index)
            choices[selector]["count"] += 1
    if not choices or len(choices) > 100:
        raise ValueError("请精简页面片段，并确保列表含同站链接、详情含标题及正文")
    return (
        html.tostring(doc, encoding="unicode"),
        list(choices),
        list(choices.values()),
        matches,
    )


async def choose_rules(model: dict, features: dict) -> dict:
    """只向已配置模型发送候选特征，限制输出大小和等待时间。

    Args:
        model: 服务端固定的模型配置。
        features: 两组匿名结构特征。
    """
    prompt = (
        "从列表和文章详情候选中选择文章链接、标题和正文容器。下标从0开始。"
        "links取自listing，title和body取自detail，避免导航和分页，正文优先选包含多个段落的容器。"
        '只返回JSON对象，格式为{"links":0,"title":0,"body":1}。'
    )
    if "fields" in features and "detail" in features:
        prompt = (
            "从 JSON 列表 fields 中选择文章详情链接字段 url，从 HTML 详情 detail 中选择标题 title 和正文容器 body。"
            "title 和 body 不能指向同一元素，正文优先选择含多个段落的容器，避免导航与摘要。"
            '两组编号分别从零开始，只返回 JSON 对象，例如{"url":0,"title":1,"body":0}。'
        )
    elif "fields" in features:
        prompt = (
            "从文章字段统计中选择文章链接、标题、完整正文。length是长度的二进制位数。"
            '仅返回三个不同的从零开始的编号，例如{"url":0,"title":1,"body":2}。'
        )
    elif features.get("pagination"):
        prompt += "本次还必须返回next，取自listing中唯一的下一页链接编号，不能与文章链接重叠。"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=24)) as client:
            async with client.post(
                model["base_url"].rstrip("/") + "/chat/completions",
                headers={"Authorization": "Bearer " + model["api_key"]},
                allow_redirects=False,
                json={
                    "model": model["model"],
                    "messages": [
                        {"role": "system", "content": prompt},
                        {"role": "user", "content": json.dumps(features)},
                    ],
                    "max_tokens": 256,
                },
            ) as response:
                if response.status != 200:
                    raise ValueError
                raw = bytearray()
                async for chunk in response.content.iter_chunked(8192):
                    raw.extend(chunk)
                    if len(raw) > 65536:
                        raise ValueError
                return json.loads(json.loads(raw)["choices"][0]["message"]["content"])
    except (
        aiohttp.ClientError,
        TimeoutError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        RecursionError,
    ) as exc:
        raise ValueError("模型请求失败或返回格式无效，请检查模型配置后重试") from exc


async def generate_draft(data: DraftRequest, model: dict):
    """限定采集模板的可写字段，打包源码并单独返回可编辑的脱敏样本。

    Args:
        data: 管理员确认的站点参数和片段。
        model: 服务器上的模型配置。
    """
    if not data.authorized:
        raise ValueError("请确认采集授权和样本脱敏")
    if not re.fullmatch(
        r"https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}(?:/[a-zA-Z0-9._~/-]*)?", data.start
    ):
        raise ValueError("请使用不带凭据、查询参数或片段的 HTTPS 栏目地址")
    if urlsplit(data.start).path.startswith("/__csi_sample_"):
        raise ValueError("栏目地址与占位样本地址冲突")
    hybrid = data.template == "json_html"
    code = data.template in ("json_feed", "json_html")
    if data.method == "POST" and (not code or (data.second_listing and not data.pagination)):
        raise ValueError("POST 仅支持 JSON 接口，采集多页时须显式指定分页参数")
    if data.fixed_params and not code:
        raise ValueError("固定查询参数仅适用于 JSON 列表接口")
    if (data.pagination or data.policy) and (not code or not data.second_listing):
        raise ValueError("分页策略仅适用于提供两页样本的 JSON 接口")
    if code:
        if hybrid and not data.detail:
            raise ValueError("请提供含标题和正文的 HTML 详情片段")
        if not hybrid and data.detail:
            raise ValueError("JSON 模板只需接口响应，不接收单独的详情页")
        fixed, body = {}, {}
        paging = data.pagination
        reserved = set()
        if paging:
            reserved = {paging.param.lower(), paging.size_param.lower(), paging.page_param.lower()}
        for item in data.fixed_params:
            if not public_name(item.name):
                raise ValueError("固定参数名须为普通字段，禁止凭据、签名和跳转参数")
            if item.name.lower() in reserved:
                raise ValueError("固定参数名不能重复或与分页、条数参数同名")
            if not public_value(item.value):
                raise ValueError("固定参数请填写 1 至 128 个字符的未编码公开文本，禁止凭据和网址")
            if item.location == "body" and data.method != "POST":
                raise ValueError("只有 POST 支持固定请求体参数")
            target = body if item.location == "body" else fixed
            target[item.name] = item.value
            reserved.add(item.name.lower())
        if len(urlencode(fixed)) > 1024:
            raise ValueError("固定参数编码后不能超过 1024 个字符")
        documents = [parse_feed(data.listing)]
        if data.second_listing:
            documents.append(parse_feed(data.second_listing))
        if data.method == "POST" and any(not isinstance(doc[0], dict) for doc in documents):
            raise ValueError("POST 列表响应须为 JSON 对象")
        if data.pagination:
            if data.method == "POST" and not all(
                public_name(k) for k in (paging.param, paging.size_param) if k
            ):
                raise ValueError("POST 分页参数须为公开字段名")
            data.pagination.check_samples(documents)
        keys, features, following = describe_feed(
            *documents[0], bool(data.second_listing) and not data.pagination, hybrid=hybrid
        )
        if fixed and following:
            next_value = documents[0][0]
            for key in following:
                next_value = next_value[key]
            fixed_address(same_site(data.start, next_value), fixed)
        if data.policy:
            data.policy.check_samples(documents, data.pagination, following)
        choices = {"fields": features}
        detail = ""
        selectors = {}
        if hybrid:
            detail, fields, choices["detail"], nodes = candidates(data.detail, False, data.start, {})
        result = await choose_rules(model, choices)
        if hybrid:
            if (
                not isinstance(result, dict)
                or set(result) != {"url", "title", "body"}
                or any(
                    type(result[key]) is not int or not 0 <= result[key] < len(fields)
                    for key in ("title", "body")
                )
            ):
                raise ValueError("模型须返回有效的链接字段和详情选择器编号")
            selectors = {key: fields[result[key]] for key in ("title", "body")}
            if nodes[selectors["title"]][0] == nodes[selectors["body"]][0]:
                raise ValueError("标题与正文不能指向同一元素")
            result = {"url": result["url"]}
        source, pages, expectations = render_feed(
            data,
            documents,
            keys,
            following,
            result,
            detail=detail,
            selectors=selectors,
            fixed=fixed,
            body=body,
        )
        implementation = "collector.py"
    else:
        if not data.detail:
            raise ValueError("请提供文章详情页片段")
        aliases = {}
        listing, links, link_features, matches = candidates(data.listing, True, data.start, aliases)
        detail, fields, field_features, nodes = candidates(data.detail, False, data.start, aliases)
        options = {"links": links, "title": fields, "body": fields}
        if data.second_listing:
            if len(aliases) < 2:
                raise ValueError("首页须包含文章和独立的下一页链接")
            options["next"] = links
        result = await choose_rules(
            model,
            {"listing": link_features, "detail": field_features, "pagination": bool(data.second_listing)},
        )
        if (
            not isinstance(result, dict)
            or set(result) != set(options)
            or any(
                type(result[k]) is not int or not 0 <= result[k] < len(values)
                for k, values in options.items()
            )
        ):
            raise ValueError("模型返回的选择器编号无效，请调整列表和详情片段")
        rules = {k: v[result[k]] for k, v in options.items()}
        if nodes[rules["title"]][0] == nodes[rules["body"]][0]:
            raise ValueError("标题与正文不能指向同一元素")
        rules.update(start=data.start, section=data.section)
        rules.setdefault("next", "")
        pages = {data.start: listing}
        excluded = set()
        if data.second_listing:
            following = matches[rules["next"]]
            if len(following) != 1 or following[0] in matches[rules["links"]]:
                raise ValueError("下一页必须唯一且不能被文章选择器命中")
            second = next(url for url, alias in aliases.items() if alias == following[0])
            if second == data.start:
                raise ValueError("下一页不能指向首页")
            excluded.add(following[0])
            second_html, _, _, second_matches = candidates(data.second_listing, True, second, aliases)
            excluded.update(second_matches.get(rules["next"], []))
            pages[urljoin(data.start, following[0])] = second_html
        # 预期来自片段中的全部同站非分页地址，不能只使用模型命中的链接。
        if data.second_listing:
            addresses = [urljoin(data.start, a) for a in aliases.values() if a not in excluded]
            if not addresses or len(addresses) > 100 or len(detail.encode()) * len(addresses) > 800000:
                raise ValueError("请保留 1 至 100 篇文章链接，并精简详情片段")
            expectations = {
                "pages": list(pages),
                "articles": {url: {"contains": "样本文字"} for url in addresses},
            }
            pages.update(dict.fromkeys(addresses, detail))
        else:
            # 兼容首批单页模板的合并占位方式。
            listing = re.sub(r'href="/__csi_sample_[0-9]+__"', 'href="/__csi_sample_article__"', listing)
            pages = {data.start: listing, urljoin(data.start, "/__csi_sample_article__"): detail}
        implementation = "rules.json"
        source = json.dumps(rules, ensure_ascii=False, indent=2)
    manifest = dict(
        id=data.site,
        name=data.name,
        version=data.version,
        type="collector",
        runtime="python" if code else "rules",
        spec_version="1.3" if code else "1.0",
        domains=[urlsplit(data.start).hostname],
        capabilities=["default"],
        output={"type": "article", "schema_version": "1.0"},
    )
    package = io.BytesIO()
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(zipfile.ZipInfo("manifest.json"), json.dumps(manifest, ensure_ascii=False, indent=2))
        archive.writestr(zipfile.ZipInfo(implementation), source)
    sample = {
        "inputs": {"platforms": {"type": "value", "value": [data.site]}},
        "config": {"page": 2 if data.second_listing else 1, "samples": {data.site: pages}},
    }
    if code or data.second_listing:
        sample["config"]["article_expectations" if code else "rule_expectations"] = expectations
        if len(json.dumps(sample, ensure_ascii=False).encode()) > 1024 * 1024:
            raise ValueError("占位样本超过 1 MiB，请缩小页面片段")
    return package.getvalue(), sample
