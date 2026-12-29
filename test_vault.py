"""Offline R17.5 acceptance tests. Run with python3 -IB -m unittest discover."""
import hashlib
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from app import vault, pages
from app.journal import Journal
import portable


class EncryptedSnapshot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root/'shop'
        self.home.mkdir(mode=0o700)
        self.journal = Journal(self.home/'knowledge.sqlite3')
        self.event = dict(id='one',agent='Register',action='Check count',outcome='done',detail='Private stock')
        self.journal.record(self.event)
        pages.save_page(self.journal,'Inventory','An internal note')
        self.secret = secrets.token_urlsafe(36).encode()
        self.file = self.root/'private.tlbrain'
        self.target = self.root/'reopened'
        request = patch.object(portable.proof,'_exchange',side_effect=AssertionError('unexpected transport'))
        self.calls = request.start()
        self.addCleanup(request.stop)

    def tearDown(self):
        self.calls.assert_not_called()

    def save(self):
        with patch.object(vault,'prompt',return_value=self.secret):
            result = portable.save(self.home,self.file,'en')
        self.assertTrue(result['encrypted'])
        self.assertEqual(hashlib.sha256(self.file.read_bytes()).hexdigest(),result['sha256'])
        return result['sha256']

    def test_round_trip(self):
        h = self.save()
        with patch.object(vault,'prompt',return_value=self.secret):
            result = portable.examine(self.file,self.target,h,False)
        self.assertTrue(result['restored'])
        self.assertEqual(Journal(self.target/'knowledge.sqlite3').rows(),self.journal.rows())
        self.assertIn(b'An internal note',(self.target/'reader/index.html').read_bytes())
        self.assertEqual((self.target/'reader/verify.html').read_bytes(),
                         (portable.HERE/'portable-viewer.html').read_bytes())
        self.assertEqual(result['receipts'],0)

    def test_wrong_phrase_publishes_nothing(self):
        h = self.save()
        with patch.object(vault,'prompt',return_value=secrets.token_urlsafe(35).encode()):
            with self.assertRaises(vault.VaultError):
                portable.examine(self.file,self.target,h,False)
        self.assertFalse(self.target.exists())

    def test_private_export_requires_explicit_plain(self):
        plain = self.root/'copy.zip'
        with self.assertRaises(vault.VaultError):
            portable.save(self.home,plain,'en')
        self.assertFalse(plain.exists())
        with self.assertRaises(vault.VaultError):
            portable.save(self.home,self.file,'en',plain=True)
        self.assertFalse(self.file.exists())

    def test_transfer_old_snapshot(self):
        old = self.root/'previous.zip'
        info = portable.save(self.home,old,'it',plain=True)
        with patch.object(vault,'prompt',return_value=self.secret):
            result = portable.examine(old,None,info['sha256'],False,protect_to=self.file)
        self.assertEqual(info['sha256'],hashlib.sha256(old.read_bytes()).hexdigest())
        self.assertEqual(old.read_bytes(),vault.unseal(self.file.read_bytes(),self.secret))
        self.assertNotEqual(info['sha256'],result['sha256'])

    def test_user_cancel(self):
        with patch.object(vault,'prompt',side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                portable.save(self.home,self.file,'ru')
        self.assertFalse(self.file.exists())

    def test_immutable_output(self):
        h = self.save()
        with self.assertRaises(ValueError):
            portable.save(self.home,self.file,'en')
        self.assertEqual(hashlib.sha256(self.file.read_bytes()).hexdigest(),h)

    def test_no_implicit_downgrade(self):
        with patch.object(vault,'_provider',side_effect=vault.VaultError('Unsupported')):
            with self.assertRaises(vault.VaultError):
                portable.save(self.home,self.file,'en')
        self.assertEqual(list(self.root.iterdir()),[self.home])

    def test_stopped(self):
        (self.home/'STOP').touch()
        with self.assertRaises(ValueError):
            self.save()
        self.assertFalse(self.file.exists())
