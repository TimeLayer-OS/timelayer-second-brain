"""CLI, Second Brain and local recovery. Deterministic transport double, no network or signatures."""
import unittest,os,sys,contextlib,io,tempfile,json,zipfile
from pathlib import Path
from unittest.mock import patch
import agent_run as a
class Restart(unittest.TestCase):
 def setUp(self):
  temp=tempfile.TemporaryDirectory(dir=Path(__file__).parent); self.addCleanup(temp.cleanup)
  self.root=Path(temp.name).resolve();self.home=self.root/'session'
  self.calls=[];self.saved={};self.drop=False;self.unknown=False
  def ask(mode,uid,digest,quota_source=None):
   self.calls.append((mode,uid,digest,quota_source))
   if mode=='issue':
    self.assertNotIn(uid,self.saved)
    self.saved[uid]=dict(request_id=uid,action_hex=digest,status='confirmed',http=200,format='TLNET01',pair_verified=True,cert_hex='aa',bundle_hex='bb',pq_hex='cc')
    if self.drop:self.drop=False;raise TimeoutError()
   if mode=='get' and self.unknown:return dict(status='unknown')
   return self.saved[uid]
  def check(blob,digest):
   with zipfile.ZipFile(io.BytesIO(blob)) as z:
    self.assertEqual(z.read('expected.bin').hex(),digest)
    self.assertEqual(z.read('response.txt'),b'NOTARIZED_PQ PASS cert_hex=aa bundle_hex=bb pq_hex=cc\n')
  for name,fn in [('preflight',lambda:None),('transport',ask),('verify_zip',check),('check_quota',lambda source:None)]:
   stub=patch.object(a.proof,name,fn);stub.start();self.addCleanup(stub.stop)
 def cmd(self,*args,raw=b''):
  with patch.object(sys,'argv',['agent_run.py','--home',str(self.home),*args]),patch.object(sys,'stdin',io.TextIOWrapper(io.BytesIO(raw))),contextlib.redirect_stderr(io.StringIO()):
   return a.command()
 def start(self,mode='run',quota='free',n=2):
  self.cmd('start','--project','restart','--mode',mode,'--count',str(n),'--quota',quota)
 def rec(self,name):
  self.cmd('record',raw=(Path(__file__).parent/'events'/(name+'.json')).read_bytes())
 def report(self):return self.cmd('status','--report')
 def summary_roundtrip(self,mode):
  self.start(mode)
  self.rec('first')
  if mode=='steps':self.cmd('sync','--issue','free')
  self.rec('last')
  self.cmd('sync','--issue','free')
  initial=self.report()
  self.assertTrue(initial['export_ready'])
  r=a.Run(self.home)
  pages=r.j._store.state()['pages']
  actual=next(p for p in pages if p['title'].startswith('TLNET01 · '))
  self.assertTrue(actual['body'].startswith('Проект restart'))
  kept=list(self.calls)
  for lang,title,body in [('it','Intero incarico' if mode=='run' else 'Per passaggio','Impronta del manifesto'),('en','Whole task' if mode=='run' else 'Per step','Manifest fingerprint'),('ru','За весь запуск' if mode=='run' else 'По шагам','Отпечаток перечня')]:
   self.cmd('--lang',lang,'wiki')
   text=(self.home/'brain/wiki.html').read_text()
   self.assertIn('TLNET01 · '+title,text)
   self.assertIn(body,text)
   if lang!='ru':self.assertNotIn('Проект restart',text)
   for req in initial['requests']:
    self.assertIn(req['request_id'],text)
    self.assertIn(req['action_hex'],text)
   self.assertEqual(self.report(),initial)
   self.assertEqual(a.Run(self.home).j._store.state()['pages'],pages)
   other=dict(actual,body='User note')
   self.assertEqual(a.Run(self.home).summary_view([other],r.rows()),[other])
  self.cmd('sync')
  self.assertEqual(self.calls,kept)
  self.assertEqual(r.j._store.state()['pages'],pages)
 def test_steps_summary_view(self):self.summary_roundtrip('steps')
 def test_task_summary_view(self):self.summary_roundtrip('run')
 def test_open_then_closed_report(self):
  self.start()
  self.rec('first')
  self.assertEqual(self.report()['requests'],[])
  self.rec('last')
  plan=json.loads((self.home/'plan.json').read_bytes())
  request=dict(key='run',request_id=plan['manifest_request'],
               action_hex=a.sha((self.home/'manifest.json').read_bytes()),state='without_reservation')
  self.assertNotEqual(request['request_id'],plan['run_id'])
  self.assertEqual(self.report()['requests'],[request])
  self.assertNotIn('requests',self.cmd('status'))
  self.assertFalse((self.home/'run.intent').exists())
  self.assertFalse(self.calls)
 def test_step_report_before_issue(self):
  self.start('steps')
  self.rec('first')
  row,=a.Run(self.home).rows()
  self.assertEqual(self.report()['requests'],[dict(key='1',request_id=row['request_id'],
                   action_hex=a.sha(row['record'].encode()),state='without_reservation')])
  self.assertFalse((self.home/'1.intent').exists())
  self.assertFalse(self.calls)
 def cycle(self,mode,quota):
  self.start(mode,quota)
  self.rec('first')
  if mode=='steps':self.cmd('sync','--issue',quota)
  self.rec('last');self.drop=True;self.unknown=True
  with self.assertRaises(TimeoutError):self.cmd('sync','--issue',quota)
  old=len(self.calls)
  self.assertEqual(self.report()['lookup_only'],1)
  requests=[dict(key=str(i) if mode=='steps' else 'run',request_id=uid,action_hex=digest,
                 state='verified' if i<old else 'lookup_only')
            for i,(_,uid,digest,_) in enumerate(self.calls,1)]
  self.assertEqual(self.report()['requests'],requests)
  self.assertFalse(self.cmd('repair-local')['export_ready'])
  self.assertEqual(len(self.calls),old)
  self.cmd('sync')
  self.cmd('sync','--issue',quota)
  self.assertEqual([x[0] for x in self.calls],['issue']*(2 if mode=='steps' else 1)+['get','reconcile'])
  self.assertEqual(len({x[1:3] for x in self.calls[-3:]}),1)
  self.assertEqual([x[3] for x in self.calls[-3:]],[quota,None,None])
  self.assertTrue(self.report()['export_ready'])
  self.assertFalse(self.report()['external_execution_confirmed'])
  requests[-1]['state']='verified'
  self.assertEqual(self.report()['requests'],requests)
  self.assertNotIn('requests',self.cmd('status'))
  saved=self.cmd('export',str(self.root/'first.zip'))
  journal=a.Run(self.home).j
  self.assertEqual(len(journal.rows()),2)
  pages=journal._store.state()['pages']
  self.assertEqual(sum(p['title'].startswith('TLNET01') for p in pages),1)
  self.assertIn(self.report()['run_id'],(self.home/'brain/wiki.html').read_text())
  (self.home/'manifest.json').unlink()
  if mode=='steps':(self.home/'2.zip').unlink()
  r=self.report()
  self.assertFalse((self.home/'manifest.json').exists())
  self.assertFalse(r['export_ready'])
  self.assertEqual(r['repair_local'],['manifest','2'] if mode=='steps' else ['manifest'])
  expected=requests[:]
  if mode=='steps':expected[-1]=dict(requests[-1],state='repair_local')
  self.assertEqual(r['requests'],expected)
  self.assertTrue(self.cmd('repair-local')['export_ready'])
  self.assertEqual(self.report()['requests'],requests)
  self.cmd('repair-local')
  self.assertEqual(self.cmd('export',str(self.root/'second.zip')),saved)
  self.assertEqual(journal._store.state()['pages'],pages)
  self.assertEqual(len(self.calls),old+2)
 def test_steps_free(self):self.cycle('steps','free')
 def test_steps_paid(self):self.cycle('steps','paid')
 def test_run_free(self):self.cycle('run','free')
 def test_run_paid(self):self.cycle('run','paid')
 def test_refuse_new(self):
  self.start();self.rec('first');self.rec('last')
  for flags in [(),('--issue','paid')]:
   with self.assertRaises(ValueError):self.cmd('sync',*flags)
  self.assertFalse(self.calls)
 def test_unconfirmed(self):
  self.start('steps');self.rec('first');self.drop=True
  with self.assertRaises(TimeoutError):self.cmd('sync','--issue','free')
  (self.home/'1.intent').unlink()
  self.assertEqual(self.report()['manual_review'],1)
  self.assertEqual(self.report()['requests'],[dict(key='1',request_id=self.calls[0][1],
                   action_hex=self.calls[0][2],state='manual_review')])
  for args in [('repair-local',),('sync','--issue','free'),('sync',)]:
   with self.assertRaises(ValueError):self.cmd(*args)
  self.assertEqual(len(self.calls),1)
 def test_stop(self):
  self.start();self.rec('first');self.rec('last')
  (self.home/'manifest.json').unlink();(self.home/'STOP').touch()
  for args in [('repair-local',),('status','--report'),('sync','--issue','free')]:
   with self.assertRaisesRegex(ValueError,'STOP'):self.cmd(*args)
  self.assertFalse(self.calls);self.assertFalse((self.home/'manifest.json').exists())
 def test_altered_manifest(self):
  self.start();self.rec('first');self.rec('last')
  (self.home/'manifest.json').write_bytes(b'changed')
  with self.assertRaises(ValueError):self.cmd('repair-local')
  self.assertFalse(self.calls)
 def test_early_outcome(self):
  self.start(n=5)
  self.cmd('record',raw=a.encode(dict(id='cancelled',type='check',action='Check',data={},outcome='cancelled',final=True)))
  self.assertEqual(self.report()['outcome'],'cancelled')
  self.assertFalse(self.report()['export_ready'])
  self.assertEqual(self.report()['without_reservation'],1)
if __name__=='__main__':unittest.main()

