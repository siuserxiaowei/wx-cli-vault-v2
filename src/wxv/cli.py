from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .adapter import WxCli
from .config import Settings
from .errors import WxvError
from .redact import clean
from .report import create_feishu_doc, todo_markdown
from .todos import scan_sessions
from .workflows import digest, group_members, save_digest, stats


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wxv", description="Read-only WeChat workflow layer")
    parser.add_argument("--redact-identifiers", action="store_true", help="hide wxid and chatroom IDs")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("contacts", help="search contacts")
    p.add_argument("--search")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("query", help="read one conversation")
    p.add_argument("chat")
    p.add_argument("--since", default="7d")
    p.add_argument("--until")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--all", action="store_true", dest="all_messages")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("search", help="full-text search")
    p.add_argument("keyword")
    p.add_argument("--since", default="30d")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("timeline", help="recent cross-conversation messages")
    p.add_argument("--since", default="24h")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("sessions", help="recent sessions")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("members", help="read group owner, announcement and members")
    p.add_argument("group")
    p.add_argument("--no-refresh", action="store_true", help="use the existing decrypted cache")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("stats", help="message and speaker statistics")
    p.add_argument("chat")
    p.add_argument("--since", default="30d")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("digest", help="make a private digest and tag suggestion file")
    p.add_argument("chat")
    p.add_argument("--since", default="30d")
    p.add_argument("--save", action="store_true")
    p.add_argument("--include-messages", action="store_true")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("refresh", help="ask wx-cli to incrementally refresh its cache")
    p = sub.add_parser("doctor", help="show external wx-cli status")
    p = sub.add_parser("todo", help="scan conversations for likely unfinished actions")
    p.add_argument("--since", default="30d")
    p.add_argument("--max-sessions", type=int, default=20_000)
    p.add_argument("--per-chat", type=int, default=120)
    p.add_argument("--max-messages", type=int, default=100_000)
    p.add_argument("--feishu", action="store_true", help="write the result directly to a new Feishu document")
    p.add_argument("--title", default="微信待办扫描", help="Feishu document title")
    p.add_argument("--json", action="store_true")
    return parser


def _emit(value: Any, *, as_json: bool) -> None:
    if as_json or not isinstance(value, str):
        print(json.dumps(value, ensure_ascii=False, indent=2))
    else:
        print(value)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    settings = Settings.load()
    wx = WxCli(settings)
    try:
        if args.command == "contacts":
            value = wx.contacts(args.search, args.limit)
        elif args.command == "query":
            value = wx.query(args.chat, since=args.since, until=args.until, limit=args.limit, all_messages=args.all_messages)
        elif args.command == "search":
            value = wx.search(args.keyword, since=args.since)
        elif args.command == "timeline":
            value = wx.timeline(since=args.since, limit=args.limit)
        elif args.command == "sessions":
            value = wx.sessions(args.limit)
        elif args.command == "members":
            value = group_members(wx, settings, args.group, identifiers=args.redact_identifiers, refresh=not args.no_refresh)
        elif args.command == "stats":
            value = stats(wx, args.chat, since=args.since)
        elif args.command == "digest":
            value = digest(
                wx,
                args.chat,
                since=args.since,
                identifiers=args.redact_identifiers,
                include_messages=args.include_messages,
            )
            if args.save:
                path = save_digest(settings, args.chat, value, identifiers=args.redact_identifiers)
                value["saved_to"] = str(path)
        elif args.command == "refresh":
            value = wx.refresh()
        elif args.command == "doctor":
            value = wx.status()
        elif args.command == "todo":
            value = scan_sessions(
                wx,
                since=args.since,
                max_sessions=args.max_sessions,
                per_chat=args.per_chat,
                max_messages=args.max_messages,
            )
            if args.feishu:
                clean_value = clean(value, identifiers=args.redact_identifiers)
                response = create_feishu_doc(todo_markdown(clean_value, title=args.title), title=args.title)
                document = response.get("data", {}).get("document", {})
                value = {
                    "since": value.get("since"),
                    "scanned_sessions": value.get("scanned_sessions"),
                    "scanned_messages": value.get("scanned_messages"),
                    "todo_count": value.get("todo_count"),
                    "truncated": value.get("truncated"),
                    "feishu_url": document.get("url"),
                }
        else:
            raise WxvError(f"未知命令：{args.command}")
        _emit(clean(value, identifiers=args.redact_identifiers), as_json=getattr(args, "json", False))
        return 0
    except WxvError as exc:
        print(f"wxv: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
