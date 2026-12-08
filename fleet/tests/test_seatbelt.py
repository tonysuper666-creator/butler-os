#!/usr/bin/env python3
"""Unit & live macOS kernel tests for fleet/seatbelt.py (zero-image agent sandbox)."""
from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

FLEET_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(FLEET_DIR) not in sys.path:
    sys.path.insert(0, str(FLEET_DIR))

import seatbelt  # noqa: E402


class SeatbeltSandboxTest(unittest.TestCase):
    def test_profile_and_bwrap_compilation(self):
        with tempfile.TemporaryDirectory() as fake_home, tempfile.TemporaryDirectory() as wt:
            ssh = pathlib.Path(fake_home) / ".ssh"
            ssh.mkdir()
            secret_file = pathlib.Path(fake_home) / ".netrc"
            secret_file.write_text("machine example.com", encoding="utf-8")

            prof = seatbelt.build_seatbelt_profile(wt, home=fake_home, allow_network=False)
            self.assertIn("(version 1)", prof)
            self.assertIn("(deny network-outbound (remote ip))", prof)
            self.assertIn(".ssh", prof)

            argv = seatbelt.build_bwrap_argv(["pytest", "-q"], wt, home=fake_home, allow_network=False)
            self.assertIn("--unshare-net", argv)
            self.assertIn("--tmpfs", argv)
            self.assertEqual(argv[-2:], ["pytest", "-q"])

    def test_live_macos_kernel_confinement_and_secret_blackout(self):
        if not seatbelt.can_use_seatbelt():
            self.skipTest("macOS /usr/bin/sandbox-exec not available in this environment")

        with tempfile.TemporaryDirectory() as fake_home, tempfile.TemporaryDirectory() as wt:
            home_p = pathlib.Path(fake_home)
            wt_p = pathlib.Path(wt)
            ssh_dir = home_p / ".ssh"
            ssh_dir.mkdir()
            key_file = ssh_dir / "id_ed25519"
            key_file.write_text("PRIVATE_KEY_PAYLOAD", encoding="utf-8")
            butler_cfg = home_p / ".config" / "butler"
            butler_cfg.mkdir(parents=True)
            tok_file = butler_cfg / "ingest-secret"
            tok_file.write_text("INGEST_SECRET", encoding="utf-8")

            inside = wt_p / "allowed.txt"
            outside = home_p / "forbidden_write.txt"

            # 1. Writing inside authorized worktree succeeds
            r1 = seatbelt.run_sandboxed(
                ["/usr/bin/python3", "-c", f"open({str(inside)!r}, 'w').write('ok')"],
                wt_p,
                home=home_p,
            )
            self.assertEqual(r1.returncode, 0, r1.stderr)
            self.assertEqual(inside.read_text(encoding="utf-8"), "ok")

            # 2. Writing outside worktree in $HOME is kernel-blocked
            r2 = seatbelt.run_sandboxed(
                ["/usr/bin/python3", "-c", f"open({str(outside)!r}, 'w').write('escape')"],
                wt_p,
                home=home_p,
            )
            self.assertNotEqual(r2.returncode, 0)
            self.assertFalse(outside.exists())

            # 3. Reading ~/.ssh or ~/.config/butler secrets is kernel-blocked even if inside worktree
            for protected in (key_file, tok_file):
                r3 = seatbelt.run_sandboxed(
                    ["/usr/bin/python3", "-c", f"open({str(protected)!r}).read()"],
                    wt_p,
                    home=home_p,
                )
                self.assertNotEqual(r3.returncode, 0, f"expected EPERM reading {protected}")

            # 4. allow_network=False blocks IP socket creation/connect
            net_probe = (
                "import socket; s = socket.socket(socket.AF_INET, socket.SOCK_STREAM); "
                "s.settimeout(0.5); s.connect(('1.1.1.1', 80))"
            )
            r4 = seatbelt.run_sandboxed(
                ["/usr/bin/python3", "-c", net_probe],
                wt_p,
                home=home_p,
                allow_network=False,
            )
            self.assertNotEqual(r4.returncode, 0)


if __name__ == "__main__":
    unittest.main()
