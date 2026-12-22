import sqlite3
import tempfile
import unittest
from pathlib import Path

from wxv.rooms import members


class RoomTests(unittest.TestCase):
    def test_members_from_synthetic_schema(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "wxid_test/db_storage/contact"
            db.mkdir(parents=True)
            path = db / "contact.db"
            con = sqlite3.connect(path)
            con.executescript(
                """
                CREATE TABLE contact (id INTEGER, username TEXT, nick_name TEXT, remark TEXT, alias TEXT);
                CREATE TABLE chat_room (id INTEGER, username TEXT, owner TEXT, ext_buffer TEXT);
                CREATE TABLE chat_room_info_detail (username_ TEXT, announcement_ TEXT);
                CREATE TABLE chatroom_member (room_id INTEGER, member_id INTEGER);
                INSERT INTO contact VALUES (1, 'room@chatroom', '测试群', '', '');
                INSERT INTO contact VALUES (2, 'wxid_a', '甲', '', '');
                INSERT INTO chat_room VALUES (10, 'room@chatroom', 'wxid_a', '');
                INSERT INTO chat_room_info_detail VALUES ('room@chatroom', '公告');
                INSERT INTO chatroom_member VALUES (10, 1);
                INSERT INTO chatroom_member VALUES (10, 2);
                """
            )
            con.commit()
            con.close()
            result = members(Path(temp), "测试群")
            self.assertEqual(result["groups"][0]["announcement"], "公告")
            self.assertEqual(len(result["groups"][0]["members"]), 2)
