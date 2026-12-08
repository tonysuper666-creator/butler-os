"""TON-2799: what the shared ledger carries into every controller's prompt has no email address or password in it."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import shared_chats_digest as d
import shared_chats_sync as sync


class Scrub(unittest.TestCase):
    def test_emails_and_passwords_said_in_chinese_are_masked(self):
        cases = {
            "授权邀 tester01@example.com 进团队": "授权邀 [REDACTED-EMAIL] 进团队",
            "你就用账户名 demo，密码 Ab12cd34 那个": "你就用账户名 demo，密码 [REDACTED] 那个",
            "示例账号密码：Qx7Qx7Qx": "示例账号密码：[REDACTED]",
            "账号弱密码：不想改，就用 五个五": "账号弱密码：不想改，就用 [REDACTED]",
            "保留示例账号5个5密码不予修改": "保留示例账号[REDACTED]密码不予修改",
        }
        for raw, want in cases.items():
            self.assertEqual(d.scrub_secrets(raw), want, raw)
            self.assertEqual(sync.scrub_secrets(raw), want, "sync: " + raw)     # the copied transcripts get the same rules

    def test_talk_about_passwords_is_left_alone(self):
        for s in ("由助手弹最短路径窗供输密码", "否决改密码与重启", "设密码未成功(需 8 字符)", "派 3 个人去验收",
                  "Builder-Sol-W 合并了 PR #88", "ssh ubuntu@orbitcore 看日志",
                  "换一个3–5 人的团队要 3–6 周。" + "后面很长的一段别的话，" * 4 + "最后提到密码由负责人输入",
                  "两个2.5G 口和一个10G 口，密码另说", "一个个解决，密码不改"):
            self.assertEqual(d.scrub_secrets(s), s, s)
            self.assertEqual(sync.scrub_secrets(s), s, "sync: " + s)

    def test_entries_written_before_the_rule_are_cleaned_when_the_ledger_loads(self):
        tmp = Path(tempfile.mkdtemp(prefix="ledger-"))
        f = tmp / "ledger.json"
        f.write_text(json.dumps({"entries": [
            {"id": "D1", "kind": "decision", "status": "active", "text": "邀 a.b@example.org 进团队", "quote": "邀请他"},
            {"id": "D2", "kind": "decision", "status": "active", "text": "保留弱密码", "quote": "密码 Zz99xx11 不改"}]}), encoding="utf-8")
        with patch.object(d, "LEDGER_FILE", f):
            led = d.load_ledger()
        self.assertEqual([(e["text"], e["quote"]) for e in led["entries"]],
                         [("邀 [REDACTED-EMAIL] 进团队", "邀请他"), ("保留弱密码", "密码 [REDACTED] 不改")])
        self.assertEqual(d.scrub_secrets(d.scrub_secrets("密码 Zz99xx11")), d.scrub_secrets("密码 Zz99xx11"))   # idempotent

    def test_auto_gate_bot_messages_never_count_as_owner_decisions(self):
        import release_gate_watcher as rgw
        msg = {"role": "user", "text": "<!-- auto-gate-bot -->\n**【全自动无人值守门禁 · 老板已授权免点批直通】**\n- `TON-2663`"}
        self.assertTrue(d.is_pasted_brief(msg))
        tmp = Path(tempfile.mkdtemp(prefix="ledger-")) / "ledger.json"
        tmp.write_text(json.dumps({"entries": [
            {"id": "D1800", "kind": "decision", "status": "active", "text": "直通放行 TON-2319", "quote": "全自动无人值守门禁 · 老板已授权免点批直通"}
        ]}), encoding="utf-8")
        with patch.object(d, "LEDGER_FILE", tmp):
            led = d.load_ledger()
        self.assertEqual(led["entries"][0]["status"], "superseded")
        # release_gate_watcher unblocks immediately on genuine post-dispatch update after 180s burst guard
        rec = {"TON-2663": {"at": 1000.0, "iso": "2026-12-08T00:00:00Z", "next_fp": rgw.next_fp("合并 PR"), "updated_at": "2026-12-08T00:00:05Z"}}
        skip_same, _ = rgw.card_is_deferred_or_cooled("TON-2663", {"title": "CI", "updated_at": "2026-12-08T00:00:10Z"}, "合并 PR", rec, 1500.0)
        self.assertTrue(skip_same)
        skip_updated, _ = rgw.card_is_deferred_or_cooled("TON-2663", {"title": "CI", "updated_at": "2026-12-08T01:10:00Z"}, "合并 PR", rec, 1500.0)
        self.assertFalse(skip_updated)


if __name__ == "__main__":
    unittest.main()
