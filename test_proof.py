"""Offline protocol tests with mocked HTTPS and verifier. No actual receipts."""
import io
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from app import proof


REQUEST = "00000000-0000-4000-8000-000000000001"
ACTION = "ab" * 32
CONFIRMED = dict(http=200, status="confirmed", request_id=REQUEST, action_hex=ACTION,
                 format="TLNET01", pair_verified=True, cert_hex="a2", bundle_hex="02", pq_hex="00")
WIRE = b"NOTARIZED_PQ PASS cert_hex=a2 bundle_hex=02 pq_hex=00\n"


class AdapterTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.binary = self.root / "tl-net-verify"
        self.binary.write_bytes(b"synthetic stub only")
        self.binary.chmod(0o700)
        for file in ("genesis.bin", "pq.roster"):
            (self.root / file).write_bytes(b"synthetic")
        for idx, file in enumerate(("network.hex", "genesis_pin.hex", "pin.hex"), start=1):
            (self.root / file).write_text(str(idx) * 64 + "\n", encoding="ascii")
        fake = dict(TIMELAYER_API_KEY="tlv4_" + "X" * 43,
                    TIMELAYER_VERIFIER=str(self.binary), TIMELAYER_TRUST=str(self.root),
                    HTTPS_PROXY="http://proxy.invalid")
        for p in (patch.dict(os.environ, fake, clear=True),
                  patch.object(proof.http.client, "HTTPSConnection"),
                  patch.object(proof.subprocess, "run")):
            p.start()
            self.addCleanup(p.stop)
        self.connection = proof.http.client.HTTPSConnection
        self.client = self.connection.return_value
        self.reply = self.client.getresponse.return_value.__enter__.return_value
        self.reply.status = 200
        self.reply.read.return_value = json.dumps(CONFIRMED).encode()
        self.run = proof.subprocess.run
        self.run.return_value.returncode = 0

    def test_preflight_is_local_and_custom_transport_needs_no_key(self):
        proof.preflight()
        del os.environ["TIMELAYER_API_KEY"]
        proof.preflight(require_key=False)
        with self.assertRaises(ValueError):
            proof.preflight()
        os.environ["TIMELAYER_API_KEY"] = "invalid"
        with self.assertRaises(ValueError):
            proof.transport("issue", REQUEST, ACTION, quota_source="free")
        self.connection.assert_not_called()
        self.run.assert_not_called()

    def test_missing_or_incompatible_profile_prevents_issue(self):
        os.environ["TIMELAYER_VERIFIER"] = str(self.root / "timelayer-verifier")
        with self.assertRaises(ValueError):
            proof.transport("issue", REQUEST, ACTION, quota_source="free")
        os.environ["TIMELAYER_VERIFIER"] = str(self.binary)
        (self.root / "pin.hex").write_text("bad", encoding="ascii")
        with self.assertRaises(ValueError):
            proof.transport("issue", REQUEST, ACTION, quota_source="free")
        self.connection.assert_not_called()

    def test_wire_requests(self):
        prefix = "/v1/receipts/" + REQUEST
        for index, (mode, method, path, body) in enumerate((
            ("issue", "POST", "/v1/notarize", {"request_id": REQUEST, "action_hex": ACTION, "quota_source": "free"}),
            ("get", "GET", prefix, None),
            ("reconcile", "POST", prefix + "/reconcile", {}),
        ), start=1):
            self.assertEqual(proof.transport(mode, REQUEST, ACTION, quota_source="free" if mode == "issue" else None), CONFIRMED)
            args, kw = self.connection.call_args
            self.assertEqual(args, ("api.timelayer-os.com",))
            self.assertTrue(kw["context"].check_hostname)
            self.assertEqual(kw["context"].verify_mode, ssl.CERT_REQUIRED)
            args, kw = self.client.request.call_args
            self.assertEqual(args, (method, path))
            self.assertEqual(json.loads(kw["body"]) if kw["body"] else None, body)
            self.assertEqual(kw["headers"]["Authorization"], "Bearer " + os.environ["TIMELAYER_API_KEY"])
            self.assertEqual(self.client.request.call_count, index)
            self.assertEqual(self.client.close.call_count, index)

    def test_redirect_is_terminal_and_http_status_cannot_be_spoofed(self):
        self.reply.status = 307
        self.assertEqual(proof.transport("issue", REQUEST, ACTION, quota_source="free"), {"http": 307})
        self.client.request.assert_called_once()
        self.reply.read.assert_not_called()
        self.reply.status = 202
        self.reply.read.return_value = json.dumps(dict(CONFIRMED, extra="ignored")).encode()
        self.assertEqual(proof.transport("get", REQUEST, ACTION), dict(CONFIRMED, http=202))

    def test_input_and_response_binding(self):
        for args in (("bad", REQUEST, ACTION), ("get", REQUEST + "/", ACTION),
                     ("issue", REQUEST, ACTION.upper())):
            with self.assertRaises(ValueError):
                proof.transport(*args)
        self.connection.assert_not_called()
        for data in (json.dumps(dict(CONFIRMED, request_id="other")).encode(),
                     json.dumps(dict(CONFIRMED, action_hex="00" * 32)).encode(),
                     b'{"a":1,"a":2}', b"x" * 512001):
            self.reply.read.return_value = data
            with self.assertRaises(ValueError):
                proof.transport("get", REQUEST, ACTION)

    def test_no_retry_after_disconnect(self):
        self.client.request.side_effect = OSError("disconnected")
        with self.assertRaises(RuntimeError):
            proof.transport("issue", REQUEST, ACTION, quota_source="free")
        self.client.request.assert_called_once()
        self.client.close.assert_called_once()

    def test_verify_and_recheck_locally_with_clean_environment(self):
        def check(argv, **kwargs):
            self.assertEqual(argv[:-2], [
                str(self.binary), "--wire", str(self.root / "genesis.bin"), "1" * 64,
                "2" * 64, str(self.root / "pq.roster"), "3" * 64])
            self.assertEqual(Path(argv[-2]).read_bytes(), bytes.fromhex(ACTION))
            self.assertEqual(Path(argv[-1]).read_bytes(), WIRE)
            self.assertEqual(kwargs["env"], {})
            self.assertEqual(kwargs["stdout"], subprocess.PIPE)
            for stream in ("stdin", "stderr"):
                self.assertEqual(kwargs[stream], subprocess.DEVNULL)
            return subprocess.CompletedProcess(argv, 0, stdout=b"TL_NETWORK_VERIFIED\n")
        self.run.side_effect = check
        del os.environ["TIMELAYER_API_KEY"]
        blob = proof.verifier(CONFIRMED, ACTION)
        proof.verify_zip(blob, ACTION)
        self.assertEqual(self.run.call_count, 2)
        self.assertFalse(Path(self.run.call_args.kwargs["cwd"]).exists())
        self.connection.assert_not_called()

    def test_reject_unconfirmed_malformed_and_wrong_subject(self):
        for field in (dict(http=202), dict(status="unknown"), dict(format="other"),
                      dict(pair_verified=1), dict(action_hex="cd" * 32),
                      dict(pq_hex="abc"), dict(bundle_hex="0g")):
            with self.assertRaises(ValueError):
                proof.verifier(dict(CONFIRMED, **field), ACTION)
        for wire, action in ((WIRE, "01" * 32), (WIRE + b"\n", ACTION)):
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as archive:
                archive.writestr("expected.bin", bytes.fromhex(action))
                archive.writestr("response.txt", wire)
            with self.assertRaises(ValueError):
                proof.verify_zip(data.getvalue(), ACTION)
        self.run.assert_not_called()

    def test_rejection_or_timeout_never_yields_proof(self):
        for wrong in (b"", b"TL_NETWORK_REJECTED", b"TL_NETWORK_VERIFIED\nextra"):
            self.run.return_value.stdout = wrong
            with self.assertRaises(ValueError):
                proof.verifier(CONFIRMED, ACTION)
        self.run.return_value.stdout = b"TL_NETWORK_VERIFIED"
        self.run.return_value.returncode = 1
        with self.assertRaises(ValueError):
            proof.verifier(CONFIRMED, ACTION)
        self.run.side_effect = subprocess.TimeoutExpired("stub", 12)
        with self.assertRaises(RuntimeError):
            proof.verifier(CONFIRMED, ACTION)


if __name__ == "__main__":
    unittest.main()
