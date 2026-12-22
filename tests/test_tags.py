import unittest

from wxv.tags import suggest


class TagTests(unittest.TestCase):
    def test_suggestions_keep_review_flag(self):
        result = suggest(
            [
                {"sender": "Alice", "content": "最近在做 AI 玩具和硬件"},
                {"sender": "Alice", "content": "准备做出海 GEO"},
            ]
        )
        self.assertEqual(result[0]["display_name"], "Alice")
        self.assertIn("AI工具", result[0]["tags"])
        self.assertIn("硬件与穿戴", result[0]["tags"])
        self.assertTrue(result[0]["needs_review"])

    def test_ascii_terms_use_boundaries(self):
        result = suggest([{"sender": "Alice", "content": "请发我 email，不讨论工具"}])
        self.assertEqual(result, [])
