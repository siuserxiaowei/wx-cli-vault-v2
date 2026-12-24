from __future__ import annotations

import re
import time
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from typing import Any

from .cache import VaultStore, is_group_chat, is_system_account
from .timeparse import format_ts
from .xmlsafe import extract_transfer_info

SCOPE_NOTE = "仅覆盖聊天记录中的微信转账消息，不含微信支付账单、商家收款码或银行转账。"

_CURRENCY_PREFIXES = (
    ("HK$", "HKD"),
    ("US$", "USD"),
    ("￥", "CNY"),
    ("¥", "CNY"),
    ("$", "USD"),
    ("€", "EUR"),
    ("£", "GBP"),
    ("CNY", "CNY"),
    ("RMB", "CNY"),
    ("USD", "USD"),
    ("HKD", "HKD"),
    ("EUR", "EUR"),
    ("GBP", "GBP"),
    ("JPY", "JPY"),
)
_AMOUNT_RE = re.compile(r"([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)")


def parse_amount(feedesc: str) -> tuple[str, Decimal | None]:
    raw = (feedesc or "").strip()
    currency = "CNY"
    for prefix, code in _CURRENCY_PREFIXES:
        if raw.upper().startswith(prefix.upper()):
            currency = code
            break
    m = _AMOUNT_RE.search(raw)
    if not m:
        return currency, None
    try:
        return currency, Decimal(m.group(1).replace(",", ""))
    except InvalidOperation:
        return currency, None


def _fmt_money(currency: str, amount: Decimal) -> str:
    symbols = {"CNY": "¥", "USD": "US$", "HKD": "HK$", "EUR": "€", "GBP": "£", "JPY": "¥(JPY)"}
    sym = symbols.get(currency, f"{currency} ")
    return f"{sym}{amount:,.2f}"


def _fmt_currency_map(totals: dict[str, Decimal], *, signed: bool = False) -> str:
    if not totals:
        return "0"
    parts = []
    for cur in sorted(totals):
        val = totals[cur]
        prefix = "+" if signed and val > 0 else ("-" if val < 0 else "")
        parts.append(f"{prefix}{_fmt_money(cur, abs(val))}")
    return " / ".join(parts)


