"""插件包和签名（O2 第 2 批，方案第 7 节；D20）。

插件包 `.atlaspkg` 是一个 zip，里面两样东西：
- content.tar：插件目录打成的 tar。采用确定性打包（files_of / pack /
  extract / verify_dir：文件按相对路径排序，时间、属主、权限清零，同样的内容永远得到同样的字节；内容哈希＝tar 的 SHA-256；
- signature.json（可以没有）：{format: 1, key: 公钥编号, sig: 签名（base64）}。Ed25519，签的是
  "guhai-atlas-plugin:v1:<插件 id>@<版本>:<内容哈希>"，插件 id、版本、内容哈希任何一个对不上签名都不成立。

签名校验的结论（status）：
- signed：签名对、公钥在内置的可信列表里；
- bad：签名写坏了、或者和内容对不上（包被改过）——一律不装；
- unknown_key：签名本身没问题，但公钥不在可信列表里——按没签名对待；
- unsigned：没有签名。
没签名（含 unknown_key）的插件只能在开发者模式里安装和加载。

可信公钥 TRUSTED_KEYS：{公钥编号: 公钥（32 字节，base64）}。正式公钥 2026-12-04（O3 第 2 批）写进来（D20）；换钥时新旧公钥都留着；
测试用临时生成的密钥（改这个字典）。公钥编号＝公钥 SHA-256 的前 16 位十六进制。
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import yaml

# ---------------------------------------------------------------- 打包（拷自平台 packages.py）
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".git"}   # 开源版多跳过 .git（本地开发的文件夹）
SKIP_TOP = {"dist", ".venv"}      # 开源版加的：插件目录顶层的 dist/（atlas plugin pack 的输出）、虚拟环境不打进包（web/dist 这类照打）
SKIP_SUFFIX = (".pyc", ".pyo", ".atlaspkg")
MARK = ".package.json"

MAX_PACKAGE = 32 << 20            # 包文件最大 32 MB
MAX_CONTENT = 64 << 20            # 解开后合计最大 64 MB
MAX_FILES = 2000
CONTENT, SIGNATURE = "content.tar", "signature.json"
SIG_PREFIX = "guhai-atlas-plugin:v1:"

TRUSTED_KEYS: dict[str, str] = {
    # 股海星图市场的官方插件签名公钥
    "3c2849f9e3afcaad": "00G5MfP5A1foGFM6aeln0T4oPDEF0h2XCREQ7bcnZ+Q=",
}


class PackageError(ValueError):
    """包本身有问题（不是 zip、缺内容、条目不合规、太大）。"""


def files_of(root: Path) -> list[Path]:
    """要打进包的文件（相对路径排好序）。.package.json（安装时写的登记）不算内容。"""
    out = []
    for p in sorted(root.rglob("*"), key=lambda x: x.relative_to(root).as_posix()):
        rel = p.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts) or rel.parts[0] in SKIP_TOP or not p.is_file() or p.suffix in SKIP_SUFFIX:
            continue
        if rel.as_posix() == MARK:
            continue
        out.append(p)
    return out


def pack(root: str | Path) -> tuple[str, bytes, list[dict]]:
    """→ (内容哈希, tar 字节, 文件清单 [{path, size, sha256}])。"""
    root = Path(root)
    buf = io.BytesIO()
    listing = []
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for p in files_of(root):
            data = p.read_bytes()
            rel = p.relative_to(root).as_posix()
            info = tarfile.TarInfo(rel)
            info.size, info.mtime, info.mode, info.uid, info.gid, info.uname, info.gname = len(data), 0, 0o644, 0, 0, "", ""
            tar.addfile(info, io.BytesIO(data))
            listing.append({"path": rel, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    raw = buf.getvalue()
    return hashlib.sha256(raw).hexdigest(), raw, listing


def content_hash(root: str | Path) -> str:
    return pack(root)[0]


def _members(tar: tarfile.TarFile) -> list[tarfile.TarInfo]:
    """检查条目：只认普通文件、相对路径，不出目录；数量和合计大小有上限（防解压炸弹）。"""
    ms = tar.getmembers()
    if len(ms) > MAX_FILES:
        raise PackageError(f"包里文件太多（最多 {MAX_FILES} 个）")
    total = 0
    for m in ms:
        if not m.isfile() or m.name.startswith("/") or "\\" in m.name or ":" in m.name or ".." in Path(m.name).parts:
            raise PackageError(f"包里有不合规的条目：{m.name}")
        total += m.size
    if total > MAX_CONTENT:
        raise PackageError(f"包解开后太大（最多 {MAX_CONTENT >> 20} MB）")
    return ms


def extract(raw: bytes, dest: Path) -> None:
    """解包（只认普通文件、相对路径，不跟随链接、不出目录）。"""
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r") as tar:
        for m in _members(tar):
            target = dest / m.name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(tar.extractfile(m).read())


def verify_dir(plugin_dir: Path) -> tuple[bool, str]:
    """装好的插件：.package.json 登记的哈希和目录内容一致才算数。"""
    try:
        rec = json.loads((plugin_dir / MARK).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, "没有安装登记（不是从插件包装的）"
    sha = content_hash(plugin_dir)
    if sha != rec.get("sha256"):
        return False, f"内容和安装时登记的不一致（登记 {str(rec.get('sha256'))[:12]}，实际 {sha[:12]}），可能被改过，请重新安装"
    return True, ""


# ---------------------------------------------------------------- 签名
def key_id(public_raw: bytes) -> str:
    return hashlib.sha256(public_raw).hexdigest()[:16]


def message(pid: str, version: str, sha: str) -> bytes:
    return f"{SIG_PREFIX}{pid}@{version}:{sha}".encode()


def sign(private_key, pid: str, version: str, sha: str) -> dict:
    """private_key：cryptography 的 Ed25519PrivateKey。→ signature.json 的内容。"""
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    pub = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return {"format": 1, "key": key_id(pub), "sig": base64.b64encode(private_key.sign(message(pid, version, sha))).decode()}


def check_signature(sig: dict | None, pid: str, version: str, sha: str, keys: dict[str, str] | None = None) -> tuple[str, str | None]:
    """→ (status, 公钥编号)。status 见文件头：signed / bad / unknown_key / unsigned。"""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    if sig is None:
        return "unsigned", None
    if not (isinstance(sig, dict) and sig.get("format") == 1 and isinstance(sig.get("key"), str) and isinstance(sig.get("sig"), str)):
        return "bad", None
    kid = sig["key"]
    pub = (TRUSTED_KEYS if keys is None else keys).get(kid)
    if pub is None:
        return "unknown_key", kid
    try:
        raw_pub = base64.b64decode(pub, validate=True)
        if key_id(raw_pub) != kid:
            return "bad", kid
        Ed25519PublicKey.from_public_bytes(raw_pub).verify(base64.b64decode(sig["sig"], validate=True), message(pid, version, sha))
    except (InvalidSignature, ValueError):
        return "bad", kid
    return "signed", kid


# ---------------------------------------------------------------- .atlaspkg
@dataclass
class Package:
    sha256: str
    content: bytes                    # content.tar
    manifest: dict                    # content.tar 里的 manifest.yaml（还没校验）
    signature: dict | None = None
    files: list[str] = field(default_factory=list)

    @property
    def id(self) -> str:
        return str(self.manifest.get("id") or "")

    @property
    def version(self) -> str:
        return str(self.manifest.get("version") or "")

    def check(self, keys: dict[str, str] | None = None) -> tuple[str, str | None]:
        return check_signature(self.signature, self.id, self.version, self.sha256, keys)


def build(root: str | Path, private_key=None) -> bytes:
    """把插件目录打成 .atlaspkg（private_key 给了就签名）。"""
    sha, tar_raw, _ = pack(root)
    mf = yaml.safe_load((Path(root) / "manifest.yaml").read_text(encoding="utf-8")) or {}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in [(CONTENT, tar_raw)] + ([(SIGNATURE, json.dumps(sign(private_key, str(mf.get("id")), str(mf.get("version")), sha)).encode())]
                                                   if private_key is not None else []):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return buf.getvalue()


def open_package(raw: bytes) -> Package:
    """读包：内容哈希、清单、签名（不在这里判断签名对不对）。"""
    if len(raw) > MAX_PACKAGE:
        raise PackageError(f"插件包太大（最多 {MAX_PACKAGE >> 20} MB）")
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as e:
        raise PackageError("不是插件包（.atlaspkg 应该是 zip）") from e
    with z:
        names = {i.filename: i for i in z.infolist()}
        if CONTENT not in names:
            raise PackageError("插件包里没有 content.tar")
        extra = set(names) - {CONTENT, SIGNATURE}
        if extra:
            raise PackageError("插件包里有多余的文件：" + "、".join(sorted(extra)))
        if names[CONTENT].file_size > MAX_CONTENT + (4 << 20) or (SIGNATURE in names and names[SIGNATURE].file_size > 4096):
            raise PackageError("插件包内容太大")
        content = z.read(CONTENT)
        sig = None
        if SIGNATURE in names:
            try:
                sig = json.loads(z.read(SIGNATURE))
            except ValueError:
                sig = {"format": "broken"}            # 签名文件写坏了：按 bad 处理
    try:
        with tarfile.open(fileobj=io.BytesIO(content), mode="r") as tar:
            ms = _members(tar)
            mf = next((m for m in ms if m.name == "manifest.yaml"), None)
            if mf is None:
                raise PackageError("插件包里没有 manifest.yaml")
            manifest = yaml.safe_load(tar.extractfile(mf).read().decode("utf-8"))
    except (tarfile.TarError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise PackageError(f"插件包内容读不出来：{type(e).__name__}") from e
    if not isinstance(manifest, dict):
        raise PackageError("manifest.yaml 应该是映射")
    return Package(hashlib.sha256(content).hexdigest(), content, manifest, sig, [m.name for m in ms])
