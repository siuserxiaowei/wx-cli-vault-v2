from __future__ import annotations

import re
import time
from typing import Any

from .cache import VaultStore, is_group_chat, is_openim, is_private_chat, is_system_account
from .moments import analyze_moments_risk
from .pending import is_low_signal_text
from .timeparse import format_ts
from .transfers import scan_transfers

MIN_CONTEXT_MSGS = 25

# Generic commercial intent signals (brand-agnostic)
_PRICING_RE = re.compile(
    r"(报价|多少钱|什么价|怎么收费|费用|预算|套餐|单价|税点|"
    r"(?:￥|¥|\$)\s*\d+|\d+\s*(?:元|块|美金|美元)|月卡|年卡|季付|年付)",
    re.IGNORECASE,
)
_PROPOSAL_DOC_RE = re.compile(
    r"(报价单|确认单|验收单|框架协议|采购合同|合同模板|明细单|开票信息|银行账号|对公账户|收款账号|"
    r"\.pdf|\.docx|\.xlsx|feishu\.cn/(?:docx|wiki|base|sheets))",
    re.IGNORECASE,
)
_DELIVERY_RE = re.compile(
    r"(可以了哈|充好了|已开通|刷新看看|已交付|已经充好|已开票|成品号.*发)",
    re.IGNORECASE,
)
_SCHEDULING_RE = re.compile(
    r"(约个时间|开会|明天|后天|下周|封账|审批|财务.*确认|领导.*批|报销|公务卡)",
    re.IGNORECASE,
)
_PAYMENT_RE = re.compile(
    r"(打款|对公|转账|收款|尾款|定金|预存|开票|普票|专票|税号|抬头|发票|公务卡|session)",
    re.IGNORECASE,
)

# Cold outreach / broadcast spam (only filtered when ME has never replied in the thread)
_COLD_SPAM_RE = re.compile(
    r"(优质刊物|期刊推荐|发表论文|学术专著|核心期刊|学历提升|成人本科|专升本|"
    r"猎头|免费直播|公开课|城市年会|报名截止|领资料|免费领|开户\d+|百度搜索.*广告)",
    re.IGNORECASE,
)
# Broadcast / mass-promo messages that remain non-leads even if ME chatted with the assistant earlier
_BROADCAST_PROMO_RE = re.compile(
    r"(双十一|双十二|年底大促|年终.{0,8}返场|最后返场|补录名额|倒计时|恢复原价|立减\d+|7天无理由|"
    r"名额.{0,8}(?:仅剩|有限)|少量.{0,6}名额|城市年会|陆续截止报名|报名截止|免费直播|公开课|"
    r"扫码报名|点击预约|限时特惠|早鸟价|领资料|免费领|转发.{0,8}朋友圈|导师放养|"
    r"保底.{0,6}SCI|论文.{0,6}辅导|期刊推荐|优质刊物|发表论文|学术专著)",
    re.IGNORECASE,
)
_BUYER_ASK_RE = re.compile(
    r"(想买|买一个|要一个|续费|怎么买|怎么收费|什么价|多少钱|发一下.{0,12}(?:账号|合同|确认单|报价单)|"
    r"(?:可以|能|支持).{0,6}开.{0,4}票吗|麻烦.{0,8}(?:开票|充|发)|已转|打款了)",
    re.IGNORECASE,
)

# Risk / disqualification signals (evaluated across full >=25-msg thread!)
_FAKE_INVOICE_RE = re.compile(
    r"(虚开|卖票|买发票|假发票|不打款.{0,30}(开.{0,12}发票|税点|手续费)|"
    r"(帮|给)我开.{0,12}发票.{0,15}手续费|无实际业务.{0,10}开票|纯过账|走一圈.{0,10}手续费)",
    re.IGNORECASE,
)
_DECLINE_RE = re.compile(
    r"(暂时不用|不需要了|已经.*其他(公司|家).*合作|用了另外一家|找别人家了|"
    r"先不充|太贵了|被否掉了|先不考虑|取消了|不弄了)",
    re.IGNORECASE,
)

_STAGE_RANK = {
    "payment_risk": 7,
    "awaiting_reply": 6,
    "proposal_sent_silent": 5,
    "warm_silent": 4,
    "delivered_silent": 3,
    "cold_silent": 2,
    "disqualified": 1,
}

