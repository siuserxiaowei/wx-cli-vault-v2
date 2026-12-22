from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from .messages import body, display_sender, rows


URGENT = ("截止", "今天", "现在", "马上", "尽快", "明天", "本周", "下周")
ACTION = (
    "麻烦",
    "记得",
    "跟进",
    "确认",
    "发我",
    "给我",
    "看一下",
    "处理",
    "安排",
    "对接",
    "提交",
    "报名",
    "需要你",
    "能否",
    "可以吗",
    "什么时候",
)
TEXT_TYPES = {"1", "49", "10000", "0"}
DIRECT_REQUESTS = ("麻烦", "记得", "跟进", "发我", "看一下", "处理", "安排", "对接", "提交", "能否", "可以吗", "什么时候")
EXPLICIT_REQUESTS = (
    "请确认",
    "请回复",
    "请发",
    "请提交",
    "请报名",
    "请看",
    "请安排",
    "请跟进",
    "请处理",
    "确认一下",
    "帮忙确认",
    "需要确认",
    "报名截止",
)


def _sequence(message: dict[str, Any]) -> int:
    for key in ("sort_seq", "create_time", "server_id"):
        try:
            return int(message.get(key) or 0)
        except (TypeError, ValueError):
            continue
    return 0


def _incoming(message: dict[str, Any]) -> bool:
    return str(message.get("direction", "")).lower() in {"incoming", "in", "received"}


def _snippet(message: dict[str, Any], limit: int = 240) -> str:
    value = re.sub(r"\s+", " ", body(message)).strip()
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _candidate(message: dict[str, Any], *, chat: dict[str, Any], source: str, base_score: int = 0) -> dict[str, Any] | None:
    content = body(message)
    if not content or str(message.get("msg_type", "1")) not in TEXT_TYPES:
        return None
    urgent = [word for word in URGENT if word in content]
    actions = [word for word in ACTION if word in content]
    question = "？" in content or "?" in content
    score = base_score + len(urgent) * 3 + len(actions) * 2 + (1 if question else 0)
    if score <= 0:
        return None
    reason = "、".join(dict.fromkeys([*urgent, *actions]))
    return {
        "chat": chat.get("display_name") or chat.get("username"),
        "chat_id": chat.get("username"),
        "sender": display_sender(message),
        "source": source,
        "score": score,
        "reason": reason or "对方最后发言后尚未看到你的回复",
        "suggested_action": "阅读原消息，确认是否需要回复、跟进或设定截止时间",
        "create_time": message.get("create_time"),
        "sort_seq": message.get("sort_seq"),
        "evidence": _snippet(message),
    }


def _is_group_request(content: str) -> bool:
    if any(phrase in content for phrase in EXPLICIT_REQUESTS):
        return True
    question = "？" in content or "?" in content
    urgent = any(word in content for word in URGENT)
    direct = any(phrase in content for phrase in DIRECT_REQUESTS)
    if direct and (question or urgent or "请" in content):
        return True
    return "给我" in content and (question or "请" in content)


def scan_sessions(
    wx: Any,
    *,
    since: str = "30d",
    max_sessions: int = 20_000,
    per_chat: int = 120,
    max_messages: int = 100_000,
) -> dict[str, Any]:
    session_payload = wx.sessions(limit=max_sessions, all_sessions=True)
    sessions = rows(session_payload)[:max_sessions]
    session_by_id = {str(item.get("username")): item for item in sessions if item.get("username")}
    timeline: list[dict[str, Any]] = []
    offset = 0
    page_size = 20_000
    truncated = False
    while len(timeline) < max_messages:
        requested = min(page_size, max_messages - len(timeline))
        page = rows(wx.timeline(since=since, limit=requested, offset=offset))
        timeline.extend(page)
        if len(page) < requested:
            break
        offset += len(page)
        if len(timeline) >= max_messages:
            truncated = True
            break
    by_chat: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for message in timeline:
        chat_id = str(message.get("talker") or message.get("chat") or "")
        if chat_id:
            by_chat[chat_id].append(message)
    todos: list[dict[str, Any]] = []
    for username, messages in by_chat.items():
        chat = session_by_id.get(
            username,
            {"username": username, "display_name": messages[0].get("talker_display_name")},
        )
        messages.sort(key=_sequence)
        if "@chatroom" not in username:
            incoming = [message for message in messages if _incoming(message)]
            outgoing = [message for message in messages if not _incoming(message)]
            if incoming and (not outgoing or _sequence(incoming[-1]) > _sequence(outgoing[-1])):
                item = _candidate(incoming[-1], chat=chat, source="private_pending", base_score=4)
                if item:
                    todos.append(item)
        else:
            for message in messages:
                if not _is_group_request(body(message)):
                    continue
                item = _candidate(message, chat=chat, source="group_request")
                if item:
                    todos.append(item)
    todos.sort(key=lambda item: (int(item.get("score", 0)), int(item.get("sort_seq") or 0)), reverse=True)
    return {
        "since": since,
        "scanned_sessions": len(sessions),
        "scanned_messages": len(timeline),
        "todo_count": len(todos),
        "todos": todos,
        "truncated": truncated,
        "errors": [],
    }
