"""Opt-in run receipts for TimeLayer Second Brain. The host owns the actions."""
import argparse, contextlib, hashlib, io, json, os, re, sys, tempfile, uuid, zipfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import second_brain as brain
from app import pages, proof
from app.journal import Journal
MAX=32*1024*1024
OUTCOMES=('done','cancelled','failed','unknown')
def need(ok,msg):
    if not ok: raise ValueError(msg)
def sha(b):return hashlib.sha256(b).hexdigest()
def encode(x):return json.dumps(x,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(',',':')).encode()
def unique(pairs):
    out={}
    for k,v in pairs:
        need(k not in out,'duplicate JSON field');out[k]=v
    return out
def load(raw):
    obj=json.loads(raw.decode('utf-8'),object_pairs_hook=unique)
    encode(obj)
    return obj
def read(p):
    brain.private_file(p);return p.read_bytes()
def store(p,b,replace=False):
    brain.private_file(p)
    if p.exists() and not replace:
        need(read(p)==b,'different immutable bytes');return
    with tempfile.NamedTemporaryFile(dir=p.parent,delete=False) as t:
        t.write(b);t.flush();os.fsync(t.fileno())
    try:
        if replace:os.replace(t.name,p)
        else:os.link(t.name,p)
    finally:Path(t.name).unlink(missing_ok=True)
    if os.name=='posix':
        fd=os.open(p.parent,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)
def ident(s):return isinstance(s,str) and re.fullmatch('[a-zA-Z0-9._-]{1,96}',s)
def plan(mode,count,quota,requires=False):
    need(mode in ('run','steps') and type(count) is int and 1<=count<=256,'invalid plan')
    need(quota in ('free','paid','free_then_paid') and type(requires) is bool,'choose quota')
    need(not requires or mode=='steps','this workflow requires step receipts')
    return dict(mode=mode,quota=quota,events=count,maximum=count if mode=='steps' else 1,requires=requires)
def validate(m):
    need(set(m)==set('format mode run_id project count outcome complete events'.split()),'manifest fields')
    need(m['format']=='timelayer.run/1' and m['mode'] in ('run','steps'),'format')
    need(str(uuid.UUID(m['run_id'],version=4))==m['run_id'] and re.fullmatch('[A-Za-z0-9._-]{1,64}',m['project']),'run identity')
    need(type(m['complete']) is bool and m['outcome'] in OUTCOMES and (m['complete'] or m['outcome']=='unknown'),'outcome')
    need(type(m['events']) is list and type(m['count']) is int and 1<=m['count']==len(m['events'])<=256,'count')
    seen=set();calls=set();opened=set()
    for i,e in enumerate(m['events'],1):
        need(set(e)==set('seq id type call_id sha256'.split()) and type(e['seq']) is int and e['seq']==i,'event order')
        t=e['type'];c=e['call_id']
        need(ident(e['id']) and e['id'] not in seen and re.fullmatch('[a-z][a-z0-9_-]{0,31}',t) and re.fullmatch('[a-f0-9]{64}',e['sha256']),'event')
        seen.add(e['id'])
        if t=='call':
            need(ident(c) and c not in calls,'call');calls.add(c);opened.add(c)
        elif t=='response' or t=='error' and c is not None:
            need(c in opened,'unmatched response');opened.remove(c)
        else:need(c is None,'unexpected call_id')
    need(not opened or not m['complete'],'unresolved calls')
def detail(row):return load(row['event']['detail'].encode())
def manifest(cfg,rows):
    last=detail(rows[-1]);need(last['final'],'run not closed')
    m=dict(format='timelayer.run/1',mode=cfg['mode'],run_id=cfg['run_id'],project=cfg['project'],
           count=len(rows),outcome=rows[-1]['event']['outcome'],complete=last['complete'],events=[])
    for i,row in enumerate(rows,1):
        d=detail(row)
        need(all(d[k]==cfg[k] for k in ('mode','project','run_id')) and d['seq']==i and d['final']==(i==len(rows)),'mixed run')
        m['events'].append(dict(seq=i,id=row['event']['id'],type=d['type'],call_id=d['call_id'],sha256=row['action_hex']))
    validate(m);return m
