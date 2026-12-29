#!/usr/bin/env python3
"""TimeLayer Second Brain. Run with python3 -IB alongside the bundled app package."""
import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
import stat
import sys
import tempfile


PROGRAM = Path(__file__).resolve().parent
LIMIT = 64 * 1024
WIKI_MARK = '<!doctype html>\n<!-- TimeLayer Second Brain / local wiki -->\n'


def balance(cmd):
    group = cmd.add_mutually_exclusive_group()
    group.add_argument("--free", dest="source", action="store_const", const="free",
                       help="Только бесплатный остаток / Use free allowance only")
    group.add_argument("--free-then-paid", dest="source", action="store_const", const="free_then_paid",
                       help="Сначала Free, затем купленный остаток / Free first, then prepaid balance / Prima Free, poi il saldo acquistato")
    group.add_argument("--paid", dest="source", action="store_const", const="paid",
                       help="Списать одну платную квитанцию / Spend one paid receipt")


def parser():
    cli = argparse.ArgumentParser(
        description="TimeLayer Second Brain · Личная вики / Personal wiki",
        epilog="0 OK · 2 Ошибка / Error · 3 Нет проверенной квитанции / No verified receipt",
        allow_abbrev=False)
    cli.add_argument("--home", metavar="DIR", type=Path,
                     help="Личная папка одного проекта / Private directory for one project")
    cli.add_argument("--lang", choices=("ru", "en", "it"), default="ru",
                     help="Язык вики и сообщений / Wiki and message language (default: ru)")
    cmds = cli.add_subparsers(dest="command", required=True)
    record = cmds.add_parser("record", allow_abbrev=False,
        help="Записать одно событие из stdin / Save one event from stdin",
        description="UTF-8 JSON ≤ 64 KiB: id, agent, action, outcome, detail.\n"
                    "outcome: done | failed | unknown | cancelled.\n"
                    "Без секретов / Never include secrets.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    record.add_argument("--receipt", action="store_true",
                        help="Запросить квитанцию после записи / Request a receipt after saving")
    balance(record)
    for name, help_text in (
            ("sync", "Запросить или уточнить статус квитанции / Request or check a receipt"),
            ("verify", "Перепроверить квитанцию локально / Recheck a receipt offline"),
            ("export", "Сохранить record.json и receipt.zip / Export record.json and receipt.zip")):
        cmd = cmds.add_parser(name, help=help_text, description=help_text, allow_abbrev=False)
        cmd.add_argument("id", metavar="ID")
        if name == "sync":
            balance(cmd)
        if name == "export":
            cmd.add_argument("dest", type=Path, metavar="NEW_DIR")
    cmds.add_parser("wiki", help="Обновить wiki.html / Rebuild wiki.html")
    cmds.add_parser("history", help="История в JSON без текста / JSON history without free text")
    check = cmds.add_parser("check-export", help="Сверить экспорт без базы / Verify an export without the database")
    check.add_argument("directory", type=Path)
    page = cmds.add_parser("page", help="Записать страницу из UTF-8 stdin / Save a page from UTF-8 stdin")
    page.add_argument("--title", required=True)
    page.add_argument("--id", help="Обновить страницу / Existing page ID")
    page.add_argument("--version", type=int, help="Ожидаемая версия / Expected version")
    revisions = cmds.add_parser("revisions", help="История страницы / Page history")
    revisions.add_argument("id")
    revisions.add_argument("--show-text", action="store_true", help="Включить личный текст / Include private text")
    return cli


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate key")
        obj[key] = value
    return obj


def read_event():
    data = sys.stdin.buffer.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("size")
    obj = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    if (type(obj) is not dict or set(obj) != {"id", "agent", "action", "outcome", "detail"}
            or any(type(value) is not str for value in obj.values())):
        raise ValueError("shape")
    # JSON escape sequences can introduce lone surrogate code points.
    for value in obj.values():
        value.encode("utf-8")
    return obj


def summary(row):
    return {"id": row["event"]["id"], "outcome": row["event"]["outcome"],
            "status": row["status"], "page_id": row["page_id"],
            "version": row["version"], "action_hex": row["action_hex"]}


def emit(value):
    print(json.dumps(value, separators=(",", ":"), allow_nan=False))


