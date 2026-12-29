"""Offline Second Brain snapshots. Use .tlbrain for encrypted storage. Keep the passphrase and digest separate."""
from pathlib import Path
from copy import copy
from contextlib import closing, nullcontext
from hashlib import sha256
from base64 import b64encode
from html import escape
import argparse, io, json, os, re, shutil, sqlite3, sys, tempfile, zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import agent_run as ar
import second_brain as brain
from app import pages, proof, vault
from app.journal import Journal

DB = 'knowledge.sqlite3'
LANG = ('en', 'it', 'ru')
LIMIT = 192 * 1024 * 1024
FORMAT = 'timelayer.portable/1'
RUN_FILE = re.compile(r'(?:plan\.json|manifest\.json|wiki\.lang|(?:run|[1-9][0-9]{0,2})\.(?:intent|zip))')
def require(test, message):
    if not test:
        raise ValueError(message)

def hash_file(stream):
    h = sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
        h.update(chunk)
    return h.hexdigest()

def kind(home):
    require(home.resolve() == home and home.is_dir(), 'Use a local project directory')
    run = os.path.lexists(home / 'plan.json')
    require(not (run and (home / DB).exists()), 'Ambiguous project')
    if not run:
        require(not (home.name == 'brain' and (home.parent / 'plan.json').exists()),
                'Pass the parent run directory, not its brain subfolder')
    return run

def source_files(home):
    files = {}
    for p in home.iterdir():
        if RUN_FILE.fullmatch(p.name):
            brain.private_file(p)
            require(p.stat().st_size <= 512000, 'Invalid run file')
            files[p.name] = p.read_bytes()
    return files

def copy_db(db, target):
    # SQLite backup sees committed WAL changes. No sidecars or other home files are copied.
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro', uri=True, timeout=15)) as source, \
         closing(sqlite3.connect(str(target))) as dest:
        source.execute('PRAGMA query_only=ON')
        source.backup(dest)
        dest.execute('PRAGMA journal_mode=DELETE')
        dest.execute('PRAGMA secure_delete=ON')
        dest.execute('VACUUM')
        require(dest.execute('PRAGMA integrity_check').fetchall()==[('ok',)], 'Snapshot integrity')
    target.chmod(0o600)

def snapshot(home, temp):
    run = kind(home)
    folder = home/'brain' if run else home
    ar.stopped(home)
    db = brain.project_path(folder, False)
    dest = temp/'brain' if run else temp
    dest.mkdir(mode=0o700, exist_ok=True)
    with brain.wiki_lock(home) if run else nullcontext():
        before = source_files(home) if run else {}
        copy_db(db, dest/DB)
        ar.stopped(home)
        if run:
            require(before == source_files(home), 'Run changed during snapshot')
            for name, data in before.items():
                (temp/name).write_bytes(data)

def b64(data):
    return b64encode(data).decode('ascii') if data is not None else None

def whole(run, rows, raw):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w', zipfile.ZIP_STORED) as z:
        def add(name, value):
            z.writestr(zipfile.ZipInfo(name), value)
        add('manifest.json', raw)
        add('receipt.zip', ar.read(run.home/'run.zip'))
        for i,row in enumerate(rows,1):
            add('records/%04d.json'%i, row['record'].encode())
    require(len(stream.getvalue()) <= ar.MAX, 'Run too large')
    return stream.getvalue()

