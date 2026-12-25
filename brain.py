"""Check single-line Markdown quotations against one explicitly supplied source.

Adapted from TimeLayer Second Brain's notary.py. This edition only reads
local files and compares exact quotations using the source anchor format.
Copyright 2026 TimeLayer. SPDX-License-Identifier: Apache-2.0
"""

import argparse
import tl_network
from hashlib import sha256
from pathlib import Path
import re
import sys


ANCHOR = re.compile(
    r"> (?P<quote>.+) "
    r"\[\[raw/(?P<name>[A-Za-z0-9][A-Za-z0-9_-]*)\.txt"
    r"#L(?P<line>[1-9][0-9]{0,8})-L(?P=line)"
    r"\|src:(?P=name)@(?P<digest>[0-9a-f]{64})\]\]"
)


def read_file(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected a regular file")
    return path.read_bytes()


def check(note: Path, source: Path, *, network=None) -> tuple[int, str]:
    """Return the number of matched lines and SHA-256 of the exact note bytes."""
    if source.parent != note.parent / "raw" or source.parent.is_symlink():
        raise ValueError("supply a file in the raw directory next to the note")

    note_bytes = read_file(note)
    source_bytes = read_file(source)
    source_hash = sha256(source_bytes).hexdigest()
    lines = source_bytes.decode("utf-8").splitlines()
    count = 0

    for number, line in enumerate(note_bytes.decode("utf-8").splitlines(), 1):
        if not line.strip():
            continue
        match = ANCHOR.fullmatch(line)
        if not match or "[[" in match["quote"] or not match["quote"].strip():
            raise ValueError(f"line {number}: expected one quotation and one anchor")
        if source.name != match["name"] + ".txt":
            raise ValueError(f"line {number}: different source filename")
        if source_hash != match["digest"]:
            raise ValueError(f"line {number}: source SHA-256 mismatch")
        index = int(match["line"]) - 1
        if index >= len(lines) or match["quote"] != lines[index]:
            raise ValueError(f"line {number}: quotation mismatch")
        count += 1

    if not count:
        raise ValueError("no quotations")
    digest = sha256(note_bytes).hexdigest()
    if network is not None:
        tl_network.confirm(network, note_bytes, digest)
    return count, digest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    digest = commands.add_parser("hash", help="print SHA-256 of a file")
    digest.add_argument("file", type=Path)
    verify = commands.add_parser("check", help="check the note and print its SHA-256")
    verify.add_argument("note", type=Path)
    verify.add_argument("source", type=Path)
    tl_network.bind(verify)
    args = parser.parse_args()
    network = args.command == "check" and tl_network.enabled(verify, args)
    try:
        if args.command == "hash":
            print(sha256(read_file(args.file)).hexdigest())
        else:
            count, note_hash = check(args.note.absolute(), args.source.absolute(),
                                     network=args if network else None)
            print(f"MATCH {count}", file=sys.stderr)
            print(note_hash)
    except (OSError, UnicodeError):
        print("ERROR: cannot read the supplied files as UTF-8 text", file=sys.stderr)
        return 1
    except (ValueError, RecursionError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
