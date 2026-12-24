from __future__ import annotations

import datetime
import re
import time

from .errors import WxvError

_REL_RE = re.compile(r"^(\d+)([mhdw])$", re.IGNORECASE)
_UNITS = {"m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_timestamp(spec: str | int | None, *, now: int | None = None, default_seconds: int = 0) -> int:
    """Parse relative (`48h`, `7d`, `2w`), keyword (`now`, `today`, `yesterday`), ISO date, or Unix seconds."""
    current = int(time.time()) if now is None else int(now)
    if spec is None:
        return max(0, current - default_seconds) if default_seconds else current
    if isinstance(spec, int):
        return spec
    raw = str(spec).strip()
    if not raw or raw.lower() == "now":
        return current
    if raw.isdigit():
        val = int(raw)
        return val // 1000 if val > 10_000_000_000 else val
    low = raw.lower()
    if low == "today":
        dt = datetime.datetime.fromtimestamp(current).replace(hour=0, minute=0, second=0, microsecond=0)
        return int(dt.timestamp())
    if low == "yesterday":
        dt = datetime.datetime.fromtimestamp(current).replace(hour=0, minute=0, second=0, microsecond=0)
        return int((dt - datetime.timedelta(days=1)).timestamp())
    m = _REL_RE.match(low)
    if m:
        return max(0, current - int(m.group(1)) * _UNITS[m.group(2)])
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return int(datetime.datetime.strptime(raw, fmt).timestamp())
        except ValueError:
            continue
    raise WxvError(f"无法解析时间参数：{spec}（支持 48h/7d/today/yesterday/YYYY-MM-DD/Unix秒）")


def format_ts(ts: int | float | None, *, with_year: bool = True) -> str:
    if not ts:
        return ""
    try:
        dt = datetime.datetime.fromtimestamp(int(ts))
        return dt.strftime("%Y-%m-%d %H:%M" if with_year else "%m-%d %H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def iso_now(now: int | None = None) -> str:
    ts = time.time() if now is None else float(now)
    try:
        return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError, OverflowError):
        return datetime.datetime.now().astimezone().isoformat(timespec="seconds")
