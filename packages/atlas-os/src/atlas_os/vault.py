"""本机密钥存储（数据目录 secrets.bin）：推送渠道的机器人密钥这类不能明文放在业务库和 config.toml 里的东西。

- Windows：用 DPAPI（CryptProtectData，绑当前 Windows 用户），换了用户或换了电脑解不开——换电脑后重新填；
- 其他系统：Fernet 加密，密钥放同目录的 secrets.key（只有本人可读写）；
- 文件是 JSON {v: 1, items: {名字: 密文 base64}}，写的时候先写临时文件再替换；
- 不进备份（backup.py 说明里写了），插件子进程的审计钩子不让插件读这两个文件（plugins/worker.py）。
密钥只在要用的时候解开（推送时交给推送渠道插件），界面上只显示「已填」，日志里不写。
"""
from __future__ import annotations

import base64
import json
import os
import threading
from pathlib import Path

ENTROPY = b"guhai-atlas-os:vault:v1"


class VaultError(Exception):
    pass


def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(b: bytes) -> BLOB:
        buf = ctypes.create_string_buffer(b, len(b))
        return BLOB(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    src, ent, out = blob(data), blob(ENTROPY), BLOB()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(src), None, ctypes.byref(ent), None, None, 0x01, ctypes.byref(out))   # CRYPTPROTECT_UI_FORBIDDEN
    if not ok:
        raise VaultError(("加密" if protect else "解密") + "失败（换了 Windows 用户或电脑时解不开，请重新填写）")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


class Vault:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ 加解密
    def _fernet(self):
        from cryptography.fernet import Fernet
        kf = self.path.with_name("secrets.key")
        if not kf.exists():
            kf.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(kf, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(Fernet.generate_key())
        return Fernet(kf.read_bytes().strip())

    def _seal(self, text: str) -> str:
        raw = text.encode("utf-8")
        enc = _dpapi(raw, True) if os.name == "nt" else self._fernet().encrypt(raw)
        return base64.b64encode(enc).decode("ascii")

    def _open(self, sealed: str) -> str:
        enc = base64.b64decode(sealed)
        try:
            raw = _dpapi(enc, False) if os.name == "nt" else self._fernet().decrypt(enc)
        except VaultError:
            raise
        except Exception as e:  # noqa: BLE001  Fernet 的 InvalidToken 等
            raise VaultError("解密失败（密钥文件变了，请重新填写）") from e
        return raw.decode("utf-8")

    # ------------------------------------------------------------------ 文件
    def _load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            raise VaultError(f"密钥文件读不了：{e}") from e
        items = d.get("items") if isinstance(d, dict) else None
        return dict(items) if isinstance(items, dict) else {}

    def _save(self, items: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps({"v": 1, "items": items}, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)

    # ------------------------------------------------------------------ 接口
    def has(self, name: str) -> bool:
        with self._lock:
            return name in self._load()

    def names(self, prefix: str = "") -> list[str]:
        with self._lock:
            return sorted(k for k in self._load() if k.startswith(prefix))

    def get(self, name: str) -> str | None:
        with self._lock:
            sealed = self._load().get(name)
        return None if sealed is None else self._open(sealed)

    def put(self, name: str, value: str) -> None:
        sealed = self._seal(str(value))
        with self._lock:
            items = self._load()
            items[name] = sealed
            self._save(items)

    def delete(self, name: str | None = None, prefix: str | None = None) -> int:
        with self._lock:
            items = self._load()
            gone = [k for k in items if k == name or (prefix is not None and k.startswith(prefix))]
            for k in gone:
                del items[k]
            if gone:
                self._save(items)
            return len(gone)
