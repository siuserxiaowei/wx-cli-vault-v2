import unittest

from wxv.redact import clean


class RedactTests(unittest.TestCase):
    def test_secret_is_always_hidden(self):
        value = clean({"content": "token=abc123 wxid_demo123"})
        self.assertNotIn("abc123", value["content"])
        self.assertIn("wxid_demo123", value["content"])

    def test_identifier_mode(self):
        value = clean({"content": "wxid_demo123 12345@chatroom"}, identifiers=True)
        self.assertNotIn("wxid_demo123", value["content"])
        self.assertNotIn("@chatroom", value["content"])

    def test_xml_and_json_secret_values_are_hidden(self):
        value = clean({"content": '<app cdnurl="https://example.test/a?sig=secret&amp;x=2" token="abc" />'} )
        self.assertNotIn("secret", value["content"])
        self.assertNotIn("abc", value["content"])
        value = clean({"content": '{"token": "abc123"}'})
        self.assertNotIn("abc123", value["content"])
