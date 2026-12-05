import io
import json
from pathlib import Path

import pytest

from atlas_examples_wecom_bot.push import content_of, key_of
from atlas_sdk.testing import Plugin

ROOT = Path(__file__).resolve().parents[1]
KEY = "0123abcd-4567-89ef-0123-456789abcdef"


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def sent(monkeypatch):
    calls = []

    def fake(req, timeout=0):
        calls.append(req)
        return _Resp(b'{"errcode": 0, "errmsg": "ok"}')
    monkeypatch.setattr("urllib.request.urlopen", fake)
    return calls


def test_send(sent):
    msg = {"title": "持仓提醒", "body": "贵州茅台 跌破 20 日线\n仅供参考，不构成投资建议", "url": "#/holdings",
           "source_name": "示例任务", "created_at": "2026-12-04T15:10:00+08:00"}
    assert Plugin(ROOT).notifier("wecom", {"key": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=" + KEY}, msg) == {"ok": True}
    req = sent[0]
    assert req.full_url.endswith("key=" + KEY)
    content = json.loads(req.data.decode("utf-8"))["markdown"]["content"]
    assert content.splitlines()[0] == "**持仓提醒**"
    assert "跌破 20 日线" in content and "#/holdings" not in content      # 本机地址在手机上打不开，不给链接
    assert "示例任务 · 12-04 15:10" in content


def test_errcode(monkeypatch):
    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=0: _Resp(b'{"errcode": 93000, "errmsg": "invalid webhook url"}'))
    with pytest.raises(RuntimeError, match="93000"):
        Plugin(ROOT).notifier("wecom", {"key": KEY}, {"title": "x"})


def test_key():
    assert key_of(KEY) == KEY
    with pytest.raises(ValueError):
        key_of("https://example.com/send?key=" + KEY)
    with pytest.raises(ValueError):
        key_of("")


def test_long_message_cut():
    c = content_of({"title": "长", "body": "很长的一行。" * 2000})
    assert len(c.encode("utf-8")) <= 4000 and c.endswith("……")
