import json
import os
import tempfile
import unittest
from pathlib import Path

from wxv.config import Settings
from wxv.workflows import digest, save_digest, stats


class FakeWx:
    def __init__(self):
        self.calls = []

    def query(self, chat, **kwargs):
        self.calls.append((chat, kwargs))
        return {
            "items": [
                {"sender": "Alice", "sender_display_name": "Alice", "content": "AI 工具"},
                {"sender": "Alice", "sender_display_name": "Alice", "content": "硬件"},
            ],
            "paging": {"has_more": True},
        }


class WorkflowTests(unittest.TestCase):
    def test_digest_reports_truncation(self):
        value = digest(FakeWx(), "演示群", since="30d")
        self.assertTrue(value["truncated"])
        self.assertEqual(value["message_count"], 2)

    def test_save_uses_private_mode_and_hashed_name_when_redacted(self):
        with tempfile.TemporaryDirectory() as temp:
            path = save_digest(
                Settings("wx-cli", Path(temp)),
                "内部群",
                {"chat": "内部群"},
                identifiers=True,
            )
            self.assertTrue(path.name.startswith("chat-"))
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(path.read_text())["chat"], "内部群")
