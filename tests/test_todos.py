import unittest

from wxv.todos import scan_sessions


class FakeWx:
    def sessions(self, **kwargs):
        return {"items": [
            {"username": "alice", "display_name": "Alice"},
            {"username": "room@chatroom", "display_name": "演示群"},
        ]}

    def query(self, username, **kwargs):
        if username == "alice":
            return {"items": [
                {"direction": "incoming", "sender_display_name": "Alice", "content": "请明天回复我", "sort_seq": 2, "msg_type": 1},
            ]}
        return {"items": [
            {"direction": "incoming", "sender_display_name": "Bob", "content": "请确认报名截止时间", "sort_seq": 3, "msg_type": 1},
        ]}


class TodoTests(unittest.TestCase):
    def test_private_pending_and_group_request(self):
        result = scan_sessions(FakeWx(), since="30d")
        self.assertEqual(result["scanned_sessions"], 2)
        self.assertEqual(result["todo_count"], 2)
        self.assertEqual({item["source"] for item in result["todos"]}, {"private_pending", "group_request"})
