from __future__ import annotations

import datetime
import json
import subprocess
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
    except (TypeError, ValueError, OSError):
        return ""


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


def create_feishu_doc(markdown: str, *, title: str) -> dict[str, Any]:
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
