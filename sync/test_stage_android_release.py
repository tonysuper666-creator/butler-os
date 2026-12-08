import contextlib
import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import stage_android_release as stage


class ReleaseStageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.path = self.root / "official-android15-abcdef12" / "orbitapp-android-1.5.0-10500.apk"
        self.path.parent.mkdir()
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("AndroidManifest.xml", b"fixture")
            z.writestr("classes.dex", b"fixture")
            z.writestr("lib/arm64-v8a/libcore.so", b"fixture")

    def test_validates_only_named_official_apk(self):
        p, digest = stage.validate_apk(str(self.path), self.root)
        self.assertEqual(p, self.path)
        self.assertEqual(digest, hashlib.sha256(p.read_bytes()).hexdigest())
        wrong = self.root / "orbitapp-android-1.5.0-10500.apk"
        wrong.write_bytes(p.read_bytes())
        with self.assertRaises(ValueError):
            stage.validate_apk(str(wrong), self.root)
        alias = p.with_name("orbitapp-android-1.5.1-10501.apk")
        alias.symlink_to(p)
        with self.assertRaises(ValueError):
            stage.validate_apk(str(alias), self.root)

    def test_no_link_until_service_verified(self):
        p, digest = stage.validate_apk(str(self.path), self.root)
        output = io.StringIO()
        with patch.object(stage, "remote_stage", return_value="NOT_VERIFIED"):
            with contextlib.redirect_stdout(output), self.assertRaises(RuntimeError):
                stage.stage(p, digest)
        self.assertEqual(output.getvalue(), "")
        with patch.object(stage, "remote_stage", return_value="VERIFIED"):
            with contextlib.redirect_stdout(output):
                stage.stage(p, digest)
        self.assertIn(stage.PUBLIC_BASE + p.name, output.getvalue())


if __name__ == "__main__":
    unittest.main()
