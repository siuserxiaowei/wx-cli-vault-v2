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


def sender(message: dict[str, Any]) -> str:
    for key in ("sender", "talker", "from_username", "username", "display_name"):
        value = message.get(key)
        if value:
            return str(value)
    return "unknown"


def display_sender(message: dict[str, Any]) -> str:
    for key in ("sender_display_name", "talker_display_name", "display_name", "sender"):
        value = message.get(key)
        if value:
            return str(value)
    return sender(message)


def body(message: dict[str, Any]) -> str:
    for key in ("content", "text", "snippet", "summary"):
        value = message.get(key)
        if value is not None:
            return str(value)
    return ""


def speaker_counts(messages: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    counts = Counter(display_sender(item) for item in messages)
    return [{"speaker": name, "messages": count} for name, count in counts.most_common()]
