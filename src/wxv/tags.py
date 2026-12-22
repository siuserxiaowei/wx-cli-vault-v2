from __future__ import annotations

import re
from collections import defaultdict
from typing import Iterable

from .messages import body, display_sender, sender


RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("AI工具", ("AI", "人工智能", "大模型", "SkyDive", "Gemini", "Claude", "自动化")),
    ("独立开发", ("独立开发", "开发者", "小游戏", "应用", "网站", "产品")),
    ("硬件与穿戴", ("硬件", "PCB", "穿戴", "AI玩具", "机器人", "3D打印")),
    ("出海与GEO", ("出海", "GEO", "海外", "SEO", "自媒体", "eSIM")),
    ("To B项目", ("To B", "私有化", "政府", "企业", "研究院", "部署")),
    ("支付与服务", ("支付", "Paddle", "订阅", "服务器", "GPU", "算力")),
    ("行业趋势", ("趋势", "风向", "行业", "项目方向", "动态")),
)


def _matches(content: str, word: str) -> bool:
    # ASCII terms such as AI and GEO need token boundaries. Plain substring
    # matching would classify ordinary words like "email" as AI-related.
    if word.isascii() and word.replace(" ", "").isalpha():
        return bool(re.search(rf"(?<![A-Za-z]){re.escape(word)}(?![A-Za-z])", content, re.IGNORECASE))
    return bool(re.search(re.escape(word), content, re.IGNORECASE))


def _matched_tags(content: str) -> list[tuple[str, str]]:
    matches: list[tuple[str, str]] = []
    for tag, words in RULES:
        for word in words:
            if _matches(content, word):
                matches.append((tag, word))
                break
    return matches


def suggest(messages: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    by_person: dict[str, set[str]] = defaultdict(set)
    evidence: dict[str, set[str]] = defaultdict(set)
    message_hits: dict[str, set[int]] = defaultdict(set)
    for index, message in enumerate(messages):
        person = display_sender(message)
        content = body(message)
        if not content:
            continue
        for tag, word in _matched_tags(content):
            by_person[person].add(tag)
            evidence[person].add(word)
            message_hits[person].add(index)
    result: list[dict[str, Any]] = []
    for person, tags in by_person.items():
        confidence = "high" if len(message_hits[person]) >= 4 else "medium" if len(message_hits[person]) >= 2 else "low"
        result.append(
            {
                "display_name": person,
                "tags": sorted(tags),
                "evidence": [f"命中关键词“{word}”" for word in sorted(evidence[person])],
                "confidence": confidence,
                "needs_review": True,
            }
        )
    return sorted(result, key=lambda item: item["display_name"])
