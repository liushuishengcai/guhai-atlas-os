"""前端下发（平台 11.2 的本地版）：同一份源码的两个包，按浏览器版本下发。

- 新版包 web/dist/modern 挂在 /；Chromium 81 兼容包 web/dist/legacy 挂在 /legacy/（通达信内嵌浏览器用它）。
- 入口页（/、/index.html、/tdx、/tdx.html）按 User-Agent 选包，带 Vary: User-Agent，不缓存；
  本机访问时把本机令牌嵌进入口页（<meta name="atlas-local-token">），局域网访问不嵌（要配对）。
- 带哈希的静态资源长期缓存；sw.js 不缓存，保证新版本能及时生效。
- 没构建前端时入口页给内置的简易页（static/home.html）。
"""
from __future__ import annotations

import re
from pathlib import Path

from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

_CHROME = re.compile(r"(?:Chrome|Chromium)/(\d+)")
_FIREFOX = re.compile(r"Firefox/(\d+)")
_IOS = re.compile(r"(?:iPhone|iPad|iPod).*? OS (\d+)_(\d+)")
_SAFARI = re.compile(r"Version/(\d+)\.(\d+)(?:\.\d+)? .*Safari/")
MODERN_CHROME = 100      # 新版包按 ES2022 构建，留余量
MODERN_FIREFOX = 100
MODERN_SAFARI = (16, 4)
STATIC = Path(__file__).parent / "static"


def pick_build(ua: str | None) -> str:
    """返回 'modern' 或 'legacy'。认不出的浏览器给兼容包（兼容包在新浏览器上也能用）。"""
    ua = ua or ""
    if "tdxcef" in ua.lower():
        return "legacy"
    m = _IOS.search(ua)                 # iOS 上所有浏览器都是 WebKit，看系统版本
    if m:
        return "modern" if (int(m.group(1)), int(m.group(2))) >= MODERN_SAFARI else "legacy"
    m = _CHROME.search(ua)
    if m:
        return "modern" if int(m.group(1)) >= MODERN_CHROME else "legacy"
    m = _FIREFOX.search(ua)
    if m:
        return "modern" if int(m.group(1)) >= MODERN_FIREFOX else "legacy"
    m = _SAFARI.search(ua)
    if m:
        return "modern" if (int(m.group(1)), int(m.group(2))) >= MODERN_SAFARI else "legacy"
    return "legacy"


class _ImmutableStatic(StaticFiles):
    async def get_response(self, path, scope):
        r = await super().get_response(path, scope)
        if r.status_code == 200:
            r.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return r


def inject_token(html: str, token: str) -> str:
    if not token:
        return html
    return html.replace("<head>", f'<head><meta name="atlas-local-token" content="{token}">', 1)


def routes(dist: Path | None, token_for) -> list:
    """token_for(req) → 这个请求该嵌的本机令牌（不是本机访问返回空串）。"""
    modern = dist / "modern" if dist else None
    legacy = dist / "legacy" if dist else None
    built = bool(modern and (modern / "index.html").exists())
    headers = {"Cache-Control": "no-store", "Vary": "User-Agent", "Referrer-Policy": "no-referrer",
               "X-Frame-Options": "SAMEORIGIN"}

    def entry(name: str):
        async def handler(req: Request) -> Response:
            build = pick_build(req.headers.get("user-agent"))
            if not built:
                if name.startswith("tdx"):
                    return Response("前端未构建：没有通达信入口", status_code=503, media_type="text/plain; charset=utf-8")
                f = STATIC / "home.html"
            else:
                f = (modern if build == "modern" else legacy) / name
                if not f.exists():
                    f = modern / name
            html = inject_token(f.read_text(encoding="utf-8"), token_for(req))
            return HTMLResponse(html, headers={**headers, "X-Atlas-Build": build if built else "none"})
        return handler

    def plain(name: str, media: str):
        async def handler(_: Request) -> Response:
            f = modern / name if modern else None
            if not f or not f.exists():
                return Response(status_code=404)
            return FileResponse(f, media_type=media, headers={"Cache-Control": "no-cache"})
        return handler

    out = [
        Route("/", entry("index.html")), Route("/index.html", entry("index.html")),
        Route("/tdx", entry("tdx.html")), Route("/tdx.html", entry("tdx.html")),
        Route("/sw.js", plain("sw.js", "text/javascript; charset=utf-8")),
        Route("/version.json", plain("version.json", "application/json")),
        Route("/manifest.webmanifest", plain("manifest.webmanifest", "application/manifest+json")),
    ]
    if modern and (modern / "assets").is_dir():
        out.append(Mount("/assets", _ImmutableStatic(directory=modern / "assets")))
    if modern and (modern / "icons").is_dir():
        out.append(Mount("/icons", StaticFiles(directory=modern / "icons")))
    if legacy and (legacy / "assets").is_dir():
        out.append(Mount("/legacy/assets", _ImmutableStatic(directory=legacy / "assets")))
    return out
