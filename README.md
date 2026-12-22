# wx-cli-vault-v2

一个从零实现的 macOS 微信本地数据只读工作流层。它把 `wx-cli` 当作外部依赖，通过 JSON 子进程接口读取数据，再用本仓库自己的 Python 代码完成群成员整理、统计、摘要和联系人标签建议。

## 设计边界

- 只读取本机微信数据，不发送消息。
- 不修改微信源数据库，不写回微信联系人标签。
- 不在仓库中保存密钥、聊天记录或导出文件。
- 不绕过微信登录，不接收微信账号凭据。
- 标签命令只生成带证据和置信度的建议，最终由人工确认。

## 安装

先安装并配置外部依赖 [pandorafuture/wx-cli](https://github.com/pandorafuture/wx-cli)，确保 `wx-cli status` 可用。然后在本仓库目录执行：

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e .
wxv doctor
```

也可以通过 `WX_CLI_BIN=/path/to/wx-cli` 指定二进制路径。

## 常用命令

```bash
# 联系人和聊天
wxv contacts --search "关键词" --json
wxv query "联系人或群" --since 30d --all --json
wxv search "关键词" --since 30d --json
wxv timeline --since 24h --json

# 群成员、统计和摘要
wxv members "群名" --json
wxv members "群名" --no-refresh --json  # 明确使用现有解密缓存
wxv stats "群名" --since 30d --json
wxv digest "群名" --since 30d --json
wxv --redact-identifiers digest "群名" --since 30d --save --json

# 先刷新外部 CLI 的本地缓存
wxv refresh

# 扫描所有会话，找出可能未完成的回复、跟进和截止事项
wxv --redact-identifiers todo --since 30d --json
# 完整结果保存到本机，终端只显示统计
wxv --redact-identifiers todo --since 30d --max-messages 500000 --save --json
```

`members` 默认先请求 `wx-cli decrypt --incremental` 更新解密缓存，使用 `--no-refresh` 可以跳过。`--redact-identifiers` 会隐藏 `wxid` 和群 ID。涉及私聊时，优先使用脱敏输出，保存的文件默认写入用户缓存目录并设置为仅当前用户可读写。

## 联系人标签建议

`digest` 会基于消息中的公开讨论内容生成候选标签，例如 `AI工具`、`硬件与穿戴`、`出海与GEO` 和 `To B项目`。输出包含 `evidence`、`confidence` 和 `needs_review` 字段。规则是透明的，标签不能替代人工判断，也不会自动写回微信。

`todo` 会读取会话列表，再分页读取指定时间范围内的时间线。私聊重点识别“对方最后发言后尚未看到你的回复”，群聊重点识别明确的请求、跟进、确认动作和截止时间。它是候选筛选器，输出必须人工复核，不会声称已经完成真正的任务判断。`--max-messages` 可以控制扫描上限。

## 开发与测试

```bash
python3 -m unittest discover -s tests -v
```

测试使用合成 JSON 和临时 SQLite，不读取真实微信数据。

## 版权与来源

本仓库的工作流层、领域逻辑、文档和测试从零实现并由 `siuserxiaowei` 维护。`wx-cli` 是外部运行依赖，按其自身许可证处理。本仓库没有复制外部仓库的源文件。