def inspect(home, verify=False):
    run = ar.Run(home) if kind(home) else None
    journal = run.j if run else Journal(brain.project_path(home,False))
    rows = run.rows() if run else journal.rows()
    library = journal._store.state()['pages']
    own = {r['page_id'] for r in rows}
    notes = []
    for page in library:
        if page['id'] not in own:
            notes.extend(reversed(pages.history(journal, page['id'])))
    checks = []
    package = None
    if run:
        states = []
        expected = {'plan.json','wiki.lang','manifest.json'}
        for key,rid,raw,row in run.intents(rows=rows):
            intent = home / (key+'.intent')
            receipt = home / (key+'.zip')
            expected.update([intent.name,receipt.name])
            reserved, present = intent.exists(), receipt.exists()
            if reserved:
                require(ar.read(intent)==ar.encode(dict(request_id=rid,action_hex=ar.sha(raw),quota=run.cfg['quota'])),
                        'Reservation identity mismatch')
            if row and row['status']!='local':
                require(reserved,'Missing original reservation')
            if present:
                require(reserved,'Missing original reservation')
                if row:
                    require(ar.read(receipt)==row['proof'],'Step receipt differs from journal')
                else:
                    require(ar.read(home/'manifest.json')==raw,'Manifest missing')
                    checks.append((ar.read(receipt),ar.sha(raw)))
                    package = whole(run, rows, raw)
            states.append(ar.receipt_state(row, reserved, present))
        require(not set(source_files(home)).difference(expected), 'Unexpected run evidence')
        require(run.cfg['mode']!='run' or all(r['status']=='local' for r in rows),'Mixed receipt modes')
    for row in rows:
        if row['proof'] is not None:
            checks.append((row['proof'],row['action_hex']))
    for blob, digest in checks:
        require(0 < len(blob) <= 512000, 'Receipt size')
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            require(sorted(z.namelist())==['expected.bin','response.txt'] and
                    z.getinfo('expected.bin').file_size==32 and z.read('expected.bin').hex()==digest,
                    'Receipt does not match the record')
        if verify:
            proof.verify_zip(blob,digest)
    audit = ar.encode(dict(format='timelayer.brain/1',run=b64(package),
                  rows=[dict(status=r['status'],record=r['record'],receipt=b64(r['proof'])) for r in rows]))
    require(len(audit)<=LIMIT,'This history exceeds the 192 MiB offline viewer limit')
    info = dict(kind=run.cfg['mode'] if run else 'journal', events=len(rows), page_versions=len(notes),
                receipts=len(checks), pending=sum(r['status']=='pending' for r in rows),
                covered=len(rows) if package else len(checks), signatures_checked=bool(verify and checks))
    if run:
        # A saved local state never attests to signatures or to server acceptance.
        closed=bool(rows and ar.detail(rows[-1])['final'])
        info.update(ar.receipt_progress(states, closed, (home/'manifest.json').exists()))
    return info, rows, notes, audit, package

def matches_saved_info(saved, info, rows, folder, package):
    current=dict(info,signatures_checked=False)
    if ar.encode(saved)==ar.encode(current):
        return True
    if info['kind']=='journal':
        return False
    # Older portable/1 copies recorded only submitted steps or a reserved run.
    # Match the entire old schema against the restored state, then show current counts.
    for field in ('lookup_only','without_reservation','export_ready'):
        del current[field]
    current['pending']=sum(r['status']=='pending' for r in rows)
    if info['kind']=='run' and not package and (folder/'run.intent').exists():
        current['pending']=1
    return ar.encode(saved)==ar.encode(current)

def reader_notes(run, rows, notes, lang):
    # Keep every revision of edited pages in its original language.
    edited = {p['id'] for p in notes if p['version'] > 1}
    originals = [p for p in notes if p['id'] not in edited]
    view = copy(run)
    view.lang = lang
    localized = {p['id']: p for p in view.summary_view(originals, rows)}
    return [localized.get(p['id'], p) for p in notes]