def stopped(root):
    for d in (root,root.parent,root/'brain',Path(__file__).resolve().parent):
        need(not os.path.lexists(d/'STOP'),'STOP')

def receipt_state(row, reserved, present):
    """Classify a receipt slot after the caller has checked its local evidence."""
    if present:return 'verified'
    if reserved:
        return 'repair_local' if row and row['status']=='verified' else 'lookup_only'
    if row and row['status']!='local':return 'manual_review'
    return 'without_reservation'

def receipt_progress(states, closed, installed):
    # One entry per required receipt, not per event or attempted request.
    verified=states.count('verified')
    return dict(pending=len(states)-verified, lookup_only=states.count('lookup_only'),
                without_reservation=states.count('without_reservation'),
                export_ready=bool(closed and installed and verified and verified==len(states)))

def export_hint(status, lang):
    def tr(en,it,ru):
        return {'en':en,'it':it,'ru':ru}[lang]
    if status['manual_review']:
        hint=tr('Review the original request manually.','Controlla manualmente la richiesta originale.',
                'Сверьте исходный запрос вручную.')
    elif status['repair_local']:
        hint=tr('Restore the missing local files with repair-local.',
                'Ripristina i file locali mancanti con repair-local.',
                'Восстановите недостающие файлы командой repair-local.')
    elif status['lookup_only']:
        hint=tr('Check the existing request with sync, without --issue.',
                'Controlla la richiesta esistente con sync senza --issue.',
                'Проверьте прежний запрос через sync без --issue.')
    elif status['without_reservation']:
        hint=(tr('Obtain the first receipt before continuing.',
                 'Ottieni la prima ricevuta prima di continuare.',
                 'Сначала получите первую квитанцию.') if not status['verified'] else
              tr('Obtain the missing receipt before continuing.',
                 'Ottieni la ricevuta mancante prima di continuare.',
                 'Сначала получите недостающую квитанцию.'))
    else:
        hint=tr('Finish recording the run first.', 'Completa prima la registrazione delle attività.',
                'Сначала завершите запись поручения.')
    events=tr('Events','Eventi','События')
    return f"{events} {status['events']}/{status['planned']}. {hint} status --report"

