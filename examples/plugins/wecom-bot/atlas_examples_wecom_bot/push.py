"""企业微信群机器人（推送渠道）。

entry(ctx, message)：ctx.params 是用户在「本机设置 · 消息推送」里填的设置（这里是机器人 Webhook，密钥类，存本机密钥文件）；
message：{title, body（正文、页脚、风险提示，按行）, lines, url, tag, symbol, kind, source, source_name, created_at}。
发不出去就抛错（框架记失败、不重试刷屏，用户在消息里看得到原因）。错误信息里不要带 Webhook（它就是密钥）。

企业微信群机器人接口：POST https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=<key>，
{"msgtype": "markdown", "markdown": {"content": ...}}，内容最多 4096 字节；返回 {"errcode": 0, "errmsg": "ok"}。
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request

API = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send"
MAX_BYTES = 4000
KEY = re.compile(r"^[A-Za-z0-9-]{8,64}$")


def key_of(raw: str) -> str:
    """Webhook 地址或 key 本身 → key。"""
    raw = (raw or "").strip()
    if raw.startswith("http"):
        u = urllib.parse.urlsplit(raw)
        if u.hostname != "qyapi.weixin.qq.com":
            raise ValueError("Webhook 地址要是企业微信的（qyapi.weixin.qq.com）")
        raw = (urllib.parse.parse_qs(u.query).get("key") or [""])[0]
    if not KEY.match(raw):
        raise ValueError("机器人 Webhook 不对：整个地址粘贴进来，或只填 key= 后面那串")
    return raw


def _cut(text: str, limit: int = MAX_BYTES) -> str:
    b = text.encode("utf-8")
    if len(b) <= limit:
        return text
    return b[: limit - 10].decode("utf-8", errors="ignore").rstrip() + "\n……"


def content_of(message: dict) -> str:
    """企业微信的 markdown：标题加粗，正文按行，最后一行灰字写来源和时间；有网址的给链接（本机地址在手机上打不开，不给）。"""
    out = [f"**{message.get('title') or '股海星图'}**"]
    body = message.get("body") or "\n".join(message.get("lines") or [])
    out += [line for line in body.splitlines() if line.strip()]
    url = message.get("url") or ""
    if url.startswith(("https://", "http://")) and "127.0.0.1" not in url and "localhost" not in url:
        out.append(f"[查看详情]({url})")
    when = str(message.get("created_at") or "")[5:16].replace("T", " ")
    tail = " · ".join(x for x in (message.get("source_name") or "", when) if x)
    if tail:
        out.append(f'<font color="comment">{tail}</font>')
    return _cut("\n".join(out))


def send(ctx, message: dict) -> dict:
    key = key_of(str(ctx.params.get("key") or ""))
    body = json.dumps({"msgtype": "markdown", "markdown": {"content": content_of(message)}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(API + "?key=" + urllib.parse.quote(key), data=body, method="POST",
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            res = json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"企业微信返回 HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"连不上企业微信：{e.reason}") from None
    if res.get("errcode") != 0:
        raise RuntimeError(f"企业微信没收：{res.get('errcode')} {str(res.get('errmsg') or '')[:100]}")
    return {"ok": True}
