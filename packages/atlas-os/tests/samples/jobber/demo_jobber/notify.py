import json
import os
import tempfile


def send(ctx, message):
    """推送渠道：把消息写到系统临时目录里的文件（测试看文件内容）。"""
    if ctx.params.get("token") != "s3cret":
        raise RuntimeError("密钥不对")
    with open(os.path.join(tempfile.gettempdir(), ctx.params["name"]), "a", encoding="utf-8") as f:
        f.write(json.dumps(message, ensure_ascii=False) + "\n")
    return {"ok": True}