def wiki(rows, notes, info, lang, run=None):
    labels = dict(
      en=('Open the offline verifier','Choose audit.json from this folder. The status shown here comes from the saved copy. Verify the receipts independently. Page edits are not signed.', 'Receipts','Covered events','Page versions','Pending'),
      it=('Apri il verificatore offline','Seleziona audit.json in questa cartella. Lo stato visualizzato proviene dalla copia salvata. Verifica le ricevute in modo indipendente. Le revisioni delle pagine non sono firmate.', 'Ricevute','Eventi coperti','Versioni delle pagine','In attesa'),
      ru=('Открыть офлайн-верификатор','Выберите audit.json из этой папки. Здесь показан сохранённый статус. Проверьте квитанции независимо. Правки страниц не подписаны.', 'Квитанции','События с квитанцией','Версии страниц','Ожидают подтверждения'))
    button, text, count, covered, versions, pending = labels[lang]
    progress=f'{pending} · {info["pending"]}<br>'
    if info['kind']!='journal':
        due,unreserved,lookup,ready,yes,no={
          'en':('Unconfirmed receipts','Without a local reservation','Reserved requests with an unknown outcome',
                'Ready for receipt export after verification','Yes','No'),
          'it':('Ricevute non confermate','Senza prenotazione locale','Richieste prenotate con esito incerto',
                'Esportazione delle ricevute possibile dopo la verifica','Sì','No'),
          'ru':('Неподтверждённые квитанции','Без локальной брони','Запросы с бронью и неизвестным исходом',
                'Экспорт квитанций доступен после проверки','Да','Нет')
        }[lang]
        progress=(f'{due} · {info["pending"]}<br>{unreserved} · {info["without_reservation"]}<br>'
                  f'{lookup} · {info["lookup_only"]}<br>{ready} · {yes if info["export_ready"] else no}<br>')
    links = ' · '.join('<a href="wiki-'+code+'.html" lang="'+code+'">'+title+'</a>'
                       for code,title in [('en','English'),('it','Italiano'),('ru','Русский')])
    banner = (f'<article><div>{links}</div><h2>{count} · {info["receipts"]}</h2>'
              f'<p>{covered} · {info["covered"]} / {info["events"]}<br>{progress}'
              f'{versions} · {info["page_versions"]}</p><a href="verify.html?lang={lang}">{button} ↗</a>'
              f'<p class="muted">{text}</p></article>')
    if run and notes and info['covered'] == len(rows):
        notes = reader_notes(run, rows, notes, lang)
    body = brain.render(rows,lang,notes)
    return body.replace('<main><aside>', '<main><aside>'+banner,1).encode()

def output_path(output, plain):
    output = output.expanduser().absolute()
    suffix = '.zip' if plain else '.tlbrain'
    if output.suffix.lower()!=suffix:
        raise vault.VaultError('Use a new .tlbrain filename for encryption. An unencrypted .zip requires --plain.')
    require(output.parent.resolve()==output.parent and output.parent.is_dir() and
            not os.path.lexists(output), 'Choose a new file in an existing folder')
    ar.stopped(output)
    return output


