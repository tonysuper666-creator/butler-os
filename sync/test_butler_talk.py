import json
import pathlib
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import butler_sync
import butler_talk
import shared_chats_sync


class ButlerTalkAndPeerSyncTests(unittest.TestCase):
    def test_queued_command_owner_and_peer_messages_parsed_in_butler_and_shared_chats(self):
        owner_msg = "现在这个额度计算里怎么显示 Fable 是 94% 未在用？明明是已经用了 94%"
        digest = butler_sync.relay_digest(owner_msg)
        lines = [
            json.dumps({
                "type": "attachment",
                "uuid": "u-owner-1",
                "timestamp": "2026-12-07T19:15:42Z",
                "attachment": {
                    "type": "queued_command",
                    "prompt": owner_msg,
                    "origin": {"kind": "peer", "from": "unknown"},
                    "isMeta": True,
                },
            }, ensure_ascii=False),
            json.dumps({
                "type": "attachment",
                "uuid": "u-peer-1",
                "timestamp": "2026-12-07T19:16:10Z",
                "attachment": {
                    "type": "queued_command",
                    "prompt": '<cross-session-message from-name="fable">\n我刚把 collect.py 的 94% 未在用改成已用 94%，你改 MiniMax 时请保留。\n</cross-session-message>',
                    "isMeta": True,
                },
            }, ensure_ascii=False),
            json.dumps({
                "type": "attachment",
                "uuid": "u-subagent-1",
                "timestamp": "2026-12-07T19:16:20Z",
                "attachment": {
                    "type": "queued_command",
                    "prompt": '<agent-message from="a123">\n[Subagent hand-back] internal subagent output\n</agent-message>',
                    "isMeta": True,
                },
            }, ensure_ascii=False),
            json.dumps({
                "type": "assistant",
                "uuid": "u-asst-1",
                "timestamp": "2026-12-07T19:16:30Z",
                "message": {"model": "claude-opus-5-5", "role": "assistant", "content": [{"type": "text", "text": "收到，我合并时会保留这处措辞。"}]},
            }, ensure_ascii=False),
        ]
        raw = "\n".join(lines) + "\n"
        with tempfile.TemporaryDirectory() as td:
            jf = pathlib.Path(td) / "sample.jsonl"
            jf.write_text(raw, encoding="utf-8")
            with patch.object(butler_sync, "load_relay_submitted", return_value=[digest]):
                tr = butler_sync.parse_claude_chat_tail(jf, "Opus 主控", peer_as_me=butler_sync.relay_owner_words)
                self.assertIsNotNone(tr)
                msgs = tr["messages"]
                self.assertEqual(len(msgs), 3)
                self.assertEqual(msgs[0]["from"], "me")
                self.assertIn("94% 未在用", msgs[0]["text"])
                self.assertEqual(msgs[1]["from"], "system")
                self.assertIn("【跨主控直连 · Fable 5.2】", msgs[1]["text"])
                self.assertIn("collect.py", msgs[1]["text"])
                self.assertEqual(msgs[2]["from"], "agent")

                sc_msgs, _ = shared_chats_sync.parse_claude_jsonl_text(raw)
                self.assertEqual(len(sc_msgs), 3)
                self.assertEqual(sc_msgs[0]["role"], "user")
                self.assertIn("94% 未在用", sc_msgs[0]["text"])
                self.assertEqual(sc_msgs[1]["role"], "user")
                self.assertIn("【跨主控直连 · Fable 5.2】", sc_msgs[1]["text"])
                self.assertEqual(sc_msgs[2]["role"], "assistant")

    def test_butler_talk_rate_limit_and_claude_route(self):
        with tempfile.TemporaryDirectory() as td:
            rf = pathlib.Path(td) / "rate.json"
            with patch.object(butler_talk.claude_relay, "remote_id", return_value="cse_TEST123"), \
                 patch.object(butler_talk.subprocess, "run", return_value=MagicMock(returncode=0)) as m_run:
                res = butler_talk.send_peer_message("fable", "opus", "请核对 PR #14 与 collect.py", rate_file=rf)
                self.assertTrue(res["ok"])
                self.assertEqual(res["route"], "claude-native-remote")
                sent_input = m_run.call_args.kwargs["input"]
                self.assertIn('<cross-session-message from-name="fable">', sent_input)
                self.assertIn("Fable 5.2", sent_input)

                butler_talk.send_peer_message("fable", "opus", "msg 2", rate_file=rf)
                butler_talk.send_peer_message("fable", "opus", "msg 3", rate_file=rf)
                with self.assertRaises(RuntimeError):
                    butler_talk.send_peer_message("fable", "opus", "msg 4 should rate limit", rate_file=rf)

    def test_lookup_multica_channel_card_reads_hub_dir_state_files(self):
        with tempfile.TemporaryDirectory() as td:
            hub = pathlib.Path(td)
            (hub / "state.json").write_text(
                json.dumps({
                    "channels": {
                        "carbon": {"card_id": "card-carbon-123"},
                        "studio-brain": {"card_id": "card-butler-456"},
                    }
                }),
                encoding="utf-8",
            )
            (hub / "sol-state.json").write_text(
                json.dumps({"card_id": "card-sol-789"}),
                encoding="utf-8",
            )
            self.assertEqual(butler_talk.lookup_multica_channel_card("carbon", hub_dir=hub), "card-carbon-123")
            self.assertEqual(butler_talk.lookup_multica_channel_card("studio-brain", hub_dir=hub), "card-butler-456")
            self.assertEqual(butler_talk.lookup_multica_channel_card("sol-62", hub_dir=hub), "card-sol-789")

    def test_read_only_route_probe_and_queued_receipt(self):
        with tempfile.TemporaryDirectory() as td:
            rate = pathlib.Path(td) / "rate.json"
            with patch.object(butler_talk, "lookup_multica_channel_card", return_value="fixture-card"), \
                 patch.object(butler_talk, "mc", side_effect=[
                     {"id": "fixture-card", "status": "backlog"}, {"id": "fixture-message"}
                 ]) as mc, \
                 patch("session_registry.get_channel", return_value={"currentId": "fixture-session"}):
                self.assertEqual(butler_talk.check_target("carbon")["session"], "fixture-session")
                self.assertFalse(rate.exists())
                result = butler_talk.send_peer_message("fable", "carbon", "hello", rate_file=rate)
                self.assertEqual(result["delivery"], "queued")
                self.assertEqual(result["message_id"], "fixture-message")
                self.assertIn("peer-talk:fable->carbon", mc.call_args.kwargs["stdin_text"])

    def test_native_probe_never_sends(self):
        with patch.object(butler_talk.claude_relay, "remote_id", return_value="cse_fixture"), \
             patch.object(butler_talk.subprocess, "run") as run:
            self.assertEqual(butler_talk.check_target("fable")["route"], "claude-native-remote")
            run.assert_not_called()

    def test_shared_memory_never_calls_peer_the_owner(self):
        messages = [
            {"role": "user", "text": "这是负责人的话"},
            {"role": "user", "text": "<!-- peer-talk:fable->carbon -->\n来对齐一下"},
            {"role": "user", "text": "【跨主控直连 · Carbon】\n这是 Carbon 的话"},
        ]
        result = shared_chats_sync.trim_and_dedupe({
            "fixture": {"slug": "fixture", "pinned": True, "messages": messages},
        })
        self.assertEqual([m["role"] for m in result[0]["messages"]], ["user", "peer", "peer"])


if __name__ == "__main__":
    unittest.main()