def scan_transfers(
    store: VaultStore,
    *,
    since_ts: int,
    until_ts: int | None = None,
    chat_filters: list[str] | None = None,
    status_filters: list[str] | None = None,
    alarm_only: bool = False,
    alarm_hours: int = 24,
    now: int | None = None,
) -> dict[str, Any]:
    current = int(time.time()) if now is None else int(now)
    end_ts = current if until_ts is None else int(until_ts)

    # Resolve optional chat filters
    usernames: list[str] | None = None
    if chat_filters:
        matched: list[str] = []
        contacts = store.contacts()
        for s in store.sessions(since_ts=0):
            u = s["username"]
            if is_system_account(u):
                continue
            c = contacts.get(u)
            hay = f"{u} {c.remark if c else ''} {c.nick_name if c else ''} {c.alias if c else ''}".lower()
            if any(f.lower() in hay for f in chat_filters):
                matched.append(u)
        usernames = matched

    # Look back 3 extra days before since_ts to catch settlements for transfers initiated earlier
    grouped: dict[str, list[tuple[str, dict[str, Any], dict[str, str]]]] = defaultdict(list)
    issues: list[dict[str, Any]] = []

    for chat_u, msg in store.iter_transfer_events(
        since_ts=max(0, since_ts - 3 * 86400),
        until_ts=end_ts,
        usernames=usernames,
    ):
        tf = extract_transfer_info(msg["raw_text"])
        if not tf:
            continue
        tid = tf.get("transferid") or tf.get("transcationid") or ""
        if not tid:
            issues.append(
                {
                    "reason": "missing_transfer_id",
                    "chat": store.display_name(chat_u),
                    "chat_id": chat_u,
                    "time": format_ts(msg["create_time"]),
                    "feedesc": tf.get("feedesc", ""),
                }
            )
            continue
        grouped[tid].append((chat_u, msg, tf))

    all_records: list[dict[str, Any]] = []
    latest_received_in: dict[tuple[str, str], list[tuple[int, Decimal]]] = defaultdict(list)
    in_totals: dict[str, Decimal] = defaultdict(Decimal)
    out_totals: dict[str, Decimal] = defaultdict(Decimal)

    for tid, events in grouped.items():
        chats_seen = {e[0] for e in events}
        if len(chats_seen) > 1:
            issues.append(
                {
                    "reason": "cross_chat_duplicate_transfer_id",
                    "transfer_id": tid,
                    "chats": sorted(chats_seen),
                }
            )
            continue

        events.sort(key=lambda x: (x[1]["create_time"], x[1]["local_id"]))
        chat_u = events[0][0]
        init_ev = next((e for e in events if e[2]["paysubtype"] == "1"), events[0])
        recv_ev = next((e for e in events if e[2]["paysubtype"] == "3"), None)
        ref_ev = next((e for e in events if e[2]["paysubtype"] in {"4", "8", "9"}), None)

        init_ts = init_ev[1]["create_time"]
        settled_ts = (recv_ev or ref_ev)[1]["create_time"] if (recv_ev or ref_ev) else 0
        latest_ts = max(init_ts, settled_ts)
        if latest_ts < since_ts or init_ts > end_ts:
            continue

        tf0 = init_ev[2]
        feedesc = tf0.get("feedesc") or (recv_ev[2]["feedesc"] if recv_ev else "")
        currency, amount = parse_amount(feedesc)
        if amount is None:
            issues.append(
                {
                    "reason": "unparseable_amount",
                    "transfer_id": tid,
                    "chat": store.display_name(chat_u),
                    "chat_id": chat_u,
                    "feedesc": feedesc,
                }
            )
            continue

        payer = tf0.get("payer_username") or (init_ev[1]["sender"] if init_ev[2]["paysubtype"] == "1" else "")
        receiver = tf0.get("receiver_username") or ""
        is_grp = is_group_chat(chat_u)

        if is_grp:
            # In group chats, strictly ignore third-party transfers between other members!
            if init_ev[1]["is_me"] or (payer and payer in store.me_set):
                direction = "out"
            elif (receiver and receiver in store.me_set) or (recv_ev is not None and recv_ev[1]["is_me"]):
                direction = "in"
            else:
                continue
        elif init_ev[1]["is_me"] and init_ev[2]["paysubtype"] == "1":
            direction = "out"
        elif receiver and receiver in store.me_set:
            direction = "in"
        elif payer and payer in store.me_set:
            direction = "out"
        elif not init_ev[1]["is_me"] and init_ev[2]["paysubtype"] == "1":
            direction = "in"
        elif recv_ev is not None:
            # In WeChat, the party who clicks receive sends the paysubtype=3 message
            direction = "in" if recv_ev[1]["is_me"] else "out"
        else:
            direction = "unknown"

        try:
            invalid_ts = int(tf0.get("invalidtime") or 0)
        except ValueError:
            invalid_ts = 0
        if not invalid_ts and init_ts:
            invalid_ts = init_ts + 86400  # WeChat standard 24h expiry window

        hours_to_expiry = round((invalid_ts - current) / 3600.0, 1) if invalid_ts else None

        status = "unknown"
        alarm_level = "none"
        action_hint = ""

        if direction == "unknown":
            issues.append({"reason": "unknown_direction", "transfer_id": tid, "chat_id": chat_u, "feedesc": feedesc})
            continue
        elif recv_ev is not None:
            status = "received"
            if direction == "in":
                in_totals[currency] += amount
            else:
                out_totals[currency] += amount
        elif ref_ev is not None:
            if direction == "in":
                status = "refunded_unreceived"
                alarm_level = "critical"
                action_hint = "对方转款已退回（你未收款），请核实是否已交付服务并联系重转"
            else:
                status = "refunded"
        else:
            # Unsettled (paysubtype == 1 only)
            if direction == "in":
                if invalid_ts and current >= invalid_ts:
                    status = "expired_unreceived"
                    alarm_level = "critical"
                    action_hint = "转账已超过 24 小时未收款（疑似已自动退回），立刻核实账单与交付！"
                elif invalid_ts and (invalid_ts - current) <= alarm_hours * 3600:
                    status = "expiring_soon"
                    alarm_level = "critical"
                    action_hint = f"距离 24 小时自动退回仅剩约 {max(0.0, hours_to_expiry or 0.0):.1f} 小时，请尽快点收款"
                else:
                    status = "pending_to_me"
                    alarm_level = "warning"
                    action_hint = "待你点击收款"
            else:
                status = "pending_from_me"
                alarm_level = "info"
                action_hint = "你已转出，对方尚未收款"

        rec = {
            "transfer_id": tid,
            "status": status,
            "alarm_level": alarm_level,
            "direction": direction,
            "chat": store.display_name(chat_u),
            "chat_id": chat_u,
            "counterparty": store.short_name(chat_u),
            "currency": currency,
            "amount": f"{amount:.2f}",
            "amount_display": _fmt_money(currency, amount),
            "memo": tf0.get("pay_memo", ""),
            "sent_ts": init_ts,
            "sent_at": format_ts(init_ts),
            "expires_ts": invalid_ts,
            "expires_at": format_ts(invalid_ts),
            "settled_ts": settled_ts,
            "settled_at": format_ts(settled_ts),
            "hours_to_expiry": hours_to_expiry,
            "action_hint": action_hint,
        }

        if status == "received" and direction == "in":
            latest_received_in[(chat_u, currency)].append((max(init_ts, settled_ts), amount))
        all_records.append(rec)

    # Downgrade expired/refunded alarms when the same counterparty later sent a received transfer of >= amount
    records: list[dict[str, Any]] = []
    alarms: list[dict[str, Any]] = []
    for rec in all_records:
        if rec["status"] in {"expired_unreceived", "refunded_unreceived"}:
            later_hits = latest_received_in.get((rec["chat_id"], rec["currency"]), [])
            rec_amt = Decimal(rec["amount"])
            if any(ts > rec["sent_ts"] and amt >= rec_amt for ts, amt in later_hits):
                rec["status"] = "superseded_unreceived"
                rec["alarm_level"] = "info"
                rec["action_hint"] = "旧转账虽曾过期/退回，但对方后续已重转并成功收款"

        if rec["status"] in {"expired_unreceived", "expiring_soon", "refunded_unreceived"}:
            alarms.append(rec)

        if alarm_only and rec["alarm_level"] != "critical":
            continue
        if status_filters and rec["status"] not in set(status_filters):
            continue
        records.append(rec)

    records.sort(key=lambda r: (r["sent_ts"], r["transfer_id"]), reverse=True)
    alarms.sort(key=lambda r: (0 if r["status"] == "expiring_soon" else 1, -r["sent_ts"]))

    all_cur = sorted(set(in_totals) | set(out_totals))
    net_totals = {c: in_totals.get(c, Decimal(0)) - out_totals.get(c, Decimal(0)) for c in all_cur}

    return {
        "scope_note": SCOPE_NOTE,
        "alarm_hours": alarm_hours,
        "summary": {
            "total_records": len(records),
            "alarm_count": len(alarms),
            "expired_unreceived_count": sum(1 for a in alarms if a["status"] == "expired_unreceived"),
            "expiring_soon_count": sum(1 for a in alarms if a["status"] == "expiring_soon"),
            "refunded_unreceived_count": sum(1 for a in alarms if a["status"] == "refunded_unreceived"),
            "issue_count": len(issues),
        },
        "totals": {
            "in": {c: f"{v:.2f}" for c, v in sorted(in_totals.items())},
            "out": {c: f"{v:.2f}" for c, v in sorted(out_totals.items())},
            "net": {c: f"{v:.2f}" for c, v in sorted(net_totals.items())},
            "in_display": _fmt_currency_map(in_totals),
            "out_display": _fmt_currency_map(out_totals),
            "net_display": _fmt_currency_map(net_totals, signed=True),
        },
        "alarms": alarms,
        "records": records,
        "issues": issues,
    }
