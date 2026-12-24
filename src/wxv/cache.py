from __future__ import annotations

import hashlib
import os
import pathlib
import re
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Iterator

_MSG_SHARD_RE = re.compile(r"^message_\d+\.db$")
_SORT_SEQ_SLACK_SECONDS = 7200  # 2h slack for WeChat v4.2.x sort_seq vs create_time sync drift

from .errors import WxvError
from .timeparse import format_ts
from .xmlsafe import (
    TRANSFER_SUBTYPE,
    decode_blob,
    format_message,
    parse_xml_safe,
    split_local_type,
    strip_group_prefix,
    xml_text,
)

WECHAT_SOURCE_ROOT = pathlib.Path.home() / "Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files"

SYSTEM_ACCOUNTS = {
    "weixin",
    "filehelper",
    "newsapp",
    "fmessage",
    "floatbottle",
    "medianote",
    "qmessage",
    "qqmail",
    "tmessage",
    "brandsessionholder",
    "brandservicesessionholder",
    "notifymessage",
    "mphelper",
    "officialaccounts",
    "service_officialaccounts",
    "@placeholder_foldgroup",
    "@opencustomerservicemsg",
    "chatroom_session_box",
    "holder_weixin",
}


def message_table_name(username: str) -> str:
    return "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()


def base_wxid(account_dir_name: str) -> str:
    """Extract base wxid (e.g. `wxid_demo`) from `wxid_demo_0001`."""
    parts = account_dir_name.split("_")
    if len(parts) >= 3 and parts[0] == "wxid":
        return "_".join(parts[:-1])
    return account_dir_name


def is_system_account(username: str) -> bool:
    if not username:
        return True
    if (
        username in SYSTEM_ACCOUNTS
        or username.startswith("gh_")
        or username.endswith("@app")
        or username.endswith("@opencustomerservicemsg")
    ):
        return True
    return False


def is_group_chat(username: str) -> bool:
    return username.endswith("@chatroom") or username.endswith("@im.chatroom")


def is_openim(username: str) -> bool:
    return username.endswith("@openim") or username.endswith("@kefu.openim")


def is_private_chat(username: str) -> bool:
    return not is_system_account(username) and not is_group_chat(username)


def resolve_account_dir(cache_root: pathlib.Path, account: str | None = None) -> pathlib.Path:
    if not cache_root.exists():
        raise WxvError(f"找不到 wx-cli 缓存目录：{cache_root}（请先运行 wxv refresh）")
    candidates = [
        p for p in sorted(cache_root.iterdir()) if p.is_dir() and (p / "db_storage").is_dir()
    ]
    if not candidates:
        raise WxvError(f"缓存目录中没有已解密的微信账号：{cache_root}")
    if account:
        for p in candidates:
            if p.name == account or base_wxid(p.name) == account or account in p.name:
                return p
        raise WxvError(f"找不到指定账号的解密缓存：{account}")
    # Pick the most recently updated db_storage
    def _mtime(p: pathlib.Path) -> float:
        best = 0.0
        for rel in ("session/session.db", "contact/contact.db"):
            f = p / "db_storage" / rel
            if f.exists():
                best = max(best, f.stat().st_mtime)
        return best or p.stat().st_mtime

    return max(candidates, key=_mtime)


def _db_with_wal_mtime(path: pathlib.Path) -> float:
    best = path.stat().st_mtime if path.exists() else 0.0
    wal = pathlib.Path(str(path) + "-wal")
    if wal.exists():
        best = max(best, wal.stat().st_mtime)
    return best


