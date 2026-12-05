# 企业微信群机器人（推送渠道）

把股海星图的消息（插件定时任务的提醒等）推送到企业微信群。

用法：
1. 企业微信群里「添加群机器人」，复制它的 Webhook 地址；
2. 装这个插件（安装时同意联网 `qyapi.weixin.qq.com`）；
3. 「本机设置 · 消息推送」里把 Webhook 粘贴进去、保存、点「发测试消息」，群里收到就好了，再打开开关、选推哪些消息。

Webhook 是密钥：存在本机的密钥文件里（Windows 用当前用户的 DPAPI 加密），不进业务库和备份；别发给别人。

演示的写法：推送渠道的清单（`fields` 里 `secret` 类型的设置项）、声明联网域名 `network:qyapi.weixin.qq.com`、
发不出去抛错（错误里不带密钥）、测试里用 `monkeypatch` 换掉 `urlopen`，不真的发。

飞书、钉钉群机器人照这个写：换接口地址和消息格式，`permissions` 换成它们的域名（`open.feishu.cn`、`oapi.dingtalk.com`）。

许可证 MIT。
