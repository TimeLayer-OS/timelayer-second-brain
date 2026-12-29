# TimeLayer Second Brain

[Русский](README.ru.md) · [Italiano](README.it.md)

Keep a separate project directory for each shop, employee or agent. Review the history at home, even without a network connection or API key.

[Download R17.7](https://timelayer-os.com/downloads/timelayer-second-brain.zip) · [Snapshot guide](https://timelayer-os.com/docs/second-brain/#portable) · [Task receipts](R17.en.md)

## Two ways to take your work with you

**For a reviewer** · Follow the [task guide](R17.en.md). Choose one receipt for the task or one per step. When `export_ready=true`, run `export`. The task ZIP is unencrypted and includes records by default. Check its contents and share it only with the designated reviewer.

**For your own use** · [Save an encrypted snapshot](#portable). Move the entire project in `Brain.tlbrain`. Keep the passphrase and the original SHA-256 separately. A receipt cannot unlock the archive.

**After a lost response** · Keep the original ID. For an already submitted task request, use `python3 -ISB agent_run.py --home "$DIR" sync` without `--issue`. For a pending single event, use `python3 -ISB second_brain.py --home "$DIR" sync ID` without a balance option. Never repeat the original action to recover proof.

## Start a project

Keep an agent's work in a local project journal. Each new event adds a wiki
version. You can later request a TimeLayer receipt for the exact record and
verify it offline. The agent reports what happened. A receipt authenticates
the record, without judging whether the agent's report is true.

## Start offline

Use **Python 3.10+** and the standard library from the package root. The sample project uses `~/garden-brain`, a private directory outside the source tree. Start with a new or empty directory. Keep the same `--home "$DIR"` for this project in all subsequent commands.

For wiki headings and messages, choose `--lang en`, `--lang it` or `--lang ru` (default). Place the option before the `second_brain.py` subcommand. The example uses English. Switching the wiki language leaves the event text and IDs unchanged.

```sh
DIR="$HOME/garden-brain"
python3 -IB example/agent.py --home "$DIR" --lang en
python3 -IB second_brain.py --home "$DIR" --lang en record < example/action.json
python3 -IB second_brain.py --home "$DIR" --lang en history
python3 -IB second_brain.py --home "$DIR" --lang en wiki
```

Open `~/garden-brain/wiki.html`. Recording and syncing refresh it. Use `wiki` to rebuild it. `history` reads JSON summaries from an **existing project directory** containing `knowledge.sqlite3`. If the path is wrong, point `--home` to the directory used for the first record. Keep the database, wiki and exports private.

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

The manual example records `outcome=unknown`. When an action has an unknown outcome, only read its status from the recipient using the original ID. Never repeat the action or assign a different ID. Stop at `STOP`.

## Write and revise a wiki page

Save your initial text and revision in `notes.txt` and `next.txt` as UTF-8. Create the page with the first command.

```sh
python3 -IB second_brain.py --home "$DIR" --lang en page --title "Decisions" < notes.txt
```

Set the shell variable `PAGE_ID` to the returned `id` before continuing. Use `--version 1` only while version 1 is current. The client rejects stale edits.

```sh
python3 -IB second_brain.py --home "$DIR" --lang en page --title "Decisions" --id "${PAGE_ID:?}" --version 1 < next.txt
python3 -IB second_brain.py --home "$DIR" --lang en revisions "${PAGE_ID:?}"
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

**Issuing a receipt can consume free or paid quota.** Check your
[dashboard](https://cabinet.timelayer-os.com/dashboard) first. Use a local
secret manager to inject `TIMELAYER_API_KEY` only for the requesting process.
Never paste a key into code, agent instructions, chats or command arguments.
The issuance request sends the request ID, record digest and selected balance over HTTPS.
The document and journal text stay local.

The offline example records locally. For an optional new request, select a `local` event with a known outcome in `history` and set `EVENT_ID` to its `id`. Supply the key only to the requesting `sync` process. The following command explicitly authorises one free receipt after configuration and a successful quota check.

```sh
python3 -IB second_brain.py --home "$DIR" --lang en sync "${EVENT_ID:?}" --free
```

`sync ID --free` uses only the free allowance. `sync ID --paid` requires separate consent to spend one purchased receipt. The client checks `GET /v1/quota` and stops if access, availability or the check fails. Keep the selected quota policy.

For one new event in `second_brain.py`, choose a single balance option. `--free` uses Free only. `--paid` spends from the purchased balance only. To allow Free first with paid fallback, use `record --receipt --free-then-paid` with the event on stdin **or** `sync ID --free-then-paid` for an existing `local` event with a known outcome. Replace `ID` with the event ID from `history`. Each event can use at most one receipt. If a response is lost, check `history`. For `pending`, use only `sync ID` in the original project without any balance option.

With explicit approval, `free_then_paid` uses Free first. It can draw on your existing paid balance only when confirmed operations have exhausted the daily or monthly Free allowance. No automatic purchase or top-up. A 429 response, lost connection or pending request alone never authorises paid issuance.

| Status | Next step |
| --- | --- |
| `local` | The record is local. Plain `sync ID` leaves it local. |
| `pending` | Check the submitted request with `sync ID` using the original event ID and project. Omit all balance flags. |
| `verified` | The receipt passed local verification. You can verify or export it offline. |

If a response is lost, check `history` first. For `pending` use only the command below. It reconciles the saved request ID. Never resubmit the operation or change the ID or balance.

```sh
python3 -IB second_brain.py --home "$DIR" --lang en sync "${EVENT_ID:?}"
```

Exit 3 means the client has no verified receipt for this request. Exit 2 indicates an error.

## Verify and export offline

Use the same `EVENT_ID` from `history` with status `verified`. With the verifier and trust profile configured, these commands run offline. Choose a **new** export directory.

```sh
OUT="$HOME/garden-proof"
python3 -IB second_brain.py --home "$DIR" --lang en verify "${EVENT_ID:?}"
python3 -IB second_brain.py --home "$DIR" --lang en export "${EVENT_ID:?}" "$OUT"
python3 -IB second_brain.py --lang en check-export "$OUT"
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

## R17 task journal

[One ZIP for an agent task](R17.en.md) · [Одно поручение агента в одном ZIP](R17.ru.md) · [Un solo ZIP per l’incarico di un agente](R17.it.md)

**R17.7** · Use `agent_run.py` with Python 3.10+. For `start`, set `--home` to a new path outside the code. Leave the last directory for `start` to create. Keep that path and mode throughout.

- With `--mode run --count 2`, record both events locally. One receipt covers the pair after the final event. In `steps`, wait for verification before the next action.
- `plan`, `start`, `record` and `status` use no quota. For a new task, select `--quota free`, `--quota paid` or `--quota free_then_paid` in both `agent_run.py plan` and `agent_run.py start`. To request a receipt explicitly, use the matching `sync --issue free`, `sync --issue paid` or `sync --issue free_then_paid`. The maximum is one receipt for the whole task in `run` or one per step in `steps`.
- With explicit approval, `free_then_paid` uses Free first. It can draw on your existing paid balance only when confirmed operations have exhausted the daily or monthly Free allowance. No automatic purchase or top-up. A 429 response, lost connection or pending request alone never authorises paid issuance.
- Unknown outcome? Only read the status by the original ID. Never repeat the action. For an already submitted request, use `sync` without `--issue` in the same `--home`. Halt at `STOP`.
- In `status --report` and the portable reader, `pending` counts receipts still needed. `without_reservation` counts requests not submitted yet. For `lookup_only`, run `sync` without `--issue` to check the existing request.
- Export when `export_ready` is true. Use `repair-local` only for items listed in `repair_local`. Restore an older snapshot into a new directory to refresh the reader. The original archive stays unchanged.
- If the first receipt response is lost, run `sync` without `--issue` in the same `--home`. It checks the original request ID without issuing another receipt, even if later steps have not yet been submitted. Once the first result is confirmed, only an explicit `sync --issue` with the original quota can submit those steps.
- In saved and restored copies, the system summary follows the page language. Your entries stay in their original language.
- Run `python3 -ISB agent_run.py --home "$DIR" status --report` using the original journal path. The `requests` list gives the receipt request ID (`request_id`) and SHA-256 (`action_hex`) for each step or the closed task. Use these for reconciliation. The task ID (`run_id`) identifies the whole journal.

## License

Copyright 2026 TimeLayer. [Apache License 2.0](LICENSE).

<a id="portable"></a>

## Move a project in an encrypted snapshot

Keep a separate working directory for each shop, employee or agent. The snapshot contains the entire project database, including every note and revision, the journal, receipts and pending request IDs. External attachments and account settings stay on the original device.

Optional `--agent NAME` stops the export if the journal contains an event by another agent. All notes remain in the snapshot. Corporate mode is not available yet.

### Prepare both devices

Install Python 3.10+ and the client on each device. In an active virtual environment, install the library with Argon2id and AES-256-GCM support before going offline.

```sh
python3 -m pip install 'cryptography>=44'
```

Run the commands below from the extracted client directory with the environment active. Saving, restoring and checking existing receipts work offline without an API key or a new receipt.

### Save a private copy

Pause writes. Replace `HOME_DIR` with the journal directory. For TL-Agent use the entire task directory, including its `brain` folder. Choose a new output file outside that directory. The `.tlbrain` format uses encryption by default.

```sh
python3 -IB portable.py save "HOME_DIR" Brain.tlbrain --lang en
```

At the hidden terminal prompts, enter a separate passphrase of at least 16 characters twice. Keep it safe. The archive does not store it, and your account cannot reset it. A receipt cannot unlock the file.

Keep the printed SHA-256 separately. Copy only the encrypted `Brain.tlbrain` to the USB drive. Keep the live database on local storage.

### Restore and read offline

On the other device, replace `HASH` with the saved SHA-256 and `NEW_HOME` with a new directory inside a protected local folder. Enter the passphrase when prompted.

```sh
python3 -IB portable.py restore Brain.tlbrain "NEW_HOME" --sha256 HASH
```

Open `NEW_HOME/reader/index.html` to read the wiki in English, Italian or Russian. Open `NEW_HOME/reader/verify.html`, select `audit.json` from the same directory and click Verify all. For an independent check, use `portable-viewer.html` from a separate trusted client. The restored files are readable locally. Protect the directory and continue working from one current copy.

### Verify the archive from the terminal

To check the original archive directly, configure an independently obtained `tl-net-verify` executable and the trusted TLNET01 profile with `TIMELAYER_VERIFIER` and `TIMELAYER_TRUST`. Use the same saved `HASH`.

```sh
python3 -IB portable.py verify Brain.tlbrain --sha256 HASH
```

The saved SHA-256 covers the entire archive. Receipts cover the recorded data. Wiki edits are unsigned. Confirm execution with the receiving system.

### Protect an existing project ZIP

Use `protect` only for a complete Second Brain snapshot. A task ZIP cannot be converted into a project. Replace `HASH` with the original SHA-256 of `Brain.zip`.

```sh
python3 -IB portable.py protect Brain.zip New.tlbrain --sha256 HASH
```

Set the passphrase when prompted. The original ZIP stays in place and remains unencrypted. Store it separately in a secure location. To restore `New.tlbrain`, use that filename and the new SHA-256 printed by `protect`.

Existing ZIP files remain readable and unencrypted. Creating an unencrypted snapshot requires `python3 -IB portable.py save "HOME_DIR" Brain.zip --plain`. Without `--plain` the program refuses a new ZIP snapshot. The separate task ZIP created with `export` is unencrypted. Share it only with the designated reviewer.
