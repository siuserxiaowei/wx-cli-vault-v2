from __future__ import annotations

import html
import io
import re
import xml.etree.ElementTree as ET
from typing import Any

from .redact import text as redact_text

try:
    from compression import zstd as _stdlib_zstd  # Python 3.14+
except ImportError:  # pragma: no cover
    _stdlib_zstd = None

try:
    import zstandard as _zstandard  # Optional fallback for Python 3.11-3.13
except ImportError:  # pragma: no cover
    _zstandard = None

_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_MAX_DECOMPRESSED_BYTES = 1_048_576
_MAX_XML_CHARS = 1_000_000
_UNSAFE_XML = re.compile(r"(?i)<!\s*(?:DOCTYPE|ENTITY|ELEMENT|ATTLIST)\b")
_ILLEGAL_XML_C0 = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_XML_TAG_STRIP = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")

TRANSFER_SUBTYPE = 2000
RED_PACKET_SUBTYPE = 2001
QUOTE_SUBTYPE = 57
FILE_SUBTYPE = 6
LINK_SUBTYPES = {5, 33, 36, 51, 53}


def _sanitize_utf8(text: str) -> str:
    """Replace lone UTF-16 surrogates so JSON/file UTF-8 encoding never fails."""
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8", errors="replace").decode("utf-8")


