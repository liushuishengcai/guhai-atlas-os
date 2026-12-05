"""通达信股本变迁文件 T0002/hq_cache/gbbq 解码（只读，numpy 向量化）。

解密算法与密钥表来自 pytdx（MIT License，作者 rainx），见 THIRD_PARTY_NOTICES.md。
文件：4 字节记录数，之后每条 29 字节 = 24 字节密文（3 个 8 字节块）+ 5 字节明文。
明文结构 <B7sIBffff：市场（0 深、1 沪、2 北）、代码、日期 yyyymmdd、类别、四个浮点。

类别 1（除权除息）：f1 每 10 股派现（元）、f2 配股价、f3 每 10 股送转股、f4 每 10 股配股。
其余类别（股本变动）：f1 前流通股本、f2 前总股本、f3 后流通股本、f4 后总股本（万股）。
"""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np

from ..errors import NotFound, SourceFailed

SOURCE = "gbbq"
RECORD = 29
GBBQ_DTYPE = np.dtype([("market", "u1"), ("code", "S7"), ("date", "<u4"), ("category", "u1"),
                       ("f1", "<f4"), ("f2", "<f4"), ("f3", "<f4"), ("f4", "<f4")])
MARKET_PREFIX = {0: "sz", 1: "sh", 2: "bj"}

CATEGORY = {
    1: "除权除息", 2: "送配股上市", 3: "非流通股上市", 4: "未知股本变动", 5: "股本变化", 6: "增发新股",
    7: "股份回购", 8: "增发新股上市", 9: "转配股上市", 10: "可转债上市", 11: "扩缩股", 12: "非流通股缩股",
    13: "送认购权证", 14: "送认沽权证",
}


def _tables():
    from ._gbbq_keys import HEX
    k = np.frombuffer(bytes.fromhex(HEX), dtype="<u4")
    box = np.stack([k[(base // 4):(base // 4) + 256] for base in (0x48, 0x448, 0x848, 0xC48)]).astype(np.uint32)
    rounds = k[1:17][::-1].astype(np.uint32)        # 0x04..0x40，倒序
    return np.uint32(k[0x44 // 4]), np.uint32(k[0]), rounds, box


def decode(raw: bytes) -> np.ndarray:
    if len(raw) < 4:
        raise SourceFailed("gbbq 文件过短", SOURCE, size=len(raw))
    count = int(np.frombuffer(raw[:4], "<u4")[0])
    body = np.frombuffer(raw, dtype=np.uint8, count=count * RECORD, offset=4)
    if body.size != count * RECORD:
        raise SourceFailed("gbbq 记录数与文件长度不符", SOURCE, count=count, size=len(raw))
    rec = body.reshape(count, RECORD)
    k44, k0, rounds, (s1, s2, s3, s4) = _tables()
    clear = np.empty((count, RECORD), dtype=np.uint8)
    for blk in range(3):
        words = rec[:, blk * 8:(blk + 1) * 8].copy().view("<u4")     # (count, 2)
        num = words[:, 0] ^ k44
        numold = words[:, 1].copy()
        for rk in rounds:
            eax = s2[(num >> 16) & 0xFF] + s1[num >> 24]                # uint32 自然回绕
            eax ^= s3[(num >> 8) & 0xFF]
            eax = (eax + s4[num & 0xFF]) ^ rk
            num, numold = numold ^ eax, num
        out = np.stack([numold ^ k0, num], axis=1).astype("<u4")
        clear[:, blk * 8:(blk + 1) * 8] = out.view(np.uint8).reshape(count, 8)
    clear[:, 24:] = rec[:, 24:]
    return clear.reshape(-1).view(GBBQ_DTYPE)


def read_gbbq(path: str | os.PathLike) -> np.ndarray:
    p = Path(path)
    if not p.exists():
        raise NotFound(f"gbbq 文件不存在：{p}", SOURCE, path=str(p))
    try:
        raw = p.read_bytes()
    except OSError as e:
        raise SourceFailed(f"读 gbbq 失败：{e}", SOURCE, path=str(p)) from e
    return decode(raw)


def symbols_of(rec: np.ndarray) -> np.ndarray:
    """记录对应的 sh600000 形式代码。"""
    pre = np.array([MARKET_PREFIX.get(int(m), "xx") for m in range(3)] + ["xx"] * 253)
    codes = np.char.decode(np.char.rstrip(rec["code"], b"\x00"), "ascii")
    return np.char.add(pre[rec["market"]], codes)


def default_path(tdx_root: str | os.PathLike = r"D:\new_tdx64") -> Path:
    return Path(tdx_root) / "T0002" / "hq_cache" / "gbbq"