class Run:
    def __init__(self,home):
        self.home=Path(home).absolute()
        self.cfg=load(read(self.home/'plan.json'))
        self.guard()
        pref=self.home/'wiki.lang'
        self.lang=read(pref).decode('ascii') if os.path.lexists(pref) else 'ru'
        need(self.lang in ('ru','en','it'),'wiki language')
        self.j=Journal(brain.project_path(self.home/'brain',False))
        self.rows()
    @classmethod
    def create(cls,home,project,mode,count,quota,requires=False,lang=None):
        need(lang in (None,'ru','en','it'),'wiki language')
        home=Path(home).absolute()
        stopped(home)
        cfg=plan(mode,count,quota,requires)
        need(re.fullmatch('[A-Za-z0-9._-]{1,64}',project) and home.resolve()==home,'project or directory')
        cfg.update(project=project,run_id=str(uuid.uuid4()),manifest_request=str(uuid.uuid4()))
        try:
            home.mkdir(mode=0o700,parents=True,exist_ok=False)
        except FileExistsError:
            raise ValueError({
                'en':'Path already exists. Choose a new path or check the existing run with status --report.',
                'it':'Percorso già esistente. Scegli un nuovo percorso o usa status --report.',
                'ru':'Путь уже существует. Выберите новый путь или проверьте журнал через status --report.'
            }[lang or 'ru']) from None
        Journal(brain.project_path(home/'brain',True))
        if lang:store(home/'wiki.lang',lang.encode('ascii'))
        store(home/'plan.json',encode(cfg))
        return cls(home)
    def guard(self):
        stopped(self.home)
        need(self.home.resolve()==self.home and read(self.home/'plan.json')==encode(self.cfg),'changed plan')
        c=self.cfg
        need(type(c['maximum']) is int and plan(c['mode'],c['events'],c['quota'],c['requires'])['maximum']==c['maximum'],'plan')
    def rows(self):
        self.guard();rows=self.j.rows()
        for i,row in enumerate(rows,1):
            d=detail(row)
            need(type(d['seq']) is int and type(d['final']) is bool and type(d['complete']) is bool,'event types')
            need(d['complete'] or (d['final'] and row['event']['outcome']=='unknown'),'incomplete event')
            need(all(d[k]==self.cfg[k] for k in ('run_id','mode','project')) and d['seq']==i and (not d['final'] or i==len(rows)),'history')
        need(len(rows)<=self.cfg['events'],'event budget')
        if rows:
            final=detail(rows[-1])['final']
            need(len(rows)<self.cfg['events'] or final,'missing final')
            if final:
                need(len(rows)==self.cfg['events'] or rows[-1]['event']['outcome']!='done','planned events missing')
                manifest(self.cfg,rows)
        if os.path.lexists(self.home/'manifest.json'):
            need(read(self.home/'manifest.json')==encode(manifest(self.cfg,rows)),'manifest changed')
        return rows
    def record(self,id,type,action,data,outcome='done',final=False,complete=True,call_id=None,agent='TL-Agent'):
        rows=self.rows();seq=len(rows)+1;c=self.cfg
        need(not rows or not detail(rows[-1])['final'],'closed run')
        need(not rows or c['mode']=='run' or rows[-1]['status']=='verified','previous receipt pending')
        need(seq<=c['events'] and (seq<c['events'] or final),'budget or missing final')
        need(isinstance(final,bool) and isinstance(complete,bool) and isinstance(data,dict) and outcome in OUTCOMES,'event')
        need(complete or final and outcome=='unknown','mark incomplete as unknown')
        need(not any(r['event']['id']==id for r in rows),'event already registered')
        if final and complete and seq<c['events'] and outcome=='done':
            raise ValueError('planned events missing, mark incomplete')
        d=dict(run_id=c['run_id'],mode=c['mode'],project=c['project'],seq=seq,type=type,call_id=call_id,
               complete=complete,final=final,data=data)
        e=dict(id=id,agent=agent,action=action,outcome=outcome,detail=encode(d).decode())
        # Check call correlations before committing the row, including a non-terminal prefix.
        marker=dict(d,final=True,complete=complete if final else False)
        temp=dict(e,detail=encode(marker).decode(),outcome=outcome if final else 'unknown')
        manifest(c,rows+[dict(event=temp,action_hex='0'*64)])
        self.guard();row=self.j.record(e)
        if final:store(self.home/'manifest.json',encode(manifest(c,self.rows())))
        self.publish()
        return row
    def publish(self):
        self.guard();brain.publish(self.j,self.home/'brain',self.lang,page_view=self.summary_view)
    def intents(self, *, rows=None):
        if rows is None:rows=self.rows()
        if self.cfg['mode']=='steps':
            return [(str(i),r['request_id'],r['record'].encode(),r) for i,r in enumerate(rows,1)]
        if not rows or not detail(rows[-1])['final']:return []
        raw=encode(manifest(self.cfg,rows))

        return [('run',self.cfg['manifest_request'],raw,None)]
    def sync(self,transport=None):
        return self._sync(transport,issue=self.cfg['quota'])
    def _sync(self,transport,*,issue):
        self.guard()
        before=self.status(report=True)
        need(not before['manual_review'],'reservation missing, review original request')
        allow_issue=issue==self.cfg['quota']
        defer_from=None
        if before['without_reservation']:
            need(allow_issue or (issue is None and before['lookup_only']),
                 'choose the agreed --issue balance explicitly')
            if not allow_issue:
                # A lookup is safe only for a contiguous reserved prefix.
                tail=before['requests'][-before['without_reservation']:]
                need(all(req['state']=='without_reservation' for req in tail),
                     'reservation gap, review original requests')
                defer_from=tail[0]['key']
        if before['repair_local']:self.repair_local()
        for key,rid,raw,row in self.intents():
            self.guard()
            digest=sha(raw);src=self.cfg['quota']
            state=self.home/(key+'.intent');zipfile_=self.home/(key+'.zip')
            # A restored steps journal can have local events after a lost reply.
            if key==defer_from:break
            reserved=state.exists()
            need(reserved or allow_issue,'intent lost, manual reconciliation needed')
            intent=dict(request_id=rid,action_hex=digest,quota=src)
            if zipfile_.exists():
                need(read(state)==encode(intent),'identity')
                blob=read(zipfile_); proof.verify_zip(blob,digest)
                if row:need(row['proof']==blob,'stored proof mismatch')
                continue
            if row and row['status']=='verified':
                need(read(state)==encode(intent),'binding')
                proof.verify_zip(row['proof'],digest);store(zipfile_,row['proof']);continue
            def send(method,request,subject):
                self.guard()
                need(request==rid and subject==digest,'identity')
                if state.exists():
                    need(read(state)==encode(intent),'changed intent')
                    if method=='issue':method='get'
                else:
                    need(allow_issue and not reserved and method=='issue','intent lost, manual reconciliation needed')
                    store(state,encode(intent))
                self.guard()
                result=(transport or proof.transport)(method,rid,digest,quota_source=src if method=='issue' else None)
                if result.get('status')=='unknown' and method=='get':
                    need(result.get('request_id',rid)==rid and result.get('action_hex',digest)==digest,'mismatched lookup')
                else:
                    need(result.get('request_id')==rid and result.get('action_hex')==digest,'unconfirmed, use sync')
                return result
            print(f'TimeLayer {key}: '+('lookup only' if reserved else f'1 {src} receipt'),file=sys.stderr,flush=True)
            if not transport:
                proof.preflight()
                if not reserved:proof.check_quota(src)
            if row:
                try:blob=self.j.sync(row['event']['id'],send,proof.verifier)['proof']
                finally:self.publish()
            else:
                mode='get' if state.exists() else 'issue'
                response=send(mode,rid,digest)
                if mode=='get' and response.get('status')=='unknown':response=send('reconcile',rid,digest)
                blob=proof.verifier(response,digest)
            self.guard()
            need(read(state)==encode(intent),'changed intent')
            store(zipfile_,blob)
        status=self.status()
        if status['closed'] and status['verified'] and not status['pending']:self.summary()
        return status
    def _summary_text(self,raw,verified,intents,lang):
        # The stored summary stays byte-for-byte compatible with existing journals.
        m=load(raw)
        def tr(ru,en,it):return {'ru':ru,'en':en,'it':it}[lang]
        mode=tr('За весь запуск','Whole task','Intero incarico') if m['mode']=='run' else tr('По шагам','Per step','Per passaggio')
        title='TLNET01 · '+mode+' · '+m['run_id']
        text=tr('Проект ','Project ','Progetto ')+m['project']+tr(' · событий ',' · events ',' · eventi ')+str(m['count'])+tr(' · квитанций ',' · receipts ',' · ricevute ')+str(verified)
        text+='\n'+tr('Исход по журналу ','Recorded outcome ','Esito registrato ')+m['outcome']
        if not m['complete']:text+=tr(' · Запись неполная',' · Incomplete record',' · Registrazione incompleta')
        if m['mode']=='run':
            text+='\n'+tr('Сеть подтвердила перечень событий. Отдельных сетевых квитанций у шагов нет.',
                          'The network confirmed the event list. Individual steps have no separate network receipts.',
                          'La rete ha confermato l’elenco degli eventi. I singoli passaggi non hanno ricevute di rete separate.')
        text+='\n'+tr('Отпечаток перечня ','Manifest fingerprint ','Impronta del manifesto ')+sha(raw)+'\n'
        for key,rid,body,row in intents:text+='\n'+key+' · '+rid+' · '+sha(body)
        return title,text
    def summary_view(self,pages_in,rows):
        # Only project an exact machine-created summary for this run. No edits to user pages.
        if self.lang=='ru' or not rows or not detail(rows[-1])['final']:return pages_in
        raw=encode(manifest(self.cfg,rows))
        intents=self.intents(rows=rows)
        expected=self._summary_text(raw,len(intents),intents,'ru')
        title,body=self._summary_text(raw,len(intents),intents,self.lang)
        return [dict(page,title=title,body=body) if (page['title'],page['body'])==expected else page for page in pages_in]
    def summary(self):
        # Keep unsigned intermediate journal rows local. The verified manifest is a separate fact.
        status=self.status()
        need(status['closed'] and status['verified'] and not status['pending'],'unconfirmed run')
        raw=read(self.home/'manifest.json')
        title,text=self._summary_text(raw,status['verified'],self.intents(),'ru')
        found=[p for p in self.j._store.state()['pages'] if p['title']==title]
        need(len(found)<=1 and (not found or found[0]['body']==text),'summary changed')
        if not found:pages.save_page(self.j,title,text,None,None)
        self.publish()
    def status(self, *, report=False):
        rows=self.rows()
        intents=self.intents(rows=rows)
        closed=bool(rows and detail(rows[-1])['final'])
        installed=os.path.lexists(self.home/'manifest.json')
        fixes=['manifest'] if closed and not installed else []
        states=[]
        requests=[]
        for key,uid,raw,row in intents:
            self.guard()
            path=self.home/(key+'.zip')
            intent=self.home/(key+'.intent')
            exists=os.path.lexists(intent)
            digest=sha(raw)
            if exists:
                need(read(intent)==encode(dict(request_id=uid,action_hex=digest,quota=self.cfg['quota'])),'intent')
            present=os.path.lexists(path)
            if present:
                need(exists,'missing receipt binding')
                blob=read(path)
                if row:need(row['status']=='verified' and row['proof']==blob,'stored proof mismatch')
                proof.verify_zip(blob,digest)
            state=receipt_state(row,exists,present)
            states.append(state)
            if state=='repair_local':fixes.append(key)
            if report:
                # The account identifies a receipt by this pair, not by run_id.
                # A local reservation alone does not establish server acceptance.
                need(isinstance(uid,str) and str(uuid.UUID(uid,version=4))==uid,'request identity')
                requests.append(dict(key=key,request_id=uid,action_hex=digest,state=state))
        self.guard()
        need(rows==self.rows() and installed==os.path.lexists(self.home/'manifest.json'),'journal changed')
        progress=receipt_progress(states,closed,installed)
        result=dict(mode=self.cfg['mode'],run_id=self.cfg['run_id'],events=len(rows),
                    verified=states.count('verified'),pending=progress['pending'],closed=closed)
        if report:
            result.update(requests=requests,planned=self.cfg['events'],manifest_present=installed,repair_local=fixes,
                          manual_review=states.count('manual_review'),
                          outcome=rows[-1]['event']['outcome'] if closed else None,
                          complete=detail(rows[-1])['complete'] if closed else None,
                          external_execution_confirmed=False,**progress)
        return result

    def repair_local(self):
        before=self.status(report=True)
        need(not before['manual_review'],'missing reservation, review original request')
        rows=self.rows()
        pending=[]
        if 'manifest' in before['repair_local']:
            pending.append((self.home/'manifest.json',encode(manifest(self.cfg,rows))))
        for key,uid,raw,row in self.intents(rows=rows):
            if key not in before['repair_local']:continue
            self.guard()
            need(row and row['status']=='verified','missing verified step')
            digest=sha(raw)
            need(read(self.home/(key+'.intent'))==encode(dict(request_id=uid,action_hex=digest,quota=self.cfg['quota'])),'intent')
            proof.verify_zip(row['proof'],digest)
            pending.append((self.home/(key+'.zip'),row['proof']))
        for path,body in pending:
            self.guard()
            need(rows==self.rows(),'history changed')
            store(path,body)
        result=self.status(report=True)
        if result['export_ready']:self.summary()
        else:self.publish()
        return result

    def export(self,output,include=None):
        report=self.status(report=True)
        if not report['export_ready']:
            raise ValueError(export_hint(report,self.lang))
        status={k:report[k] for k in ('mode','run_id','events','verified','pending','closed')}
        need(os.path.lexists(self.home/'manifest.json'),'manifest changed')
        need(status['closed'] and not status['pending'] and status['verified'],'unconfirmed')
        m=read(self.home/'manifest.json')
        rows=self.rows()
        need(include is None or self.cfg['mode']=='run' and set(include)<=set(range(1,len(rows)+1)),'selection')
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,'w',zipfile.ZIP_STORED) as z:
            def add(name,b):z.writestr(zipfile.ZipInfo(name),b)
            add('manifest.json',m)
            if self.cfg['mode']=='run':add('receipt.zip',read(self.home/'run.zip'))
            for i,r in enumerate(rows,1):
                if include is None or i in include:add('records/%04d.json'%i,r['record'].encode())
                if self.cfg['mode']=='steps':add('receipts/%04d.zip'%i,read(self.home/(str(i)+'.zip')))
        need(len(buf.getvalue())<=MAX,'package too large')
        target=Path(output).absolute()
        need(target.suffix.lower()=='.zip' and not target.is_relative_to(self.home),'export ZIP outside the private journal')
        store(target,buf.getvalue())
        return dict(status,archive_sha256=sha(buf.getvalue()))

