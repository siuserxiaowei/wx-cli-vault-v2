from __future__ import annotations

import re
from typing import Any


HIDDEN = "[已脱敏]"
_ID = re.compile(
    r"(?i)(?<![A-Za-z0-9_.-])"
    r"(?:wxid_[a-z0-9_-]+|[a-z0-9_.-]+@(?:im\.)?chatroom|[a-z0-9_.-]+@(?:kefu\.)?openim|gh_[a-z0-9_-]+)"
    r"(?![A-Za-z0-9_.-])"
)
_ATTACH_HASH = re.compile(r"(?i)(/msg/attach/)[0-9a-f]{32}(?=/|$)")
_SECRET_NAMES = (
    r"(?:newformat)?(?:aeskey|fileid)|"
    r"cdn(?:attach|thumb|video|midimg|bigimg|smallimg)?url|"
    r"(?:encrypt|decrypt|encryption|decryption|auth|access|api|raw|master|db|sqlcipher)[_-]?key|"
    r"(?:(?:access|refresh)[_-]?)?token|password|secret|salt|authorization|cookie|"
    r"data_key|enc_keys|image_key|filekey|encrypturl|secret_key"
)
_SECRET_KEY_RE = re.compile(rf"(?i)^(?:{_SECRET_NAMES})$")
# Match escaped quoted secrets (closed or truncated), e.g. \"secret\" or \"secret]
_SECRET_ESCAPED = re.compile(
    rf'(?i)((?:\\?["\'])?(?:{_SECRET_NAMES})(?:\\?["\'])?\s*[=:：]\s*)(\\"|\\\')(?:(.*?)\2|([^\s,;&<>\]}}]*))'
)
# Match normal quoted secrets (closed or truncated), e.g. "secret" or "secret]
_SECRET_QUOTED = re.compile(
    rf'(?i)(["\']?(?:{_SECRET_NAMES})["\']?\s*[=:：]\s*)(["\'])(?:(.*?)\2|([^\s,;&<>\]}}"\']*))'
)
# Match bare secret values, e.g. aeskey=0123456789abcdef
_SECRET_BARE = re.compile(
    rf'(?i)(["\']?(?:{_SECRET_NAMES})["\']?\s*[=:：]\s*)(?![\\"\']|\[已脱敏\])([^\s,;&<>\]}}"\']+)'
)
# Defense-in-depth for 64-hex SQLCipher keys printed next to key labels
_HEX64_SECRET = re.compile(r'(?i)((?:key|cipher|secret)\s*[=:：\s]\s*["\']?)[0-9a-f]{64}(["\']?)')
_PHONE = re.compile(r"(?<!\d)(?:\+?86[\s-]?)?(1[3-9]\d)[\s-]?\d{4}[\s-]?(\d{4})(?!\d)")


def mask_transfer_id(value: str | None, *, identifiers: bool) -> str | None:
    if not value or not identifiers:
        return value
    if len(value) <= 6:
        return HIDDEN
    return f"***{value[-4:]}"


def _replace_quoted(m: re.Match[str]) -> str:
    if m.group(3) is not None:
        return f"{m.group(1)}{m.group(2)}{HIDDEN}{m.group(2)}"
    return f"{m.group(1)}{m.group(2)}{HIDDEN}"


def text(value: Any, *, identifiers: bool) -> Any:
    if not isinstance(value, str):
        return value
    value = _SECRET_ESCAPED.sub(_replace_quoted, value)
    value = _SECRET_QUOTED.sub(_replace_quoted, value)
    value = _SECRET_BARE.sub(lambda m: f"{m.group(1)}{HIDDEN}", value)
    value = _HEX64_SECRET.sub(lambda m: f"{m.group(1)}{HIDDEN}{m.group(2)}", value)
    if identifiers:
        value = _ID.sub(HIDDEN, value)
        value = _ATTACH_HASH.sub(rf"\1{HIDDEN}", value)
        value = _PHONE.sub(r"\1****\2", value)
    return value


_ID_KEYS = {
    "chat_id",
    "username",
    "user_name",
    "talker",
    "account_dir",
    "me_wxid",
    "owner",
    "alias",
    "sender_username",
    "from_username",
    "fromusr",
    "payer_username",
    "receiver_username",
}
_TRANSFER_ID_KEYS = {
    "transfer_id",
    "transferid",
    "transcationid",
    "transaction_id",
}
_DISPLAY_FALLBACK_KEYS = {
    "chat",
    "display_name",
    "short_name",
    "counterparty",
    "sender",
    "last_message_sender",
    "from",
    "source",
}


def _clean_inner(value: Any, *, identifiers: bool, known_ids: frozenset[str]) -> Any:
    if isinstance(value, dict):
        local_ids = set(known_ids)
        if identifiers:
            for k, v in value.items():
                if str(k) in _ID_KEYS and isinstance(v, str) and v:
                    local_ids.add(v)
        next_known = frozenset(local_ids)
        out: dict[str, Any] = {}
        for k, v in value.items():
            ks = str(k)
            if ks == "raw":
                continue
            if _SECRET_KEY_RE.match(ks) and v not in (None, "", False, True):
                out[ks] = HIDDEN
            elif identifiers and ks in _TRANSFER_ID_KEYS and isinstance(v, str):
                out[ks] = mask_transfer_id(v, identifiers=True)
            elif identifiers and ks in _ID_KEYS and isinstance(v, str) and v:
                out[ks] = HIDDEN
            elif identifiers and ks == "chats" and isinstance(v, list):
                out[ks] = [HIDDEN if isinstance(item, str) else _clean_inner(item, identifiers=True, known_ids=next_known) for item in v]
            elif identifiers and ks in _DISPLAY_FALLBACK_KEYS and isinstance(v, str) and v in next_known:
                out[ks] = HIDDEN
            else:
                out[ks] = _clean_inner(v, identifiers=identifiers, known_ids=next_known)
        return out
    if isinstance(value, list):
        return [_clean_inner(v, identifiers=identifiers, known_ids=known_ids) for v in value]
    return text(value, identifiers=identifiers)


def clean(value: Any, *, identifiers: bool = False) -> Any:
    return _clean_inner(value, identifiers=identifiers, known_ids=frozenset())
