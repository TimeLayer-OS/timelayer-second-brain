"""Opt-in TimeLayer transport and local TLNET01 verification.

For new requests check_quota(source) before journal.sync and bind quota_source on transport.
With an application-provided trusted transport, call preflight(require_key=False)
and pass that callable to journal.sync instead of transport. No network activity
takes place during import, preflight or proof verification.
"""
import http.client
import io
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import tempfile
import zipfile
import zlib


_MAX_BODY = 512_000
_MAX_WIRE = 200_000
_PROOF_FIELDS = ("cert_hex", "bundle_hex", "pq_hex")
_FIELDS = ("request_id", "action_hex", "status", "pair_verified", "format",
           *_PROOF_FIELDS, "created_at")
_REQUEST = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_ACTION = re.compile(r"[0-9a-f]{64}")
_WIRE = re.compile(rb"NOTARIZED_PQ PASS cert_hex=([0-9a-f]+) bundle_hex=([0-9a-f]+) pq_hex=([0-9a-f]+)\n")


def _check_action(action_hex):
    if type(action_hex) is not str or not _ACTION.fullmatch(action_hex):
        raise ValueError("Invalid action digest")


def _check_request(request_id):
    if type(request_id) is not str or not _REQUEST.fullmatch(request_id):
        raise ValueError("Invalid request ID")


def _key():
    value = os.environ.get("TIMELAYER_API_KEY", "")
    if not re.fullmatch(r"tlv4_[A-Za-z0-9_-]{43}", value):
        raise ValueError("Missing or invalid TIMELAYER_API_KEY")
    return value


def _independent(path):
    if path.is_symlink() or not path.is_file():
        return False
    info = path.stat()
    return info.st_nlink == 1 and info.st_size > 0


def _profile():
    binary = Path(os.environ.get("TIMELAYER_VERIFIER", ""))
    trust = Path(os.environ.get("TIMELAYER_TRUST", ""))
    if not (binary.is_absolute() and binary.name in ("tl-net-verify", "tl-net-verify.exe")
            and _independent(binary) and os.access(binary, os.X_OK)):
        raise ValueError("TIMELAYER_VERIFIER must point to an executable tl-net-verify by absolute path")
    if not (trust.is_absolute() and not trust.is_symlink() and trust.is_dir()):
        raise ValueError("TIMELAYER_TRUST must be an absolute directory path")

    def public_file(name):
        path = trust / name
        if not (_independent(path) and os.access(path, os.R_OK)):
            raise ValueError("Missing or empty public profile file " + name)
        return str(path)

    def pin(name):
        with open(public_file(name), "rb") as source:
            data = source.read(67)
        if not re.fullmatch(rb"[0-9a-fA-F]{64}(?:\r?\n)?", data):
            raise ValueError("Invalid public profile file " + name)
        return data.strip().decode("ascii")

    return [str(binary), "--wire", public_file("genesis.bin"), pin("network.hex"),
            pin("genesis_pin.hex"), public_file("pq.roster"), pin("pin.hex")]


def preflight(*, require_key: bool = True) -> None:
    """Check configuration locally. Only a verified receipt establishes validity."""
    if require_key:
        _key()
    _profile()


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Ambiguous response")
        result[key] = value
    return result


def transport(mode: str, request_id: str, action_hex: str, *, quota_source=None) -> dict:
    """Perform exactly one direct HTTPS request. Never retry or follow redirects."""
    _check_request(request_id)
    _check_action(action_hex)
    if mode not in ("get", "issue", "reconcile"):
        raise ValueError("Invalid transport mode")
    if mode == "issue":
        if quota_source not in ("free", "paid", "free_then_paid"):
            raise ValueError("Explicit balance required")
        _profile()
    path = "/v1/receipts/" + request_id
    body = None
    headers = {"Accept": "application/json", "Authorization": "Bearer " + _key()}
    if mode != "get":
        headers["Content-Type"] = "application/json"
        if mode == "issue":
            path = "/v1/notarize"
            body = json.dumps({"request_id": request_id, "action_hex": action_hex,
                               "quota_source": quota_source}).encode("ascii")
        else:
            path += "/reconcile"
            body = b"{}"

    code, obj = _exchange(path, body, headers)
    if code not in (200, 202):
        return {"http": code}
    if (type(obj) is not dict or obj.get("request_id") != request_id
            or obj.get("action_hex") != action_hex or type(obj.get("status")) is not str):
        raise ValueError("Mismatched or missing receipt identity")
    return {"http": code, **{k: obj[k] for k in _FIELDS if k in obj}}