_STAGE_BASE = {
    "payment_risk": 90,
    "awaiting_reply": 55,
    "proposal_sent_silent": 50,
    "warm_silent": 35,
    "delivered_silent": 28,
    "cold_silent": 20,
    "disqualified": 0,
}


def scan_followup(
    store: VaultStore,
    *,
    since_ts: int,
    until_ts: int | None = None,
    silent_min_days: float = 1.0,
    silent_max_days: float = 14.0,
    context_msgs: int = 30,
    max_group_members: int = 20,
    moments_days: int = 30,
    enable_moments: bool = True,
    include_openim_bots: bool = False,
    stage_filters: list[str] | None = None,
    chat_filter: str | None = None,
    limit: int = 50,
    now: int | None = None,
) -> dict[str, Any]:
    current = int(time.time()) if now is None else int(now)
    end_ts = current if until_ts is None else int(until_ts)
    warnings: list[str] = []

    if context_msgs < MIN_CONTEXT_MSGS:
        warnings.append(f"context_msgs={context_msgs} 低于安全下限 {MIN_CONTEXT_MSGS}，已自动提升至 {MIN_CONTEXT_MSGS}")
        context_msgs = MIN_CONTEXT_MSGS

    # Always scan transfers over last 30 days to catch payment risks (expired/refunded unreceived)
    tf_result = scan_transfers(
        store,
        since_ts=min(since_ts, end_ts - 30 * 86400),
        until_ts=end_ts,
        alarm_hours=24,
        now=current,
    )
    alarms_by_chat: dict[str, list[dict[str, Any]]] = {}
    for alarm in tf_result["alarms"]:
        alarms_by_chat.setdefault(alarm["chat_id"], []).append(alarm)

    member_counts = store.group_member_counts()
    sessions = store.sessions(since_ts=min(since_ts, end_ts - 30 * 86400))

    scanned_chats = 0
    filtered_openim_bots = 0
    filtered_large_groups = 0
    skipped_low_signal = 0

    leads: list[dict[str, Any]] = []
    disqualified: list[dict[str, Any]] = []
    moments_since = max(0, end_ts - moments_days * 86400)

    for sess in sessions:
        u = sess["username"]
        if is_system_account(u):
            continue
        if chat_filter:
            hay = f"{u} {sess['display_name']}".lower()
            if chat_filter.lower() not in hay:
                continue

        chat_alarms = alarms_by_chat.get(u, [])
        if sess["last_ts"] < since_ts and not chat_alarms:
            continue

        is_grp = is_group_chat(u)
        openim = is_openim(u)
        mc: int | None = None

        if is_private_chat(u):
            if openim and not include_openim_bots and not store.ever_replied(u):
                filtered_openim_bots += 1
                continue
        elif is_grp:
            mc = member_counts.get(u, 0)
            if mc > max_group_members and not chat_alarms:
                filtered_large_groups += 1
                continue

        scanned_chats += 1
        msgs = store.read_messages(u, since_ts=0, until_ts=end_ts, limit=context_msgs)
        if not msgs:
            continue
        if is_grp and not any(m["is_me"] for m in msgs) and not chat_alarms:
            filtered_large_groups += 1
            continue

        substantive = [m for m in msgs if m["base_type"] not in {10000, 10002}]
        if not substantive and not chat_alarms:
            skipped_low_signal += 1
            continue

        # Filter cold one-way marketing/spam outreach where ME has never replied
        me_ever_in_window = any(m["is_me"] for m in substantive)
        if not me_ever_in_window and not chat_alarms and not chat_filter:
            all_txt = " ".join(m["text"] for m in substantive)
            if _COLD_SPAM_RE.search(all_txt):
                skipped_low_signal += 1
                continue

        last_msg = substantive[-1] if substantive else msgs[-1]
        silent_days = round(max(0.0, (current - last_msg["create_time"]) / 86400.0), 1)
        direction = "outgoing_silent" if last_msg["is_me"] else "awaiting_reply"

        # Filter mass broadcast promos at the incoming tail even if ME replied earlier in history
        if direction == "awaiting_reply" and not chat_alarms and not chat_filter:
            last_me_idx = -1
            for i, m in enumerate(substantive):
                if m["is_me"]:
                    last_me_idx = i
            incoming_tail = substantive[last_me_idx + 1 :]
            incoming_tail_txt = " ".join(m["text"] for m in incoming_tail)
            last_txt = last_msg["text"]
            is_promo_last = bool(_BROADCAST_PROMO_RE.search(last_txt)) and not bool(_BUYER_ASK_RE.search(last_txt))
            is_promo_blast = len(incoming_tail) >= 3 and bool(_BROADCAST_PROMO_RE.search(incoming_tail_txt)) and not bool(_BUYER_ASK_RE.search(last_txt))
            if is_promo_last or is_promo_blast:
                skipped_low_signal += 1
                continue

        # Detect commercial signals & chat risk flags across FULL >=25-msg thread
        commercial_signals: list[dict[str, Any]] = []
        sig_seen: set[str] = set()
        risk_flags: list[dict[str, Any]] = []
        last_decline_ts = 0
        last_intent_ts = 0
        last_delivery_ts = 0
        last_proposal_ts = 0

        for m in substantive:
            txt = m["text"]
            cts = m["create_time"]
            if not m["is_me"] and _FAKE_INVOICE_RE.search(txt):
                risk_flags.append(
                    {
                        "code": "fake_invoice_request",
                        "severity": "high",
                        "source": "chat_context",
                        "evidence": txt.replace("\n", " ")[:140],
                        "ts": cts,
                    }
                )
            if not m["is_me"] and _DECLINE_RE.search(txt):
                last_decline_ts = max(last_decline_ts, cts)
                risk_flags.append(
                    {
                        "code": "explicit_decline",
                        "severity": "low",
                        "source": "chat_context",
                        "evidence": txt.replace("\n", " ")[:140],
                        "ts": cts,
                    }
                )
            for code, pattern, outgoing_only in (
                ("pricing_quote", _PRICING_RE, False),
                ("proposal_or_doc_sent", _PROPOSAL_DOC_RE, True),
                ("delivery_made", _DELIVERY_RE, True),
                ("scheduling", _SCHEDULING_RE, False),
                ("payment_signal", _PAYMENT_RE, False),
            ):
                if outgoing_only and not m["is_me"]:
                    continue
                if code == "pricing_quote" and txt.startswith("[转账]"):
                    continue
                if pattern.search(txt):
                    last_intent_ts = max(last_intent_ts, cts)
                    if code == "delivery_made":
                        last_delivery_ts = max(last_delivery_ts, cts)
                    if code == "proposal_or_doc_sent":
                        last_proposal_ts = max(last_proposal_ts, cts)
                    if code not in sig_seen:
                        sig_seen.add(code)
                        commercial_signals.append(
                            {"code": code, "evidence": txt.replace("\n", " ")[:120], "ts": cts}
                        )

        has_commercial = bool(commercial_signals) or bool(chat_alarms)
        if not has_commercial:
            skipped_low_signal += 1
            continue

        # For outgoing_silent without payment risk, enforce silent_min_days..silent_max_days
        # (Exception: allow explicit chat_filter inspection regardless of silence window)
        if (
            not chat_alarms
            and not chat_filter
            and direction == "outgoing_silent"
            and (silent_days < silent_min_days or silent_days > silent_max_days)
        ):
            # Still check if fake_invoice_request was present so audit sees it? No, skip outside window.
            skipped_low_signal += 1
            continue

        if (
            not chat_alarms
            and not chat_filter
            and direction == "awaiting_reply"
            and is_low_signal_text(last_msg["text"])
            and silent_days < silent_min_days
        ):
            skipped_low_signal += 1
            continue

        # Automatic Moments background check for private leads
        moments_check: dict[str, Any]
        if enable_moments and not is_grp and not openim:
            m_status, m_posts = store.read_moments(
                usernames=[u],
                since_ts=moments_since,
                until_ts=end_ts,
                limit=20,
            )
            m_analysis = analyze_moments_risk(m_posts)
            moments_check = {
                "status": m_status,
                "window_days": moments_days,
                "posts_checked": m_analysis["posts_checked"],
                "suspicious_posts": m_analysis["suspicious_posts"],
                "red_flags": m_analysis["red_flags"],
            }
            risk_flags.extend(m_analysis["red_flags"])
        else:
            moments_check = {
                "status": "skipped" if not enable_moments else "not_applicable",
                "window_days": moments_days,
                "posts_checked": 0,
                "suspicious_posts": [],
                "red_flags": [],
            }

        for alarm in chat_alarms:
            risk_flags.append(
                {
                    "code": "unreceived_transfer_or_refund",
                    "severity": "critical",
                    "source": "transfers",
                    "evidence": f"{alarm['amount_display']} {alarm['status']} ({alarm['sent_at']})",
                    "ts": alarm["sent_ts"],
                }
            )

        flag_codes = {f["code"] for f in risk_flags}
        has_fake_invoice = "fake_invoice_request" in flag_codes
        has_peer_moments = "peer_competitor_moments" in flag_codes
        has_active_decline = last_decline_ts > 0 and last_decline_ts >= last_intent_ts
        has_delivery = "delivery_made" in sig_seen

        # Stage assignment (strict priority order)
        delivered_latest = has_delivery and last_delivery_ts >= last_proposal_ts
        if chat_alarms:
            stage = "payment_risk"
        elif has_fake_invoice or has_active_decline or (has_peer_moments and not has_delivery):
            stage = "disqualified"
        elif direction == "awaiting_reply":
            stage = "awaiting_reply"
        elif delivered_latest:
            stage = "delivered_silent"
        elif {"proposal_or_doc_sent", "pricing_quote"} & sig_seen:
            stage = "proposal_sent_silent"
        elif silent_days <= 7.0:
            stage = "warm_silent"
        else:
            stage = "cold_silent"

        # Transparent priority score
        score = _STAGE_BASE[stage]
        reasons = [f"base:{stage}(+{score})"]
        if stage != "disqualified":
            if {"pricing_quote", "proposal_or_doc_sent"} & sig_seen and stage != "delivered_silent":
                score += 12
                reasons.append("quote_or_doc(+12)")
            if "payment_signal" in sig_seen and stage != "delivered_silent":
                score += 10
                reasons.append("payment_signal(+10)")
            if direction == "awaiting_reply" and silent_days >= 1.0:
                score += 10
                reasons.append("awaiting>=24h(+10)")
            elif stage == "proposal_sent_silent" and 2.0 <= silent_days <= 5.0:
                score += 8
                reasons.append("silent_sweet_spot(+8)")
            if direction == "awaiting_reply" and is_low_signal_text(last_msg["text"]):
                score -= 35
                reasons.append("low_signal_ack_tail(-35)")
            if "spam_ad_moments" in flag_codes:
                score -= 20
                reasons.append("spam_ad_moments(-20)")
            if has_peer_moments:
                score -= 40
                reasons.append("peer_competitor_moments(-40)")
        score = max(0, min(100, score))

        action_map = {
            "payment_risk": "紧急核账：存在未收/即将过期/已退回转账，立刻核实交付并联系处理",
            "awaiting_reply": "立即回复：对方最后发言且含商业意向",
            "proposal_sent_silent": "高优追问：已发报价/确认单后静默，引用前文材料给一个低门槛下一步",
            "warm_silent": "温和跟进：顺着上次沟通节点确认进度",
            "delivered_silent": "已交付回访：首单已完成，留待到期续费或二次增购触达",
            "cold_silent": "收口回温：给一个新价值点或确认是否延后到下周期",
            "disqualified": "风控拦截：命中虚开发票/同行广告/明确拒绝，不主动跟进",
        }

        entry = {
            "chat": sess["display_name"],
            "chat_id": u,
            "chat_type": "group" if is_grp else ("openim" if openim else "private"),
            "is_openim_with_reply": bool(openim),
            "group_member_count": mc,
            "stage": stage,
            "direction": direction,
            "silent_days": silent_days,
            "last_message_time": format_ts(last_msg["create_time"]),
            "last_message_ts": last_msg["create_time"],
            "last_message_sender": "me" if last_msg["is_me"] else (last_msg["sender_display_name"] or sess["short_name"]),
            "last_message_text": last_msg["text"][:200],
            "context_count": len(msgs),
            "context_truncated": len(msgs) >= context_msgs,
            "score": score,
            "score_reasons": reasons,
            "commercial_signals": commercial_signals,
            "risk_flags": risk_flags,
            "moments_check": moments_check,
            "transfer_alerts": chat_alarms,
            "suggested_action": action_map[stage],
            "key_context": [
                {
                    "time": format_ts(m["create_time"]),
                    "sender": "me" if m["is_me"] else (m["sender_display_name"] or sess["short_name"]),
                    "text": m["text"][:180],
                }
                for m in substantive[-6:]
            ],
        }

        if stage_filters and stage not in set(stage_filters):
            continue
        if stage == "disqualified":
            disqualified.append(entry)
        else:
            leads.append(entry)

    leads.sort(key=lambda x: (_STAGE_RANK.get(x["stage"], 0), x["score"], x["last_message_ts"]), reverse=True)
    disqualified.sort(key=lambda x: x["last_message_ts"], reverse=True)

    stage_keys = ("payment_risk", "awaiting_reply", "proposal_sent_silent", "warm_silent", "delivered_silent", "cold_silent", "disqualified")
    matched_by_stage: dict[str, int] = {k: 0 for k in stage_keys}
    for item in leads:
        matched_by_stage[item["stage"]] = matched_by_stage.get(item["stage"], 0) + 1
    matched_by_stage["disqualified"] = len(disqualified)
    leads_matched_total = len(leads)

    if limit is not None:
        cap = max(0, limit)
        if cap == 0:
            leads = []
        elif len(leads) > cap:
            if stage_filters:
                leads = leads[:cap]
            else:
                leads = _select_balanced_leads(leads, cap)

    by_stage: dict[str, int] = {k: 0 for k in stage_keys}
    for item in leads:
        by_stage[item["stage"]] = by_stage.get(item["stage"], 0) + 1
    by_stage["disqualified"] = len(disqualified)

    return {
        "config": {
            "silent_min_days": silent_min_days,
            "silent_max_days": silent_max_days,
            "context_msgs": context_msgs,
            "max_group_members": max_group_members,
            "moments_days": moments_days,
            "moments_enabled": enable_moments,
        },
        "summary": {
            "scanned_chats": scanned_chats,
            "filtered_openim_bots": filtered_openim_bots,
            "filtered_large_groups": filtered_large_groups,
            "skipped_low_signal": skipped_low_signal,
            "leads_total": len(leads),
            "leads_matched_total": leads_matched_total,
            "truncated": len(leads) < leads_matched_total,
            "disqualified_total": len(disqualified),
            "by_stage": by_stage,
            "matched_by_stage": matched_by_stage,
        },
        "leads": leads,
        "disqualified": disqualified,
        "warnings": warnings,
    }


