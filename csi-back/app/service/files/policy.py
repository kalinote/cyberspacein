"""文件库的独立开关、存储身份和历史地址映射。"""

from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import json
import re
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import settings

RULE = "files.v1.0"
ES_TYPES = ("post", "article", "forum", "message")
MONGO_TYPES = {
    "edit": "safe_content_edits",
    "platform": "platforms",
    "wiki": "wiki_pages",
    "wiki_revision": "wiki_page_revisions",
    "user": "external_users",
    "analysis_artifact": "analysis_artifacts",
}
SCOPES = (*ES_TYPES, *MONGO_TYPES)
PUBLIC_TYPES = (*ES_TYPES, "wiki", "platform", "manual")
DEFAULT_PREFIXES = "content_resource/,media_resource/,snapshots/,logo/"
MAX_SLOTS = 2000
MAX_SOURCE = 8 * 1024 * 1024


class FileSettings(BaseSettings):
    """按需读取独立配置。未启用时不触发扫描、建索引或存储连接。"""

    model_config = SettingsConfigDict(env_file=".env", env_prefix="FILES_", extra="ignore")
    catalog_read: bool = False
    scan_mode: str = Field(default="off", pattern="^(off|dry_run|apply)$")
    manual_upload: bool = False
    derived_previews: bool = False
    raw_if_match: bool = False
    create_mode: str = Field(default="conditional", pattern="^(conditional|reserved)$")
    sdk_mode: str = Field(default="off", pattern="^(off|shadow|required)$")
    sdk_revisions: str = ""
    sdk_release_file: str = ""
    telegram_media: bool = False
    write_sync: bool = False
    read_mode: str = Field(default="legacy", pattern="^(legacy|compare|managed)$")
    read_sources: str = ""
    read_users: str = ""
    storage_id: str = Field(default="cos-main", pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    prefixes: str = DEFAULT_PREFIXES
    url_bases: str = ""
    upload_bucket: str = ""
    max_upload_bytes: int = Field(default=64 * 1024 * 1024, ge=1, le=512 * 1024 * 1024)
    quota_bytes: int = Field(default=1024 * 1024 * 1024, ge=1, le=2**50)
    page_limit: int = Field(default=100, ge=1, le=1000)
    requests_per_second: int = Field(default=8, ge=1, le=100)


def digest(value) -> str:
    """计算无歧义的规范化结构摘要，保留列表的原始顺序。"""
    data = json.dumps(value, sort_keys=True, default=str, separators=(",", ":"), ensure_ascii=False)
    return sha256(data.encode()).hexdigest()


def valid_key(key: str) -> bool:
    """检查可索引的原始对象键，不做路径折叠和二次解码。"""
    return bool(
        key
        and len(key.encode()) <= 1024
        and not re.search(r"[\x00-\x1f\x7f\\]", key)
        and not key.startswith("/")
        and not {"..", "."}.intersection(key.split("/"))
    )


@dataclass(frozen=True)
class Policy:
    """同一批次共享已验证的存储身份、受管前缀和可接受的旧 URL 基址。"""

    config: FileSettings
    bucket: str
    prefixes: tuple[str, ...]
    bases: tuple[tuple[str, str, str], ...]

    @classmethod
    def from_config(cls, config: FileSettings):
        """构造路径式、虚拟主机及手动配置的旧域名到桶根的精确映射。"""
        bucket = settings.COS_BUCKET_NAME
        endpoint = urlsplit(settings.COS_ENDPOINT.rstrip("/"))
        prefixes = tuple(p.strip() for p in config.prefixes.split(",") if p.strip())
        if not prefixes or any(
            not valid_key(p)
            or not p.endswith("/")
            or p.startswith(("analysis/", "files-private/"))
            or sum(p.startswith(other) for other in prefixes) != 1
            for p in prefixes
        ):
            raise ValueError("文件目录前缀须独立、明确且不包含私有目录")
        if config.upload_bucket and config.upload_bucket == bucket:
            raise ValueError("手动上传必须使用单独的私有桶")
        if not bucket or endpoint.scheme not in ("http", "https") or not endpoint.hostname:
            raise ValueError("未配置可用的文件存储端点或桶")
        bases = [
            f"{endpoint.scheme}://{endpoint.netloc}{endpoint.path}/{bucket}",
            f"{endpoint.scheme}://{bucket}.{endpoint.netloc}{endpoint.path}",
            *(u.strip() for u in config.url_bases.split(",") if u.strip()),
        ]
        mappings = set()
        for base in bases:
            url = urlsplit(base)
            if (
                url.scheme not in ("http", "https")
                or url.username is not None
                or not url.hostname
                or url.query
                or url.fragment
            ):
                raise ValueError("存储映射必须是无凭据、无查询参数的完整 URL")
            mappings.add((url.scheme, url.netloc.lower(), url.path.rstrip("/") + "/"))
        return cls(config, bucket, prefixes, tuple(sorted(mappings)))

    @property
    def upload_enabled(self) -> bool:
        """只允许已单独指定私有桶并显式开启的手动上传。"""
        return bool(self.config.catalog_read and self.config.manual_upload and self.config.upload_bucket)

    def resolve(self, raw: str, *, base: str = "", bare: bool = False) -> tuple[str, str, str]:
        """识别历史存储位置，只做本地运算。

        Args:
            raw: 来源字段中未经解码的值。
            base: 当前业务来源页面地址。
            bare: 该字段是否接受原始 COS 键。
        Returns:
            状态、对象键和显式版本。未知映射不推断归属。
        """
        unknown = ("unresolved", "", "")
        if not isinstance(raw, str) or not raw or len(raw) > 8192 or re.search(r"[\x00-\x1f\\]", raw):
            return unknown
        if bare and raw.startswith(self.prefixes) and valid_key(raw):
            return "managed", raw, ""
        try:
            url = urlsplit(urljoin(base, raw.strip()))
            if url.scheme not in ("http", "https") or not url.hostname or url.username is not None:
                return unknown
            matches = [
                path
                for scheme, host, path in self.bases
                if (url.scheme, url.netloc.lower()) == (scheme, host) and url.path.startswith(path)
            ]
            if not matches:
                if any(url.netloc.lower() == host for _, host, _ in self.bases):
                    return unknown
                return "external", "", ""
            path = url.path[len(max(matches, key=len)) :]
            if re.search(r"%(?![a-fA-F0-9]{2})", path):
                return unknown
            key = unquote(path, errors="strict")
            if not key.startswith(self.prefixes) or not valid_key(key):
                return unknown
            params = parse_qsl(url.query, keep_blank_values=True, max_num_fields=32)
            versions = [v for k, v in params if k == "versionId"]
            if len(versions) > 1 or (versions and not 0 < len(versions[0]) <= 1024):
                return unknown
            if any(
                k.lower() not in {"versionid", "v", "t", "expires", "signature", "awsaccesskeyid"}
                and not k.lower().startswith(("x-amz-", "q-", "response-"))
                for k, _ in params
            ):
                return unknown
            return "managed", key, versions[0] if versions else ""
        except (ValueError, UnicodeError):
            return unknown


@lru_cache(maxsize=1)
def policy() -> Policy:
    """在文件模块首次使用时解析独立配置，进程重启后重新绑定存储。"""
    return Policy.from_config(FileSettings())
