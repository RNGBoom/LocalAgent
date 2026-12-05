import json
import os
import tempfile
import unittest
from pathlib import Path
from agent_core import Registry, Reader, MAX_SCAN

class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = Path(self.tmp.name).resolve()
        self.a = self.p/'argus'; self.b = self.p/'diagnostics'; self.a.mkdir(); self.b.mkdir()
        (self.a/'readme.md').write_text('Argus only', encoding='utf-8')
        (self.b/'events.log').write_text('Shutdown\nWake\n', encoding='utf-16')
        (self.b/'token.txt').write_text('secret', encoding='utf-8')
        self.reg = Registry(self.p/'data')
        self.wa = self.reg.create('Argus', [str(self.a)], 'model')
        self.wb = self.reg.create('Diagnostics', [str(self.b)], 'model', 16384)
        self.r = Reader(self.wb); self.g = self.wb.grants[0].id
    def tearDown(self): self.tmp.cleanup()
    def test_isolation(self):
        self.assertEqual(self.r.list_files()['total_found'], 1)
        with self.assertRaises(PermissionError): self.r.read_lines(self.wa.grants[0].id,'readme.md')
        with self.assertRaises(PermissionError): self.r.read_lines(self.g,'../argus/readme.md')
    def test_utf16(self):
        self.assertEqual(self.r.read_lines(self.g,'events.log')['lines'][1]['text'],'Wake')
    def test_persistence(self):
        restored=Registry(self.p/'data'); self.assertEqual(restored.get(self.wb.id),self.wb)
        self.assertNotEqual(restored.data_path(self.wa.id),restored.data_path(self.wb.id))
    def test_chat_no_access(self):
        w=self.reg.create('Personal',[],'model',mode='chat')
        self.assertEqual(Reader(w).list_files()['total_found'],0)
        with self.assertRaises(PermissionError): Reader(w).read_lines(self.g,'events.log')
        with self.assertRaises(ValueError): self.reg.create('Bad',[str(self.b)],'model',mode='chat')
    def test_absolute_and_ads(self):
        for bad in (str(self.a/'readme.md'),'events.log:stream','CON.txt','..\\argus\\readme.md'):
            with self.assertRaises(PermissionError): self.r.read_lines(self.g,bad)
    def test_secret_name(self):
        with self.assertRaises(PermissionError): self.r.read_lines(self.g,'token.txt')
    def test_symlink(self):
        try:
            (self.b/'link.log').symlink_to(self.a/'readme.md')
        except OSError as error:
            if getattr(error, 'winerror', None) != 1314:
                raise
            self.skipTest('Windows symlink privilege unavailable')
        with self.assertRaises(PermissionError): self.r.read_lines(self.g,'link.log')
    def test_hardlink(self):
        os.link(self.a/'readme.md',self.b/'hard.log')
        with self.assertRaises(PermissionError): self.r.read_lines(self.g,'hard.log')
    def test_single_file(self):
        w=self.reg.create('Single',[str(self.b/'events.log')],'model'); r=Reader(w); g=w.grants[0].id
        self.assertEqual(r.list_files()['total_found'],1)
        with self.assertRaises(PermissionError): r.read_lines(g,'other.log')
    def test_bounded_text(self):
        (self.b/'big.log').write_text('abc\n'*100+('x'*MAX_SCAN),encoding='utf-8')
        res=self.r.read_lines(self.g,'big.log',1,10)
        self.assertEqual(len(res['lines']),10); self.assertTrue(res['scan_truncated']); self.assertEqual(res['next_line'],11)
    def test_redact(self):
        (self.b/'notes.log').write_text('password=abc\nnormal line',encoding='utf-8')
        self.assertNotIn('abc',json.dumps(self.r.read_lines(self.g,'notes.log')))

if __name__=='__main__': unittest.main()
