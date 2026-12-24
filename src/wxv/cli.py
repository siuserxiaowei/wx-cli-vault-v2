from __future__ import annotations

import argparse
import json
import math
import pathlib
import sys
import time
from typing import Any

from . import __version__
from .adapter import WxCli
from .cache import VaultStore, check_freshness, ensure_fresh, resolve_account_dir
from .config import Settings
from .errors import ExternalCommandError, WxvError
from .followup import scan_followup
from .images import scan_images
from .moments import query_moments
from .pending import load_pending_state, save_pending_state, scan_pending
from .redact import clean
from .report import create_feishu_doc, render_markdown, write_private_file
from .timeparse import format_ts, iso_now, parse_timestamp
from .transfers import scan_transfers
from .workflows import digest, group_members, save_digest, stats

SCHEMA_VERSION = "2.0"


def _add_common_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", dest="as_json", action="store_true", default=argparse.SUPPRESS, help="output canonical JSON")
    parser.add_argument("--format", choices=("json", "text"), default=argparse.SUPPRESS, help="alias for --json")
    parser.add_argument("--redact-identifiers", action="store_true", default=argparse.SUPPRESS, help="mask wxid/chatroom/openim/gh/phone/transfer_id")
    parser.add_argument("-o", "--output", default=argparse.SUPPRESS, help="write output privately (0600) to path")
    parser.add_argument("--feishu", action="store_true", default=argparse.SUPPRESS, help="create a Feishu document from the report")
    parser.add_argument("--parent-token", default=argparse.SUPPRESS, help="optional Feishu wiki node or folder token for --feishu")
    parser.add_argument("--title", default=argparse.SUPPRESS, help="report / Feishu document title")
    parser.add_argument("--refresh", action="store_true", default=argparse.SUPPRESS, help="force incremental wx-cli cache refresh")
    parser.add_argument("--no-refresh", action="store_true", default=argparse.SUPPRESS, help="skip automatic freshness refresh")
    parser.add_argument("--account", default=argparse.SUPPRESS, help="override active WeChat account dir or base wxid")


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    _add_common_flags(common)

    parser = argparse.ArgumentParser(
        prog="wxv",
        description="Unified read-only macOS WeChat workflow CLI over wx-cli (V1 + V2 fusion)",
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # Core sales & inbox workflows
    p = sub.add_parser("followup", parents=[common], help="commercial customer follow-up radar (full thread + Moments + transfers)")
    p.add_argument("--since", default="14d")
    p.add_argument("--until")
    p.add_argument("--silent-min-days", type=float, default=1.0)
    p.add_argument("--silent-max-days", type=float, default=14.0)
    p.add_argument("--context-msgs", type=int, default=30)
    p.add_argument("--max-group-members", type=int, default=20)
    p.add_argument("--moments-days", type=int, default=30)
    p.add_argument("--no-moments", action="store_true")
    p.add_argument("--include-openim", action="store_true")
    p.add_argument("--stage", action="append", choices=("payment_risk", "awaiting_reply", "proposal_sent_silent", "warm_silent", "delivered_silent", "cold_silent", "disqualified"))
    p.add_argument("--chat", help="inspect leads matching a chat name/wxid substring")
    p.add_argument("--limit", type=int, default=50)

    p = sub.add_parser("pending", parents=[common], help="precision awaiting-reply inbox (@me, quote-me, transfers, missed calls)")
    p.add_argument("--since", default="48h")
    p.add_argument("--until")
    p.add_argument("--pending-days", type=int, default=7)
    p.add_argument("--transfer-lookback-days", type=int, default=7)
    p.add_argument("--since-last", action="store_true")
    p.add_argument("--previous", help="path to previous pending JSON state")
    p.add_argument("--no-update-state", action="store_true")
    p.add_argument("--at-all-per-group", type=int, default=2)
    p.add_argument("--at-all-total", type=int, default=20)
    p.add_argument("--mention-per-group", type=int, default=2)
    p.add_argument("--mention-total", type=int, default=20)

    p = sub.add_parser("todo", parents=[common], help="(deprecated alias for pending)")
    p.add_argument("--since", default="48h")
    p.add_argument("--until")
    p.add_argument("--pending-days", type=int, default=7)
    p.add_argument("--transfer-lookback-days", type=int, default=7)
    p.add_argument("--since-last", action="store_true")
    p.add_argument("--previous")
    p.add_argument("--no-update-state", action="store_true")

    p = sub.add_parser("transfers", parents=[common], help="multi-currency chat transfer ledger + 24h unreceived/expired alarms")
    p.add_argument("--since", default="90d")
    p.add_argument("--until")
    p.add_argument("--chat", action="append")
    p.add_argument("--status", action="append")
    p.add_argument("--alarm-only", action="store_true")
    p.add_argument("--alarm-hours", type=int, default=24)
    p.add_argument("--fail-on-alarm", action="store_true")

    p = sub.add_parser("moments", parents=[common], help="query WeChat Moments (sns.db) with optional competitor/ad risk scan")
    p.add_argument("--name")
    p.add_argument("--username", action="append")
    p.add_argument("--keyword")
    p.add_argument("--since", default="30d")
    p.add_argument("--until")
    p.add_argument("--risk-scan", action="store_true")
    p.add_argument("--limit", type=int, default=30)

    p = sub.add_parser("unread", parents=[common], help="list unread sessions with summaries")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--type", choices=("all", "private", "group"), default="all")
    p.add_argument("--exclude-muted", action="store_true")

    p = sub.add_parser("favorites", parents=[common], help="search WeChat favorites (favorite.db)")
    p.add_argument("--type", choices=("text", "image", "video", "article", "file", "note", "video_channel"))
    p.add_argument("--query")
    p.add_argument("--limit", type=int, default=30)

    p = sub.add_parser("images", parents=[common], help="locate chat images via packed_info_data md5, decode and OCR")
    p.add_argument("chat")
    p.add_argument("--since", default="30d")
    p.add_argument("--until")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--decode", action="store_true")
    p.add_argument("--ocr", action="store_true")
    p.add_argument("--out-dir")

    # Direct wx-cli & cache utilities
    p = sub.add_parser("freshness", parents=[common], help="check if decrypted wx-cli cache lags behind live WeChat DB/WAL")

    p = sub.add_parser("contacts", parents=[common], help="search contacts via wx-cli")
    p.add_argument("--search")
    p.add_argument("--limit", type=int, default=50)

    p = sub.add_parser("query", parents=[common], help="read conversation messages via wx-cli")
    p.add_argument("chat")
    p.add_argument("--since", default="30d")
    p.add_argument("--until")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--all", action="store_true", dest="all_messages")

    p = sub.add_parser("search", parents=[common], help="full-text search via wx-cli")
    p.add_argument("keyword")
    p.add_argument("--since", default="30d")

    p = sub.add_parser("timeline", parents=[common], help="cross-conversation recent timeline via wx-cli")
    p.add_argument("--since", default="24h")
    p.add_argument("--limit", type=int, default=50)

    p = sub.add_parser("sessions", parents=[common], help="recent sessions via wx-cli")
    p.add_argument("--limit", type=int, default=20)

    p = sub.add_parser("members", parents=[common], help="read group owner, announcement and members")
    p.add_argument("group")

    p = sub.add_parser("stats", parents=[common], help="message and speaker statistics")
    p.add_argument("chat")
    p.add_argument("--since", default="30d")

    p = sub.add_parser("digest", parents=[common], help="generate group digest and evidence-backed tag suggestions")
    p.add_argument("chat")
    p.add_argument("--since", default="30d")
    p.add_argument("--save", action="store_true")
    p.add_argument("--include-messages", action="store_true")

    sub.add_parser("refresh", parents=[common], help="run `wx-cli decrypt --incremental`")
    sub.add_parser("doctor", parents=[common], help="show external wx-cli status and cache freshness")
    sub.add_parser("status", parents=[common], help="show external wx-cli status (supports --redact-identifiers and --json)")

    # Safe non-key passthroughs for low-level wx-cli primitives (key commands intentionally excluded to keep wxv read-only & zero-secret)
    for cmd in ("decode-image", "server"):
        pp = sub.add_parser(cmd, help=f"passthrough directly to `wx-cli {cmd}`")
        pp.add_argument("extra", nargs=argparse.REMAINDER)

    return parser


def _cache_root(wx: WxCli) -> pathlib.Path:
    paths = wx.paths()
    root_value = paths.get("cache_root")
    if not root_value:
        raise WxvError("wx-cli 没有提供 cache_root")
    return pathlib.Path(str(root_value)).expanduser()


def _wrap_envelope(
    command: str,
    payload: dict[str, Any],
    *,
    redacted: bool,
    freshness: dict[str, Any] | None = None,
    window: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "command": command,
        "generated_at": iso_now(),
        "redacted": redacted,
    }
    if freshness is not None:
        out["freshness"] = freshness
    if window is not None:
        out["window"] = window
    out.update(payload)
    out.setdefault("warnings", [])
    return out


def _emit_result(
    command: str,
    value: Any,
    *,
    as_json: bool,
    redact: bool,
    output_path: str | None,
    feishu: bool,
    parent_token: str | None,
    title: str,
) -> int:
    cleaned = clean(value, identifiers=redact)
    exit_code = 0

    saved_to: str | None = None
    if output_path:
        target = pathlib.Path(output_path).expanduser()
        if as_json or target.suffix.lower() == ".json":
            text_out = json.dumps(cleaned, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        elif isinstance(cleaned, dict):
            text_out = render_markdown(command, cleaned, title=title) + "\n"
        else:
            text_out = str(cleaned) + "\n"
        write_private_file(target, text_out)
        saved_to = str(target)
        if isinstance(cleaned, dict):
            cleaned["saved_to"] = saved_to

    if feishu and isinstance(cleaned, dict):
        md = render_markdown(command, cleaned, title=title)
        try:
            resp = create_feishu_doc(md, title=title, parent_token=parent_token)
            doc = resp.get("data", {}).get("document", {})
            cleaned["feishu_url"] = doc.get("url")
            cleaned["feishu_document_id"] = doc.get("document_id")
        except ExternalCommandError as exc:
            cleaned.setdefault("warnings", []).append(f"飞书文档创建失败：{exc}")
            print(f"wxv: warning: {exc}", file=sys.stderr)
            exit_code = 3

    if as_json:
        print(json.dumps(cleaned, ensure_ascii=False, indent=2, allow_nan=False))
    elif isinstance(cleaned, dict) and command in {"followup", "pending", "todo", "transfers"}:
        if saved_to and not feishu:
            print(f"已保存至 {saved_to}（权限 0600）")
            if cleaned.get("summary"):
                print(json.dumps(cleaned["summary"], ensure_ascii=False, indent=2, allow_nan=False))
        else:
            print(render_markdown(command, cleaned, title=title))
            if cleaned.get("feishu_url"):
                print(f"\n飞书文档：{cleaned['feishu_url']}")
    elif isinstance(cleaned, str):
        print(cleaned)
    else:
        print(json.dumps(cleaned, ensure_ascii=False, indent=2, allow_nan=False))

    return exit_code


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    as_json = bool(getattr(args, "as_json", False) or getattr(args, "format", None) == "json")
    redact = bool(getattr(args, "redact_identifiers", False))
    output_path = getattr(args, "output", None)
    feishu = bool(getattr(args, "feishu", False))
    parent_token = getattr(args, "parent_token", None)
    refresh = bool(getattr(args, "refresh", False))
    no_refresh = bool(getattr(args, "no_refresh", False))
    account = getattr(args, "account", None)

    try:
        settings = Settings.load(account=account)
        wx = WxCli(settings)

        # Low-level non-key passthrough commands
        if args.command in {"decode-image", "server"}:
            return wx.passthrough([args.command, *getattr(args, "extra", [])])

        now_ts = int(time.time())
        default_titles = {
            "followup": "微信客户跟进雷达",
            "pending": "微信待处理收件箱",
            "todo": "微信待处理收件箱",
            "transfers": "微信转账多币种台账",
            "moments": "微信朋友圈检索",
            "unread": "微信未读会话汇总",
            "favorites": "微信收藏夹检索",
            "images": "微信聊天图片检索",
            "digest": "微信群聊摘要",
        }
        title = getattr(args, "title", None) or default_titles.get(args.command, f"wxv {args.command}")

        if args.command == "status":
            status_txt = wx.status().strip()
            value = _wrap_envelope("status", {"status_text": status_txt}, redacted=redact) if as_json else status_txt
            return _emit_result("status", value, as_json=as_json, redact=redact, output_path=output_path, feishu=feishu, parent_token=parent_token, title=title)

        if args.command == "freshness":
            root = _cache_root(wx)
            info = check_freshness(root, account=settings.account)
            value = _wrap_envelope("freshness", {"freshness": info}, redacted=redact)
            return _emit_result("freshness", value, as_json=as_json, redact=redact, output_path=output_path, feishu=feishu, parent_token=parent_token, title=title)

        if args.command == "refresh":
            out = wx.refresh()
            value = _wrap_envelope("refresh", {"output": out.strip()}, redacted=redact) if as_json else out.strip()
            return _emit_result("refresh", value, as_json=as_json, redact=redact, output_path=output_path, feishu=feishu, parent_token=parent_token, title=title)

        if args.command == "doctor":
            status_txt = wx.status().strip()
            fresh_info = None
            try:
                fresh_info = check_freshness(_cache_root(wx), account=settings.account)
            except WxvError:
                pass
            value = _wrap_envelope("doctor", {"status_text": status_txt, "freshness": fresh_info}, redacted=redact) if as_json else status_txt
            return _emit_result("doctor", value, as_json=as_json, redact=redact, output_path=output_path, feishu=feishu, parent_token=parent_token, title=title)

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
            value = group_members(wx, settings, args.group, identifiers=redact, refresh=not no_refresh)
        elif args.command == "stats":
            value = stats(wx, args.chat, since=args.since)
        elif args.command == "digest":
            value = digest(wx, args.chat, since=args.since, identifiers=redact, include_messages=args.include_messages)
            if args.save:
                path = save_digest(settings, args.chat, value, identifiers=redact)
                value["saved_to"] = str(path)
        elif args.command in {"followup", "pending", "todo", "transfers", "moments", "unread", "favorites", "images"}:
            cmd = args.command
            if cmd == "todo":
                print("wxv: 'todo' 已弃用，自动转发至精准收件箱 'pending'", file=sys.stderr)
                cmd = "pending"

            root = _cache_root(wx)
            fresh = ensure_fresh(wx, root, account=settings.account, refresh=refresh, no_refresh=no_refresh)
            acct_dir = resolve_account_dir(root, settings.account)
            db_storage = acct_dir / "db_storage"

            with VaultStore(db_storage, fresh["me_wxid"]) as store:
                if cmd == "followup":
                    if not math.isfinite(args.silent_min_days) or not math.isfinite(args.silent_max_days):
                        raise WxvError("silent-min-days / silent-max-days 必须是有限数字")
                    if args.silent_min_days < 0 or args.silent_max_days < 0:
                        raise WxvError("silent-min-days / silent-max-days 不能为负数")
                    if args.silent_min_days > args.silent_max_days:
                        raise WxvError("silent-min-days 不能大于 silent-max-days")
                    until_ts = parse_timestamp(args.until, now=now_ts) if args.until else now_ts
                    since_ts = parse_timestamp(args.since, now=until_ts)
                    res = scan_followup(
                        store,
                        since_ts=since_ts,
                        until_ts=until_ts,
                        silent_min_days=args.silent_min_days,
                        silent_max_days=args.silent_max_days,
                        context_msgs=args.context_msgs,
                        max_group_members=args.max_group_members,
                        moments_days=args.moments_days,
                        enable_moments=not args.no_moments,
                        include_openim_bots=args.include_openim,
                        stage_filters=args.stage,
                        chat_filter=args.chat,
                        limit=args.limit,
                        now=now_ts,
                    )
                    win = {"since": since_ts, "until": until_ts, "since_text": format_ts(since_ts), "until_text": format_ts(until_ts), "how": args.since}
                    value = _wrap_envelope("followup", res, redacted=redact, freshness=fresh, window=win)

                elif cmd == "pending":
                    state_path = settings.resolved_state_dir / "pending-last.json"
                    prev_path = pathlib.Path(args.previous).expanduser() if getattr(args, "previous", None) else state_path
                    prev_state = load_pending_state(prev_path) if (getattr(args, "since_last", False) or getattr(args, "previous", None)) else None
                    until_ts = parse_timestamp(getattr(args, "until", None), now=now_ts) if getattr(args, "until", None) else now_ts
                    if getattr(args, "since_last", False) and prev_state and prev_state.get("window", {}).get("until"):
                        since_ts = int(prev_state["window"]["until"])
                        how = "since-last"
                    else:
                        since_ts = parse_timestamp(getattr(args, "since", "48h"), now=until_ts)
                        how = getattr(args, "since", "48h")
                    res = scan_pending(
                        store,
                        since_ts=since_ts,
                        until_ts=until_ts,
                        pending_days=getattr(args, "pending_days", 7),
                        transfer_lookback_days=getattr(args, "transfer_lookback_days", 7),
                        at_all_per_group=getattr(args, "at_all_per_group", 2),
                        at_all_total=getattr(args, "at_all_total", 20),
                        mention_per_group=getattr(args, "mention_per_group", 2),
                        mention_total=getattr(args, "mention_total", 20),
                        previous_state=prev_state,
                        now=now_ts,
                    )
                    win = {"since": since_ts, "until": until_ts, "since_text": format_ts(since_ts), "until_text": format_ts(until_ts), "how": how}
                    state_updated = False
                    if getattr(args, "since_last", False) and not getattr(args, "no_update_state", False):
                        save_pending_state(
                            state_path,
                            {
                                "window": win,
                                "private_pending": [
                                    {"chat_key": p["chat_key"], "last_ts": p["last_ts"]} for p in res["private_pending"]
                                ],
                            },
                        )
                        state_updated = True
                    res["state_file"] = str(state_path)
                    res["state_updated"] = state_updated
                    value = _wrap_envelope("pending", res, redacted=redact, freshness=fresh, window=win)

                elif cmd == "transfers":
                    until_ts = parse_timestamp(args.until, now=now_ts) if args.until else now_ts
                    since_ts = parse_timestamp(args.since, now=until_ts)
                    res = scan_transfers(
                        store,
                        since_ts=since_ts,
                        until_ts=until_ts,
                        chat_filters=args.chat,
                        status_filters=args.status,
                        alarm_only=args.alarm_only,
                        alarm_hours=args.alarm_hours,
                        now=now_ts,
                    )
                    win = {"since": since_ts, "until": until_ts, "since_text": format_ts(since_ts), "until_text": format_ts(until_ts), "how": args.since}
                    value = _wrap_envelope("transfers", res, redacted=redact, freshness=fresh, window=win)
                    code = _emit_result("transfers", value, as_json=as_json, redact=redact, output_path=output_path, feishu=feishu, parent_token=parent_token, title=title)
                    if args.fail_on_alarm and res["summary"]["alarm_count"] > 0 and code == 0:
                        return 4
                    return code

                elif cmd == "moments":
                    until_ts = parse_timestamp(args.until, now=now_ts) if args.until else now_ts
                    since_ts = parse_timestamp(args.since, now=until_ts)
                    res = query_moments(
                        store,
                        usernames=args.username,
                        name_query=args.name,
                        keyword=args.keyword,
                        since_ts=since_ts,
                        until_ts=until_ts,
                        limit=args.limit,
                        risk_scan=args.risk_scan,
                    )
                    win = {"since": since_ts, "until": until_ts, "since_text": format_ts(since_ts), "until_text": format_ts(until_ts), "how": args.since}
                    value = _wrap_envelope("moments", res, redacted=redact, freshness=fresh, window=win)

                elif cmd == "unread":
                    items = store.read_unread(limit=args.limit, chat_type=args.type, exclude_muted=args.exclude_muted)
                    res = {
                        "summary": {
                            "unread_sessions": len(items),
                            "unread_messages_sum": sum(i["unread"] for i in items),
                            "private_count": sum(1 for i in items if i["chat_type"] == "private"),
                            "group_count": sum(1 for i in items if i["chat_type"] == "group"),
                        },
                        "items": items,
                    }
                    value = _wrap_envelope("unread", res, redacted=redact, freshness=fresh)

                elif cmd == "favorites":
                    items = store.read_favorites(fav_type=args.type, query=args.query, limit=args.limit)
                    res = {"summary": {"total": len(items)}, "items": items}
                    value = _wrap_envelope("favorites", res, redacted=redact, freshness=fresh)

                elif cmd == "images":
                    until_ts = parse_timestamp(args.until, now=now_ts) if args.until else now_ts
                    since_ts = parse_timestamp(args.since, now=until_ts)
                    res = scan_images(
                        store,
                        wx,
                        args.chat,
                        since_ts=since_ts,
                        until_ts=until_ts,
                        limit=args.limit,
                        decode=args.decode,
                        ocr=args.ocr,
                        out_dir=pathlib.Path(args.out_dir).expanduser() if args.out_dir else None,
                    )
                    value = _wrap_envelope("images", res, redacted=redact, freshness=fresh)
        else:
            raise WxvError(f"未知命令：{args.command}")

        return _emit_result(
            args.command if args.command != "todo" else "pending",
            value,
            as_json=as_json,
            redact=redact,
            output_path=output_path,
            feishu=feishu,
            parent_token=parent_token,
            title=title,
        )
    except (WxvError, ValueError, OSError) as exc:
        print(f"wxv: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
