"""Public end-to-end CLI examples. No credentials, account, or network needed."""
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent


class PersonalWiki(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / "my-project"

    def run_cli(self, *args, data=b"", expect=0, script="second_brain.py"):
        result = subprocess.run(
            [sys.executable, "-IB", ROOT / script, "--home", self.home,
             "--lang", "en", *args], input=data, capture_output=True,
            env={}, timeout=20)
        self.assertEqual(result.returncode, expect, result.stderr)
        if result.stdout:
            return json.loads(result.stdout)

    def test_agent_and_personal_page(self):
        create = self.run_cli("page", "--title", "Notes", data=b"First draft.")
        check = self.run_cli(script="example/agent.py")
        self.assertEqual(check["status"], "local")
        self.assertEqual(check, self.run_cli(script="example/agent.py"))
        edit = ("page", "--title", "Notes", "--id", create["id"], "--version", "1")
        self.run_cli(*edit, data=b"Updated.")
        self.run_cli(*edit, data=b"Overwritten.", expect=2)
        versions = self.run_cli("revisions", create["id"], "--show-text")
        self.assertEqual([x["body"] for x in versions], ["First draft.", "Updated."])
        self.assertEqual(self.run_cli("history"), [check])
        self.assertIn("Updated.", (self.home / "wiki.html").read_text(encoding="utf-8"))

    def test_offline_first(self):
        data = (ROOT / "example" / "action.json").read_bytes()
        result = self.run_cli("record", "--receipt", data=data, expect=3)
        self.assertEqual(result["status"], "local")
        self.assertEqual(self.run_cli("record", data=data), result)
        self.run_cli("verify", result["id"], expect=3)
        self.run_cli("export", result["id"], self.home / "no-proof", expect=3)
        self.assertFalse((self.home / "no-proof").exists())

    def test_escaped_text_and_unique_fields(self):
        self.run_cli("record", data=b'{"id":"a","id":"b"}', expect=2)
        self.assertFalse(self.home.exists())
        event = dict(id="note-1", agent="<guest>", action="Review",
                     outcome="failed", detail="<script>demo</script>")
        self.run_cli("record", data=json.dumps(event).encode())
        html = (self.home / "wiki.html").read_text(encoding="utf-8")
        self.assertIn("&lt;script&gt;demo&lt;/script&gt;", html)
        self.assertNotIn("<script>", html)


if __name__ == "__main__":
    unittest.main()
