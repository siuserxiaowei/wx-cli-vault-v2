import json
import os
import tempfile
import unittest
from pathlib import Path

from wxv.adapter import WxCli
from wxv.config import Settings
from wxv.errors import ExternalCommandError


class AdapterTests(unittest.TestCase):
    def _fake(self, body: str) -> Path:
        handle = tempfile.NamedTemporaryFile("w", delete=False)
        handle.write("#!/usr/bin/env python3\n" + body)
        handle.close()
        os.chmod(handle.name, 0o700)
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        return Path(handle.name)

    def test_json_command_uses_list_arguments(self):
        script = self._fake("print(json.dumps({'items': [{'nick_name': '演示'}]}))\n")
        # The fake process needs json imported.
        script.write_text("#!/usr/bin/env python3\nimport json\nprint(json.dumps({'items': [{'nick_name': '演示'}]}))\n")
        value = WxCli(Settings(str(script), Path(tempfile.mkdtemp()), 2)).contacts("演示", 3)
        self.assertEqual(value["items"][0]["nick_name"], "演示")

    def test_nonzero_command_becomes_user_error(self):
        script = self._fake("import sys\nprint('boom', file=sys.stderr)\nsys.exit(3)\n")
        with self.assertRaises(ExternalCommandError):
            WxCli(Settings(str(script), Path(tempfile.mkdtemp()), 2)).status()
