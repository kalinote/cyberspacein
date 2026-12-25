"""从业务字段提取确定性的文件位置。该模块不访问网络或数据库。"""

import base64
from dataclasses import dataclass, field
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import PurePosixPath
import re
from urllib.parse import unquote, urlsplit

from .policy import MAX_SLOTS, MAX_SOURCE, RULE, Policy, digest

SHA = re.compile(r"^[0-9a-f]{64}$")
ROLES = {
    "inline",
    "content",
    "poster",
    "attachment",
    "avatar",
    "cover",
    "logo",
    "snapshot",
    "screenshot",
    "thumbnail",
}
ATTRS = ("data-src", "data-original", "data-lazy-src", "data-lazyload", "data-actualsrc", "data-url", "src")
CSS_URL = re.compile(r"""url\(\s*(['"]?)([^)'"]{1,8192})\1\s*\)""", re.I)
MARKDOWN = re.compile(
    r"""(!?)\[[^\]\n]*]\(\s*(?:<([^>\n]+)>|((?:[^()\s]|\([^()\n]{0,1000}\))+))(?:\s+[^)\n]*)?\)"""
)
FILE_SUFFIXES = frozenset(
    ".pdf .doc .docx .xls .xlsx .zip .rar .7z .tar .gz .png .jpg .jpeg .webp .mp3 .mp4 .ogg .wav".split()
)


def clean_name(value) -> str:
    """仅保留普通文件名，去除路径、签名参数、控制字符与双向覆盖标记。"""
    name = re.split(r"[?#]", str(value or ""), 1)[0].replace("\\", "/").split("/")[-1]
    return re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", name).strip()[:240]


def title_for(row: dict) -> str:
    """提取适合展示的来源标题，不持久化原始正文。"""
    return str(
        row.get("title")
        or row.get("conversation_name")
        or row.get("name")
        or row.get("sender_name")
        or row.get("platform")
        or ""
    )[:180]


@dataclass
class Layer:
    """一份来源的单层投影和有序位置，空层也参与版本核验。"""

    kind: str
    owner: str
    name: str
    version: str
    entries: list = field(default_factory=list)
    folded: int = 0
    supplied: bool = True
    explicit_empty: bool = False

    @property
    def key(self):
        """生成不跨记录、不跨来源层的同步主键。"""
        return digest([self.kind, self.owner, self.name])

    @property
    def set_id(self):
        """冻结本组位置身份，核验、可用性和重试状态不参与摘要。"""
        manifest = [(i["field"], i["slot"], i["source"]["fingerprint"]) for i in self.entries]
        return digest([self.key, self.version, RULE, manifest])

    def append(self, policy: Policy, field_name: str, slot: str, role: str, item, *, base="", bare=False):
        """将一次出现转换为无凭据的引用候选。

        Args:
            policy: 本次计划冻结的存储身份。
            field_name: 来源字段名。
            slot: 字段内稳定的显示位置。
            role: 来源用途。
            item: 字符串地址、结构化媒体项或仅平台描述。
            base: 解析相对链接时的来源页面。
            bare: 允许裸键的结构化字段。
        """
        if len(self.entries) >= MAX_SLOTS:
            raise ValueError("单层媒体位置数量超过上限")
        data = item if isinstance(item, dict) else {}
        media_id = str(data.get("media_id") or "")[:256]
        raw = (
            item if isinstance(item, str) else data.get("stored_url") or data.get("source_url") or data.get("url")
        )
        key = data.get("storage_key")
        state, path, version = policy.resolve(raw, base=base, bare=bare)
        reason = ""
        if key:
            key_result = policy.resolve(key, bare=True)
            if (
                key_result[0] != "managed"
                or data.get("stored_url")
                and (state != "managed" or path != key_result[1])
            ):
                state, path, version, reason = "unresolved", "", "", "locator_conflict"
            else:
                state, path = key_result[:2]
        if state == "managed":
            state = "archived"
        elif data.get("status") in ("failed", "skipped", "restricted", "expired", "pending"):
            state = data["status"]
            reason = state
        elif not raw and not key and (media_id or data.get("file_name")):
            state = "metadata_only"
        elif isinstance(raw, str) and raw.lower().startswith("data:"):
            reason = "inline_data"
            if len(raw) <= 512 * 1024 and ";base64," in raw[:150]:
                try:
                    content = base64.b64decode(raw.partition(",")[2], validate=True)
                    data = {**data, "sha256": sha256(content).hexdigest(), "size": len(content)}
                except (ValueError, TypeError):
                    reason = "invalid_inline_data"
        elif state == "unresolved":
            reason = reason or ("unsupported_location" if raw else "missing_location")
        name = clean_name(data.get("file_name") or data.get("filename") or data.get("name"))
        original = data.get("source_url")
        if isinstance(original, str) and original and not name:
            try:
                name = clean_name(unquote(urlsplit(original).path))
            except ValueError:
                pass
        candidate = str(data.get("sha256") or "").lower()
        source = {
            "name": name,
            "media_id": media_id,
            "type": str(data.get("type") or "")[:48],
            "size": data["size"] if type(data.get("size")) is int and 0 <= data["size"] < 2**63 else None,
            "mime": str(data.get("content_type") or data.get("mime_type") or "").partition(";")[0].lower()[:120],
            "sha256": candidate if SHA.fullmatch(candidate) else "",
            "fingerprint": digest([path or raw, version, media_id, key]),
        }
        if not source["type"]:
            if role in {"avatar", "cover", "logo", "poster", "screenshot", "thumbnail"} or slot.startswith(
                ("img[", "image[")
            ):
                source["type"] = "image"
            elif slot.startswith(("video[", "audio[")):
                source["type"] = slot.split("[", 1)[0]
        if original:
            source["original_fingerprint"] = digest(original)
        self.entries.append(
            {
                "field": field_name,
                "slot": slot,
                "position": len(self.entries),
                "source": source,
                "role": role if role in ROLES else "attachment",
                "group_key": str(data.get("media_group_id") or media_id)[:256],
                "key": path,
                "version_id": version,
                "archive_status": state,
                "error": reason,
            }
        )


