from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import stat
import time
from typing import Any

from .cache import VaultStore, is_group_chat, is_openim, is_private_chat, is_system_account
from .timeparse import format_ts
from .transfers import scan_transfers
from .xmlsafe import QUOTE_SUBTYPE, RED_PACKET_SUBTYPE, extract_quote_info

_LOW_SIGNAL_RE = re.compile(
    r"^(?:好的+|好哒|好滴|好嘞|好吧|好|收到+|谢谢+|感谢+|辛苦了?|明白|了解|嗯+|哦+|喔+|行|可以|没问题|没事|哈哈+|嘿嘿|1|ok+|okk+|roger|thx|thanks|\[表情\]|\[抱拳\]|\[玫瑰\]|\[握手\]|\[OK\]|\[强\]|\[愉快\]|\[破涕为笑\]|\[捂脸\]|👌|🙏|👍|❤️|😊)+[\s!！。.~～]*$",
    re.IGNORECASE,
)


def is_low_signal_text(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    if len(t) <= 18 and _LOW_SIGNAL_RE.match(t):
        return True
    return False


def chat_key(username: str) -> str:
    return hashlib.sha256(username.encode("utf-8")).hexdigest()[:10]


def load_pending_state(path: pathlib.Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def save_pending_state(path: pathlib.Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    os.replace(tmp, path)


def scan_pending(
    store: VaultStore,
    *,
    since_ts: int,
    until_ts: int | None = None,
    pending_days: int = 7,
    transfer_lookback_days: int = 7,
    at_all_per_group: int = 2,
    at_all_total: int = 20,
    mention_per_group: int = 2,
    mention_total: int = 20,
    previous_state: dict[str, Any] | None = None,
    now: int | None = None,
) -> dict[str, Any]:
    current = int(time.time()) if now is None else int(now)
    end_ts = current if until_ts is None else int(until_ts)
    priv_since = min(since_ts, end_ts - pending_days * 86400)
    tf_since = min(since_ts, end_ts - transfer_lookback_days * 86400)

    prev_seen: set[tuple[str, int]] = set()
    if previous_state:
        for item in previous_state.get("private_pending", []):
            ck = item.get("chat_key")
            lts = item.get("last_ts")
            if ck and lts:
                prev_seen.add((str(ck), int(lts)))

    my_names = store.my_names()
    me_set = store.me_set

    sessions = store.sessions(since_ts=min(priv_since, tf_since))
    filtered_openim = 0
    filtered_system = 0

    private_pending: list[dict[str, Any]] = []
    at_me: list[dict[str, Any]] = []
    quote_me: list[dict[str, Any]] = []
    name_mention: list[dict[str, Any]] = []
    at_all: list[dict[str, Any]] = []
    red_packets: list[dict[str, Any]] = []
    missed_calls: list[dict[str, Any]] = []

    mention_group_cnt: dict[str, int] = {}
    at_all_group_cnt: dict[str, int] = {}

    for sess in sessions:
        u = sess["username"]
        if is_system_account(u):
            filtered_system += 1
            continue

        if is_private_chat(u):
            if is_openim(u) and not store.ever_replied(u):
                filtered_openim += 1
                continue
            msgs = store.read_messages(u, since_ts=priv_since, until_ts=end_ts, limit=80)
            if not msgs:
                continue

            # Missed calls & unreceived red packets
            for idx, m in enumerate(msgs):
                if m["base_type"] == 50 and not m["is_me"] and "通话时长" not in m["raw_text"]:
                    contacted_after = any(later["is_me"] for later in msgs[idx + 1 :])
                    missed_calls.append(
                        {
                            "chat": sess["display_name"],
                            "chat_id": u,
                            "time": format_ts(m["create_time"]),
                            "create_time": m["create_time"],
                            "text": m["text"],
                            "you_contacted_after": contacted_after,
                        }
                    )
                if m["base_type"] == 49 and m["sub_type"] == RED_PACKET_SUBTYPE and not m["is_me"]:
                    claimed = any(
                        later["base_type"] == 10000 and "领取" in later["text"]
                        for later in msgs[idx + 1 :]
                    )
                    if not claimed:
                        red_packets.append(
                            {
                                "chat": sess["display_name"],
                                "chat_id": u,
                                "time": format_ts(m["create_time"]),
                                "create_time": m["create_time"],
                                "text": m["text"],
                            }
                        )

            # Determine awaiting-reply tail (ignoring system/recall noise)
            substantive = [m for m in msgs if m["base_type"] not in {10000, 10002}]
            if not substantive:
                continue
            last_me_idx = -1
            for i, m in enumerate(substantive):
                if m["is_me"] or (m["base_type"] == 50 and "通话时长" in m["raw_text"]):
                    last_me_idx = i
            waiting = substantive[last_me_idx + 1 :]
            if not waiting:
                continue
            last_msg = waiting[-1]
            ck = chat_key(u)
            low_sig = all(is_low_signal_text(m["text"]) for m in waiting)
            private_pending.append(
                {
                    "chat": sess["display_name"],
                    "chat_id": u,
                    "chat_key": ck,
                    "kind": "openim" if is_openim(u) else "private",
                    "unread": sess["unread"],
                    "waiting_count": len(waiting),
                    "waiting_since": format_ts(waiting[0]["create_time"]),
                    "last_time": format_ts(last_msg["create_time"]),
                    "last_ts": last_msg["create_time"],
                    "new_in_window": last_msg["create_time"] >= since_ts,
                    "seen_before": (ck, last_msg["create_time"]) in prev_seen,
                    "low_signal": low_sig,
                    "messages": [
                        {
                            "time": format_ts(m["create_time"]),
                            "msg_type": m["base_type"],
                            "from": m["sender_display_name"] or sess["short_name"],
                            "text": m["text"][:240],
                        }
                        for m in waiting[-5:]
                    ],
                }
            )
        elif is_group_chat(u):
            if sess["last_ts"] < since_ts:
                continue
            muted = sess["muted"]
            msgs = store.read_messages(u, since_ts=since_ts, until_ts=end_ts, limit=80 if muted else 200)
            if not msgs:
                continue
            for idx, m in enumerate(msgs):
                if m["is_me"] or m["base_type"] in {10000, 10002}:
                    continue
                raw = m["raw_text"]
                txt = m["text"]
                replied_after = any(later["is_me"] for later in msgs[idx + 1 :])
                base_entry = {
                    "chat": sess["display_name"],
                    "chat_id": u,
                    "muted": muted,
                    "sender": m["sender_display_name"] or m["sender"],
                    "time": format_ts(m["create_time"]),
                    "create_time": m["create_time"],
                    "text": txt[:240],
                    "you_replied_after": replied_after,
                }
                # 1. Explicit @me (via nick or wxid in text/raw)
                is_explicit_at = any(f"@{nm}" in txt for nm in my_names) or any(
                    wid in raw and "atuserlist" in raw.lower() for wid in me_set
                )
                if is_explicit_at:
                    at_me.append(base_entry)
                    continue
                # 2. Quote me
                if m["base_type"] == 49 and m["sub_type"] == QUOTE_SUBTYPE:
                    q = extract_quote_info(raw)
                    if q and (q["ref_from"] in me_set or q["ref_display"] in my_names):
                        quote_me.append(base_entry)
                        continue
                # 3. @all (capped)
                if "@所有人" in txt or "notify@all" in raw:
                    if (
                        at_all_group_cnt.get(u, 0) < at_all_per_group
                        and len(at_all) < at_all_total
                    ):
                        at_all_group_cnt[u] = at_all_group_cnt.get(u, 0) + 1
                        at_all.append(base_entry)
                    continue
                # 4. Plain-text name mention (capped)
                if m["base_type"] == 1 and my_names and any(nm in txt for nm in my_names):
                    if (
                        mention_group_cnt.get(u, 0) < mention_per_group
                        and len(name_mention) < mention_total
                    ):
                        mention_group_cnt[u] = mention_group_cnt.get(u, 0) + 1
                        name_mention.append(base_entry)

    # Transfers scan (7-day default lookback to catch expired/refunded unreceived transfers)
    tf_result = scan_transfers(
        store,
        since_ts=tf_since,
        until_ts=end_ts,
        alarm_hours=24,
        now=current,
    )
    tf_alarms = tf_result["alarms"]
    pending_to_me = [r for r in tf_result["records"] if r["status"] == "pending_to_me"]
    refunded_unreceived = [r for r in tf_alarms if r["status"] == "refunded_unreceived"]
    pending_from_me = [r for r in tf_result["records"] if r["status"] == "pending_from_me"]

    # Sort: high-signal newest first, low-signal last
    private_pending.sort(key=lambda x: (x["low_signal"], -x["last_ts"]))
    for bucket in (at_me, quote_me, name_mention, at_all):
        bucket.sort(key=lambda x: (x["muted"], -x["create_time"]))
    missed_calls.sort(key=lambda x: (x["you_contacted_after"], -x["create_time"]))

    return {
        "pending_days": pending_days,
        "transfer_lookback_days": transfer_lookback_days,
        "summary": {
            "private_pending": len(private_pending),
            "private_pending_new": sum(1 for x in private_pending if x["new_in_window"]),
            "groups_at_me": len(at_me),
            "groups_quote_me": len(quote_me),
            "groups_name_mention": len(name_mention),
            "groups_at_all": len(at_all),
            "money_alarm": len(tf_alarms),
            "money_pending_to_me": len(pending_to_me),
            "money_refunded_unreceived": len(refunded_unreceived),
            "money_pending_from_me": len(pending_from_me),
            "money_red_packets": len(red_packets),
            "missed_calls": len(missed_calls),
            "filtered_openim_bots": filtered_openim,
            "filtered_system_accounts": filtered_system,
        },
        "money": {
            "alarm": tf_alarms,
            "pending_to_me": pending_to_me,
            "refunded_unreceived": refunded_unreceived,
            "pending_from_me": pending_from_me,
            "red_packets": red_packets,
        },
        "private_pending": private_pending,
        "groups": {
            "at_me": at_me,
            "quote_me": quote_me,
            "name_mention": name_mention,
            "at_all": at_all,
        },
        "missed_calls": missed_calls,
    }
