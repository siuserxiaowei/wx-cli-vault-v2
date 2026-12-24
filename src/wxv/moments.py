from __future__ import annotations

import re
from typing import Any

from .cache import VaultStore

_PEER_AD_RE = re.compile(
    r"(代购.{0,12}(账号|会员|充值|开票)|"
    r"(充|代充).{0,10}(自己|官方)?账号.{0,20}(质保|包补|发票|对公)|"
    r"(可开|代开).{0,6}(普票|专票|发票).{0,12}(合同|对公)|"
    r"招代理|诚招代理|渠道价|源头货|批发价|号商|收号|出中转|低价出|"
    r"gpt\s*(plus|pro|5x|20x).{0,12}(代充|成品号|低价|现货|批发)|"
    r"claude.{0,12}(成品号|代充|中转|现货)|"
    r"gemini\s*(ultra|20x).{0,12}(现货|黑充|正充|代充))",
    re.IGNORECASE,
)

_PROMO_PUSH_RE = re.compile(
    r"(加\s*[vV微]|vx[:：]?\s*[a-zA-Z0-9_-]+|私信领取|扫码报名|名额有限|限时优惠|低价接单|引流|招合伙人)",
    re.IGNORECASE,
)


def analyze_moments_risk(posts: list[dict[str, Any]]) -> dict[str, Any]:
    """Classify a contact's recent Moments posts for competitor/peer or heavy ad signals."""
    suspicious: list[dict[str, Any]] = []
    red_flags: list[dict[str, Any]] = []
    promo_count = 0

    for post in posts:
        text = post.get("text") or ""
        if not text:
            continue
        peer_m = _PEER_AD_RE.search(text)
        promo_m = _PROMO_PUSH_RE.search(text)
        if peer_m:
            snippet = text.replace("\n", " ")[:140]
            suspicious.append(
                {
                    "time": post.get("time", ""),
                    "create_time": post.get("create_time", 0),
                    "reason": "peer_competitor_moments",
                    "matched": peer_m.group(0),
                    "snippet": snippet,
                }
            )
            red_flags.append(
                {
                    "code": "peer_competitor_moments",
                    "severity": "high",
                    "source": "moments",
                    "evidence": snippet,
                    "ts": post.get("create_time", 0),
                }
            )
        elif promo_m:
            promo_count += 1
            suspicious.append(
                {
                    "time": post.get("time", ""),
                    "create_time": post.get("create_time", 0),
                    "reason": "promo_ad_post",
                    "matched": promo_m.group(0),
                    "snippet": text.replace("\n", " ")[:140],
                }
            )

    if promo_count >= 3:
        red_flags.append(
            {
                "code": "spam_ad_moments",
                "severity": "medium",
                "source": "moments",
                "evidence": f"近期朋友圈含 {promo_count} 条营销/引流动态",
                "ts": suspicious[0]["create_time"] if suspicious else 0,
            }
        )

    # Deduplicate red_flags by code keeping highest severity / newest
    dedup: dict[str, dict[str, Any]] = {}
    for flag in red_flags:
        code = flag["code"]
        if code not in dedup or flag["ts"] > dedup[code]["ts"]:
            dedup[code] = flag

    return {
        "posts_checked": len(posts),
        "suspicious_posts": suspicious[:5],
        "red_flags": list(dedup.values()),
    }


def query_moments(
    store: VaultStore,
    *,
    usernames: list[str] | None = None,
    name_query: str | None = None,
    keyword: str | None = None,
    since_ts: int = 0,
    until_ts: int | None = None,
    limit: int = 30,
    risk_scan: bool = False,
) -> dict[str, Any]:
    status, posts = store.read_moments(
        usernames=usernames,
        name_query=name_query,
        keyword=keyword,
        since_ts=since_ts,
        until_ts=until_ts,
        limit=limit,
    )
    suspicious_count = 0
    if risk_scan:
        for post in posts:
            analysis = analyze_moments_risk([post])
            post["risk_flags"] = analysis["red_flags"]
            if analysis["suspicious_posts"]:
                suspicious_count += 1
    else:
        for post in posts:
            post["risk_flags"] = []

    contacts_matched = len({p["username"] for p in posts})
    return {
        "status": status,
        "summary": {
            "total": len(posts),
            "contacts_matched": contacts_matched,
            "suspicious_count": suspicious_count,
        },
        "items": posts,
    }