def check_freshness(
    cache_root: pathlib.Path,
    *,
    account: str | None = None,
    source_root: pathlib.Path = WECHAT_SOURCE_ROOT,
    now: int | None = None,
) -> dict[str, Any]:
    acct_dir = resolve_account_dir(cache_root, account)
    cache_db_root = acct_dir / "db_storage"
    src_db_root = source_root / acct_dir.name / "db_storage"
    current = int(time.time()) if now is None else int(now)

    stale_dbs: list[dict[str, Any]] = []
    cache_times: list[float] = []
    watch_rels = [
        "contact/contact.db",
        "session/session.db",
        "sns/sns.db",
        "favorite/favorite.db",
    ]
    shard_names: set[str] = set()
    for base_dir in (cache_db_root / "message", src_db_root / "message"):
        if base_dir.is_dir():
            for p in base_dir.iterdir():
                if _MSG_SHARD_RE.match(p.name):
                    shard_names.add(p.name)
    for name in sorted(shard_names):
        watch_rels.append(f"message/{name}")

    def _read_marker_ns(marker: pathlib.Path) -> int | None:
        if not marker.exists():
            return None
        try:
            return int(marker.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None

    for rel in watch_rels:
        cpath = cache_db_root / rel
        spath = src_db_root / rel
        if cpath.exists():
            cm = cpath.stat().st_mtime
            cache_times.append(cm)
        else:
            cm = 0.0
        if spath.exists():
            wal_path = pathlib.Path(str(spath) + "-wal")
            db_marker = _read_marker_ns(pathlib.Path(str(cpath) + ".mtime"))
            wal_marker = _read_marker_ns(pathlib.Path(str(cpath) + ".wal_mtime"))
            is_lag = False
            sm = _db_with_wal_mtime(spath)
            if not cpath.exists():
                is_lag = True
            elif db_marker is not None:
                if spath.stat().st_mtime_ns > db_marker:
                    is_lag = True
                elif wal_path.exists() and (wal_marker is None or wal_path.stat().st_mtime_ns > wal_marker):
                    is_lag = True
            elif sm > cm + 2.0:
                is_lag = True
            if is_lag:
                stale_dbs.append(
                    {
                        "db": rel,
                        "source_time": format_ts(sm),
                        "cache_time": format_ts(cm),
                        "lag_seconds": max(0, int(sm - cm)),
                    }
                )

    core_ts = int(min(cache_times)) if cache_times else 0
    newest_ts = int(max(cache_times)) if cache_times else 0
    age_minutes = max(0, int((current - newest_ts) / 60)) if newest_ts else None
    gaps = []
    if stale_dbs:
        gaps.append(f"发现 {len(stale_dbs)} 个数据库（含 WAL）比 wx-cli 缓存更新")
    if age_minutes is not None and age_minutes > 120:
        gaps.append(f"核心缓存已超过 2 小时未刷新（约 {age_minutes} 分钟）")
    return {
        "account_dir": acct_dir.name,
        "me_wxid": base_wxid(acct_dir.name),
        "cache_db_storage": str(cache_db_root),
        "source_available": src_db_root.is_dir(),
        "core_cache_ts": core_ts,
        "newest_cache_ts": newest_ts,
        "core_cache_time": format_ts(newest_ts),
        "age_minutes": age_minutes,
        "stale": bool(stale_dbs),
        "stale_dbs": stale_dbs,
        "refreshed": False,
        "gaps": gaps,
    }


def ensure_fresh(
    wx: Any,
    cache_root: pathlib.Path,
    *,
    account: str | None = None,
    refresh: bool = False,
    no_refresh: bool = False,
    source_root: pathlib.Path = WECHAT_SOURCE_ROOT,
) -> dict[str, Any]:
    info = check_freshness(cache_root, account=account, source_root=source_root)
    if refresh or (not no_refresh and info["stale"]):
        wx.refresh()
        info = check_freshness(cache_root, account=account, source_root=source_root)
        info["refreshed"] = True
    return info


@dataclass
class ContactInfo:
    username: str
    alias: str
    remark: str
    nick_name: str
    chat_room_notify: int = 1

    @property
    def display_name(self) -> str:
        if self.remark and self.nick_name and self.remark != self.nick_name:
            return f"{self.remark} ({self.nick_name})"
        return self.remark or self.nick_name or self.alias or self.username

    @property
    def short_name(self) -> str:
        return self.remark or self.nick_name or self.alias or self.username


class VaultStore:
    """Fast, read-only SQLite accessor over wx-cli decrypted cache with reused DB handles."""

    def __init__(self, db_storage: pathlib.Path, me_wxid: str) -> None:
        self.db_storage = db_storage
        self.me_wxid = me_wxid
        self.me_set = {me_wxid, db_storage.parent.name}
        self._conns: list[sqlite3.Connection] = []
        self._msg_dbs: list[tuple[pathlib.Path, sqlite3.Connection, dict[int, str]]] = []
        self._table_index: dict[str, list[tuple[sqlite3.Connection, dict[int, str]]]] = {}
        self._contacts_cache: dict[str, ContactInfo] | None = None
        self._room_counts_cache: dict[str, int] | None = None
        self._indexed = False

    def __enter__(self) -> "VaultStore":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def close(self) -> None:
        for con in self._conns:
            try:
                con.close()
            except sqlite3.Error:
                pass
        self._conns.clear()
        self._msg_dbs.clear()
        self._table_index.clear()
        self._indexed = False

    def _open_ro(self, path: pathlib.Path) -> sqlite3.Connection | None:
        if not path.exists():
            return None
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            con.execute("PRAGMA query_only = ON")
            con.execute("PRAGMA busy_timeout = 3000")
        except sqlite3.Error:
            pass
        self._conns.append(con)
        return con

    def _ensure_msg_index(self) -> None:
        if self._indexed:
            return
        self._indexed = True
        msg_dir = self.db_storage / "message"
        if not msg_dir.is_dir():
            return
        for p in sorted(msg_dir.iterdir()):
            if not _MSG_SHARD_RE.match(p.name):
                continue
            con = self._open_ro(p)
            if con is None:
                continue
            n2i: dict[int, str] = {}
            try:
                for rowid, uname in con.execute("SELECT rowid, user_name FROM Name2Id"):
                    if uname:
                        n2i[int(rowid)] = str(uname)
            except sqlite3.Error:
                pass
            self._msg_dbs.append((p, con, n2i))
            try:
                for (tname,) in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'"
                ):
                    self._table_index.setdefault(str(tname), []).append((con, n2i))
            except sqlite3.Error:
                pass

    def contacts(self) -> dict[str, ContactInfo]:
        if self._contacts_cache is not None:
            return self._contacts_cache
        out: dict[str, ContactInfo] = {}
        con = self._open_ro(self.db_storage / "contact/contact.db")
        if con is not None:
            try:
                cols = {r[1] for r in con.execute("PRAGMA table_info(contact)")}
                notify_col = "chat_room_notify" if "chat_room_notify" in cols else "1"
                for u, alias, rem, nick, notify in con.execute(
                    f"SELECT username, alias, remark, nick_name, {notify_col} FROM contact"
                ):
                    if u:
                        out[str(u)] = ContactInfo(
                            username=str(u),
                            alias=str(alias or ""),
                            remark=str(rem or ""),
                            nick_name=str(nick or ""),
                            chat_room_notify=int(notify if notify is not None else 1),
                        )
            except sqlite3.Error:
                pass
        self._contacts_cache = out
        return out

    def display_name(self, username: str) -> str:
        c = self.contacts().get(username)
        return c.display_name if c else username

    def short_name(self, username: str) -> str:
        c = self.contacts().get(username)
        return c.short_name if c else username

    def my_names(self) -> list[str]:
        names: list[str] = []
        me = self.contacts().get(self.me_wxid)
        if me:
            for val in (me.nick_name, me.remark, me.alias):
                if val and len(val.strip()) >= 2 and val.strip() not in names:
                    names.append(val.strip())
        return names

    def group_member_counts(self) -> dict[str, int]:
        if self._room_counts_cache is not None:
            return self._room_counts_cache
        out: dict[str, int] = {}
        con = self._open_ro(self.db_storage / "contact/contact.db")
        if con is not None:
            try:
                for uname, cnt in con.execute(
                    """
                    SELECT r.username, COUNT(m.member_id)
                    FROM chat_room r
                    LEFT JOIN chatroom_member m ON m.room_id = r.id
                    GROUP BY r.username
                    """
                ):
                    if uname:
                        out[str(uname)] = int(cnt or 0)
            except sqlite3.Error:
                pass
        self._room_counts_cache = out
        return out

    def is_muted(self, username: str) -> bool:
        c = self.contacts().get(username)
        if c is None:
            return False
        return c.chat_room_notify == 0

    def sessions(self, *, since_ts: int = 0) -> list[dict[str, Any]]:
        con = self._open_ro(self.db_storage / "session/session.db")
        if con is None:
            return []
        rows: list[dict[str, Any]] = []
        try:
            cols = {r[1] for r in con.execute("PRAGMA table_info(SessionTable)")}
            has_hidden = "is_hidden" in cols
            has_sender = "last_msg_sender" in cols
            sql = (
                "SELECT username, unread_count, summary, last_timestamp, sort_timestamp"
                + (", is_hidden" if has_hidden else ", 0")
                + (", last_msg_sender" if has_sender else ", ''")
                + " FROM SessionTable WHERE last_timestamp >= ? ORDER BY last_timestamp DESC"
            )
            for u, unr, summ, lts, sts, hidden, lsender in con.execute(sql, (since_ts,)):
                if not u:
                    continue
                uname = str(u)
                rows.append(
                    {
                        "username": uname,
                        "display_name": self.display_name(uname),
                        "short_name": self.short_name(uname),
                        "unread": int(unr or 0),
                        "summary": str(summ or ""),
                        "last_ts": int(lts or 0),
                        "sort_ts": int(sts or 0),
                        "is_hidden": bool(hidden),
                        "last_sender": str(lsender or ""),
                        "muted": self.is_muted(uname),
                    }
                )
        except sqlite3.Error:
            pass
        return rows

    def read_messages(
        self,
        username: str,
        *,
        since_ts: int = 0,
        until_ts: int | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        if limit is not None and limit <= 0:
            return []
        self._ensure_msg_index()
        tname = message_table_name(username)
        hits = self._table_index.get(tname, [])
        if not hits:
            return []
        is_group = is_group_chat(username)
        items: list[dict[str, Any]] = []
        for con, n2i in hits:
            try:
                cols = {r[1] for r in con.execute(f'PRAGMA table_info("{tname}")')}
                has_seq = "sort_seq" in cols
                seq_col = "sort_seq" if has_seq else "create_time"
                srv_col = "server_id" if "server_id" in cols else "0"
                pack_col = "packed_info_data" if "packed_info_data" in cols else "NULL"
                where = ["create_time >= ?"]
                params: list[Any] = [since_ts]
                if has_seq and since_ts > 0:
                    # Push down indexed sort_seq range with 2h drift slack (only when sort_seq is ms-scaled)
                    where.append("(sort_seq < 100000000000 OR sort_seq >= ?)")
                    params.append(max(0, since_ts - _SORT_SEQ_SLACK_SECONDS) * 1000)
                if until_ts is not None:
                    where.append("create_time <= ?")
                    params.append(until_ts)
                order_col = "sort_seq" if has_seq else "create_time"
                order_limit = f" ORDER BY {order_col} DESC LIMIT {int(limit)}" if limit else f" ORDER BY {order_col} ASC"
                sql = (
                    f'SELECT local_id, {srv_col}, local_type, create_time, {seq_col}, '
                    f'real_sender_id, message_content, {pack_col} '
                    f'FROM "{tname}" WHERE {" AND ".join(where)}{order_limit}'
                )
                for lid, srv_id, ltype, cts, seq, rsid, content, pack in con.execute(sql, params):
                    raw = decode_blob(content)
                    sender = n2i.get(int(rsid), str(rsid)) if rsid is not None else ""
                    prefix_sender, clean_raw = strip_group_prefix(raw, is_group)
                    if prefix_sender:
                        sender = prefix_sender
                    is_me = sender in self.me_set
                    base, sub = split_local_type(ltype)
                    items.append(
                        {
                            "local_id": int(lid or 0),
                            "server_id": int(srv_id or 0),
                            "local_type": int(ltype or 0),
                            "base_type": base,
                            "sub_type": sub,
                            "create_time": int(cts or 0),
                            "sort_seq": int(seq or cts or 0),
                            "sender": sender,
                            "sender_display_name": self.short_name(sender) if sender else "",
                            "is_me": is_me,
                            "direction": "outgoing" if is_me else "incoming",
                            "raw_text": clean_raw,
                            "text": format_message(int(ltype or 0), clean_raw),
                            "packed_info_data": pack,
                        }
                    )
            except sqlite3.Error:
                continue
        items.sort(key=lambda m: (m["create_time"], m["sort_seq"], m["local_id"]))
        if limit and len(items) > limit:
            return items[-limit:]
        return items

    def ever_replied(self, username: str) -> bool:
        """Fast check whether ME has ever sent any message in `username`."""
        self._ensure_msg_index()
        tname = message_table_name(username)
        for con, n2i in self._table_index.get(tname, []):
            me_ids = [rid for rid, u in n2i.items() if u in self.me_set]
            if not me_ids:
                continue
            placeholders = ",".join("?" for _ in me_ids)
            try:
                row = con.execute(
                    f'SELECT 1 FROM "{tname}" WHERE real_sender_id IN ({placeholders}) LIMIT 1',
                    me_ids,
                ).fetchone()
                if row is not None:
                    return True
            except sqlite3.Error:
                continue
        return False

    def iter_transfer_events(
        self,
        *,
        since_ts: int = 0,
        until_ts: int | None = None,
        usernames: list[str] | None = None,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        """Yield `(chat_username, message_dict)` for all WeChat transfer records in window."""
        self._ensure_msg_index()
        transfer_type = (TRANSFER_SUBTYPE << 32) | 49
        target_users = usernames if usernames is not None else [
            s["username"] for s in self.sessions(since_ts=0) if not is_system_account(s["username"])
        ]
        seen_tables: set[str] = set()
        for uname in target_users:
            tname = message_table_name(uname)
            if tname in seen_tables:
                continue
            seen_tables.add(tname)
            is_group = is_group_chat(uname)
            for con, n2i in self._table_index.get(tname, []):
                try:
                    where = ["local_type = ?", "create_time >= ?"]
                    params: list[Any] = [transfer_type, since_ts]
                    if until_ts is not None:
                        where.append("create_time <= ?")
                        params.append(until_ts)
                    sql = (
                        f'SELECT local_id, local_type, create_time, real_sender_id, message_content '
                        f'FROM "{tname}" WHERE {" AND ".join(where)} ORDER BY create_time ASC'
                    )
                    for lid, ltype, cts, rsid, content in con.execute(sql, params):
                        raw = decode_blob(content)
                        sender = n2i.get(int(rsid), str(rsid)) if rsid is not None else ""
                        prefix_sender, clean_raw = strip_group_prefix(raw, is_group)
                        if prefix_sender:
                            sender = prefix_sender
                        yield uname, {
                            "local_id": int(lid or 0),
                            "local_type": int(ltype or 0),
                            "create_time": int(cts or 0),
                            "sender": sender,
                            "is_me": sender in self.me_set,
                            "raw_text": clean_raw,
                        }
                except sqlite3.Error:
                    continue

    def read_moments(
        self,
        *,
        usernames: list[str] | None = None,
        name_query: str | None = None,
        keyword: str | None = None,
        since_ts: int = 0,
        until_ts: int | None = None,
        limit: int = 50,
    ) -> tuple[str, list[dict[str, Any]]]:
        """Read parsed Moments posts from `sns/sns.db`. Returns `(status, posts)`."""
        if limit <= 0:
            return "empty", []
        sns_path = self.db_storage / "sns/sns.db"
        con = self._open_ro(sns_path)
        if con is None:
            return "unavailable", []

        filter_users: set[str] | None = set(usernames) if usernames else None
        if name_query:
            q = name_query.lower()
            matched = {
                u
                for u, c in self.contacts().items()
                if q in c.remark.lower() or q in c.nick_name.lower() or q in c.alias.lower() or q in u.lower()
            }
            filter_users = matched if filter_users is None else (filter_users & matched)
            if not filter_users:
                return "ok", []

        posts: list[dict[str, Any]] = []
        try:
            where = []
            params: list[Any] = []
            if filter_users is not None:
                placeholders = ",".join("?" for _ in filter_users)
                where.append(f"user_name IN ({placeholders})")
                params.extend(sorted(filter_users))
            sql = "SELECT tid, user_name, content FROM SnsTimeLine"
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY tid DESC"
            older_streak = 0
            for tid, uname, content in con.execute(sql, params):
                raw = decode_blob(content)
                root = parse_xml_safe(raw)
                if root is None:
                    continue
                tlo = root.find("TimelineObject")
                if tlo is None:
                    tlo = root
                cts_str = xml_text(tlo, "createTime")
                try:
                    cts = int(cts_str)
                except ValueError:
                    cts = 0
                if cts and since_ts and cts < since_ts:
                    if filter_users is None:
                        older_streak += 1
                        if older_streak >= 200:
                            break
                    continue
                older_streak = 0
                if cts and until_ts is not None and cts > until_ts:
                    continue
                desc = xml_text(tlo, "contentDesc")
                co = tlo.find("ContentObject")
                title = xml_text(co, "title") if co is not None else ""
                co_url = xml_text(co, "contentUrl") if co is not None else ""
                links: list[str] = [co_url] if co_url else []
                media_count = 0
                if co is not None:
                    ml = co.find("mediaList")
                    if ml is not None:
                        for media in ml.findall("media"):
                            media_count += 1
                            murl = xml_text(media, "url")
                            if murl and murl not in links:
                                links.append(murl)
                full_text = " ".join(part for part in (desc, title) if part).strip()
                if keyword and keyword.lower() not in full_text.lower():
                    continue
                user_str = str(uname or xml_text(tlo, "username"))
                posts.append(
                    {
                        "tid": str(tid),
                        "username": user_str,
                        "display_name": self.display_name(user_str),
                        "create_time": cts,
                        "time": format_ts(cts),
                        "text": full_text,
                        "title": title,
                        "links": links[:5],
                        "media_count": media_count,
                    }
                )
                if len(posts) >= limit:
                    break
        except sqlite3.Error:
            return "error", []
        posts.sort(key=lambda p: p["create_time"], reverse=True)
        return ("ok" if posts else "empty"), posts[:limit]

    def read_favorites(
        self,
        *,
        fav_type: str | None = None,
        query: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        con = self._open_ro(self.db_storage / "favorite/favorite.db")
        if con is None:
            return []
        type_map = {
            1: "text",
            2: "image",
            4: "video",
            5: "article",
            7: "music",
            8: "file",
            14: "chat_record",
            18: "note",
            20: "video_channel",
        }
        items: list[dict[str, Any]] = []
        try:
            for lid, ftype, utime, content, fromusr in con.execute(
                "SELECT local_id, type, update_time, content, fromusr FROM fav_db_item ORDER BY update_time DESC"
            ):
                t_label = type_map.get(int(ftype or 0), f"type_{ftype}")
                if fav_type and t_label != fav_type:
                    continue
                raw = decode_blob(content)
                root = parse_xml_safe(raw)
                title = ""
                desc = ""
                url = ""
                if root is not None:
                    title = xml_text(root, ".//title") or xml_text(root, ".//datatitle")
                    desc = xml_text(root, ".//desc") or xml_text(root, ".//datadesc")
                    url = xml_text(root, ".//link") or xml_text(root, ".//source/link")
                snippet = " ".join(p for p in (title, desc) if p).strip()[:240]
                if query:
                    q = query.lower()
                    if q not in snippet.lower() and q not in url.lower() and q not in str(fromusr or "").lower():
                        continue
                items.append(
                    {
                        "local_id": int(lid or 0),
                        "fav_type": int(ftype or 0),
                        "type_label": t_label,
                        "update_time": int(utime or 0),
                        "time": format_ts(utime),
                        "title": title,
                        "source": self.display_name(str(fromusr or "")) if fromusr else "",
                        "url": url,
                        "snippet": snippet,
                    }
                )
                if len(items) >= limit:
                    break
        except sqlite3.Error:
            pass
        return items

    def read_unread(
        self,
        *,
        limit: int = 50,
        chat_type: str = "all",
        exclude_muted: bool = False,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        out: list[dict[str, Any]] = []
        for s in self.sessions(since_ts=0):
            if s["unread"] <= 0 or is_system_account(s["username"]):
                continue
            is_grp = is_group_chat(s["username"])
            if chat_type == "private" and is_grp:
                continue
            if chat_type == "group" and not is_grp:
                continue
            if exclude_muted and s["muted"]:
                continue
            out.append(
                {
                    "username": s["username"],
                    "display_name": s["display_name"],
                    "chat_type": "group" if is_grp else "private",
                    "unread": s["unread"],
                    "muted": s["muted"],
                    "last_ts": s["last_ts"],
                    "last_time": format_ts(s["last_ts"]),
                    "summary": s["summary"][:160],
                }
            )
            if len(out) >= limit:
                break
        return out