def decode_blob(value: Any) -> str:
    """Safely decode string or bounded (single/multi-frame) zstd-compressed bytes from WeChat SQLite."""
    if value is None:
        return ""
    if isinstance(value, str):
        return _sanitize_utf8(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        if raw.startswith(_ZSTD_MAGIC):
            if _stdlib_zstd is not None:
                try:
                    # ZstdFile streams across multi-frame zstd payloads while bounding output size
                    with _stdlib_zstd.ZstdFile(io.BytesIO(raw)) as zf:
                        out = zf.read(_MAX_DECOMPRESSED_BYTES + 1)
                    if len(out) > _MAX_DECOMPRESSED_BYTES:
                        return "[压缩消息超过安全上限]"
                    raw = out
                except Exception:
                    return "[压缩消息无法解码]"
            elif _zstandard is not None:
                try:
                    with _zstandard.ZstdDecompressor().stream_reader(io.BytesIO(raw)) as reader:
                        out = reader.read(_MAX_DECOMPRESSED_BYTES + 1)
                    if len(out) > _MAX_DECOMPRESSED_BYTES:
                        return "[压缩消息超过安全上限]"
                    raw = out
                except Exception:
                    return "[压缩消息无法解码]"
            else:
                return "[压缩消息无法解码]"
        return _sanitize_utf8(raw.decode("utf-8", errors="replace"))
    return _sanitize_utf8(str(value))


def parse_xml_safe(xml_text: str) -> ET.Element | None:
    """Parse XML safely while rejecting DTD/ENTITY (including C0-obfuscated) and oversized payloads."""
    if not xml_text or "<" not in xml_text:
        return None
    # Strip illegal XML C0 control bytes BEFORE security & size checks so `\x00` cannot split DOCTYPE/ENTITY
    cleaned = _ILLEGAL_XML_C0.sub("", xml_text)
    if len(cleaned) > _MAX_XML_CHARS:
        return None
    if _UNSAFE_XML.search(cleaned):
        return None
    start = cleaned.find("<")
    if start < 0:
        return None
    candidate = cleaned[start:].strip()
    try:
        return ET.fromstring(candidate)
    except ET.ParseError:
        return None


def xml_text(root: ET.Element | None, path: str) -> str:
    if root is None:
        return ""
    elem = root.find(path)
    if elem is None or elem.text is None:
        return ""
    return elem.text.strip()


def split_local_type(local_type: int) -> tuple[int, int]:
    """Return (base_type, sub_type) from WeChat v4 packed local_type."""
    try:
        val = int(local_type)
    except (TypeError, ValueError):
        return 0, 0
    return val & 0xFFFFFFFF, val >> 32


def strip_group_prefix(raw_text: str, is_group: bool) -> tuple[str | None, str]:
    """Extract leading `sender_username:\\n` prefix from group messages."""
    if not is_group or ":\n" not in raw_text:
        return None, raw_text
    prefix, rest = raw_text.split(":\n", 1)
    if prefix and len(prefix) <= 80 and " " not in prefix and "<" not in prefix:
        return prefix.strip(), rest
    return None, raw_text


def extract_transfer_info(raw_text: str) -> dict[str, str] | None:
    """Extract structured wcpayinfo fields from a WeChat transfer XML message."""
    root = parse_xml_safe(raw_text)
    if root is None:
        return None
    info = root.find(".//wcpayinfo")
    if info is None:
        return None
    data = {
        "paysubtype": xml_text(info, "paysubtype"),
        "feedesc": xml_text(info, "feedesc"),
        "transferid": xml_text(info, "transferid"),
        "transcationid": xml_text(info, "transcationid"),
        "invalidtime": xml_text(info, "invalidtime"),
        "begintransfertime": xml_text(info, "begintransfertime"),
        "pay_memo": xml_text(info, "pay_memo"),
        "receiver_username": xml_text(info, "receiver_username"),
        "payer_username": xml_text(info, "payer_username"),
    }
    if not data["paysubtype"] and not data["feedesc"] and not data["transferid"]:
        return None
    return data


def extract_quote_info(raw_text: str) -> dict[str, str] | None:
    """Extract reply text and referenced message metadata from subtype-57 quote XML."""
    root = parse_xml_safe(raw_text)
    if root is None:
        return None
    appmsg = root.find(".//appmsg")
    if appmsg is None:
        return None
    refer = appmsg.find("refermsg")
    if refer is None:
        return None
    return {
        "reply": xml_text(appmsg, "title"),
        "ref_from": xml_text(refer, "fromusr"),
        "ref_display": xml_text(refer, "displayname"),
        "ref_content": xml_text(refer, "content"),
        "ref_svrid": xml_text(refer, "svrid"),
    }


def _render_refer_content(raw_ref: str) -> str:
    """Safely render quoted message content without leaking raw XML or partial aeskey attributes."""
    if not raw_ref:
        return ""
    text = html.unescape(raw_ref).strip()
    _, text = strip_group_prefix(text, True)
    text = text.strip()
    if "<" in text and any(tag in text.lower() for tag in ("<msg", "<?xml", "<img", "<appmsg", "<videomsg", "<voicemsg", "<emoji")):
        root = parse_xml_safe(text)
        if root is not None:
            if root.find(".//img") is not None:
                return "[图片]"
            if root.find(".//videomsg") is not None:
                return "[视频]"
            if root.find(".//voicemsg") is not None:
                return "[语音]"
            if root.find(".//emoji") is not None:
                return "[表情]"
            title = xml_text(root, ".//appmsg/title")
            if title:
                return str(redact_text(title, identifiers=False))[:60]
        return "[内嵌媒体/消息]"
    redacted = str(redact_text(_WS.sub(" ", text), identifiers=False))
    return redacted[:60]


def format_message(local_type: int, raw_text: str) -> str:
    """Format a decoded WeChat message payload into clean, credential-redacted text."""
    base, sub = split_local_type(local_type)
    text = raw_text or ""

    if base == 1:
        return str(redact_text(text.strip(), identifiers=False))
    if base == 3:
        return "[图片]"
    if base == 34:
        return "[语音]"
    if base == 43:
        return "[视频]"
    if base == 47:
        return "[表情]"
    if base == 48:
        root = parse_xml_safe(text)
        loc = root.find(".//location") if root is not None else None
        label = loc.attrib.get("label", "") if loc is not None else ""
        return f"[位置] {label}".strip()
    if base == 50:
        if "通话时长" in text:
            return f"[通话] {text.strip()}"
        return "[通话/未接来电]"
    if base == 10000:
        cleaned = _WS.sub(" ", html.unescape(_XML_TAG_STRIP.sub("", text))).strip()
        return str(redact_text(cleaned or "[系统消息]", identifiers=False))
    if base == 10002:
        root = parse_xml_safe(text)
        msg = xml_text(root, ".//replacemsg") if root is not None else ""
        return msg or "[撤回/系统通知]"

    if base == 49:
        if sub == TRANSFER_SUBTYPE:
            tf = extract_transfer_info(text)
            if tf:
                state_map = {"1": "发出", "3": "已收款", "4": "已退回", "8": "已退回", "9": "已退回"}
                st = state_map.get(tf["paysubtype"], f"状态{tf['paysubtype']}")
                memo = f" ({tf['pay_memo']})" if tf["pay_memo"] else ""
                return f"[转账] {tf['feedesc']} · {st}{memo}"
            return "[转账]"
        if sub == RED_PACKET_SUBTYPE:
            root = parse_xml_safe(text)
            title = xml_text(root, ".//wcpayinfo/sendertitle") or xml_text(root, ".//appmsg/title")
            return f"[红包] {title}".strip()
        if sub == QUOTE_SUBTYPE:
            q = extract_quote_info(text)
            if q:
                ref_short = _render_refer_content(q["ref_content"])
                who = q["ref_display"] or q["ref_from"]
                out = f"[引用 @{who}: {ref_short}] {q['reply']}".strip()
                return str(redact_text(out, identifiers=False))
        root = parse_xml_safe(text)
        if root is not None:
            title = xml_text(root, ".//appmsg/title")
            url = xml_text(root, ".//appmsg/url")
            app_type = xml_text(root, ".//appmsg/type")
            if sub == FILE_SUBTYPE or app_type == "6":
                return str(redact_text(f"[文件] {title}" if title else "[文件]", identifiers=False))
            if title and url:
                return str(redact_text(f"[链接] {title} ({url})", identifiers=False))
            if title:
                return str(redact_text(f"[消息] {title}", identifiers=False))
        return "[链接/文件]"

    cleaned = _WS.sub(" ", html.unescape(_XML_TAG_STRIP.sub("", text))).strip()
    return str(redact_text(cleaned[:240] if cleaned else f"[消息 type={base}]", identifiers=False))
