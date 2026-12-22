from __future__ import annotations

import re
from typing import Any


HIDDEN = "[已脱敏]"
_ID = re.compile(r"(?i)(?<![\w])(?:wxid_[a-z0-9_-]+|[a-z0-9_-]+@chatroom)(?![\w])")
_SECRET_NAMES = r"aeskey|cdnurl|token|password|secret|authorization|cookie"
_SECRET_QUOTED = re.compile(
    rf"(?i)([\"']?(?:{_SECRET_NAMES})[\"']?\s*[=:：]\s*)([\"'])(.*?)(\2)"
)
_SECRET_BARE = re.compile(
    rf"(?i)([\"']?(?:{_SECRET_NAMES})[\"']?\s*[=:：]\s*)([^\s,;&]+)"
)


def text(value: Any, *, identifiers: bool) -> Any:
    if not isinstance(value, str):
        return value
    value = _SECRET_QUOTED.sub(lambda m: f"{m.group(1)}{m.group(2)}{HIDDEN}{m.group(4)}", value)
    value = _SECRET_BARE.sub(lambda m: f"{m.group(1)}{HIDDEN}", value)
    if identifiers:
        value = _ID.sub(HIDDEN, value)
    return value


def clean(value: Any, *, identifiers: bool = False) -> Any:
    if isinstance(value, dict):
        return {str(k): clean(v, identifiers=identifiers) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v, identifiers=identifiers) for v in value]
    return text(value, identifiers=identifiers)
