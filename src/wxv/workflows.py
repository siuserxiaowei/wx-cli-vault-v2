from __future__ import annotations

import hashlib
import json
import pathlib
from collections import Counter
from typing import Any

from .adapter import WxCli
from .config import Settings
from .errors import WxvError
from .messages import rows, speaker_counts, truncated
from .redact import clean
from .report import write_private_file
from .rooms import members as read_members
from .tags import suggest


def _write_private(path: pathlib.Path, payload: Any) -> pathlib.Path:
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    return write_private_file(path, text)


def digest(
    wx: WxCli,
    chat: str,
    *,
    since: str,
    identifiers: bool = False,
    include_messages: bool = False,
) -> dict[str, Any]:
    payload = wx.query(chat, since=since, all_messages=True)
    messages = rows(payload)
    result: dict[str, Any] = {
        "chat": chat,
        "since": since,
        "message_count": len(messages),
        "speaker_counts": speaker_counts(messages),
        "tag_suggestions": suggest(messages),
        "truncated": truncated(payload, len(messages)),
    }
    if include_messages:
        result["messages"] = messages
    return clean(result, identifiers=identifiers)


def stats(wx: WxCli, chat: str, *, since: str) -> dict[str, Any]:
    payload = wx.query(chat, since=since, all_messages=True)
    messages = rows(payload)
    types = Counter(str(item.get("msg_type", item.get("type", "unknown"))) for item in messages)
    return {
        "chat": chat,
        "since": since,
        "message_count": len(messages),
        "type_counts": dict(types),
        "speaker_counts": speaker_counts(messages),
        "truncated": truncated(payload, len(messages)),
    }


def save_digest(settings: Settings, chat: str, result: dict[str, Any], *, identifiers: bool) -> pathlib.Path:
    safe_name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in chat)[:80]
    suffix = hashlib.sha256(chat.encode("utf-8")).hexdigest()[:10]
    if identifiers:
        safe_name = f"chat-{suffix}"
    else:
        safe_name = f"{safe_name or 'chat'}-{suffix}"
    return _write_private(settings.output_dir / f"{safe_name}.json", result)


def group_members(wx: WxCli, settings: Settings, group: str, *, identifiers: bool, refresh: bool = True) -> dict[str, Any]:
    if refresh:
        wx.refresh()
    paths = wx.paths()
    root_value = paths.get("cache_root")
    if not root_value:
        raise WxvError("wx-cli 没有提供 cache_root")
    root = pathlib.Path(str(root_value)).expanduser()
    return clean(read_members(root, group, account=settings.account), identifiers=identifiers)
