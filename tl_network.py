"""Optional offline verification of a locally checked byte sequence."""
# Copyright 2026 TimeLayer. SPDX-License-Identifier: Apache-2.0
from hashlib import sha256
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory


def supplied_path(value):
    if not value:
        raise ValueError("empty path")
    return Path(value)


def bind(parser):
    parser.allow_abbrev = False
    parser.add_argument("--receipt-dir", type=supplied_path, help="directory containing response.txt")
    parser.add_argument("--trust-dir", type=supplied_path, help="independent trusted network files")
    parser.add_argument("--verifier", type=supplied_path, help="absolute path to your trusted tl-net-verify")


def enabled(parser, args):
    paths = (args.receipt_dir, args.trust_dir, args.verifier)
    if any(paths) and not all(paths):
        parser.error("supply --receipt-dir, --trust-dir and --verifier together")
    return all(paths)


def regular(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"expected a regular file: {path.name}")
    return path


def independent(path):
    if regular(path).stat().st_nlink != 1:
        raise ValueError(f"expected an independent file: {path.name}")
    return path


def control(directory, name):
    with independent(directory / name).open("rb") as source:
        value = source.read(67)
    if not re.fullmatch(rb"[0-9a-fA-F]{64}(?:\r?\n)?", value):
        raise ValueError(f"invalid control value: {name}")
    return value.rstrip(b"\r\n").decode("ascii")


def confirm(args, checked, digest):
    if args.trust_dir.is_symlink() or args.receipt_dir.is_symlink():
        raise ValueError("supply receipt and trust directories directly")
    receipt = args.receipt_dir.resolve(strict=True)
    trust = args.trust_dir.resolve(strict=True)
    if trust.is_relative_to(receipt):
        raise ValueError("use a trust directory outside the receipt")
    if not args.verifier.is_absolute():
        raise ValueError("supply an absolute path to a trusted verifier")
    verifier = independent(args.verifier).resolve(strict=True)
    if verifier.is_relative_to(receipt):
        raise ValueError("use an independent verifier outside the receipt")

    genesis = independent(trust / "genesis.bin")
    roster = independent(trust / "pq.roster")
    response = regular(receipt / "response.txt")
    network = control(trust, "network.hex")
    genesis_pin = control(trust, "genesis_pin.hex")
    roster_pin = control(trust, "pin.hex")

    with TemporaryDirectory() as folder:
        action = Path(folder).resolve() / "action"
        with action.open("xb") as out:
            out.write(checked)
        action.chmod(0o400)

        def check_copy():
            data = regular(action).read_bytes()
            if data != checked or sha256(data).hexdigest() != digest:
                raise ValueError("action copy mismatch")

        check_copy()
        try:
            result = subprocess.run(
                [verifier, "--wire", genesis, network, genesis_pin, roster,
                 roster_pin, action, response],
                cwd=action.parent, stdin=subprocess.DEVNULL, capture_output=True,
                timeout=15, check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("verifier unavailable") from exc
        check_copy()
        if result.returncode != 0 or result.stdout not in (
            b"TL_NETWORK_VERIFIED", b"TL_NETWORK_VERIFIED\n", b"TL_NETWORK_VERIFIED\r\n"
        ):
            raise ValueError("receipt rejected")
    print("TL_NETWORK_VERIFIED", file=sys.stderr)