class MediaHTML(HTMLParser):
    """按 DOM 顺序保留媒体、海报和候选资源，不执行脚本。"""

    def __init__(self, layer: Layer, policy: Policy, base: str, field_name: str):
        """初始化单个字段的标签序号和来源基址。"""
        super().__init__(convert_charrefs=True)
        self.layer, self.policy, self.base, self.field = layer, policy, base, field_name
        self.counts = {}
        self.in_style = False
        self.video = ""

    def handle_starttag(self, tag, attrs):
        """按标签和属性分别定位，重复位置不能按地址整体去重。"""
        values = dict(attrs)
        index = self.counts.get(tag, 0)
        self.counts[tag] = index + 1
        slot = f"{tag}[{index}]"
        self.in_style = tag == "style"
        if values.get("style"):
            self.styles(values["style"], slot)
        if tag == "a" and "download" in values:
            self.layer.append(
                self.policy, self.field, slot + ".href", "attachment", values.get("href"), base=self.base
            )
        if tag not in {"img", "image", "video", "audio", "source", "picture", "track"}:
            return
        if tag == "video":
            self.video = slot
            poster = values.get("poster") or values.get("data-poster")
            if poster:
                self.layer.append(self.policy, self.field, slot + ".poster", "poster", poster, base=self.base)
                self.layer.entries[-1]["group_key"] = slot
        names = ("href", "xlink:href") if tag == "image" else ATTRS
        addresses = [(k, values[k]) for k in names if values.get(k)]
        resolved = [(name, url, self.policy.resolve(url, base=self.base)) for name, url in addresses]
        chosen = [entry for entry in resolved if entry[2][0] == "managed"] or resolved
        seen = set()
        for name, url, location in chosen:
            identity = location if location[0] == "managed" else url
            if identity in seen or (seen and url.lower().startswith("data:")):
                continue
            seen.add(identity)
            self.layer.append(self.policy, self.field, f"{slot}.{name}", "inline", url, base=self.base)
            if tag in ("video", "source") and self.video:
                self.layer.entries[-1]["group_key"] = self.video
        self.layer.folded += len(addresses) - len(seen)
        srcset = values.get("data-srcset") or values.get("srcset") or ""
        if srcset:
            for n, candidate in enumerate(re.finditer(r"(?:^|,)\s*(data:[^\s]+|[^,\s]+)(?:\s+[^,]*)?", srcset)):
                self.layer.append(
                    self.policy,
                    self.field,
                    f"{slot}.srcset[{n}]",
                    "inline",
                    candidate[1].rstrip(","),
                    base=self.base,
                )
        elif not addresses and tag in ("img", "image", "source"):
            self.layer.append(self.policy, self.field, slot + ".src", "inline", None, base=self.base)

    def styles(self, css, slot):
        """提取行内及样式块的 url 表达式，复杂语法保留异常位置。"""
        matched = list(CSS_URL.finditer(css))
        for i, match in enumerate(matched):
            self.layer.append(
                self.policy, self.field, f"{slot}.css[{i}]", "inline", match[2].strip(), base=self.base
            )
        if css.lower().count("url(") != len(matched):
            self.layer.append(self.policy, self.field, f"{slot}.css[?]", "inline", None, base=self.base)

    def handle_data(self, data):
        """只在样式块解析纯文本中的资源。"""
        if self.in_style:
            self.styles(data, f"style[{self.counts['style'] - 1}]")

    def handle_endtag(self, tag):
        """结束样式范围，避免正文被误作样式。"""
        if tag == "style":
            self.in_style = False
        if tag == "video":
            self.video = ""


# 版本只包含会改变文件归属、位置或来源的字段。
LAYERS = {
    "post": {"attachments": ("media_resources", "files_urls"), "cover": ("cover_image",)},
    "article": {
        "collected_html": ("safe_raw_content",),
        "cover": ("cover_image",),
        "capture": ("screenshot", "snapshot"),
    },
    "forum": {
        "collected_html": ("safe_raw_content",),
        "attachments": ("files_urls", "safe_raw_content"),
        "capture": ("screenshot", "snapshot"),
    },
    "message": {
        "attachments": ("media_resources", "media_group_id", "content_version", "record_type", "conversation_id")
    },
    "edit": {"edited_html": ("content", "version")},
    "platform": {"profile": ("logo",)},
    "wiki": {"wiki": ("content_tree", "revision")},
    "wiki_revision": {"wiki_revision": ("snapshot", "revision", "wiki_id")},
    "user": {"profile": ("avatar",)},
    "analysis_artifact": {"private_artifact": ("key", "state", "sha256", "bytes")},
}


