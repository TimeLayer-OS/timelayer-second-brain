"""Local command-line tests using only the synthetic garden example."""

from hashlib import sha256
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent


class BrainTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(work.cleanup)
        self.note = Path(work.name) / "note.md"
        self.source = self.note.parent / "raw" / "garden.txt"
        self.source.parent.mkdir()
        self.note.write_bytes((ROOT / "example/note.md").read_bytes())
        self.source.write_bytes((ROOT / "example/raw/garden.txt").read_bytes())

    def run_check(self):
        return subprocess.run(
            [sys.executable, "-B", ROOT / "brain.py", "check", self.note, self.source],
            capture_output=True, text=True, check=False,
        )

    def assert_rejected(self, reason):
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn(reason, result.stderr)

    def test_exact_record_digest(self):
        result = self.run_check()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "MATCH 2\n")
        self.assertEqual(result.stdout, sha256(self.note.read_bytes()).hexdigest() + "\n")

    def test_changed_quote(self):
        self.note.write_bytes(self.note.read_bytes().replace(b"12 seeds", b"13 seeds"))
        self.assert_rejected("quotation mismatch")

    def test_changed_uncited_line(self):
        self.source.write_bytes(self.source.read_bytes().replace(b"plot A", b"plot B"))
        self.assert_rejected("source SHA-256 mismatch")

    def test_wrong_line(self):
        self.note.write_bytes(self.note.read_bytes().replace(b"L3-L3", b"L2-L2"))
        self.assert_rejected("quotation mismatch")

    def test_missing_anchor(self):
        self.note.write_bytes(self.note.read_bytes() + b"\n> Another line.\n")
        self.assert_rejected("expected one quotation and one anchor")

    def test_empty_note(self):
        self.note.write_bytes(b"\n")
        self.assert_rejected("no quotations")

    def test_wrong_filename(self):
        self.note.write_bytes(self.note.read_bytes().replace(b"garden", b"flowers"))
        self.assert_rejected("different source filename")


if __name__ == "__main__":
    unittest.main()