def commit(output, data, home):
    # No plaintext staging file on the destination medium. Never overwrite.
    ar.stopped(home)
    ar.stopped(output)
    fd=os.open(output,os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,'O_BINARY',0),0o600)
    try:
        with os.fdopen(fd,'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        ar.stopped(home)
        ar.stopped(output)
        digest=sha256(data).hexdigest()
        with output.open('rb') as stream:
            require(hash_file(stream)==digest,'Output verification failed')
        return digest
    except BaseException:
        output.unlink(missing_ok=True)
        raise


def save(home, output, lang, agent=None, *, plain=False):
    home = home.expanduser().absolute()
    output = output_path(output,plain)
    require(not output.is_relative_to(home), 'Choose a destination outside the project')
    ar.stopped(home)
    secret=None if plain else vault.prompt(True)
    with tempfile.TemporaryDirectory() as work:
        temp = Path(work).resolve()/'state'
        temp.mkdir(mode=0o700)
        snapshot(home,temp)
        info, rows, notes, audit, package = inspect(temp)
        if agent is not None:
            require(rows and all(row['event']['agent']==agent for row in rows),'Use a dedicated project for this agent')
        run = ar.Run(temp) if kind(temp) else None
        view = {l:wiki(rows,notes,info,l,run) for l in LANG}
        files = {'index.html':view[lang], 'audit.json':audit,
                 'verify.html':(HERE/'portable-viewer.html').read_bytes(),
                 **{'wiki-'+l+'.html':v for l,v in view.items()}}
        if package:
            files['TimeLayer.zip']=package
        states = source_files(temp) if run else {}
        db = 'brain/'+DB if run else DB
        states[db]=(temp/db).read_bytes()
        files.update({'state/'+n:data for n,data in states.items()})
        files['snapshot.json']=ar.encode(dict(format=FORMAT,lang=lang,info=info,
             hashes={n:ar.sha(data) for n,data in files.items()}))
        require(sum(map(len,files.values()))<=8*LIMIT,'Project too large')
        ar.stopped(home)
        stream=io.BytesIO()
        with zipfile.ZipFile(stream,'w',zipfile.ZIP_DEFLATED,compresslevel=5) as z:
            for n,data in sorted(files.items()):
                z.writestr(n,data)
        payload=stream.getvalue() if plain else vault.seal(stream.getvalue(),secret)
        digest=commit(output,payload,home)
        return dict(info,sha256=digest,open='index.html' if plain else 'restore',
                    encrypted=not plain,private=True)


def checked_bytes(source,digest):
    require(re.fullmatch('[a-fA-F0-9]{64}',digest) and source.is_file() and not source.is_symlink(),
            'Original archive and SHA-256 required')
    ar.stopped(source)
    with source.open('rb') as stream:
        require(0 < os.fstat(stream.fileno()).st_size <= vault.MAX_FILE, 'Archive size')
        data=stream.read(os.fstat(stream.fileno()).st_size+1)
    require(len(data)<=vault.MAX_FILE and sha256(data).hexdigest()==digest.lower(),'Archive digest differs')
    return data


def unpack(data, folder):
    with io.BytesIO(data) as stream:
        with zipfile.ZipFile(stream) as z:
            names=z.namelist()
            require(len(set(names))==len(names)<=530 and sum(x.file_size for x in z.infolist())<=8*LIMIT,
                    'Invalid archive')
            require(z.getinfo('snapshot.json').file_size<=128000,'Index size')
            meta=ar.load(z.read('snapshot.json'))
            require(meta['format']==FORMAT and meta['lang'] in LANG and
                    set(meta['hashes'])==set(names)-{'snapshot.json'},'Incomplete snapshot')
            views={'index.html','audit.json','verify.html','wiki-en.html','wiki-it.html','wiki-ru.html'}
            require(views<=set(names),'Missing reader or audit')
            for n,h in meta['hashes'].items():
                with z.open(n) as member:
                    require(hash_file(member)==h,'Member digest differs')
                if n in views or n=='TimeLayer.zip':
                    continue
                require(n.startswith('state/'),'Unknown entry')
                k=n[6:]
                require(k in (DB,'brain/'+DB) or RUN_FILE.fullmatch(k),'Unexpected state entry')
                dest=folder/k
                dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                with z.open(n) as member, dest.open('xb') as target:
                    shutil.copyfileobj(member,target)
                    target.flush()
                    os.fsync(target.fileno())
            return meta, meta['hashes']['audit.json']

def examine(source, destination, digest, verify, *, protect_to=None):
    source=source.expanduser().absolute()
    suffix=source.suffix.lower()
    require(suffix in ('.zip','.tlbrain'), 'Unknown snapshot format')
    if protect_to is not None:
        require(suffix=='.zip' and destination is None and not verify, 'Choose a legacy ZIP')
        protect_to=output_path(protect_to,False)
    data=checked_bytes(source,digest)
    if suffix=='.tlbrain':
        data=vault.unseal(data,vault.prompt(False))
    elif not data.startswith(b'PK\x03\x04'):
        raise vault.VaultError('Invalid legacy snapshot.')
    dest=destination.expanduser().absolute() if destination else None
    if dest:
        require(dest.resolve()==dest and not os.path.lexists(dest) and dest.parent.is_dir(),
                'Restore only to a new local directory')
        ar.stopped(dest)
    with tempfile.TemporaryDirectory(dir=dest.parent if dest else None) as base:
        folder=Path(base).resolve()/'state'
        folder.mkdir(mode=0o700)
        meta,audit_hash=unpack(data,folder)
        info,rows,notes,audit,package=inspect(folder,verify)
        require(ar.sha(audit)==audit_hash and matches_saved_info(meta['info'],info,rows,folder,package),
                'Audit does not match the saved state')
        require(meta['hashes'].get('TimeLayer.zip')==(ar.sha(package) if package else None),
                'Unexpected run receipt')
        ar.stopped(source)
        if protect_to is not None:
            payload=vault.seal(data,vault.prompt(True))
            new_digest=commit(protect_to,payload,source)
            return dict(info,sha256=new_digest,encrypted=True,original_unencrypted=True,private=True)
        if dest:
            # Build the reader from this trusted install, never run archive HTML.
            reader=folder/'reader'
            reader.mkdir(mode=0o700)
            run = ar.Run(folder) if kind(folder) else None
            for lang in LANG:
                rendered=wiki(rows,notes,dict(info,signatures_checked=False),lang,run)
                (reader/('wiki-'+lang+'.html')).write_bytes(rendered)
                if lang==meta['lang']:
                    (reader/'index.html').write_bytes(rendered)
            (reader/'audit.json').write_bytes(audit)
            (reader/'verify.html').write_bytes((HERE/'portable-viewer.html').read_bytes())
            if run:
                run.publish()
            else:
                brain.publish(Journal(folder/DB),folder,meta['lang'])
            ar.stopped(dest)
            require(not os.path.lexists(dest),'Destination exists')
            folder.rename(dest)
        return dict(info,restored=bool(dest),sha256=digest.lower())

def main():
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    sub=parser.add_subparsers(dest='operation',required=True)
    save_cmd=sub.add_parser('save',help='Save one complete home. Includes private text, notes and revisions.')
    save_cmd.add_argument('home',type=Path)
    save_cmd.add_argument('zip',type=Path)
    save_cmd.add_argument('--lang',choices=LANG,default='en')
    save_cmd.add_argument('--agent',help='Require every event to belong to this agent. All project pages are included.')
    save_cmd.add_argument('--plain',action='store_true',help='Explicitly write an unencrypted .zip with all private data')
    protect=sub.add_parser('protect',help='Encrypt an existing complete Second Brain ZIP. The original remains unencrypted.')
    protect.add_argument('zip',type=Path)
    protect.add_argument('output',type=Path)
    protect.add_argument('--sha256',required=True)
    for action in ('restore','verify'):
        cmd=sub.add_parser(action,help='Restore to a new folder' if action=='restore' else 'Check all receipts with the independently installed offline verifier')
        cmd.add_argument('zip',type=Path)
        if action=='restore':
            cmd.add_argument('destination',type=Path)
        cmd.add_argument('--sha256',required=True,help='Original digest printed on save, kept separately')
    args=parser.parse_args()
    try:
        if args.operation=='save':
            info=save(args.home,args.zip,args.lang,args.agent,plain=args.plain)
        elif args.operation=='protect':
            info=examine(args.zip,None,args.sha256,False,protect_to=args.output)
        else:
            info=examine(args.zip,getattr(args,'destination',None),args.sha256,args.operation=='verify')
        print(json.dumps(info,sort_keys=True))
        if args.operation=='verify' and (not info['signatures_checked'] or info['events']!=info['covered']):
            return 3
        return 0
    except vault.VaultError as error:
        print(str(error),file=sys.stderr)
        return 2
    except Exception as error:
        print('Portable operation stopped. Check the original home, agent, destination, archive digest and verifier. '
              'No receipt was requested. ('+type(error).__name__+')',file=sys.stderr)
        return 2

if __name__=='__main__':
    os.umask(0o077)
    raise SystemExit(main())
