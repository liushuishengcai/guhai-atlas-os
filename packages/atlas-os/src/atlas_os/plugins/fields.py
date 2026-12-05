"""插件扩展点的设置项（推送渠道、数据源共用）：清单里的 fields [{key, label, type: text|secret|url, required, help}]。

- 不保密的（text、url）由调用方存（推送渠道存 notifier_channels，数据源存 plugin_options 的 ds@<id>）；
- secret（机器人密钥、数据接口的 Token）存本机密钥文件（vault，Windows 用户加密）：界面上只显示「已填」，不进日志、不进备份；
- 保存时：密钥项给空串表示不改，给 null 表示清掉。
"""
from __future__ import annotations

import re

from atlas_core.plugin.manifest import NOTIFIER_FIELD_TYPES

from ..errors import ApiError
from ..vault import Vault, VaultError

URL = re.compile(r"^https?://[^\s]{1,490}$")
_KEY = re.compile(r"[a-z][a-z0-9_]{0,23}")
MAX_VALUE = 500


def valid_fields(fields) -> bool:
    """同 atlas_core 清单对推送渠道 fields 的校验（数据源的 fields 由本机这里校验，O3 时收进 atlas-core）。"""
    if fields is None:
        return True
    if not (isinstance(fields, list) and len(fields) <= 8):
        return False
    keys = set()
    for f in fields:
        if not (isinstance(f, dict) and isinstance(f.get("key"), str) and _KEY.fullmatch(f["key"])
                and f["key"] not in keys and isinstance(f.get("label"), str) and 0 < len(f["label"]) <= 20
                and f.get("type", "text") in NOTIFIER_FIELD_TYPES and isinstance(f.get("required", False), bool)
                and isinstance(f.get("help", ""), str) and len(f.get("help", "")) <= 200):
            return False
        keys.add(f["key"])
    return True


def describe(fields: list[dict], values: dict, vault: Vault, secret_name) -> tuple[list[dict], bool]:
    """给界面看的设置项（密钥只说填没填）和「必填的都填了」。secret_name(key) → 密钥在 vault 里的名字。"""
    out = []
    for f in fields or []:
        typ = f.get("type", "text")
        item = {k: f.get(k) for k in ("key", "label", "help")}
        item.update(type=typ, required=bool(f.get("required", False)))
        if typ == "secret":
            item["has_value"] = vault.has(secret_name(f["key"]))
        else:
            item["value"] = values.get(f["key"], "")
        out.append(item)
    ready = all((x.get("has_value") if x["type"] == "secret" else bool(x.get("value"))) for x in out if x["required"])
    return out, ready


def apply(fields: list[dict], given, values: dict, vault: Vault, secret_name) -> dict:
    """按用户填的改设置：返回新的不保密设置；密钥直接写进（或删出）vault。"""
    specs = {f["key"]: f for f in fields or []}
    out = dict(values)
    if not isinstance(given, dict):
        raise ApiError("bad_value", "settings 要是 {设置项: 值}")
    for k, v in given.items():
        f = specs.get(k)
        if f is None:
            raise ApiError("bad_value", f"没有设置项 {k}")
        typ = f.get("type", "text")
        if v is not None and not isinstance(v, str):
            raise ApiError("bad_value", f"{f['label']} 要是文字")
        v = v.strip() if v is not None else None
        if v and len(v) > MAX_VALUE:
            raise ApiError("bad_value", f"{f['label']} 太长")
        if typ == "url" and v and not URL.match(v):
            raise ApiError("bad_value", f"{f['label']} 要是 http(s):// 开头的地址")
        if typ == "secret":
            if v is None:
                vault.delete(secret_name(k))
            elif v:
                vault.put(secret_name(k), v)
        else:
            out[k] = v or ""
    return out


def resolve(fields: list[dict], values: dict, vault: Vault, secret_name) -> dict:
    """交给插件的设置（含密钥）。密钥读不出来（换了电脑、换了用户）报错，请用户重填。"""
    s = {k: v for k, v in (values or {}).items()}
    for f in fields or []:
        if f.get("type") == "secret":
            try:
                v = vault.get(secret_name(f["key"]))
            except VaultError as e:
                raise ApiError("secret_unreadable", f"{f['label']}：{e}", 409) from None
            if v is not None:
                s[f["key"]] = v
    return s
