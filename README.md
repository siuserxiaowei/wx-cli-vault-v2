# wx-cli-vault-v2 (`wxv` 0.2.0 — 融合增强版)

一个 **100% 从零自研、零强制外部 Python 依赖** 的 macOS 微信本地数据只读工作流 CLI。把 [pandorafuture/wx-cli](https://github.com/pandorafuture/wx-cli) 当作外部底层引擎，复用同一套 `keys.toml` 与解密缓存（`~/Library/Caches/wx-cli/`），将 V1 工作流（新鲜度闸门、朋友圈、转账告警、精准待回复、收藏、图片 OCR）与 V2 架构（模块化、零版权包袱、证据化标签、飞书直出）全面融合，并新增面向销售/B2B 运营的 **`wxv followup`** 客户追问雷达。

## 核心能力（V1 + V2 融合）

- **`wxv followup`（客户追问雷达）**：
  - 双向扫描：**对方最后发言待回** + **我方发完报价/确认单/交付后静默 1–14 天**。
  - **强制深度上下文（≥25 条，默认 30 条）**：防止截断消息导致误判。
  - **自动朋友圈背调（`sns.db`）**：自动识别同行代购/开票广告与虚开发票请求，直接归入 `disqualified` 风险拦截池。
  - **自动转账风险穿透**：未收/24h 内即将过期/已退回未收转账自动置顶 `payment_risk`。
  - **精准降噪**：自动过滤我从未回复过的 `@openim` 机器人与 >20 人大群广告。
- **`wxv pending`（精准待办收件箱）**：私聊待回 + 群 `@我`/引用我/提到我/限流 `@所有人` + 转账告警 + 未领红包 + 未接来电；支持 `--since-last` 原子断点接续（取代原高噪音 `todo`）。
- **`wxv transfers`（多币种转账台账 + 24h 告警）**：按 `transferid` 去重，`Decimal` 分币种合计，自动忽略群内第三方互转、自动降级已被后续收款覆盖的旧过期转账，精准捕捉真实漏收款。
- **`wxv moments` / `unread` / `favorites` / `images`**：朋友圈（支持 `--risk-scan`）、未读汇总、收藏检索、基于 `packed_info_data` MD5 的聊天图片定位解码与免依赖 macOS Vision / Tesseract OCR。
- **`wxv freshness` / `members` / `stats` / `digest`**：精确比对 `.mtime` / `.wal_mtime` 标记自动增量刷新，支持 `--feishu` 一键生成飞书云文档、`-o/--output` 落盘 `0600` 私密文件、`--redact-identifiers` 脱敏。
- **底层兼容**：`wxv status`（支持 `--json` 与 `--redact-identifiers`）/ `wxv decode-image` / `wxv server` 封装或透传至 `wx-cli`；为严守只读与零密钥暴露原则，`wxv` 刻意不包含 `key` 子命令（密钥提取/写入请直接使用底层 `wx-cli key`）。

## 安全与隐私边界

- **只读原则**：不发送消息，不操作微信 UI，不修改源数据库（SQLite 强制 `?mode=ro` + `PRAGMA query_only=ON`）。
- **防 XXE / Zstd 炸弹**：XML 解析拒绝 `<!DOCTYPE`/`<!ENTITY` 与超限载荷；每条 zstd 帧独立实例化解压并限制 1MB 上限。
- **凭据脱敏**：始终隐藏 `aeskey`、`cdnurl`、`token`、`password`、`data_key`、64 位十六进制密钥等字段（含截断/转义引号形式）并清洗 `wx-cli` stderr；`--redact-identifiers` 额外脱敏 `wxid_*`、`*@chatroom`、`*@im.chatroom`、`*@openim`、`*@kefu.openim`、`gh_*`、`/msg/attach/<hash>`、手机号（含 `+86`/分隔符）与 `transfer_id`。
- **零真实数据入库**：所有测试均基于合成 JSON 与临时 SQLite，不接触真实微信数据。

## 安装与全局暴露（macOS）

### 方式一：一键安装全部（推荐：`wx-cli` + `wxv` 0.2.0 + Agent Skill）

```bash
mkdir -p ~/.agents/skills
git clone https://github.com/siuserxiaowei/wx-cli-vault.git ~/.agents/skills/wx-cli
cd ~/.agents/skills/wx-cli
bash install.sh
```

> 自动编译最新 `pandorafuture/wx-cli`、拉取并安装本仓库 `wxv 0.2.0` 到独立 `.venv`、软链 `~/.local/bin/wxv` 与 Agent Skill 目录，并跑通全部单元测试。详细上手指南见 [FRIEND_SETUP.md](https://github.com/siuserxiaowei/wx-cli-vault/blob/main/docs/FRIEND_SETUP.md)。

### 方式二：仅手动安装本仓库（已有 `wx-cli` 时）

1. 先确认外部依赖 `pandorafuture/wx-cli` 已安装且 `wx-cli status` 可用。
2. 创建隔离虚拟环境并软链 `wxv` 到 `~/.local/bin/wxv`（无需激活 venv，zsh、子 shell 与各类 AI Agent 可直接调用）：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
mkdir -p ~/.local/bin
ln -sfn "$(pwd)/.venv/bin/wxv" ~/.local/bin/wxv
wxv doctor --json
```

> Python 3.14+ 原生内置 `compression.zstd`，无需安装任何三方包；Python 3.11–3.13 如需读取压缩消息，可执行 `pip install -e '.[zstd]'`。

## 常用命令

```bash
# 客户追问雷达（完整上下文 + 朋友圈背调 + 转账风险）
wxv followup --since 14d --json
wxv followup --since 14d --redact-identifiers --feishu --title "客户跟进雷达"

# 精准待回复收件箱（支持 --since-last 断点接续）
wxv pending --since 48h --json
wxv pending --since-last --json

# 转账多币种台账 & 24h 漏收告警
wxv transfers --since 30d --alarm-only --json
wxv transfers --since 2026-01-01 --feishu --title "转账台账"

# 朋友圈背调 / 未读 / 收藏 / 群成员 / 图片 OCR
wxv moments --name "联系人" --risk-scan --json
wxv unread --json
wxv favorites --type article --query "关键词" --json
wxv members "群名" --json
wxv images "联系人" --since 7d --decode --ocr --json

# 刷新缓存 & 诊断（支持 --json 与 --redact-identifiers 置于子命令前后）
wxv freshness --json
wxv refresh
wxv doctor --json
```

## 测试

```bash
.venv/bin/python -m unittest discover -s tests -v
```
