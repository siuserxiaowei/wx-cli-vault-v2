from __future__ import annotations

import datetime
import json
import os
import pathlib
import stat
import subprocess
import tempfile
from typing import Any

from .errors import ExternalCommandError


def _escape(value: Any) -> str:
    text = str(value if value is not None else "")
    for old, new in (
        ("\\", "\\\\"),
        ("`", "\\`"),
        ("*", "\\*"),
        ("_", "\\_"),
        ("[", "\\["),
        ("]", "\\]"),
        ("$", "\\$"),
        ("~", "\\~"),
        ("<", "\\<"),
        ("|", "\\|"),
    ):
        text = text.replace(old, new)
    return text.replace("\n", " ")


def _time(value: Any) -> str:
    try:
        return datetime.datetime.fromtimestamp(int(value)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def write_private_file(path: pathlib.Path, content: str) -> pathlib.Path:
    """Write sensitive report/JSON atomically with strict 0600 permissions using an unpredictable temp file."""
    if path.exists() and path.is_dir():
        raise IsADirectoryError(f"输出路径是目录而非文件：{path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8", errors="replace")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = pathlib.Path(tmp_name)
    try:
        os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(data)
        os.replace(tmp_path, path)
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path


def todo_markdown(result: dict[str, Any], *, title: str, limit: int | None = None) -> str:
    items = sorted(
        result.get("todos", []),
        key=lambda item: (-int(item.get("score", 0)), -int(item.get("sort_seq") or 0)),
    )
    if limit is not None:
        items = items[:limit]
    lines = [
        f"# {_escape(title)}",
        "",
        f"扫描范围：{_escape(result.get('since'))}　会话：{result.get('scanned_sessions')}　消息：{result.get('scanned_messages')}　候选：{result.get('todo_count')}　截断：{'是' if result.get('truncated') else '否'}",
        "",
        "以下条目是基于消息信号生成的待办候选，请结合上下文确认是否与你有关、是否已经完成，以及下一步动作。",
        "",
    ]
    for index, item in enumerate(items, 1):
        lines.extend(
            [
                f"## {index}. [{item.get('score', 0)}] {_escape(item.get('chat'))}",
                f"- 类型：{_escape(item.get('source'))}　发送人：{_escape(item.get('sender'))}　时间：{_time(item.get('create_time'))}",
                f"- 信号：{_escape(item.get('reason'))}",
                f"- 建议：{_escape(item.get('suggested_action'))}",
                f"- 证据：{_escape(item.get('evidence'))}",
                "",
            ]
        )
    return "\n".join(lines)


def pending_markdown(result: dict[str, Any], *, title: str) -> str:
    win = result.get("window") or {}
    s = result.get("summary") or {}
    money = result.get("money") or {}
    lines = [
        f"# {_escape(title)}",
        "",
        f"> 窗口：{_escape(win.get('since_text', ''))} → {_escape(win.get('until_text', ''))} ｜ "
        f"资金告警 **{s.get('money_alarm', 0)}** ｜ 私聊待回 **{s.get('private_pending', 0)}**（新 {s.get('private_pending_new', 0)}） ｜ "
        f"@我 **{s.get('groups_at_me', 0)}** ｜ 引用我 **{s.get('groups_quote_me', 0)}** ｜ "
        f"提到我 **{s.get('groups_name_mention', 0)}** ｜ 未接来电 **{s.get('missed_calls', 0)}**",
        f"> 已自动过滤：企微机器人 {s.get('filtered_openim_bots', 0)} 个 ｜ 系统/公众号 {s.get('filtered_system_accounts', 0)} 个",
        "",
    ]

    alarms = money.get("alarm") or []
    if alarms:
        lines.extend(["## 0. 资金告警（优先处理）", "| 状态 | 会话 | 金额 | 备注 | 发起 / 截止 | 建议 |", "| --- | --- | --- | --- | --- | --- |"])
        for a in alarms:
            lines.append(
                f"| {_escape(a.get('status'))} | {_escape(a.get('chat'))} | {_escape(a.get('amount_display'))} | "
                f"{_escape(a.get('memo'))} | {_escape(a.get('sent_at'))} → {_escape(a.get('expires_at'))} | {_escape(a.get('action_hint'))} |"
            )
        lines.append("")

    priv = result.get("private_pending") or []
    lines.append(f"## 1. 私聊待回复（{len(priv)}）")
    for idx, p in enumerate(priv, 1):
        tag = " `[客套/表情]`" if p.get("low_signal") else (" `[新]`" if p.get("new_in_window") else "")
        last_txt = p["messages"][-1]["text"] if p.get("messages") else ""
        lines.append(
            f"- **{idx}. {_escape(p.get('chat'))}**{tag}（{_escape(p.get('last_time'))} · 待回 {p.get('waiting_count', 0)} 条）：{_escape(last_txt)}"
        )
    lines.append("")

    groups = result.get("groups") or {}
    for label, key in (("2. 群内 @我", "at_me"), ("3. 群内引用我", "quote_me"), ("4. 群内提到我", "name_mention"), ("5. @所有人", "at_all")):
        items = groups.get(key) or []
        if not items:
            continue
        lines.append(f"## {label}（{len(items)}）")
        for it in items:
            replied = "已回复" if it.get("you_replied_after") else "待处理"
            lines.append(
                f"- **{_escape(it.get('chat'))}** · {_escape(it.get('sender'))}（{_escape(it.get('time'))} · {replied}）：{_escape(it.get('text'))}"
            )
        lines.append("")

    calls = result.get("missed_calls") or []
    if calls:
        lines.append(f"## 6. 未接来电（{len(calls)}）")
        for c in calls:
            flag = "后续已联系" if c.get("you_contacted_after") else "未回联"
            lines.append(f"- **{_escape(c.get('chat'))}**（{_escape(c.get('time'))} · {flag}）")
        lines.append("")

    return "\n".join(lines)


def followup_markdown(result: dict[str, Any], *, title: str) -> str:
    s = result.get("summary") or {}
    cfg = result.get("config") or {}
    by = s.get("by_stage") or {}
    mby = s.get("matched_by_stage") or by
    trunc_note = f"（已按阶段均衡展示 {s.get('leads_total', 0)}/{s.get('leads_matched_total', s.get('leads_total', 0))}，看全量请加大 --limit 或加 --stage）" if s.get("truncated") else ""
    lines = [
        f"# {_escape(title)}",
        "",
        f"> 口径：静默 {cfg.get('silent_min_days')}–{cfg.get('silent_max_days')} 天 ｜ "
        f"上下文 ≥{cfg.get('context_msgs')} 条/会话 ｜ 朋友圈背调：近 {cfg.get('moments_days')} 天",
        f"> 预过滤：企微机器人 {s.get('filtered_openim_bots', 0)} ｜ >{cfg.get('max_group_members', 20)}人大群 {s.get('filtered_large_groups', 0)} ｜ "
        f"深度扫描：{s.get('scanned_chats', 0)} → 低信号/非商机跳过 {s.get('skipped_low_signal', 0)} → **有效跟进 {s.get('leads_total', 0)}**{trunc_note}（风控排除 {s.get('disqualified_total', 0)}）",
        "",
        "| 阶段 | 展示 / 命中总数 |",
        "| --- | ---: |",
        f"| payment_risk（支付/漏收风险） | {by.get('payment_risk', 0)} / {mby.get('payment_risk', 0)} |",
        f"| awaiting_reply（对方等待回复） | {by.get('awaiting_reply', 0)} / {mby.get('awaiting_reply', 0)} |",
        f"| proposal_sent_silent（发报价/确认单后静默） | {by.get('proposal_sent_silent', 0)} / {mby.get('proposal_sent_silent', 0)} |",
        f"| warm_silent（商机沟通后静默 1–7 天） | {by.get('warm_silent', 0)} / {mby.get('warm_silent', 0)} |",
        f"| delivered_silent（已交付待续费/回访） | {by.get('delivered_silent', 0)} / {mby.get('delivered_silent', 0)} |",
        f"| cold_silent（商机沟通后静默 8–14 天） | {by.get('cold_silent', 0)} / {mby.get('cold_silent', 0)} |",
        f"| disqualified（风控拦截/虚开/同行/拒绝） | {by.get('disqualified', 0)} / {mby.get('disqualified', 0)} |",
        "",
    ]

    stage_titles = [
        ("payment_risk", "1. 支付与漏收风险（payment_risk）"),
        ("awaiting_reply", "2. 对方最后发言待回（awaiting_reply）"),
        ("proposal_sent_silent", "3. 已发报价/确认单后静默（proposal_sent_silent）"),
        ("warm_silent", "4. 温和静默商机（warm_silent）"),
        ("delivered_silent", "5. 已交付回访/续费池（delivered_silent）"),
        ("cold_silent", "6. 较久静默商机（cold_silent）"),
    ]
    leads = result.get("leads") or []
    for st, heading in stage_titles:
        bucket = [x for x in leads if x.get("stage") == st]
        if not bucket:
            continue
        lines.append(f"## {heading}（{len(bucket)}）")
        for item in bucket:
            mc = item.get("moments_check") or {}
            m_note = f"朋友圈近{mc.get('window_days', 30)}天检查 {mc.get('posts_checked', 0)} 条"
            if mc.get("red_flags"):
                m_note += "（含风险标记）"
            sigs = "、".join(sig["code"] for sig in item.get("commercial_signals") or [])
            lines.extend(
                [
                    f"### [{item.get('score', 0)}] {_escape(item.get('chat'))} · 静默 {item.get('silent_days')} 天 · {_escape(item.get('chat_type'))}",
                    f"- **最后消息**（{_escape(item.get('last_message_sender'))} · {_escape(item.get('last_message_time'))}）：{_escape(item.get('last_message_text'))}",
                    f"- **商业信号**：{_escape(sigs or '无')} ｜ **背调**：{_escape(m_note)}",
                    f"- **建议动作**：{_escape(item.get('suggested_action'))}",
                    "",
                ]
            )

    disq = result.get("disqualified") or []
    if disq:
        lines.extend(["## 6. 风控排除清单（disqualified，默认留底供复核）", "| 对象 | 风险标签 | 证据 |", "| --- | --- | --- |"])
        for d in disq:
            flags = "、".join(sorted({f["code"] for f in d.get("risk_flags") or []}))
            ev = "；".join(f.get("evidence", "")[:70] for f in (d.get("risk_flags") or [])[:2])
            lines.append(f"| {_escape(d.get('chat'))} | {_escape(flags)} | {_escape(ev)} |")
        lines.append("")

    return "\n".join(lines)


def transfers_markdown(result: dict[str, Any], *, title: str) -> str:
    t = result.get("totals") or {}
    s = result.get("summary") or {}
    lines = [
        f"# {_escape(title)}",
        "",
        f"> {_escape(result.get('scope_note', ''))}",
        f"> 多币种分计（不跨币种换算）：转入 **{_escape(t.get('in_display', '0'))}** ｜ 转出 **{_escape(t.get('out_display', '0'))}** ｜ 净额 **{_escape(t.get('net_display', '0'))}**",
        "",
    ]
    alarms = result.get("alarms") or []
    if alarms:
        lines.extend(["## 紧急告警（24h 内到期 / 已过期未收 / 已退回未收）", "| 状态 | 会话 | 金额 | 备注 | 发起 | 截止 | 建议 |", "| --- | --- | --- | --- | --- | --- | --- |"])
        for a in alarms:
            lines.append(
                f"| {_escape(a.get('status'))} | {_escape(a.get('chat'))} | {_escape(a.get('amount_display'))} | "
                f"{_escape(a.get('memo'))} | {_escape(a.get('sent_at'))} | {_escape(a.get('expires_at'))} | {_escape(a.get('action_hint'))} |"
            )
        lines.append("")
    recs = result.get("records") or []
    lines.extend([f"## 转账明细（{s.get('total_records', len(recs))} 笔）", "| 时间 | 状态 | 方向 | 会话 | 金额 | 备注 |", "| --- | --- | --- | --- | --- | --- |"])
    for r in recs[:100]:
        lines.append(
            f"| {_escape(r.get('sent_at'))} | {_escape(r.get('status'))} | {_escape(r.get('direction'))} | "
            f"{_escape(r.get('chat'))} | {_escape(r.get('amount_display'))} | {_escape(r.get('memo'))} |"
        )
    lines.append("")
    return "\n".join(lines)


def render_markdown(command: str, result: dict[str, Any], *, title: str) -> str:
    if command == "pending":
        return pending_markdown(result, title=title)
    if command == "followup":
        return followup_markdown(result, title=title)
    if command == "transfers":
        return transfers_markdown(result, title=title)
    if command == "todo":
        return todo_markdown(result, title=title)
    return f"# {_escape(title)}\n\n```json\n{json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)}\n```\n"


def create_feishu_doc(markdown: str, *, title: str, parent_token: str | None = None) -> dict[str, Any]:
    command = [
        "lark-cli",
        "docs",
        "+create",
        "--as",
        "user",
        "--doc-format",
        "markdown",
        "--title",
        title,
        "--content",
        "-",
    ]
    if parent_token:
        command.extend(["--parent-token", parent_token])
    try:
        proc = subprocess.run(command, input=markdown, capture_output=True, text=True, check=False, timeout=180)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise ExternalCommandError("找不到 lark-cli，或飞书文档创建超时") from exc
    if proc.returncode:
        raise ExternalCommandError(f"飞书文档创建失败：{(proc.stderr or proc.stdout)[-1200:]}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ExternalCommandError("lark-cli 没有返回合法 JSON") from exc