def bundled(name):
    source = PROGRAM / "app" / (name + ".py")
    if not source.is_file() or source.resolve() != source:
        raise FileNotFoundError("missing bundled component")


def private_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("file type")
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o022):
        raise ValueError("file ownership")


def project_path(home, create):
    home = home.expanduser()
    if home.is_symlink():
        raise ValueError("home link")
    if create:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
    home = home.resolve(strict=True)
    if home == home.parent or home in (PROGRAM, PROGRAM / "app", Path.home().resolve()):
        raise ValueError("dedicated home required")
    info = home.stat()
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o022):
        raise ValueError("home ownership")
    db = home / "knowledge.sqlite3"
    for suffix in ("", "-journal", "-wal", "-shm"):
        private_file(home / (db.name + suffix))
    if not db.exists() and (not create or any(home.iterdir())):
        raise ValueError("missing database or unrelated directory")
    return db


@contextmanager
def wiki_lock(home):
    # Take a fresh journal snapshot *after* serializing publishers. No network
    # or SQLite writes while holding this lock. The OS releases it on crash.
    if os.name == "nt":
        import msvcrt
        lock = home / ".wiki.lock"
        private_file(lock)
        with lock.open("a+b") as handle:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            yield
    else:
        import fcntl
        fd = os.open(home, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


def publish(journal, home, lang, *, page_view=None):
    from app.store import Store
    store = Store(home / "knowledge.sqlite3")
    path = home / "wiki.html"
    with wiki_lock(home):
        private_file(path)
        if path.exists():
            mark = WIKI_MARK.encode("ascii")
            with path.open("rb") as old:
                if old.read(len(mark)) != mark:
                    raise ValueError("unrelated file")
        pages = store.state()["pages"]
        rows = journal.rows()
        if page_view is not None and pages:
            pages = page_view(pages, rows)
        data = render(rows, lang, pages).encode("utf-8")
        with tempfile.NamedTemporaryFile(dir=home, delete=False) as tmp:
            name = Path(tmp.name)
            try:
                tmp.write(data)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(name, path)
            finally:
                tmp.close()
                name.unlink(missing_ok=True)
    return rows


def export(row, destination):
    destination = destination.expanduser()
    destination.mkdir(mode=0o700, exist_ok=False)
    created = []
    try:
        for name, data in (("record.json", row["record"].encode("utf-8")),
                           ("receipt.zip", row["proof"])):
            path = destination / name
            with path.open("xb") as handle:
                created.append(path)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        destination.rmdir()
        raise


def request(journal, row, source):
    if row["status"] == "verified" or (row["status"] == "local" and not source):
        return row
    try:
        bundled("proof")
        from app import proof
        proof.preflight()
        if row["status"] == "local":
            proof.check_quota(source)
        def send(mode, rid, digest):
            if mode == "issue":
                if row["status"] != "local":
                    raise ValueError("Read only")
                return proof.transport(mode, rid, digest, quota_source=source)
            return proof.transport(mode, rid, digest)
        return journal.sync(row["event"]["id"], send, proof.verifier)
    except Exception:
        # Journal alone decides whether an issue was attempted. Never retry
        # on an exception or infer refusal from a lost response.
        return journal.get(row["event"]["id"])


def check_export(directory):
    """Check the exact exported bytes. Trust must come from outside the exchange."""
    bundled("proof")
    from app.proof import verify_zip
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("directory required")
    def read(name, limit):
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("regular file required")
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if not 0 < len(data) <= limit:
            raise ValueError("invalid length")
        return data
    data = read("record.json", LIMIT)
    record = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    if type(record) is not dict or type(record.get("event")) is not dict:
        raise ValueError("expected an event record")
    digest = sha256(data).hexdigest()
    verify_zip(read("receipt.zip", 512000), digest)
    emit({"status": "verified", "action_hex": digest})


def main():
    cli = parser()
    args = cli.parse_args()
    if args.command == "record" and args.source and not args.receipt:
        cli.error("Usa --receipt con una sola opzione tra --free, --paid e --free-then-paid" if args.lang == "it" else
                  "Use --receipt with exactly one of --free, --paid or --free-then-paid")
    if args.command != "check-export" and args.home is None:
        cli.error("Specifica --home DIR" if args.lang == "it" else "--home DIR is required")
    def tr(ru, en, it):
        return it if args.lang == "it" else ru if args.lang == "ru" else en

    problem = tr("Проверьте установку. Рядом с second_brain.py нужен комплект app/.",
                 "Check the installation. The bundled app/ must be beside second_brain.py.",
                 "Controlla l’installazione. La cartella app/ deve trovarsi accanto a second_brain.py.")
    try:
        for component in ("__init__", "store", "journal"):
            bundled(component)
        sys.path.insert(0, str(PROGRAM))
        from app.journal import Journal

        command = args.command
        if command == "check-export":
            problem = tr("Проверка экспорта не пройдена. Проверьте комплект и настройки верификатора.",
                         "Export verification failed. Check the files and trusted verifier settings.",
                         "Verifica dell’esportazione non riuscita. Controlla i file e le impostazioni del verificatore attendibile.")
            check_export(args.directory)
            return 0
        if command == "page":
            problem = tr("Нужен непустой текст UTF-8 до 200 000 символов. Для изменения укажите ID и версию.",
                         "Supply nonempty UTF-8 text up to 200,000 characters. Updates need an ID and version.",
                         "Inserisci un testo UTF-8 non vuoto di massimo 200.000 caratteri. Per aggiornare la pagina indica l’ID e la versione.")
            if (args.id is None) != (args.version is None):
                raise ValueError("incomplete page reference")
            body = sys.stdin.buffer.read(800001).decode("utf-8")
            if not body.strip() or len(body) > 200000 or chr(0) in body:
                raise ValueError("invalid page")
        if command == "record":
            problem = tr("Нужен один JSON UTF-8 до 64 КиБ. См. record --help.",
                         "Expected one UTF-8 JSON event up to 64 KiB. See record --help.",
                         "È richiesto un solo evento JSON in UTF-8 di massimo 64 KiB. Consulta record --help.")
            event = read_event()
        problem = tr("Проверьте --home. Для record нужна новая или пустая личная папка либо существующая база проекта.",
                     "Check --home. Use a new or empty private directory for record, or an existing project database.",
                     "Controlla --home. Per record usa una cartella privata nuova o vuota oppure un progetto con un database esistente.")
        if command == "history":
            problem = tr("Для history укажите в --home существующую папку проекта с базой knowledge.sqlite3.",
                         "For history, set --home to an existing project directory containing knowledge.sqlite3.",
                         "Per history indica con --home una cartella di progetto esistente che contenga knowledge.sqlite3.")
        db = project_path(args.home, command == "record" or (command == "page" and args.id is None))
        problem = tr("Не удалось открыть или проверить журнал проекта.",
                     "Could not open or validate the project journal.",
                     "Impossibile aprire o verificare il registro del progetto.")
        journal = Journal(db)
        if command in ("page", "revisions"):
            bundled("pages")
            from app import pages
            problem = tr("Проверьте заголовок, ID и актуальную версию страницы.",
                         "Check the page title, ID and current version.",
                         "Controlla il titolo, l’ID e la versione corrente della pagina.")
            if command == "revisions":
                values = pages.history(journal, args.id)
                emit(values if args.show_text else [{"id": v["id"], "version": v["version"]} for v in values])
            else:
                value = pages.save_page(journal, args.title, body, args.id, args.version)
                problem = tr("Страница записана. Обновите вики командой wiki.",
                             "Page saved. Run wiki to refresh the view.",
                             "Pagina salvata. Esegui wiki per aggiornare la visualizzazione.")
                publish(journal, db.parent, args.lang)
                emit({"id": value["id"], "version": value["version"]})
            return 0
        if command == "history":
            emit([summary(row) for row in journal.rows()])
            return 0
        if command == "wiki":
            problem = tr("Не удалось проверить журнал или безопасно обновить wiki.html.",
                         "Could not validate the journal or safely refresh wiki.html.",
                         "Impossibile verificare il registro o aggiornare wiki.html in modo sicuro.")
            rows = publish(journal, db.parent, args.lang)
            emit({"wiki": "wiki.html", "lang": args.lang, "count": len(rows)})
            return 0

        if command == "record":
            problem = tr("Проверьте поля события, совпадение ID с содержимым и целостность базы.",
                         "Check event fields, ID conflicts and database integrity.",
                         "Controlla i campi dell’evento, eventuali conflitti di ID e l’integrità del database.")
            row = journal.record(event)
        else:
            problem = tr("Проверьте ID события и целостность журнала.",
                         "Check the event ID and journal integrity.",
                         "Controlla l’ID dell’evento e l’integrità del registro.")
            row = journal.get(args.id)

        if command in ("record", "sync"):
            requested = command == "sync" or args.receipt
            problem = tr("Событие сохранено. Статус не подтверждён. Проверьте history и обновите wiki.",
                         "Event saved. Status unconfirmed. Check history and refresh wiki.",
                         "Evento salvato. Stato non confermato. Consulta history e aggiorna la wiki.")
            if requested:
                row = request(journal, row, args.source)
            problem = tr("Событие сохранено. Не удалось обновить wiki.html. Проверьте history и выполните wiki.",
                         "Event saved. Could not refresh wiki.html. Check history and run wiki.",
                         "Evento salvato. Impossibile aggiornare wiki.html. Consulta history ed esegui wiki.")
            publish(journal, db.parent, args.lang)
            needs_proof = requested
        else:
            needs_proof = True
            if row["status"] == "verified":
                problem = tr("Независимая проверка не пройдена или недоступна. Экспорт не выполнялся.",
                             "Independent verification failed or is unavailable. Nothing exported.",
                             "Verifica indipendente non riuscita o non disponibile. Nessun dato esportato.")
                bundled("proof")
                from app.proof import verify_zip
                verify_zip(row["proof"], row["action_hex"])
                if command == "export":
                    problem = tr("Для экспорта укажите новый каталог в доступной личной папке.",
                                 "Specify a new export directory inside a writable private folder.",
                                 "Per l’esportazione indica una nuova cartella in una directory privata in cui puoi scrivere.")
                    export(row, args.dest)

        emit(summary(row))
        if needs_proof and row["status"] != "verified":
            if row["status"] == "pending":
                message = tr("Событие сохранено. Ответ ожидается. Отказ не подтверждён. Уточнить статус можно через sync ID.",
                             "Event saved. Receipt pending. No refusal confirmed. Check later with sync ID.",
                             "Evento salvato. Ricevuta in attesa. Nessun rifiuto confermato. Ricontrolla con sync ID.")
            else:
                message = tr("Событие сохранено локально. Проверенной квитанции нет. Для выдачи нужен выбор sync ID --free, sync ID --paid или sync ID --free-then-paid. Проверьте поддержку /v1/quota, доступ, настройки и остаток.",
                             "Event saved locally. No verified receipt. Choose sync ID --free, sync ID --paid or sync ID --free-then-paid. Check /v1/quota support, eligibility, configuration and balance.",
                             "Evento salvato in locale. Nessuna ricevuta verificata. Scegli sync ID --free, sync ID --paid oppure sync ID --free-then-paid. Controlla il supporto per /v1/quota, i requisiti di accesso, la configurazione e il saldo.")
            print(message, file=sys.stderr)
            return 3
        return 0
    except Exception:
        # Paths, event text, provider errors and credential details stay private.
        print(problem, file=sys.stderr)
        return 2


STYLE = """
:root{color-scheme:light dark;--paper:#f4f4ef;--sheet:#fffffd;--ink:#152e32;--muted:#526364;
--line:#d5ddda;--accent:#086757;--wash:#def3e9;--amber:#885111;--red:#a43422}
@media(prefers-color-scheme:dark){:root{--paper:#101b1e;--sheet:#172529;--ink:#eff4ed;
--muted:#b3c5c6;--line:#344949;--accent:#84e0be;--wash:#203f39;--amber:#ffc26f;--red:#ffa192}}
*{box-sizing:border-box}
body{margin:0;color:var(--ink);background:var(--paper);font:100%/1.55 system-ui,sans-serif;
overflow-wrap:anywhere;-webkit-text-size-adjust:100%}
main,header,footer{width:min(69rem,92%);margin:auto}
header,footer,.row{display:flex;align-items:center;justify-content:space-between;gap:.65rem;flex-wrap:wrap}
header{padding:1.75rem 0;border-bottom:1px solid var(--line)}
.brand{font-weight:730;letter-spacing:-.03em}.brand:before{content:"";display:inline-block;
width:.85rem;height:.85rem;background:var(--accent);box-shadow:.22rem -.22rem var(--ink);
margin:0 .8rem 0 0;border-radius:.2rem}
main{display:grid;grid-template-columns:16rem minmax(0,1fr);gap:clamp(2rem,5vw,5rem);padding:3rem 0}
h1,h2,h3,p,dl{margin:0}h1{font:500 clamp(2.2rem,5vw,3.8rem)/1.09 Georgia,serif;
letter-spacing:-.035em;margin:.45rem 0 1.5rem}
h2{font-size:1.15rem;letter-spacing:-.02em}h3{margin:.8rem 0 .45rem;font-size:1.14rem;line-height:1.42}
.label,dt{font-weight:650;font-size:.76rem;letter-spacing:.08em;text-transform:uppercase}
.label,a,summary,.verified,.done{color:var(--accent)}
a{text-decoration-thickness:1px;text-underline-offset:.18em}a:hover{text-decoration-thickness:2px}
:focus-visible{outline:2px solid var(--accent);outline-offset:.25rem}
small,footer,dt,details,.muted{color:var(--muted);font-size:.875rem}
aside p{margin:1rem 0}nav{border-top:1px solid var(--line);margin-top:1.5rem;padding-top:1rem}
nav a{display:block;width:fit-content;padding:.32rem 0}
article{margin-top:1rem;border:1px solid var(--line);background:var(--sheet);border-radius:1rem;
padding:clamp(1rem,3vw,1.55rem);scroll-margin-top:1rem}
article:target{border-color:var(--accent);box-shadow:0 0 0 3px var(--wash)}
.version{font-weight:700;background:var(--wash);padding:.2rem .65rem;border-radius:.45rem;
text-decoration:none;font-size:.9rem}.pending,.unknown{color:var(--amber)}.failed{color:var(--red)}
.note{white-space:pre-wrap;tab-size:4;margin-bottom:1rem}.agent{font-size:.95rem;margin-top:1.1rem}
.pages{margin-bottom:2rem}.pages details{margin-top:.7rem}.pages summary{font-size:1rem}
.pages .note{color:var(--ink);font-size:1rem;margin:1rem 0}
.status{justify-content:flex-start;column-gap:1.6rem;font-size:.9rem}
details{margin-top:1rem;padding-top:.85rem;border-top:1px solid var(--line)}
summary{cursor:pointer;width:fit-content;padding:.16rem 0}dt{font-size:.7rem;margin-top:.85rem}
dd{margin:0;font: .84rem/1.55 ui-monospace,monospace}
footer{padding:1.5rem 0 2.8rem;border-top:1px solid var(--line)}
@media(max-width:48rem){main{grid-template-columns:minmax(0,1fr);padding:1.75rem 0;gap:1.75rem}
nav a{display:inline-block;margin-right:1rem}header{padding:1rem 0}h1{margin-bottom:1rem}}
@media print{body{background:white;color:black}nav,footer{display:none}main{display:block}article{break-inside:avoid}}
"""


def render(rows, lang, pages=()):
    def tr(ru, en, it):
        return it if lang == "it" else ru if lang == "ru" else en
    statuses = {"local": tr("Только локально", "Local only", "Solo in locale"),
                "pending": tr("Ожидается ответ", "Pending", "In attesa"),
                "verified": tr("Проверена", "Verified", "Verificata")}
    outcomes = {"done": tr("Выполнено", "Done", "Completato"), "failed": tr("Ошибка", "Failed", "Non riuscito"),
                "unknown": tr("Неизвестно", "Unknown", "Sconosciuto"), "cancelled": tr("Отменено", "Cancelled", "Annullato")}
    title = tr("Личная вики", "Personal wiki", "Wiki personale")
    css_hash = base64.b64encode(sha256(STYLE.encode()).digest()).decode()
    policy = (f"default-src 'none'; script-src 'none'; style-src 'sha256-{css_hash}'; "
              "base-uri 'none'; form-action 'none'; object-src 'none'")
    updated = datetime.now(timezone.utc).strftime("%Y-%m-%d · %H:%M UTC")
    agents = {}
    counts = dict.fromkeys(statuses, 0)
    articles = []
    for row in reversed(rows):
        event = row["event"]
        status, outcome = row["status"], event["outcome"]
        counts[status] += 1
        digest = escape(row["action_hex"])
        anchor = "entry-" + digest
        agents.setdefault(event["agent"], anchor)
        note = f'<p class="note" dir="auto">{escape(event["detail"])}</p>' if event["detail"] else ""
        articles.append(f"""
<article id="{anchor}">
 <div class="row"><a class="version" href="#{anchor}">{tr("Версия", "Version", "Versione")} {int(row["version"])}</a>
 <small>ID <bdi>{escape(event["id"])}</bdi></small></div>
 <p class="agent"><span class="muted">{tr("Агент", "Agent", "Agente")}</span> <bdi>{escape(event["agent"])}</bdi></p>
 <h3 dir="auto">{escape(event["action"])}</h3>{note}
 <div class="row status">
  <span>{tr("Итог", "Outcome", "Esito")} · <strong class="{outcome}">{outcomes[outcome]}</strong></span>
  <span>{tr("Квитанция", "Receipt", "Ricevuta")} · <strong class="{status}">{statuses[status]}</strong></span>
 </div>
 <details><summary>{tr("Данные для сверки", "Record identifiers", "Identificativi della registrazione")}</summary><dl>
 <dt>{tr("Страница", "Page", "Pagina")}</dt><dd>{escape(row["page_id"])}</dd>
 <dt>SHA-256 · record.json</dt><dd>{digest}</dd></dl></details>
</article>""")
    links = "".join(f'<a href="#{anchor}"><bdi>{escape(agent)}</bdi></a>'
                    for agent, anchor in agents.items())
    if links:
        links = f'<nav><h2>{tr("Последнее по агентам", "Latest by agent", "Ultima azione per agente")}</h2>{links}</nav>'
    stats = "".join(f'<div class="row"><span>{label}</span><b>{counts[key]}</b></div>'
                    for key, label in statuses.items())
    journal_ids = {row["page_id"] for row in rows}
    notes = []
    for page in pages:
        if page["id"] in journal_ids:
            continue
        notes.append(f"""<details>
<summary><bdi>{escape(page["title"])}</bdi> · <small>{tr("Версия", "Version", "Versione")} {int(page["version"])}</small></summary>
<small>ID · {escape(page["id"])}</small>
<p class="note" dir="auto">{escape(page["body"])}</p></details>""")
    library = ""
    if notes:
        library = f"""<section class="pages" id="pages">
<h2>{tr("Страницы проекта", "Project pages", "Pagine del progetto")} · {len(notes)}</h2>{"".join(notes)}</section>"""
    content = "".join(articles) or tr("<p>Записей пока нет.</p>", "<p>No entries yet.</p>", "<p>Nessuna registrazione.</p>")
    return WIKI_MARK + f"""<html lang="{lang}">
<head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="format-detection" content="telephone=no,email=no,address=no">
<title>{title} · TimeLayer Second Brain</title><style>{STYLE}</style></head>
<body id="top"><header><span class="brand">TimeLayer · Second Brain</span>
<small>{tr("Обновлено", "Updated", "Aggiornata il")} <time>{updated}</time></small></header>
<main><aside><span class="label">{tr("История проекта", "Project history", "Cronologia del progetto")}</span>
<h1>{title}</h1>{stats}
<p class="muted">{tr("Квитанция подтверждает запись. Итог действия сообщает агент. Ожидание ответа не означает отказ.",
                    "A receipt verifies the record. The agent reports the outcome. A pending response does not imply refusal.",
                    "La ricevuta conferma la registrazione. L’agente comunica l’esito dell’azione. Una risposta in attesa non equivale a un rifiuto.")}</p>
{links}</aside><div>{library}<section><div class="row"><h2>{tr("Действия", "Actions", "Azioni")} · {len(rows)}</h2>
<small>{tr("Сначала новые", "Newest first", "Prima le più recenti")}</small></div>{content}</section></div></main>
<footer><span>{tr("Локальная копия · личные записи", "Local copy · private notes", "Copia locale · note private")}</span>
<a href="#top">{tr("Наверх", "Back to top", "Torna in alto")} ↑</a></footer></body></html>"""


if __name__ == "__main__":
    if os.name == "posix":
        os.umask(0o077)
    raise SystemExit(main())
