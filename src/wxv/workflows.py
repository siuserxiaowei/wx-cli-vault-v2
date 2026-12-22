from __future__ import annotations

import json
import hashlib
import os
import pathlib
import stat
from collections import Counter
from typing import Any

from .adapter import WxCli
from .config import Settings
from .errors import WxvError
from .messages import rows, speaker_counts, truncated
from .redact import clean
from .rooms import members as read_members
from .tags import suggest


def _write_private(path: pathlib.Path, payload: Any) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(path, flags, stat.S_IRUSR | stat.S_IWUSR)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    return path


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


def save_todos(settings: Settings, result: dict[str, Any]) -> pathlib.Path:
    return _write_private(settings.output_dir / "todo-latest.json", result)


def group_members(wx: WxCli, settings: Settings, group: str, *, identifiers: bool, refresh: bool = True) -> dict[str, Any]:
    if refresh:
        wx.refresh()
    paths = wx.paths()
    root_value = paths.get("cache_root")
    if not root_value:
        raise WxvError("wx-cli 没有提供 cache_root")
    root = pathlib.Path(str(root_value)).expanduser()
    return clean(read_members(root, group), identifiers=identifiers)
