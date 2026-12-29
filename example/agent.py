"""Check the bundled garden quotations and record the successful check.

Run from the downloaded project with python3 -IB example/agent.py --home DIR.
Add --receipt only to request a TimeLayer receipt. Repeating the same check in
the same project reuses the event ID, even if the interface language changes.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "example"


def check_garden():
    # The checker imports its sibling tl_network.py. Keep its script directory
    # available, disable user packages and ignore all Python environment options.
    result = subprocess.run(
        [sys.executable, "-EBs", ROOT / "brain.py", "check",
         EXAMPLE / "note.md", EXAMPLE / "raw" / "garden.txt"],
        stdin=subprocess.DEVNULL, capture_output=True, env={}, timeout=15,
    )
    count = re.fullmatch(rb"MATCH ([1-9][0-9]*)\r?\n", result.stderr)
    digest = re.fullmatch(rb"([0-9a-f]{64})\r?\n", result.stdout)
    if result.returncode or not count or not digest:
        raise ValueError("No verified quotation match")

    # Each checked anchor includes the digest of the complete source file.
    # The note digest therefore identifies both inputs after a successful check.
    return {
        "id": "garden-check-v1-" + digest[1].decode("ascii"),
        "agent": "Garden quotation checker",
        "action": "Check the garden note against its source",
        "outcome": "done",
        "detail": "Matching quotations: " + count[1].decode("ascii"),
    }


def record(event, args):
    command = [sys.executable, "-IB", ROOT / "second_brain.py",
               "--home", args.home.expanduser().absolute(), "--lang", args.lang, "record"]
    env = {}
    if args.receipt:
        command.extend(["--receipt", args.source])
        for name in ("TIMELAYER_API_KEY", "TIMELAYER_VERIFIER", "TIMELAYER_TRUST"):
            if name in os.environ:
                env[name] = os.environ[name]
    # The journal owns deduplication and receipt recovery. Never retry here.
    payload = json.dumps(event, separators=(",", ":")).encode("utf-8")
    return subprocess.run(command, input=payload, env=env).returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--home", required=True, type=Path, metavar="DIR")
    parser.add_argument("--receipt", action="store_true", help="Request a receipt after recording")
    parser.add_argument("--lang", choices=("ru", "en", "it"), default="ru")
    group = parser.add_mutually_exclusive_group()
    for flag in ("--free", "--paid", "--free-then-paid"):
        group.add_argument(flag, dest="source", action="store_const", const=flag)
    args = parser.parse_args()
    if bool(args.source) != args.receipt:
        parser.error("Usa --receipt con una sola opzione tra --free, --paid e --free-then-paid" if args.lang == "it" else
                  "Use --receipt with exactly one of --free, --paid or --free-then-paid")
    try:
        event = check_garden()
    except (ValueError, OSError, subprocess.SubprocessError):
        print("Verifica dell’orto non riuscita. Nessun evento inviato." if args.lang == "it" else
              "Garden check failed. No event was submitted.", file=sys.stderr)
        return 1
    try:
        return record(event, args)
    except (OSError, RuntimeError):
        print("Impossibile avviare Second Brain." if args.lang == "it" else
              "Unable to start the Second Brain CLI.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
