"""Portable receipt progress and export guidance using the offline restart fixture."""
import json
import unittest
import zipfile

import agent_run as ar
import portable
import test_restart


class Progress(unittest.TestCase):
    def setUp(self):
        self.fixture = test_restart.Restart()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.home = self.fixture.home
        self.root = self.fixture.root

    def refuse(self):
        dest = self.root/'not-ready.zip'
        with self.assertRaises(ValueError) as caught:
            self.fixture.cmd('export', str(dest))
        self.assertFalse(dest.exists())
        self.assertIn('status --report', str(caught.exception)[:96])
        return str(caught.exception)

    def transfer(self, expected, lang='en'):
        case = self.fixture
        before = list(case.calls)
        report = case.report()
        archive, dest = self.root/'copy.zip', self.root/'restored'
        saved = portable.save(self.home, archive, lang, plain=True)
        restored = portable.examine(archive, dest, saved['sha256'], False)
        with zipfile.ZipFile(archive) as z:
            meta = json.loads(z.read('snapshot.json'))
            self.assertEqual(meta['format'], 'timelayer.portable/1')
            self.assertEqual(z.read('index.html'), (dest/'reader/index.html').read_bytes())
            for code in ('en','it','ru'):
                reader = 'wiki-'+code+'.html'
                self.assertEqual(z.read(reader), (dest/'reader'/reader).read_bytes())
        for info in (report, saved, meta['info'], restored, ar.Run(dest).status(report=True)):
            self.assertEqual(tuple(info[k] for k in ('pending','without_reservation','lookup_only','export_ready')), expected)
        self.assertFalse(saved['signatures_checked'])
        self.assertFalse(restored['signatures_checked'])
        self.assertEqual(case.calls, before)
        return dest/'reader'

    def test_first_step_before_any_request(self):
        f = self.fixture
        f.start('steps')
        f.rec('first')
        message = self.refuse()
        self.assertIn('1/2', message)
        self.assertNotIn('repair-local', message)
        reader = self.transfer((1,1,0,False))
        for lang,due,lookup,no in [('en','Unconfirmed receipts','unknown outcome','No'),
                                  ('it','Ricevute non confermate','esito incerto','No'),
                                  ('ru','Неподтверждённые квитанции','неизвестным исходом','Нет')]:
            page = (reader/('wiki-'+lang+'.html')).read_text()
            for word in (due+' · 1',lookup+' · 0',' · '+no+'<br>'):
                self.assertIn(word,page)
        self.assertFalse(f.calls)

    def test_closed_run_before_any_request(self):
        f = self.fixture
        f.start()
        f.rec('first')
        f.rec('last')
        message = self.refuse()
        self.assertIn('2/2',message)
        self.assertNotIn('repair-local',message)
        self.transfer((1,1,0,False),'it')
        self.assertFalse(f.calls)

    def test_open_run_does_not_need_a_receipt_yet(self):
        f = self.fixture
        f.start()
        self.assertIn('0/2',self.refuse())
        f.rec('first')
        for lang,word in [('en','Finish'),('it','Completa'),('ru','завершите')]:
            f.cmd('--lang',lang,'wiki')
            text = self.refuse()
            self.assertIn(word,text)
            self.assertNotIn('repair-local',text)
        self.transfer((0,0,0,False),'ru')
        self.assertFalse(f.calls)

    def test_unknown_run_outcome_is_not_a_new_request(self):
        f = self.fixture
        f.start()
        f.rec('first')
        f.rec('last')
        f.drop = True
        with self.assertRaises(TimeoutError):
            f.cmd('sync','--issue','free')
        self.assertIn('sync',self.refuse())
        self.transfer((1,0,1,False))
        self.assertEqual(len(f.calls),1)

    def test_ready_run_keeps_one_receipt_for_two_events(self):
        f = self.fixture
        f.start()
        f.rec('first')
        f.rec('last')
        f.cmd('sync','--issue','free')
        reader = self.transfer((0,0,0,True))
        self.assertIn(' · Yes<br>',(reader/'index.html').read_text())
        self.assertEqual(f.report()['verified'],1)
        self.assertNotIn('requests',f.cmd('export',str(self.root/'ok.zip')))

    def test_missing_local_zip_is_not_a_pending_network_request(self):
        f = self.fixture
        f.start('steps')
        f.rec('first')
        f.cmd('sync','--issue','free')
        (self.home/'1.zip').unlink()
        self.assertIn('repair-local',self.refuse())
        self.transfer((1,0,0,False))
        self.assertFalse((self.home/'1.zip').exists())

    def test_manual_review_takes_priority_over_local_repair(self):
        f = self.fixture
        f.start('steps',n=1)
        f.rec('last')
        f.drop = True
        with self.assertRaises(TimeoutError):
            f.cmd('sync','--issue','free')
        (self.home/'manifest.json').unlink()
        (self.home/'1.intent').unlink()
        self.assertEqual(f.report()['repair_local'],['manifest'])
        self.assertEqual(f.report()['manual_review'],1)
        self.assertNotIn('repair-local',self.refuse())
        self.assertEqual(len(f.calls),1)

    def test_start_keeps_existing_path(self):
        f = self.fixture
        f.start()
        original=(self.home/'plan.json').read_bytes()
        for lang in ('en','it','ru'):
            with self.assertRaisesRegex(ValueError,'status --report'):
                ar.Run.create(self.home,'again','run',2,'free',lang=lang)
            self.assertEqual((self.home/'plan.json').read_bytes(),original)

    def test_legacy_reader_recomputes_local_counts(self):
        f = self.fixture
        f.start('steps')
        f.rec('first')
        info, rows, _, _, package = portable.inspect(self.home)
        old = {k:v for k,v in info.items() if k not in ('without_reservation','lookup_only','export_ready')}
        old['pending'] = 0
        self.assertTrue(portable.matches_saved_info(old,info,rows,self.home,package))
        self.assertFalse(portable.matches_saved_info(dict(old,pending=1),info,rows,self.home,package))
        self.assertFalse(portable.matches_saved_info(dict(info,pending=0),info,rows,self.home,package))
        self.assertFalse(portable.matches_saved_info(dict(old,events=2),info,rows,self.home,package))


if __name__ == '__main__':
    unittest.main()
