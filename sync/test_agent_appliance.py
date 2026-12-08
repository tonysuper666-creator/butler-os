#!/usr/bin/env python3
from __future__ import annotations
"""Unit tests for `sync/agent_appliance.py` lossless TOML patching & safe zombie reaper."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_appliance as aa  # noqa: E402


WINBOX_SAMPLE = (
    'model = "gpt-6.2-sol"\r\n'
    'model_reasoning_effort = "xhigh"\r\n'
    'service_tier = "priority"\r\n'
    '\r\n\r\n'
    'notify = [ "C:\\\\Program Files\\\\WindowsApps\\\\OpenAI.Codex\\\\codex-computer-use.exe", "turn-ended" ]\r\n'
    '\r\n'
    '[marketplaces.openai-bundled]\r\n'
    'source_type = "local"\r\n'
    "source = '\\\\?\\C:\\Users\\DEVUSER\\.codex\\.tmp\\bundled-marketplaces\\openai-bundled'\r\n"
    '\r\n'
    '[plugins."browser@openai-bundled"]\r\n'
    'enabled = true\r\n'
    '\r\n'
    "[projects.'c:\\users\\devuser\\desktop']\r\n"
    'trust_level = "trusted"\r\n'
    '\r\n'
    '[windows]\r\n'
    'sandbox = "elevated"\r\n'
)

OLDMBP_SAMPLE = (
    'notify = ["/Users/dev_host/.codex/SkyComputerUseClient", "turn-ended"]\n'
    'model = "gpt-6.2-astra"\n'
    'model_reasoning_effort = "high"\n'
    '# 2026-11-01 节能编排：上下文到 96k 就压缩\n'
    'model_auto_compact_token_limit = 96000\n'
    'service_tier = "default"\n'
    'approval_policy = "never"\n'
    'sandbox_mode = "danger-full-access"\n'
    '\n'
    '[desktop]\n'
    'enabled-reasoning-efforts = ["low", "medium", "high", "xhigh", "ultra", "max"]\n'
    '\n'
    '[mcp_servers.node_repl]\n'
    'args = []\n'
    'command = "/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node_repl"\n'
)


class TestAgentAppliance(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows PowerShell recovery harness")
    def test_windows_recovery_scenarios(self) -> None:
        harness = Path(__file__).with_name("test_winbox_recovery.ps1")
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(harness)],
            env=dict(os.environ, COMPUTERNAME="example-org"),
            capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))

    @unittest.skipUnless(os.name == "nt", "native Windows CLI")
    def test_native_reap_propagates_failure_without_fleet_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(aa, "LOCK_FILE", Path(tmp) / "lock"), \
                mock.patch.object(aa, "reap_all_orphans", side_effect=AssertionError("fleet dispatch")), \
                mock.patch.object(aa, "_reap_winbox", return_value={"ok": False}), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(aa.main(["--reap"]), 1)
            self.assertEqual(json.loads(output.getvalue())["reap"], {"winbox": {"ok": False}})

    @unittest.skipUnless(os.name == "nt", "Windows byte-range locking")
    def test_native_lock_prevents_second_reaper(self) -> None:
        import msvcrt

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(aa, "LOCK_FILE", Path(tmp) / "lock"), \
                mock.patch.object(aa, "_reap_winbox", side_effect=AssertionError("lock ignored")), \
                aa.LOCK_FILE.open("a+b") as owner, contextlib.redirect_stdout(io.StringIO()) as output:
            msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK, 1)
            self.assertEqual(aa.main(["--reap"]), 0)
            self.assertIn("skipped", json.loads(output.getvalue()))

    def test_native_verify_reports_unreachable_upstream_as_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(aa, "_probe_winbox", return_value={}), \
                mock.patch.object(aa, "_verify_codex_configs", return_value=(True, {})), \
                mock.patch.object(aa, "run_local", return_value=(1, "", "offline")):
            report_path = Path(tmp) / "winbox.json"
            report = aa.verify_winbox(report_path)
            self.assertEqual(report, json.loads(report_path.read_text(encoding="utf-8")))
            self.assertEqual(report["scope"], "winbox")
            self.assertFalse(report["checks"]["mirror_matches_upstream"])
            self.assertFalse(report["overall_pass"])

    def test_winbox_patch_preserves_tables_and_crlf_and_is_idempotent(self) -> None:
        _, orig_tables = aa._split_toml_root_and_tables(WINBOX_SAMPLE)
        patched, changes = aa.patch_codex_config_toml(
            WINBOX_SAMPLE,
            downgrade_xhigh=True,
            downgrade_priority_tier=True,
        )
        self.assertIn("model_reasoning_effort: xhigh -> high", changes)
        self.assertIn("service_tier: priority -> default", changes)
        _, new_tables = aa._split_toml_root_and_tables(patched)
        self.assertEqual(orig_tables, new_tables)

        vals = aa.parse_codex_root_values(patched)
        self.assertEqual(vals["model"], "gpt-6.2-sol")
        self.assertEqual(vals["model_reasoning_effort"], "high")
        self.assertEqual(vals["service_tier"], "default")
        self.assertEqual(vals["model_auto_compact_token_limit"], 200000)
        self.assertIn("shared-chats/DIGEST.md", vals["compact_prompt"])

        # Strict idempotency
        patched2, changes2 = aa.patch_codex_config_toml(
            patched,
            downgrade_xhigh=True,
            downgrade_priority_tier=True,
        )
        self.assertEqual(changes2, [])
        self.assertEqual(patched2, patched)

    def test_oldmbp_upgrades_96k_to_200k_without_touching_desktop_xhigh_list(self) -> None:
        _, orig_tables = aa._split_toml_root_and_tables(OLDMBP_SAMPLE)
        patched, changes = aa.patch_codex_config_toml(OLDMBP_SAMPLE, downgrade_xhigh=True)
        self.assertTrue(any("96000 -> 200000" in c for c in changes))
        _, new_tables = aa._split_toml_root_and_tables(patched)
        self.assertEqual(orig_tables, new_tables)
        self.assertIn('"xhigh"', new_tables)  # [desktop] enabled-reasoning-efforts untouched!

        patched2, changes2 = aa.patch_codex_config_toml(patched, downgrade_xhigh=True)
        self.assertEqual(changes2, [])
        self.assertEqual(patched2, patched)

    def test_empty_team_config_bootstraps_required_defaults(self) -> None:
        patched, changes = aa.patch_codex_config_toml(
            "",
            ensure_defaults={
                "model_reasoning_effort": '"high"',
                "approval_policy": '"never"',
                "sandbox_mode": '"danger-full-access"',
            },
        )
        self.assertTrue(len(changes) >= 5)
        vals = aa.parse_codex_root_values(patched)
        self.assertEqual(vals["model_reasoning_effort"], "high")
        self.assertEqual(vals["approval_policy"], "never")
        self.assertEqual(vals["sandbox_mode"], "danger-full-access")
        self.assertEqual(vals["model_auto_compact_token_limit"], 200000)

    def test_reaper_safety_guards(self) -> None:
        proc_table = {
            1: {"pid": 1, "ppid": 0, "age_sec": 999999, "args": "/sbin/launchd"},
            100: {"pid": 100, "ppid": 1, "age_sec": 50000, "args": "/Users/dev_host/.local/bin/butler-headless-keepawake"},
            200: {"pid": 200, "ppid": 1, "age_sec": 50000, "args": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"},
            300: {"pid": 300, "ppid": 1, "age_sec": 50000, "args": "C:\\Program Files\\TradingView\\TradingView.exe --headless"},
            400: {"pid": 400, "ppid": 1, "age_sec": 12000, "args": "/Applications/Multica.app/multica daemon start"},
            401: {"pid": 401, "ppid": 400, "age_sec": 7200, "args": "/Users/team/.local/bin/claude -p task"},
            402: {"pid": 402, "ppid": 401, "age_sec": 7200, "args": "chromium --headless --user-data-dir=/tmp/agent-browser-1"},
            500: {"pid": 500, "ppid": 1, "age_sec": 1200, "args": "/opt/homebrew/bin/agent-browser daemon"},
            600: {"pid": 600, "ppid": 1, "age_sec": 7200, "args": "/opt/homebrew/bin/agent-browser daemon --session stale"},
            601: {"pid": 601, "ppid": 1, "age_sec": 7200, "args": "/Users/studio/.cache/ms-playwright/chromium/chrome --headless=new"},
        }
        # Never touch keepawake, desktop Chrome, TradingView, active session child, or <60m daemon
        self.assertFalse(aa.is_orphan_headless_browser_candidate(100, proc_table)[0])
        self.assertFalse(aa.is_orphan_headless_browser_candidate(200, proc_table)[0])
        self.assertFalse(aa.is_orphan_headless_browser_candidate(300, proc_table)[0])
        self.assertFalse(aa.is_orphan_headless_browser_candidate(402, proc_table)[0])
        self.assertFalse(aa.is_orphan_headless_browser_candidate(500, proc_table)[0])
        # Only reap >60m truly orphaned headless automation browsers
        self.assertTrue(aa.is_orphan_headless_browser_candidate(600, proc_table)[0])
        self.assertTrue(aa.is_orphan_headless_browser_candidate(601, proc_table)[0])

    def _make_devicectl_device(
        self,
        *,
        reality: str = "physical",
        product_type: str = "iPhone19,4",
        name: str = "Zheng.L的iPhone",
        transport_type: str = "wired",
        tunnel_state: str = "connected",
        conn_state: str = "connected",
        pairing_state: str = "paired",
    ) -> dict:
        cp = {
            "pairingState": pairing_state,
            "transportType": transport_type,
        }
        if tunnel_state:
            cp["tunnelState"] = tunnel_state
        p_conn = {
            "pairingState": pairing_state,
            "transportType": transport_type,
        }
        if conn_state:
            p_conn["state"] = conn_state
        return {
            "connectionProperties": cp,
            "deviceProperties": {"name": name},
            "hardwareProperties": {
                "productType": product_type,
                "reality": reality,
            },
            "properties": {
                "connection": p_conn,
                "hardware": {
                    "productType": product_type,
                    "reality": reality,
                },
                "state": {"name": name},
            },
        }

    def test_duo_physical_requires_connected_and_wired_or_tunnel(self) -> None:
        wired_ok = {
            "result": {
                "devices": [
                    self._make_devicectl_device(
                        transport_type="wired",
                        tunnel_state="connected",
                        conn_state="connected",
                    )
                ]
            }
        }
        ok, detail = aa.evaluate_duo_physical(wired_ok)
        self.assertTrue(ok)
        self.assertIn("physical connected", detail)

        # Newer properties.connection.state == "connected" with wired transport also passes
        wired_no_tunnel_field = {
            "result": {
                "devices": [
                    self._make_devicectl_device(
                        transport_type="wired",
                        tunnel_state="",
                        conn_state="connected",
                    )
                ]
            }
        }
        ok2, _ = aa.evaluate_duo_physical(wired_no_tunnel_field)
        self.assertTrue(ok2)

        # USB transport with connected state also passes
        usb_ok = {
            "result": {
                "devices": [
                    self._make_devicectl_device(
                        transport_type="usb",
                        tunnel_state="",
                        conn_state="connected",
                    )
                ]
            }
        }
        ok3, _ = aa.evaluate_duo_physical(usb_ok)
        self.assertTrue(ok3)

        # Tunnel connected without explicit transportType (and not localNetwork) also passes
        tunnel_ok = {
            "result": {
                "devices": [
                    self._make_devicectl_device(
                        transport_type="",
                        tunnel_state="connected",
                        conn_state="connected",
                    )
                ]
            }
        }
        ok4, _ = aa.evaluate_duo_physical(tunnel_ok)
        self.assertTrue(ok4)

    def test_duo_physical_rejects_localnetwork_disconnected_and_simulated(self) -> None:
        # Real OldMBP sample: localNetwork + disconnected
        local_net_disconnected = {
            "result": {
                "devices": [
                    self._make_devicectl_device(
                        transport_type="localNetwork",
                        tunnel_state="disconnected",
                        conn_state="disconnected",
                    )
                ]
            }
        }
        ok, detail = aa.evaluate_duo_physical(local_net_disconnected)
        self.assertFalse(ok)
        self.assertIn("RED:", detail)
        self.assertIn("localNetwork", detail)
        self.assertIn("disconnected", detail)

        # localNetwork must still fail even if state/tunnelState says connected
        local_net_connected = {
            "result": {
                "devices": [
                    self._make_devicectl_device(
                        transport_type="localNetwork",
                        tunnel_state="connected",
                        conn_state="connected",
                    )
                ]
            }
        }
        ok_ln, detail_ln = aa.evaluate_duo_physical(local_net_connected)
        self.assertFalse(ok_ln)
        self.assertIn("localNetwork", detail_ln)

        # wired but disconnected must fail with reason
        wired_disconnected = {
            "result": {
                "devices": [
                    self._make_devicectl_device(
                        transport_type="wired",
                        tunnel_state="disconnected",
                        conn_state="disconnected",
                    )
                ]
            }
        }
        ok_wd, detail_wd = aa.evaluate_duo_physical(wired_disconnected)
        self.assertFalse(ok_wd)
        self.assertIn("disconnected", detail_wd)

        # Transitional structured states (e.g. tunnelState=connecting) must fail closed
        wired_connecting = {
            "result": {
                "devices": [
                    self._make_devicectl_device(
                        transport_type="wired",
                        tunnel_state="connecting",
                        conn_state="connected",
                    )
                ]
            }
        }
        ok_wc, detail_wc = aa.evaluate_duo_physical(wired_connecting)
        self.assertFalse(ok_wc)
        self.assertIn("RED:", detail_wc)
        self.assertIn("connecting", detail_wc)

        # simulated iPhone Duo must never satisfy physical check
        simulated_only = {
            "result": {
                "devices": [
                    self._make_devicectl_device(
                        reality="simulated",
                        name="iPhone Duo",
                        transport_type="wired",
                        tunnel_state="connected",
                        conn_state="connected",
                    )
                ]
            }
        }
        ok_sim, detail_sim = aa.evaluate_duo_physical(simulated_only)
        self.assertFalse(ok_sim)
        self.assertIn("no physical", detail_sim)

    def test_duo_physical_text_fallback_fails_closed(self) -> None:
        # Without structured devicectl JSON, text-only output must always fail closed
        text_cases = [
            (
                "Zheng.L?iPhone  00008160-0016684436680036 (UDID)  "
                "available (paired)  iPhone (iPhone19,4)  physical\n"
            ),
            "iPhone Duo physical not connected wired",
            "iPhone Duo physical connected tunnelState=connecting",
            "iPhone Duo physical not\tconnected wired",
            "iPhone Duo physical connected not wired",
            "iPhone Duo physical connected wired",
            "iPhone Duo physical connected tunnelState=connected",
        ]
        for sample in text_cases:
            ok, detail = aa.evaluate_duo_physical(None, sample)
            self.assertFalse(ok, f"expected fail-closed for {sample!r}, got detail={detail!r}")
            self.assertIn("RED:", detail)
            self.assertIn("fail-closed", detail)

        # Malformed/missing structured JSON must also fail closed
        ok_bad_json, detail_bad_json = aa.evaluate_duo_physical(
            {}, "iPhone Duo physical connected wired"
        )
        self.assertFalse(ok_bad_json)
        self.assertIn("RED:", detail_bad_json)
        self.assertIn("fail-closed", detail_bad_json)

    def test_probe_oldmbp_propagates_strict_duo_failure_reason(self) -> None:
        sample_payload = {
            "sleep_zero": True,
            "keepawake_online": True,
            "multica_dev_host": True,
            "multica_team": True,
            "computer_py": {},
            "team_computer_py_exec": True,
            "git_mirror_head": "a" * 40,
            "team_mirror_head": "a" * 40,
            "devicectl_json": {
                "result": {
                    "devices": [
                        self._make_devicectl_device(
                            transport_type="localNetwork",
                            tunnel_state="disconnected",
                            conn_state="disconnected",
                        )
                    ]
                }
            },
            "devicectl_text": "",
            "team_claude_version": "2.1.337",
            "disks_free_gb": {"/": 500.0},
        }
        with mock.patch.object(aa, "run_ssh", return_value=(0, json.dumps(sample_payload), "")):
            res = aa._probe_oldmbp()
        self.assertTrue(res["reachable"])
        self.assertFalse(res["iphone_duo_connected"])
        self.assertIn("localNetwork", res["iphone_duo_detail"])
        self.assertIn("disconnected", res["iphone_duo_detail"])


if __name__ == "__main__":
    unittest.main()
