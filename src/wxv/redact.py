from __future__ import annotations

import re
from typing import Any


HIDDEN = "[已脱敏]"
_ID = re.compile(
    r"(?i)(?<![\w])(?:wxid_[a-z0-9_-]+|[a-z0-9_.-]+@chatroom|[a-z0-9_.-]+@openim|gh_[a-z0-9_-]+)(?![\w])"
)
_SECRET_NAMES = (
    r"(?:newformat)?(?:aeskey|fileid)|"
    r"cdn(?:attach|thumb|video|midimg|bigimg|smallimg)?url|"
    r"(?:encrypt|decrypt|encryption|decryption|auth|access|api)[_-]?key|"
    r"(?:(?:access|refresh)[_-]?)?token|password|secret|salt|authorization|cookie|"
    r"data_key|enc_keys|image_key|filekey|encrypturl|secret_key"
)
_SECRET_KEY_RE = re.compile(rf"(?i)^(?:{_SECRET_NAMES})$")
_SECRET_QUOTED = re.compile(
    rf"(?i)([\"']?(?:{_SECRET_NAMES})[\"']?\s*[=:：]\s*)([\"'])(.*?)(\2)"
)
_SECRET_BARE = re.compile(
    rf"(?i)([\"']?(?:{_SECRET_NAMES})[\"']?\s*[=:：]\s*)([^\s,;&<>\"']+)"
)
_PHONE = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")


def mask_transfer_id(value: str | None, *, identifiers: bool) -> str | None:
    if not value or not identifiers:
        return value
    if len(value) <= 6:
        return HIDDEN
    return f"***{value[-4:]}"


def text(value: Any, *, identifiers: bool) -> Any:
    if not isinstance(value, str):
        return value
    value = _SECRET_QUOTED.sub(lambda m: f"{m.group(1)}{m.group(2)}{HIDDEN}{m.group(4)}", value)
    value = _SECRET_BARE.sub(lambda m: f"{m.group(1)}{HIDDEN}", value)
    if identifiers:
        value = _ID.sub(HIDDEN, value)
        value = _PHONE.sub(r"\1****\2", value)
    return value


def clean(value: Any, *, identifiers: bool = False) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            ks = str(k)
            if ks == "raw":
                continue
            if _SECRET_KEY_RE.match(ks) and v not in (None, "", False, True):
                out[ks] = HIDDEN
            elif identifiers and ks in {"transfer_id", "transferid"} and isinstance(v, str):
                out[ks] = mask_transfer_id(v, identifiers=True)
            else:
                out[ks] = clean(v, identifiers=identifiers)
        return out
    if isinstance(value, list):
        return [clean(v, identifiers=identifiers) for v in value]
    return text(value, identifiers=identifiers)