def command():
    p=argparse.ArgumentParser(description='TimeLayer · One run, one separate Second Brain journal')
    p.add_argument('--home',type=Path)
    p.add_argument('--lang',choices=['ru','en','it'],help='Wiki language for start or wiki. Saved for this journal. Default for new journals: ru.')
    sub=p.add_subparsers(dest='command',required=True)
    for name in ['plan','start']:
        a=sub.add_parser(name);a.add_argument('--mode',choices=['steps','run'],required=True)
        a.add_argument('--count',type=int,required=True);a.add_argument('--quota',choices=['free','paid','free_then_paid'],help='free_then_paid spends existing paid receipts only after confirmed Free exhaustion. No purchases.',required=True)
        a.add_argument('--requires-step-receipt',action='store_true')
        if name=='start':a.add_argument('--project',required=True)
    sub.add_parser('record',help='Read a single local event from stdin. No network request.')
    sub.add_parser('status').add_argument('--report',action='store_true',help='Show receipt request IDs, SHA-256 digests and local recovery states without requesting a receipt.')
    sub.add_parser('repair-local',help='Restore a missing final manifest or a verified step ZIP from the original journal. No issuance.')
    a=sub.add_parser('sync',help='Only recover a submitted operation unless --issue is supplied.')
    a.add_argument('--issue',choices=['free','paid','free_then_paid'],help='free_then_paid spends existing paid receipts only after confirmed Free exhaustion. No purchases.')
    a=sub.add_parser('export')
    a.add_argument('file',type=Path);a.add_argument('--include',type=int,nargs='*')
    sub.add_parser('wiki',help='Rebuild the local wiki in the chosen language. No receipt request.')
    args=p.parse_args()
    need(args.lang is None or args.command in ('start','wiki'),'use --lang before start or wiki')
    if args.command=='plan':return plan(args.mode,args.count,args.quota,args.requires_step_receipt)
    need(args.home is not None,'--home is required')
    if args.command=='start':
        return Run.create(args.home,args.project,args.mode,args.count,args.quota,args.requires_step_receipt,lang=args.lang).cfg
    home=args.home.absolute()
    need(home.resolve()==home and home.is_dir(),'existing run directory required')
    stopped(home)
    brain.private_file(home/'.wiki.lock')
    with brain.wiki_lock(home):
        r=Run(home)
        if args.command=='wiki':
            if args.lang and args.lang!=r.lang:
                r.guard()
                store(home/'wiki.lang',args.lang.encode('ascii'),replace=True)
                r.lang=args.lang
            r.publish()
            return dict(lang=r.lang,wiki='brain/wiki.html',events=len(r.rows()))
        if args.command=='status':return r.status(report=args.report)
        if args.command=='repair-local':return r.repair_local()
        if args.command=='sync':
            return r._sync(None,issue=args.issue)
        if args.command=='export':
            return r.export(args.file,args.include)
        if args.command=='record':
            raw=sys.stdin.buffer.read(65537)
            need(len(raw)<=65536,'oversized input')
            r.record(**load(raw))
        return r.status()
if __name__=='__main__':
    os.umask(0o077)
    try: print(encode(command()).decode())
    except Exception as exc:
        print('STOP:',type(exc).__name__,str(exc)[:96] if type(exc)==ValueError else '',file=sys.stderr)
        sys.exit(2)
