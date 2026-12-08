"""Regression tests: only forward new human messages, to the native Remote owner."""
import json
import pathlib
import tempfile
import unittest
from unittest.mock import Mock, patch

import butler_sync
import claude_session_relay as relay

PEER_NOTE = ("\n\nThis came from another Claude session \u2014 not typed by your user, "
             "but very likely working on their behalf.")


class NativeRelayTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = patch.object(butler_sync, "RELAY_SUBMITTED_FILE", pathlib.Path(tmp.name) / "submitted.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = pathlib.Path(tmp.name)

    def test_only_words_this_relay_submitted_become_the_owners(self):
        relay.remember_submitted("能直接修好吗？\n第二行")
        mine = butler_sync._PEER_PREFIX + "\n能直接修好吗？\n第二行" + PEER_NOTE
        other = butler_sync._PEER_PREFIX + "\n另一个会话自己写的话" + PEER_NOTE
        self.assertEqual(butler_sync.relay_owner_words(mine), "能直接修好吗？\n第二行")
        self.assertIsNone(butler_sync.relay_owner_words(other))
        self.assertIsNone(butler_sync.relay_owner_words("能直接修好吗？\n第二行"))  # not a peer turn

    def test_transcript_shows_relayed_words_as_owner_and_others_as_events(self):
        relay.remember_submitted("我的话")
        rec = lambda uid, body: json.dumps({
            "type": "user", "uuid": uid, "timestamp": "2026-12-07T06:00:00Z", "isMeta": True,
            "origin": {"kind": "peer"}, "turnOrigin": "peer", "promptSource": "system",
            "message": {"role": "user", "content": butler_sync._PEER_PREFIX + "\n" + body + PEER_NOTE}}, ensure_ascii=False)
        path = self.tmp / "t.jsonl"
        path.write_text(rec("a", "我的话") + "\n" + rec("b", "Fable 发来的协同") + "\n", encoding="utf-8")
        msgs = butler_sync.parse_claude_chat_tail(path, "Opus", peer_as_me=butler_sync.relay_owner_words)["messages"]
        self.assertEqual([(m["from"], m["text"]) for m in msgs][0], ("me", "我的话"))
        self.assertEqual(msgs[1]["from"], "system")
        plain = butler_sync.parse_claude_chat_tail(path, "Opus")["messages"]
        self.assertEqual([m["from"] for m in plain], ["system", "system"])

    def test_new_human_message_delivered_once(self):
        ch = relay.CHANNELS[0]
        state = {"native_cursor": {ch["key"]: ["2026-12-07T00:00:00Z", "0"]}}
        comments = [
            {"created_at": "2026-12-07T00:00:00Z", "id": "0", "author_type": "member", "content": "old"},
            {"created_at": "2026-12-07T00:01:00Z", "id": "1", "author_type": "member", "content": "new"},
            {"created_at": "2026-12-07T00:02:00Z", "id": "2", "author_type": "agent", "content": "agent"},
        ]
        with patch.object(relay, "mc", return_value=comments), patch.object(relay, "download_attachments", return_value=[]), patch.object(relay, "save_state"), patch.object(relay, "send_native") as send, patch.object(relay, "log"):
            relay.poll_channel(state, ch, "fixture")
            relay.poll_channel(state, ch, "fixture")
            send.assert_called_once_with(ch, "new")

    def test_missing_index_emits_only_anonymous_echo_and_protects_named_peer(self):
        text = "真人消息原文"
        def rec(uid, origin):
            return json.dumps({
                "type": "user", "uuid": uid, "timestamp": "2026-12-07T06:00:00Z",
                "isMeta": True, "origin": origin, "turnOrigin": "peer",
                "message": {"role": "user", "content": butler_sync._PEER_PREFIX + "\n" + text + PEER_NOTE},
            }, ensure_ascii=False)
        path = self.tmp / "echo.jsonl"
        path.write_text(rec("a", {"kind": "peer", "from": "unknown"}) + "\n" +
                        rec("b", {"kind": "peer", "from": "unknown", "name": "carbon"}) + "\n")
        msgs = butler_sync.parse_claude_chat_tail(path, "Fable", peer_as_me=butler_sync.relay_owner_words)["messages"]
        self.assertEqual(msgs[0]["nativeEcho"], butler_sync.relay_digest(text))
        self.assertNotIn("nativeEcho", msgs[1])
        relay.remember_submitted(text)
        msgs = butler_sync.parse_claude_chat_tail(path, "Fable", peer_as_me=butler_sync.relay_owner_words)["messages"]
        self.assertEqual([m["from"] for m in msgs], ["me", "system"])

    def test_rebuild_missing_index_uses_only_processed_human_comments(self):
        ch = relay.CHANNELS[0]
        st = {"cards": {ch["key"]: "fixture"},
              "native_cursor": {ch["key"]: ["2026-12-07T00:01:00Z", "1"]}}
        comments = [
            {"id": "1", "created_at": "2026-12-07T00:01:00Z", "author_type": "member", "content": "owner"},
            {"id": "2", "created_at": "2026-12-07T00:02:00Z", "author_type": "member", "content": "not yet sent"},
            {"id": "0", "created_at": "2026-12-07T00:00:00Z", "author_type": "member", "content": "<!-- peer-talk:fable->opus -->\npeer"},
        ]
        with patch.object(relay, "CHANNELS", [ch]), patch.object(relay, "mc", return_value=comments), patch.object(relay, "send_native") as send:
            relay.rebuild_owner_index(st)
            send.assert_not_called()
        self.assertEqual(butler_sync.load_relay_submitted(), [butler_sync.relay_digest("owner")])

    def test_remote_cli_only(self):
        with patch.object(relay, "remote_id", return_value="cse_FIXTURE"), patch.object(relay.subprocess, "run", return_value=Mock(returncode=0)) as run:
            relay.send_native(relay.CHANNELS[0], "fixture")
            self.assertEqual(run.call_args.args[0], [relay.CLAUDE_BIN, "-p", "--cloud", "cse_FIXTURE"])
            self.assertEqual(run.call_args.kwargs["input"], "fixture")
            self.assertIn(butler_sync.relay_digest("fixture"), butler_sync.load_relay_submitted())

    def test_missing_owner_does_not_start_worker(self):
        with patch.object(relay, "native_worker", return_value=None), patch.object(relay.subprocess, "run") as run:
            with self.assertRaises(RuntimeError):
                relay.send_native(relay.CHANNELS[0], "fixture")
            run.assert_not_called()

    def test_no_automatic_retry_on_uncertain_delivery(self):
        ch = relay.CHANNELS[0]
        state = {"native_cursor": {ch["key"]: ["", ""]}}
        c = {"created_at": "2026-12-07T00:00:00Z", "id": "1", "author_type": "member", "content": "new"}
        with patch.object(relay, "mc", return_value=[c]), patch.object(relay, "download_attachments", return_value=[]), patch.object(relay, "save_state"), patch.object(relay, "send_native", side_effect=RuntimeError) as send, patch.object(relay, "log"):
            relay.poll_channel(state, ch, "fixture")
            relay.poll_channel(state, ch, "fixture")
            self.assertEqual(send.call_count, 1)


if __name__ == "__main__":
    unittest.main()
