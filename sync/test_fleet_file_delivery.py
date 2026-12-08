import hashlib
import pathlib
import tempfile
import unittest
from unittest.mock import patch
import fleet_file_delivery as f


class FleetDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.home=pathlib.Path(self.temp.name).resolve(); (self.home/'Desktop').mkdir()
        self.addCleanup(patch.stopall)
        patch.object(f,'ROOT',self.home/'registry').start();patch.object(f,'HOME',self.home).start()
        self.name='orbitapp-windows-1.3.1-x64.msi';self.file=self.home/self.name;self.file.write_bytes(b'fixture-msi')
        self.digest=hashlib.sha256(self.file.read_bytes()).hexdigest()
        self.job={'id':'fl_test_abcdef','release':self.name,'target':'studio','folder':'desktop'}
        f.register_release(self.file,self.digest)

    def test_direct_uses_no_vps_and_is_idempotent(self):
        with patch('stage_android_release.stage') as vps:
            r=f.run_job(self.job,None);self.assertTrue(r['ok']);self.assertEqual(r['route'],'same-host')
            self.assertEqual((self.home/'Desktop'/self.name).read_bytes(),self.file.read_bytes())
            self.assertTrue(f.run_job(self.job,None)['ok']);vps.assert_not_called()
        self.assertEqual(len(list((self.home/'Desktop').iterdir())),1)

    def test_different_existing_file_never_overwritten(self):
        existing=self.home/'Desktop'/self.name;existing.write_bytes(b'prior file')
        r=f.run_job(self.job,None);self.assertTrue(r['ok']);self.assertEqual(existing.read_bytes(),b'prior file')
        self.assertIn(self.digest[:8],r['name']);self.assertEqual((existing.parent/r['name']).read_bytes(),self.file.read_bytes())

    def test_browser_fallback_requires_explicit_target(self):
        with patch('stage_android_release.stage') as vps:
            r=f.run_job({**self.job,'target':'browser'},None);self.assertTrue(r['ok']);self.assertEqual(r['route'],'vps')
            vps.assert_called_once_with(self.file,self.digest,download_name=self.name,quiet=True)

    def test_reference_fallback_uses_opaque_cache_name(self):
        with patch('stage_android_release.stage') as vps:
            r=f.run_job({**self.job,'release':'','path':'/fixture/approved.pdf','target':'browser'},lambda p,tmp:(self.file,'approved.pdf','studio'))
            self.assertTrue(r['ok']);vps.assert_called_once_with(self.file,self.digest,download_name='artifact-fl_test_abcdef.bin',quiet=True)

    def test_changed_release_and_production_target_rejected(self):
        self.file.write_bytes(b'changed');self.assertFalse(f.run_job(self.job,None)['ok'])
        with self.assertRaises(ValueError):f.run_job({**self.job,'target':'macmini'},None)
        with self.assertRaises(ValueError):f.register_release(self.file,f.sha(self.file))

if __name__=='__main__':unittest.main()
