from __future__ import annotations

from collections import Counter
from typing import Any, Iterable


def rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for key in ("items", "messages", "results", "rows", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
    return []


def truncated(payload: Any, count: int) -> bool:
    if isinstance(payload, dict):
        paging = payload.get("paging")
        if isinstance(paging, dict) and any(paging.get(key) for key in ("has_more", "hasMore", "next_offset", "nextOffset")):
            return True
    return count >= 20_000


def _is_clean_sender(value: str) -> bool:
    s = value.strip()
    if not s or len(s) > 120:
        return False
    if "<" in s or "<?xml" in s.lower() or "\n" in s:
        return False
    return True


def sender(message: dict[str, Any]) -> str:
    for key in ("sender", "talker", "from_username", "username", "display_name"):
        value = message.get(key)
        if value and _is_clean_sender(str(value)):
            return str(value).strip()
    if str(message.get("direction", "")).lower() in {"outgoing", "out", "sent"}:
        return "me"
    return "unknown"


def display_sender(message: dict[str, Any]) -> str:
    for key in ("sender_display_name", "talker_display_name", "display_name", "sender"):
        value = message.get(key)
        if value and _is_clean_sender(str(value)):
            val = str(value).strip()
            if "@chatroom" in val and str(message.get("msg_type", "")) in {"10000", "10002"}:
                return "system"
            return val
    return sender(message)


def body(message: dict[str, Any]) -> str:
    for key in ("content", "text", "snippet", "summary"):
        value = message.get(key)
        if value is not None:
            return str(value)
    return ""


def speaker_counts(messages: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    counts = Counter()
    for item in messages:
        if str(item.get("msg_type", "")) in {"10000", "10002"}:
            continue
        name = display_sender(item)
        if name == "system":
            continue
        counts[name] += 1
    return [{"speaker": name, "messages": count} for name, count in counts.most_common()]
