# TimeLayer Second Brain

[Русский](README.ru.md)

Check each quotation in a Markdown note against a line in a local source.
A change anywhere in the source invalidates the stored SHA-256, even if the
quoted line still matches. This local edition of Second Brain uses Python
3.9+ and its standard library. It reads two files without sending or editing them.

## Try it offline

The [garden log](example/raw/garden.txt) and [note](example/note.md) are
fictional. The note quotes lines 2 and 3 of the log. From the repository root,
run these commands in a terminal.

```sh
python3 brain.py hash example/raw/garden.txt
python3 brain.py check example/note.md example/raw/garden.txt
```

With the supplied LF line endings, the first command prints the source hash
`76ccb044bb951039bedbcc3380a98671d775f496f22b04fa4ec7f7a531a6b510`.
The second reports `MATCH 2` on stderr and prints the SHA-256 of the exact
**note bytes** on stdout.

```text
4f11bd4b02a9bdaa4be035627bd3e198d01d3c6ff1d6a0a4a8fa00627f731584
```

To see how a changed quote or source is handled, run the tests. They edit
temporary copies of the example.

```sh
python3 -B -m unittest -v test_brain test_network
```

## Make a note

Keep one UTF-8 source in `raw/` next to the note. Use a simple name such as
`garden.txt`. Run `hash` on that file. For each quotation, copy the complete
line after `> `, append one space, then cite the filename, one-based line
number twice, filename stem and full lowercase source hash.

```text
> 12 seeds were planted. [[raw/garden.txt#L2-L2|src:garden@76ccb044bb951039bedbcc3380a98671d775f496f22b04fa4ec7f7a531a6b510]]
```

Pass the source file explicitly to `check`. The program never opens a path
taken from the note. Only blank lines and single-line quotations are supported.
An empty note, a missing anchor or a mismatch returns exit code 1 and leaves
stdout empty. A match establishes textual agreement. The source itself could
be wrong, and someone can edit both files and recompute the hash.

## Optional receipt verification

The local check above needs only Python. To check a receipt, supply all three
options together. Set `VERIFIER` to the absolute path of an independently
trusted [tl-net-verify](https://github.com/TimeLayer-OS/timelayer-verifier).
Never run executables from the received package.

- `RECEIPT` contains `response.txt`.
- Populate a separate `TRUST` directory from a trusted source with `genesis.bin`,
  `pq.roster`, `network.hex`, `genesis_pin.hex` and `pin.hex`. Each `.hex` file
  contains one 64-digit hexadecimal value.

```sh
python3 brain.py check example/note.md example/raw/garden.txt \
  --receipt-dir "${RECEIPT:?}" --trust-dir "${TRUST:?}" --verifier "${VERIFIER:?}"
```

After local validation, the verifier receives a private temporary copy of
the exact bytes of `example/note.md`. Even line endings affect SHA-256.
Success requires exit 0 and the single line `TL_NETWORK_VERIFIED` on verifier
stdout. The Python script reports receipt success on stderr.

## License

Copyright 2026 TimeLayer. [Apache License 2.0](LICENSE).
This local edition replaces the original workflow with an exact quotation check.