def source_layers(scope: str, owner: str, row: dict, *, extract=True, policy: Policy | None = None) -> list[Layer]:
    """为扫描和读取生成完全一致的分层版本，可选择仅计算摘要。

    Args:
        scope: 已授权的来源适配器。
        owner: 实际业务主键。
        row: 仅读取所需字段的业务记录。
        extract: 关闭后不再次解析 HTML。
        policy: 提取引用需要的存储配置。
    """
    kind = scope
    if scope == "edit":
        kind, _, owner = owner.partition(":")
        if kind not in ("article", "forum") or not owner or not row.get("version") or "content" not in row:
            raise ValueError("修订来源无效")
    if scope == "wiki_revision":
        kind, owner = "wiki", str(row["wiki_id"])
    if not owner or len(owner) > 512:
        raise ValueError("来源主键无效")
    base = str(row.get("url") or "")
    layers = []
    for name, fields in LAYERS[scope].items():
        raw = {key: row[key] for key in fields if key in row}
        if scope == "wiki_revision":
            name += ":" + str(int(row["revision"]))
        layer = Layer(kind, owner, name, digest([raw, base, row.get("platform")]))
        layer.supplied = any(row.get(key) is not None for key in fields)
        if name == "attachments":
            primary = "media_resources" if row.get("media_resources") is not None else "files_urls"
            layer.supplied = row.get(primary) is not None
            layer.explicit_empty = row.get(primary) == []
        elif name == "edited_html":
            layer.supplied = row.get("content") is not None
            layer.explicit_empty = layer.supplied
        layers.append(layer)
        if not extract:
            continue
        if name.endswith("_html"):
            content = row.get(fields[0]) or ""
            if not isinstance(content, str) or len(content.encode()) > MAX_SOURCE:
                raise ValueError("正文类型无效或超过提取上限")
            parser = MediaHTML(layer, policy, base, fields[0])
            parser.feed(content)
            parser.close()
        elif name == "attachments":
            selected = "media_resources" if row.get("media_resources") is not None else "files_urls"
            resources = row.get(selected)
            if resources is None:
                resources = []
            if not isinstance(resources, list):
                raise ValueError("媒体清单无效")
            if selected == "media_resources" and isinstance(row.get("files_urls"), list):
                layer.folded = len(row["files_urls"])
            mirrored = {item["source"]["fingerprint"] for item in layers[0].entries} if scope == "forum" else set()
            for i, item in enumerate(resources):
                data = item if isinstance(item, dict) else {}
                if scope == "message" and data.get("type") == "link" and not data.get("media_id"):
                    continue
                layer.append(policy, selected, f"[{i}]", str(data.get("role") or "attachment"), item, base=base)
                if scope == "post" and data.get("media_id"):
                    layer.entries[-1]["group_key"] = layer.entries[-1]["source"]["media_id"]
                elif row.get("media_group_id"):
                    layer.entries[-1]["group_key"] = str(row["media_group_id"])[:256]
                if not data.get("role") and layer.entries[-1]["source"]["fingerprint"] in mirrored:
                    layer.entries.pop()
                    layer.folded += 1
        elif name.startswith("wiki"):
            tree = (row.get("snapshot") or row)["content_tree"]
            pending = [(tree, "root")]
            while pending:
                node, path = pending.pop()
                if not isinstance(node, dict) or len(path) > 1024:
                    raise ValueError("Wiki 内容层级无效")
                image = (node.get("infobox") or {}).get("image")
                if image:
                    layer.append(policy, "content_tree", path + ".infobox.image", "inline", image)
                markdown = re.sub(r"```.*?```|`[^`\n]*`", "", node.get("content") or "", flags=re.S)
                for i, match in enumerate(MARKDOWN.finditer(markdown)):
                    url = match[2] or match[3]
                    if match[1] or PurePosixPath(clean_name(url)).suffix.lower() in FILE_SUFFIXES:
                        layer.append(
                            policy,
                            "content_tree",
                            f"{path}.markdown[{i}]",
                            "inline" if match[1] else "attachment",
                            url,
                        )
                pending.extend(
                    reversed([(child, f"{path}.{n}") for n, child in enumerate(node.get("children") or [])])
                )
        elif name == "private_artifact":
            if row.get("key") != f"analysis/private/{owner}":
                raise ValueError("私有附件定位不匹配")
            layer.append(policy, "key", "key", "attachment", {"status": "restricted", "size": row.get("bytes")})
        else:
            for key in fields:
                if row.get(key):
                    role = "cover" if key == "cover_image" else key
                    layer.append(policy, key, key, role, row[key], base=base, bare=(key == "logo"))
    return layers