def _select_balanced_leads(leads: list[dict[str, Any]], cap: int) -> list[dict[str, Any]]:
    """Keep all payment_risk first, then allocate remaining slots across active stages so no single stage starves others."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for item in leads:
        buckets.setdefault(item["stage"], []).append(item)

    selected: list[dict[str, Any]] = []
    # Always preserve payment_risk first
    pr = buckets.get("payment_risk", [])
    selected.extend(pr[:cap])
    remaining = cap - len(selected)
    if remaining <= 0:
        return selected

    stage_weights = (
        ("awaiting_reply", 3),
        ("proposal_sent_silent", 3),
        ("warm_silent", 1),
        ("delivered_silent", 1),
        ("cold_silent", 1),
    )
    active = [(st, w, buckets[st]) for st, w, in stage_weights if buckets.get(st)]
    if not active:
        return selected

    taken: dict[str, int] = {st: 0 for st, _, _ in active}
    total_weight = sum(w for _, w, _ in active)

    # Initial proportional floor (or 1 each in priority order when remaining < len(active))
    if remaining < len(active):
        for st, _, items in active:
            if remaining <= 0:
                break
            taken[st] = 1
            remaining -= 1
    else:
        for st, w, items in active:
            share = max(1, int(remaining * w / total_weight))
            take = min(len(items), share)
            taken[st] = take
        used = sum(taken.values())
        leftover = remaining - used
        # Fill any leftover slots by priority order
        while leftover > 0:
            progressed = False
            for st, _, items in active:
                if leftover <= 0:
                    break
                if taken[st] < len(items):
                    taken[st] += 1
                    leftover -= 1
                    progressed = True
            if not progressed:
                break

    for st, _, items in active:
        selected.extend(items[: taken[st]])

    selected.sort(key=lambda x: (_STAGE_RANK.get(x["stage"], 0), x["score"], x["last_message_ts"]), reverse=True)
    return selected[:cap]