def _exchange(path, body, headers):
    # HTTPSConnection uses a direct socket, ignoring environment proxy settings.
    # Construct a verifying context explicitly so SSLKEYLOGFILE is never enabled.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    connection = http.client.HTTPSConnection("api.timelayer-os.com", timeout=50, context=context)
    connection.set_debuglevel(0)
    try:
        connection.request("GET" if body is None else "POST", path, body=body, headers=headers)
        with connection.getresponse() as reply:
            code = reply.status
            if code not in (200, 202):
                return code, None
            data = reply.read(_MAX_BODY + 1)
    except (OSError, http.client.HTTPException):
        raise RuntimeError("TimeLayer request failed") from None
    finally:
        connection.close()
    if len(data) > _MAX_BODY:
        raise ValueError("TimeLayer response too large")
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_pairs)
    except (ValueError, RecursionError):
        raise ValueError("Invalid TimeLayer response") from None
    return code, obj


def check_quota(source):
    """Require a compatible active API before the journal reserves a new request."""
    if source not in ("free", "paid", "free_then_paid"):
        raise ValueError("Explicit balance required")
    code, q = _exchange("/v1/quota", None, {"Accept": "application/json",
                                           "Authorization": "Bearer " + _key()})
    if (code != 200 or type(q) is not dict or q.get("enabled") is not True
            or q.get("eligible") is not True):
        raise ValueError("Quota API unavailable or account not eligible")
    def count(name):
        value = q.get(name)
        if type(value) is not int or value < 0:
            raise ValueError("Invalid quota")
        return value
    if source != "paid":
        day, month = count("day_remaining"), count("month_remaining")
        if day > 10 or month > 200:
            raise ValueError("Invalid quota")
        if day and month:
            if count("next_free_at") > count("server_time"):
                raise ValueError("Wait for the next Free slot")
            return
        if source == "free":
            raise ValueError("Free allowance unavailable")
    # Keep the original policy in the one issuance request. Only the server
    # can check confirmed use (including concurrent requests) atomically.
    if not count("paid_remaining"):
        raise ValueError("Paid balance unavailable")


def verify_zip(blob: bytes, action_hex: str) -> None:
    """Validate a local ZIP against the expected action and configured trust roots."""
    _check_action(action_hex)
    if type(blob) is not bytes or not 0 < len(blob) <= _MAX_BODY:
        raise ValueError("Invalid proof size")
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            if sorted(archive.namelist()) != ["expected.bin", "response.txt"]:
                raise ValueError("Invalid proof entries")
            for entry in archive.infolist():
                if (entry.file_size > _MAX_WIRE or entry.flag_bits & 1
                        or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                    raise ValueError("Invalid proof entry")
            subject = archive.read("expected.bin")
            wire = archive.read("response.txt")
    except (zipfile.BadZipFile, RuntimeError, OSError, EOFError, zlib.error):
        raise ValueError("Unreadable proof") from None
    if subject != bytes.fromhex(action_hex):
        raise ValueError("Proof action mismatch")
    match = _WIRE.fullmatch(wire)
    if not match or any(len(v) % 2 for v in match.groups()):
        raise ValueError("Invalid TLNET01 wire data")
    command = _profile()
    with tempfile.TemporaryDirectory() as work:
        expected = Path(work) / "expected.bin"
        response = Path(work) / "response.txt"
        expected.write_bytes(subject)
        response.write_bytes(wire)
        expected.chmod(0o400)
        response.chmod(0o400)
        try:
            result = subprocess.run(
                [*command, str(expected), str(response)], cwd=work, env={},
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, timeout=12, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            raise RuntimeError("Local verifier unavailable") from None
        if result.returncode != 0 or result.stdout not in (
                b"TL_NETWORK_VERIFIED", b"TL_NETWORK_VERIFIED\n", b"TL_NETWORK_VERIFIED\r\n"):
            raise ValueError("Local verifier rejected proof")
        if (not _independent(expected) or not _independent(response)
                or expected.read_bytes() != subject or response.read_bytes() != wire):
            raise ValueError("Local verifier rejected proof")


def verifier(response: dict, action_hex: str) -> bytes:
    """Package the confirmed pair and return it only on successful local verification.

    The calling Journal binds request_id to the pending event before this call.
    """
    _check_action(action_hex)
    if (type(response) is not dict or type(response.get("http")) is not int
            or response["http"] != 200 or response.get("status") != "confirmed"
            or response.get("action_hex") != action_hex or response.get("format") != "TLNET01"
            or response.get("pair_verified") is not True):
        raise ValueError("Unconfirmed or mismatched receipt")
    _check_request(response.get("request_id"))
    fields = []
    for key in _PROOF_FIELDS:
        value = response.get(key)
        if (type(value) is not str or len(value) > _MAX_WIRE or len(value) % 2
                or not re.fullmatch(r"[a-f0-9]+", value)):
            raise ValueError("Invalid receipt field")
        fields.append(key + "=" + value)
    wire = ("NOTARIZED_PQ PASS " + " ".join(fields) + "\n").encode("ascii")
    if len(wire) > _MAX_WIRE:
        raise ValueError("Receipt exceeds local verifier limit")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr(zipfile.ZipInfo("expected.bin"), bytes.fromhex(action_hex))
        archive.writestr(zipfile.ZipInfo("response.txt"), wire)
    blob = buf.getvalue()
    verify_zip(blob, action_hex)
    return blob
