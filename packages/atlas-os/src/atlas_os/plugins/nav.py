"""导航（O2 第 2 批）：本机基础功能 + 已加载插件的页面。

照平台 atlas_platform/plugins/nav.py（提交 2d95cad）的 build_nav：插件页面挂在清单 navigation.group 指定的分组下
（只能是 atlas_core NAV_GROUPS 那 7 个），路由 p/<插件 id>/<页面 id>；同一分组里基础功能在前，插件按清单的 order、再按插件 id 排；
空分组不显示。开源版只有一个用户（这台电脑的主人），页面的 roles 不再筛；没有管理员自定义布局。
"""
from __future__ import annotations

import copy

from atlas_core.plugin.manifest import NAV_GROUPS

ORDER = ["overview", "create", "research", "market", "trade", "info", "me"]


def build_nav(base: list[dict], snap) -> list[dict]:
    groups = {g["key"]: g for g in copy.deepcopy(base)}
    for p in sorted(snap.plugins.values(), key=lambda p: (p.order, p.id)):
        if p.group not in NAV_GROUPS:
            continue
        for pg in p.pages:
            if not pg["nav"]:
                continue
            g = groups.setdefault(p.group, {"key": p.group, "title": NAV_GROUPS[p.group], "items": []})
            g["items"].append({"key": f"p/{p.id}/{pg['id']}", "title": pg["title"], "icon": pg["icon"], "kind": "plugin",
                               "plugin": p.id, "version": snap.web_version(p.id), "page": pg["id"], "entry": pg["entry"],
                               "mobile": pg["mobile"], "tdx": pg["tdx"]})
    keys = [k for k in ORDER if k in groups] + [k for k in groups if k not in ORDER]
    return [groups[k] for k in keys if groups[k]["items"]]
