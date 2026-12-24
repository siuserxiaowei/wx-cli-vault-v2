from __future__ import annotations

import pathlib
import sqlite3
from typing import Any

from .cache import is_group_chat, resolve_account_dir
from .errors import WxvError


def _columns(con: sqlite3.Connection, table: str) -> list[str]:
    return [str(row[1]) for row in con.execute(f'pragma table_info("{table}")')]


def _first(row: sqlite3.Row, names: tuple[str, ...]) -> Any:
    keys = set(row.keys())
    for name in names:
        if name in keys and row[name] not in (None, ""):
            return row[name]
    return None


def _contact_dbs(cache_root: pathlib.Path, account: str | None = None) -> list[pathlib.Path]:
    if account:
        acct_dir = resolve_account_dir(cache_root, account)
        db = acct_dir / "db_storage/contact/contact.db"
        return [db] if db.exists() else []
    return sorted(cache_root.glob("*/db_storage/contact/contact.db"))


def find_group(cache_root: pathlib.Path, query: str, *, account: str | None = None) -> dict[str, Any]:
    matches: list[dict[str, Any]] = []
    for db in _contact_dbs(cache_root, account=account):
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            contact_cols = _columns(con, "contact")
            wanted = [c for c in ("username", "nick_name", "remark", "alias") if c in contact_cols]
            if not wanted:
                con.close()
                continue
            where = " OR ".join(f'"{c}" LIKE ?' for c in wanted)
            params = [f"%{query}%"] * len(wanted)
            for row in con.execute(f'SELECT * FROM contact WHERE {where} LIMIT 20', params):
                username = row["username"]
                if isinstance(username, str) and is_group_chat(username):
                    matches.append(
                        {
                            "username": username,
                            "display_name": _first(row, ("remark", "nick_name", "alias", "username")),
                            "db": str(db),
                        }
                    )
            con.close()
        except sqlite3.Error:
            continue
    return {"matches": matches}


def members(cache_root: pathlib.Path, group: str, *, account: str | None = None) -> dict[str, Any]:
    found = find_group(cache_root, group, account=account)
    if not found["matches"] and is_group_chat(group):
        for db in _contact_dbs(cache_root, account=account):
            found["matches"].append({"username": group, "display_name": group, "db": str(db)})
    output: list[dict[str, Any]] = []
    for item in found["matches"]:
        db = pathlib.Path(item["db"])
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            try:
                room = con.execute(
                    "SELECT id, username, owner FROM chat_room WHERE username = ? LIMIT 1",
                    (item["username"],),
                ).fetchone()
                if room is None:
                    continue
                try:
                    announcement = con.execute(
                        "SELECT announcement_ FROM chat_room_info_detail WHERE username_ = ? LIMIT 1",
                        (item["username"],),
                    ).fetchone()
                except sqlite3.OperationalError:
                    announcement = None
                member_rows = con.execute(
                    """
                    SELECT c.username, c.nick_name, c.remark, c.alias
                    FROM chatroom_member m
                    LEFT JOIN contact c ON c.id = m.member_id
                    WHERE m.room_id = ?
                    ORDER BY c.nick_name, c.username
                    """,
                    (room["id"],),
                ).fetchall()
                output.append(
                    {
                        "username": room["username"],
                        "display_name": item.get("display_name"),
                        "owner": room["owner"],
                        "announcement": announcement[0] if announcement else None,
                        "members": [dict(row) for row in member_rows],
                    }
                )
            finally:
                con.close()
        except sqlite3.Error as exc:
            raise WxvError(f"读取群成员缓存失败：{db}") from exc
    if not output:
        raise WxvError(f"找不到群：{group}")
    return {"groups": output}
