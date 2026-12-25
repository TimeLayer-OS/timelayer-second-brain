# TimeLayer Second Brain

[Русский](README.ru.md)

Keep an agent's work in a local project journal. Each new event adds a wiki
version. You can later request a TimeLayer receipt for the exact record and
verify it offline. The agent reports what happened. A receipt authenticates
the record, without judging whether the agent's report is true.

## Start offline

Use **Python 3.10+** and its standard library. Run these commands from the
downloaded project root. Choose a new or empty private directory per project,
outside the source tree. No account is needed for local recording.

```sh
DIR="$HOME/garden-brain"
python3 -IB example/agent.py --home "$DIR" --lang en
python3 -IB second_brain.py --home "$DIR" --lang en record < example/action.json
python3 -IB second_brain.py --home "$DIR" history
python3 -IB second_brain.py --home "$DIR" --lang en wiki
```

Open `wiki.html` in that directory. The CLI refreshes it after recording or
syncing. Use `wiki` to rebuild it and `history` for JSON summaries without
free text. Keep the wiki, `knowledge.sqlite3` and exports private. Use
`--lang ru` (default) or `--lang en` before the CLI command.

The [agent](example/agent.py) checks the bundled garden quotations and
automatically records a successful check without copying the documents.
[The manual example](example/action.json) has a separate ID. For your own
agent, send one UTF-8 JSON object (up to 64 KiB) to `record` on stdin.

```json
{"id":"review-17","agent":"Editor","action":"Review the note","outcome":"done","detail":"Two quotations checked."}
```

Use exactly these five strings. IDs may contain 1–96 ASCII letters, digits,
dots, underscores or hyphens. Outcomes are `done`, `failed`, `unknown` or
`cancelled`. Reusing an ID with identical data returns the same event.
Conflicting data is rejected. Give each genuinely new action a new ID.
Keep secrets out of all fields.

## Write and revise a wiki page

Save the page text in a UTF-8 file. Creation returns an ID and a version.
To edit, use that ID and the current version. A stale edit is rejected.

```sh
python3 -IB second_brain.py --home "$DIR" --lang en page --title "Decisions" < notes.txt
python3 -IB second_brain.py --home "$DIR" --lang en page --title "Decisions" --id PAGE_ID --version 1 < next.txt
python3 -IB second_brain.py --home "$DIR" revisions PAGE_ID
```

Add `--show-text` to `revisions` to print private text on your own device.
One project holds up to 99 ordinary pages and a separate agent journal.
Page edits are local. Receipts attach to action records. The files are
plaintext. Stop writers and copy the whole project directory when making
a backup. Avoid issuing receipts from two restored copies at once.

## Optional TimeLayer receipts

For verification, install a separately trusted
[tl-net-verify](https://github.com/TimeLayer-OS/timelayer-verifier/tree/66e997e4ad62fa85150b7f0f712c16eb2e1e7cda)
and unpack the [TLNET01 trust profile](https://timelayer-os.com/downloads/TimeLayer-TLNET01-trust.zip)
independently of any receipt. Set these environment variables to absolute paths.

- `TIMELAYER_VERIFIER` points to the executable `tl-net-verify`.
- `TIMELAYER_TRUST` points to the directory containing `genesis.bin`,
  `pq.roster`, `network.hex`, `genesis_pin.hex` and `pin.hex`.
  Use independent regular files without symbolic or hard links.

**Issuing a receipt consumes your account allowance.** Check your
[dashboard](https://cabinet.timelayer-os.com/dashboard) first. Use a local
secret manager to inject `TIMELAYER_API_KEY` only for the requesting process.
Never paste a key into code, agent instructions, chats or command arguments.
The issuance request sends the request ID and record digest over HTTPS.
The document and journal text stay local.

```sh
python3 -IB example/agent.py --home "$DIR" --lang en --receipt
```

For stricter credential isolation, run the agent offline and supply the key
only to `sync` below. Replace `ID` with the event ID from `history`.

| Status | Next step |
| --- | --- |
| `local` | Saved locally. `sync ID` can initiate issuance and consume allowance. |
| `pending` | Outcome uncertain. Use `sync ID` to check and reconcile the same request. |
| `verified` | The receipt passed local verification. Repeat sync skips issuance. |

```sh
python3 -IB second_brain.py --home "$DIR" --lang en sync ID
```

After an interruption, keep the same project and event ID. Check `history`
before proceeding. A pending request never triggers a second issue call.
CLI exit 3 means no verified receipt is available. Exit 2 signals an error.

## Verify and export offline

With the verifier and trust profile configured, these commands need no API
key or network. Choose a **new** export directory.

```sh
OUT="$HOME/garden-proof"
python3 -IB second_brain.py --home "$DIR" verify ID
python3 -IB second_brain.py --home "$DIR" export ID "$OUT"
python3 -IB second_brain.py check-export "$OUT"
```

An independent reviewer can run the last command with only `record.json`,
`receipt.zip` and their own trusted installation. It hashes the exact JSON
bytes with SHA-256, compares the digest with `expected.bin` inside the ZIP
and checks `response.txt` with the offline verifier. Preserve the original
bytes, including line endings. The export contains the event text.

## Check quotations directly

```sh
python3 -B brain.py hash example/raw/garden.txt
python3 -B brain.py check example/note.md example/raw/garden.txt
```

The fictional [note](example/note.md) quotes lines 2 and 3 of the
[garden log](example/raw/garden.txt). Expect `MATCH 2` on stderr and the
note's SHA-256 on stdout. Place one UTF-8 source in `raw/` beside your note.
After `> `, quote a complete line, add a space, then cite the filename,
one-based line number twice, filename stem and full lowercase source hash.

```text
> 12 seeds were planted. [[raw/garden.txt#L2-L2|src:garden@76ccb044bb951039bedbcc3380a98671d775f496f22b04fa4ec7f7a531a6b510]]
```

Only blank lines and single-line quotations are supported. Any change to
the source changes its hash. A mismatch exits with code 1. To check a
separate receipt covering the **note bytes**, set `RECEIPT` to the directory
containing its `response.txt` and use the same local verification settings.

```sh
python3 -B brain.py check example/note.md example/raw/garden.txt \
  --receipt-dir "${RECEIPT:?}" --trust-dir "${TIMELAYER_TRUST:?}" \
  --verifier "${TIMELAYER_VERIFIER:?}"
```

## License

Copyright 2026 TimeLayer. [Apache License 2.0](LICENSE).
