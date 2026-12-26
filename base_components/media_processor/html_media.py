"""按位置发现与替换净化正文内的媒体，生成与文件库一致的有序引用。"""

import re
from html.parser import HTMLParser

from bs4 import BeautifulSoup
from csi_base_component_sdk.files import FileProtocolError, fingerprint


SOURCES = ("data-src", "data-original", "data-lazy-src", "data-lazyload", "data-actualsrc", "data-url", "src")
LAZY = ("zoomfile", "file", *SOURCES[:-1], "data-lazy", "data-image", "data-img", "real_src")
SRCSET = re.compile(r"(?:^|,)\s*(data:[^\s]+|[^,\s]+)(?:\s+[^,]*)?")
CSS = re.compile(r"""url\(\s*(['"]?)([^)'"]{1,8192})\1\s*\)""", re.I)


class BodyMedia:
    """保留标签和属性位置，文本、普通超链接与脚本不参与替换。"""

    def __init__(self, html):
        """从净化后的正文收集原始位置，同一地址的多次出现独立保留。

        Args:
            html: 上游已净化的 HTML 字符串。
        """
        self.html = html
        self.soup = BeautifulSoup(html, "html.parser")
        self.fields = []
        self.urls = []
        for tag in self.soup.find_all(True):
            attrs = []
            if tag.get("style"):
                attrs.append(("style", CSS))
            if tag.name == "style" and tag.string:
                attrs.append((None, CSS))
            if tag.name == "a" and tag.has_attr("download"):
                attrs.append(("href", None))
            if tag.name in {"img", "image", "video", "audio", "source", "picture", "track"}:
                if tag.name == "video":
                    attrs.append(("poster" if tag.get("poster") else "data-poster", None))
                if tag.name == "image":
                    attrs.extend((key, None) for key in ("href", "xlink:href"))
                else:
                    # 懒加载图的占位 src 不产生额外下载，失败时仍保留原标签。
                    lazy = next((k for k in LAZY if tag.get(k)), None)
                    attrs.append((lazy or "src", None))
                attrs.append(("data-srcset" if tag.get("data-srcset") else "srcset", SRCSET))
            for key, pattern in attrs:
                value = str(tag.string) if key is None else tag.get(key)
                if not isinstance(value, str) or not value.strip():
                    continue
                spans = []
                if pattern:
                    group = 2 if pattern is CSS else 1
                    for match in pattern.finditer(value):
                        start, end = match.span(group)
                        if pattern is SRCSET:
                            end = start + len(match[group].rstrip(","))
                        spans.append((start, end))
                else:
                    spans.append((0, len(value)))
                self.fields.append((tag, key, value, spans))
                self.urls.extend(value[start:end].strip() for start, end in spans)

    def replace(self, mapping):
        """仅用已归档的地址改写对应的属性值及候选片段。

        Args:
            mapping: 原始地址到归档地址的映射，未成功的位置没有映射。
        """
        changed = False
        for tag, key, value, spans in self.fields:
            parts = []
            cursor = 0
            for start, end in spans:
                target = mapping.get(value[start:end].strip())
                if target:
                    parts.extend((value[cursor:start], target))
                    cursor = end
            if not parts:
                continue
            result = "".join(parts) + value[cursor:]
            if key is None:
                tag.string = result
            else:
                tag[key] = result
                if key in LAZY:
                    tag["src"] = result
                elif key == "data-poster":
                    tag["poster"] = result
                elif key == "data-srcset":
                    tag["srcset"] = result
            changed = True
        return str(self.soup) if changed else self.html


class OutputMedia(HTMLParser):
    """从最终 HTML 逐位置关联上传结果，保留重复出现、海报和来源属性。"""

    def __init__(self, records):
        """按最终链接关联本条记录的归档或失败事实。"""
        super().__init__(convert_charrefs=True)
        self.records = records
        self.addresses = set()
        self.items = []
        self.in_style = False

    def add(self, name, value):
        """只传来源指纹和处理事实，不把外链、内联字节写进清单。"""
        if len(self.items) >= 2000:
            raise FileProtocolError("正文中媒体位置超过文件协议上限")
        self.addresses.add(value)
        record = self.records.get(value)
        if not record:
            record = {"status": "external" if value else "unresolved", "source_hash": fingerprint(value)}
        role = {"poster": "poster", "download": "attachment"}.get(name, "inline")
        self.items.append({**record, "attribute": name, "role": role})

    def handle_starttag(self, tag, attrs):
        """按最终属性定位已保留的资源，优先采用成功本地化的地址。"""
        values = dict(attrs)
        self.in_style = tag == "style"
        if values.get("style"):
            self.styles(values["style"])
        if tag == "a" and "download" in values:
            self.add("download", values.get("href"))
        if tag not in {"img", "image", "video", "audio", "source", "picture", "track"}:
            return
        if tag == "video" and (values.get("poster") or values.get("data-poster")):
            self.add("poster", values.get("poster") or values.get("data-poster"))
        keys = ("href", "xlink:href") if tag == "image" else SOURCES
        links = {values[k]: k.replace(":", "-") for k in keys if values.get(k)}
        local = {url: name for url, name in links.items() if self.records.get(url, {}).get("key")}
        for i, (url, name) in enumerate((local or links).items()):
            if not i or not url.lower().startswith("data:"):
                self.add(name, url)
        candidates = values.get("data-srcset") or values.get("srcset")
        if candidates:
            for match in SRCSET.finditer(candidates):
                self.add("srcset", match[1].rstrip(","))
        elif not links and tag in ("img", "image", "source"):
            self.add("src", "")

    def styles(self, css):
        """解析保留在样式内的 URL。"""
        for match in CSS.finditer(css):
            self.add("style", match[2].strip())

    def handle_data(self, data):
        """样式元素之外的文字不当成资源。"""
        if self.in_style:
            self.styles(data)

    def handle_endtag(self, tag):
        """样式元素结束时恢复普通解析。"""
        if tag == "style":
            self.in_style = False
