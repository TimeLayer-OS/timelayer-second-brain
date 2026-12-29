"""Offline-only checks using temporary local journals and a scripted API."""
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout, redirect_stderr, ExitStack
from app import proof
import second_brain as cli

Q = dict(enabled=True, eligible=True, day_remaining=3, month_remaining=30,
         paid_remaining=8, next_free_at=100, server_time=100)

class QuotaTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "sandbox"
        self.calls = []
        self.quota = (200, Q)
        self.response = None
        self.key = stack.enter_context(patch.object(proof, "_key", return_value="offline"))
        stack.enter_context(patch.object(proof, "_profile"))
        stack.enter_context(patch.object(proof, "_exchange", side_effect=self.mock_api))
        stack.enter_context(patch.object(proof, "verifier", return_value=b"synthetic only"))
        stack.enter_context(patch.object(proof.http.client, "HTTPSConnection", side_effect=AssertionError))
        self.assertEqual(self.invoke("record"), "local")
        self.key.assert_not_called()

    def invoke(self, *args):
        event = dict(id="one", agent="unit", action="offline", detail="", outcome="done")
        stream = io.TextIOWrapper(io.BytesIO(json.dumps(event).encode()))
        argv = ["cli", "--home", str(self.root), *args]
        with patch.object(sys, "argv", argv), patch.object(sys, "stdin", stream), redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            code = cli.main()
        row = json.loads(out.getvalue())
        self.assertEqual(code, 3 if (args[0]=="sync" or "--receipt" in args) and row["status"]!="verified" else 0)
        return row["status"]

    def mock_api(self, path, body, headers):
        data = json.loads(body) if body else None
        self.calls.append((path, data))
        if path == "/v1/quota":
            return self.quota
        if path == "/v1/notarize":
            self.pair = {key:data[key] for key in ("request_id", "action_hex")}
            if self.response == "lost":
                raise OSError()
            if self.response:
                return self.response
        if path.endswith(self.pair["request_id"]):
            return 200, dict(self.pair, status="unknown")
        return 200, dict(self.pair, status="confirmed")

    def test_no_selection_is_offline(self):
        self.assertEqual(self.invoke("sync","one"),"local")
        self.assertEqual(self.invoke("record","--receipt"),"local")
        self.key.assert_not_called()
        for args in [("sync","one","--free","--paid"),("record","--paid")]:
            with self.assertRaises(SystemExit):
                self.invoke(*args)
        self.assertFalse(self.calls)
        with self.assertRaises(ValueError):
            proof.transport("issue", "00000000-0000-4000-8000-000000000001", "00"*32)

    def test_free_only(self):
        self.assertEqual(self.invoke("sync","one","--free"),"verified")
        self.assertEqual(self.calls,[("/v1/quota",None),("/v1/notarize",dict(self.pair,quota_source="free"))])
        self.assertEqual(self.invoke("sync","one","--paid"),"verified")
        self.assertEqual(len(self.calls),2)

    def test_paid_explicit_record(self):
        self.quota=(200,dict(Q,day_remaining=0))
        self.assertEqual(self.invoke("record","--receipt","--paid"),"verified")
        self.assertEqual(self.calls[1][1]["quota_source"],"paid")

    def test_legacy_or_disabled_or_ineligible_stops_before_issue(self):
        for self.quota in [(404,None),(200,{}),(200,dict(Q,enabled=False)),(200,dict(Q,eligible=False))]:
            for choice in ("--free","--paid"):
                self.assertEqual(self.invoke("sync","one",choice),"local")
        self.assertEqual(self.calls,[("/v1/quota",None)]*8)

    def test_no_fallback_to_paid(self):
        for field in [dict(day_remaining=0),dict(month_remaining=0),dict(next_free_at=101),dict(day_remaining=True)]:
            self.quota=(200,dict(Q,**field))
            self.assertEqual(self.invoke("sync","one","--free"),"local")
        self.quota=(200,dict(Q,paid_remaining=0))
        self.assertEqual(self.invoke("sync","one","--paid"),"local")
        self.assertEqual(self.calls,[("/v1/quota",None)]*5)

    def test_disconnect_pending_reads_original_id_only(self):
        self.response="lost"
        self.assertEqual(self.invoke("sync","one","--free"),"pending")
        self.quota=(404,None)
        self.assertEqual(self.invoke("sync","one"),"verified")
        path="/v1/receipts/"+self.pair["request_id"]
        self.assertEqual(self.calls[2:],[(path,None),(path+"/reconcile",{})])

    def test_quota_changed_after_check_no_second_issue(self):
        self.response=(429,None)
        self.assertEqual(self.invoke("sync","one","--free"),"pending")
        self.assertEqual(self.invoke("sync","one","--paid"),"verified")
        self.assertEqual(len([p for p,b in self.calls if p=="/v1/notarize"]),1)
