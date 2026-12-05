"""清单的开源单机版字段（D18，2026-12-03）：runtime: local、datasource / notifier、network:<域名>、license、requires.os。
平台不传 local=True：这些照旧报错，平台上的插件审核不受影响。"""
import pytest

from atlas_core.plugin import validate
from atlas_core.plugin.manifest import is_network, load_manifest, needs_grant, permission_text

LOCAL_PLUGIN = {
    "id": "someone/wecom-push", "name": "企业微信推送", "version": "0.1.0", "publisher": "someone",
    "risk_level": "tool", "runtime": "local", "license": "MIT",
    "requires": {"core": ">=1.0", "os": ["windows", "linux"]},
    "permissions": ["notify", "network:qyapi.weixin.qq.com", "network:*.example.com"],
    "provides": {
        "notifier": {"id": "wecom", "title": "企业微信机器人", "entry": "wecom_push.send:send",
                     "fields": [{"key": "webhook", "label": "机器人地址", "type": "url", "required": True},
                                {"key": "key", "label": "密钥", "type": "secret"}]},
        "datasource": [{"id": "csv", "title": "本地 CSV", "entry": "wecom_push.ds:fetch", "serves": ["daily", "securities"]}],
        "screener": {"id": "s1", "title": "示例", "summary": "示例选股器", "entry": "wecom_push.s:run"},
        "job": {"id": "run", "entry": "wecom_push.job:run", "schedule": "16:45"},
    },
}


def paths(raw, **kw):
    return {i.path for i in validate(raw, **kw)}


def test_local_plugin_valid_only_in_local_mode():
    assert validate(LOCAL_PLUGIN, local=True) == []
    # 平台（默认）：runtime: local、联网权限、数据源 / 推送渠道都不认
    p = paths(LOCAL_PLUGIN)
    assert {"runtime", "permissions[1]", "permissions[2]", "provides.notifier", "provides.datasource"} <= p


def test_platform_runtimes_unchanged():
    base = {**LOCAL_PLUGIN, "runtime": "trusted", "scope": "per_user", "tests": {"golden": "tests/golden/"},
            "permissions": ["notify"], "provides": {"engine": {"entry": "x.y:z", "periods": ["1d"]}}}
    assert validate(base) == [] and validate(base, local=True) == []
    # 数据源只给本机插件
    bad = {**base, "provides": {"datasource": {"id": "d", "title": "d", "entry": "x.y:z", "serves": ["daily"]}}}
    assert "provides.datasource" in paths(bad, local=True)
    # trusted 插件也不能联网（只给本机插件）
    assert "permissions[1]" in paths({**base, "permissions": ["notify", "network:a.com"]}, local=True)


@pytest.mark.parametrize("patch,path", [
    ({"license": "随便"}, "license"),
    ({"license": ""}, "license"),
    ({"requires": {"os": ["dos"]}}, "requires.os"),
    ({"requires": {"os": []}}, "requires.os"),
    ({"requires": {"os": ["linux", "linux"]}}, "requires.os"),
    ({"permissions": ["network:"]}, "permissions[0]"),
    ({"permissions": ["network:http://a.com"]}, "permissions[0]"),
    ({"permissions": ["network:localhost"]}, "permissions[0]"),
    ({"scope": "everyone"}, "scope"),
    ({"tests": {"golden": "../x"}}, "tests.golden"),
    ({"provides": {"datasource": {"id": "d", "title": "d", "entry": "x.y:z", "serves": ["ticks"]}}}, "provides.datasource.serves"),
    ({"provides": {"datasource": {"id": "d", "title": "d", "entry": "x.y:z", "serves": []}}}, "provides.datasource.serves"),
    ({"provides": {"datasource": {"id": "d", "title": "d", "serves": ["daily"]}}}, "provides.datasource"),           # 缺 entry
    ({"provides": {"notifier": {"id": "n", "title": "n", "entry": "x.y:z", "fields": [{"key": "A", "label": "x"}]}}},
     "provides.notifier.fields"),
    ({"provides": {"notifier": {"id": "n", "title": "n", "entry": "x.y:z", "fields": [{"key": "a", "label": "x", "type": "file"}]}}},
     "provides.notifier.fields"),
    ({"provides": {"notifier": {"id": "n", "title": "n", "entry": "x.y:z", "timeout": 300}}}, "provides.notifier.timeout"),
])
def test_local_rejections(patch, path):
    assert path in paths({**LOCAL_PLUGIN, **patch}, local=True)


def test_license_and_os_are_descriptive_everywhere():
    trusted = {"id": "ab/b-c", "name": "x", "version": "1.0.0", "publisher": "ab", "risk_level": "tool", "runtime": "trusted",
               "scope": "shared", "tests": {"golden": "g/"}, "license": "Apache-2.0 OR MIT",
               "requires": {"os": ["windows"]}, "provides": {"engine": {"entry": "x.y:z", "periods": ["1d"]}}}
    assert validate(trusted) == []
    assert "license" in paths({**trusted, "license": "a b"})


def test_permission_helpers(tmp_path):
    assert is_network("network:qyapi.weixin.qq.com") and is_network("network:*.feishu.cn")
    assert not is_network("network:*") and not is_network("read:bars")
    assert needs_grant("network:a.com") and needs_grant("read:holdings") and not needs_grant("read:bars")
    assert permission_text("network:*.feishu.cn") == "连接网络：feishu.cn 及其子域名"
    assert permission_text("network:a.com") == "连接网络：a.com"
    assert permission_text("notify").startswith("给你发站内消息")
    import yaml
    (tmp_path / "manifest.yaml").write_text(yaml.safe_dump(LOCAL_PLUGIN, allow_unicode=True), encoding="utf-8")
    m = load_manifest(tmp_path, local=True)
    assert m.network == ["qyapi.weixin.qq.com", "*.example.com"]
    with pytest.raises(ValueError):
        load_manifest(tmp_path)                 # 平台默认不认
