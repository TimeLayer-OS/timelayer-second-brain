"""Public offline checks. No transport, account or issuer required."""
import tempfile
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import zipfile
import portable
from app import proof,pages
from app.journal import Journal
import agent_run as ar

class Portable(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.home=self.root/'shop'
        self.home.mkdir(mode=0o700)
        self.book=Journal(self.home/'knowledge.sqlite3')
        self.file=self.root/'copy.zip'
        self.event=dict(id='one',agent='Register',action='Check count',outcome='done',detail='Count < 8')
        net=patch.object(proof,'_exchange',side_effect=AssertionError('unexpected network'))
        self.calls=net.start()
        self.addCleanup(net.stop)

    def test_move(self):
        self.book.record(self.event)
        note=pages.save_page(self.book,'Shop','First')
        pages.save_page(self.book,'Shop','Second',note['id'],1)
        (self.home/'unrelated.txt').write_text('not part of the journal')
        info=portable.save(self.home,self.file,'en','Register',plain=True)
        self.assertEqual(info['page_versions'],2)
        with zipfile.ZipFile(self.file) as z:
            self.assertNotIn('state/unrelated.txt',z.namelist())
            self.assertIn(b'Count &lt; 8',z.read('index.html'))
            for lang in ('en','it','ru'):
                self.assertIn(('lang="'+lang+'"').encode(),z.read('wiki-'+lang+'.html'))
        dest=self.root/'new'
        portable.examine(self.file,dest,info['sha256'],False)
        book=Journal(dest/'knowledge.sqlite3')
        self.assertEqual(book.rows(),self.book.rows())
        self.assertEqual(pages.history(book,note['id']),pages.history(self.book,note['id']))
        self.calls.assert_not_called()

    def test_no_overwrite(self):
        info=portable.save(self.home,self.file,'it',plain=True)
        with self.assertRaises(ValueError):portable.save(self.home,self.file,'en',plain=True)
        with self.assertRaises(ValueError):portable.examine(self.file,self.home,info['sha256'],False)
        with self.assertRaises(ValueError):portable.examine(self.file,self.root/'new','0'*64,False)
        self.assertFalse((self.root/'new').exists())

    def test_mixed_agent_guard(self):
        self.book.record(self.event)
        self.book.record(dict(self.event,id='two',agent='Stock'))
        with self.assertRaises(ValueError):portable.save(self.home,self.file,'en','Stock',plain=True)
        self.assertFalse(self.file.exists())

    def test_pending_preserved(self):
        self.book.record(self.event)
        with self.assertRaises(TimeoutError):
            self.book.sync('one',lambda *_: (_ for _ in ()).throw(TimeoutError()),proof.verifier)
        info=portable.save(self.home,self.file,'ru',plain=True)
        self.assertEqual(info['pending'],1)
        self.assertEqual(info['covered'],0)
        dest=self.root/'new'
        portable.examine(self.file,dest,info['sha256'],False)
        self.assertEqual(Journal(dest/'knowledge.sqlite3').get('one'),self.book.get('one'))
        self.calls.assert_not_called()

class AutoQuota(unittest.TestCase):
    def setUp(self):
        self.q=dict(enabled=True,eligible=True,day_remaining=1,month_remaining=100,paid_remaining=1,
                    server_time=123,next_free_at=123)
        for key in ('_key','_profile'):
            p=patch.object(proof,key,return_value='offline')
            p.start()
            self.addCleanup(p.stop)
    def check(self,**change):
        with patch.object(proof,'_exchange',return_value=(200,dict(self.q,**change))):
            proof.check_quota('free_then_paid')

    def test_policy_requires_choice(self):
        for mode,limit in [('steps',2),('run',1)]:
            self.assertEqual(ar.plan(mode,2,'free_then_paid')['maximum'],limit)
            with self.assertRaises(ValueError):ar.plan(mode,2,'auto')

    def test_rate_limit_and_exhaustion(self):
        self.check(paid_remaining=0)
        self.check(day_remaining=0,next_free_at=180)
        self.check(month_remaining=0)
        for values in [dict(next_free_at=124),dict(day_remaining=0,paid_remaining=0),dict(day_remaining=True),dict(eligible=False),dict(month_remaining=201),dict(enabled=False)]:
            with self.assertRaises(ValueError):self.check(**values)

    def test_one_request_even_when_busy(self):
        rid='00000000-0000-4000-8000-000000000001'
        with patch.object(proof,'_exchange',return_value=(429,None)) as call:
            self.assertEqual(proof.transport('issue',rid,'00'*32,quota_source='free_then_paid'),{'http':429})
            self.assertEqual(call.call_count,1)
            self.assertEqual(json.loads(call.call_args.args[1])['quota_source'],'free_then_paid')
