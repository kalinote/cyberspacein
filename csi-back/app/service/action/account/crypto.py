"""账号会话、认证挑战与平台凭据共用的密钥管理和加密封装。"""

import base64
import json
import secrets
from functools import lru_cache

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.exceptions import ApiException
from app.models.action.accounts import AccountModel
from app.models.platform.platform import PlatformModel
from app.utils import status_codes


class SessionSettings(BaseSettings):
    """独立读取密钥，不进入可导出或回滚的系统配置。"""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=True)
    ACCOUNT_SESSION_KEYS: SecretStr = SecretStr("")


@lru_cache(maxsize=1)
def keyring() -> dict[str, AESGCM]:
    """按配置顺序选择写入密钥，重启后可同时读取待轮换的旧版本。"""
    keys = {}
    try:
        for pair in SessionSettings().ACCOUNT_SESSION_KEYS.get_secret_value().split(","):
            version, raw = pair.strip().split(":", 1)
            key = base64.b64decode(raw, validate=True)
            if not version.isalnum() or len(key) != 32 or version in keys:
                raise ValueError
            keys[version] = AESGCM(key)
    except (TypeError, ValueError):
        raise ApiException(status_codes.MISSING_REQUIRED_CONFIG, "请配置有效的采集账号会话密钥") from None
    return keys


def seal(account: AccountModel | PlatformModel, purpose: str, plaintext: str) -> str:
    """使用独立随机数和账号、平台、用途、密钥版本作为认证上下文。"""
    version, cipher = next(iter(keyring().items()))
    aad = json.dumps([account.id, getattr(account, "platform_id", account.id), purpose, version]).encode()
    nonce = secrets.token_bytes(12)
    encrypted = cipher.encrypt(nonce, plaintext.encode(), aad)
    return version + ":" + base64.b64encode(nonce + encrypted).decode()


def unseal(account: AccountModel | PlatformModel, purpose: str, ciphertext: str) -> str:
    """校验密文及绑定关系，拒绝明文和未知密钥版本。"""
    try:
        version, raw = ciphertext.split(":", 1)
        aad = json.dumps([account.id, getattr(account, "platform_id", account.id), purpose, version]).encode()
        data = base64.b64decode(raw, validate=True)
        return keyring()[version].decrypt(data[:12], data[12:], aad).decode()
    except (KeyError, InvalidTag, ValueError):
        raise ApiException(status_codes.ACCOUNT_IDENTITY_CONFLICT, "会话校验失败，请核对密钥或重新认证") from None
