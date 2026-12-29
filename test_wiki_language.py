"""Language belongs to the local view, not to the receipt or the signed plan."""
import unittest,sys,tempfile,io,json
from unittest.mock import patch
from pathlib import Path
import agent_run as a
class WikiView(unittest.TestCase):
 def setUp(self):
  tmp=tempfile.TemporaryDirectory(dir=Path(__file__).parent); self.addCleanup(tmp.cleanup)
  self.home=Path(tmp.name).resolve()/'run'
  self.page=self.home/'brain/wiki.html'
  net=patch.object(a.proof,'_exchange',side_effect=AssertionError('unexpected network'))
  net.start();self.addCleanup(net.stop)
 def call(self,*args,body=None):
  raw=(Path(__file__).parent/'events'/body).read_bytes() if body else b''
  with patch.object(sys,'argv',['agent_run.py','--home',str(self.home),*args]),patch.object(sys,'stdin',io.TextIOWrapper(io.BytesIO(raw))):
   return a.command()
 def start(self,*opt):
  self.call(*opt,'start','--project','demo','--count','2','--mode','run','--quota','free')
 def test_it_reopen_switch_without_changing_proof(self):
  self.start('--lang','it')
  self.call('record',body='first.json')
  self.assertIn('<html lang="it">',self.page.read_text())
  self.call('record',body='last.json')
  self.assertIn('<html lang="it">',self.page.read_text())
  saved=[(self.home/x).read_bytes() for x in ('plan.json','manifest.json')]
  before=self.call('status','--report')
  for language in ('en','it','ru'):
   self.assertEqual(self.call('--lang',language,'wiki')['events'],2)
   self.assertIn('<html lang="'+language+'">',self.page.read_text())
   self.assertEqual(self.call('status','--report'),before)
   self.assertEqual(saved,[(self.home/x).read_bytes() for x in ('plan.json','manifest.json')])
 def test_existing_journal_default_and_refresh(self):
  self.start()
  self.assertFalse((self.home/'wiki.lang').exists())
  self.call('record',body='first.json')
  self.assertIn('<html lang="ru">',self.page.read_text())
  self.call('--lang','it','wiki')
  self.page.unlink()
  self.call('record',body='last.json')
  self.assertIn('<html lang="it">',self.page.read_text())
  self.assertEqual(self.call('wiki')['events'],2)
 def test_stop_before_local_update(self):
  self.start('--lang','en')
  (self.home/'STOP').touch()
  with self.assertRaises((ValueError,RuntimeError)):self.call('--lang','it','wiki')
  self.assertEqual((self.home/'wiki.lang').read_text(),'en')
  self.assertFalse(self.page.exists())
