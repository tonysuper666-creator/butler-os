#!/usr/bin/env python3
"""Zero-dependency randomized property & invariant tests + poison-pill mutant verifier.

Locks down the four recurring bug families from Butler production operations:
1. Dispatch fingerprint idempotency (own handouts + running tasks) vs 100% edit sensitivity.
2. Time-gate (not_before) exact-second monotonicity vs work-product date immunity.
3. Local redaction firewall zero-leak across multiline KV, spoken passwords, sub URLs, emails & public IPs.
4. D1956 test-auth package boundary & L3 computer.guard() anti-bypass (including Base64 PowerShell).
5. Poison-pill ("塞错题验考官") meta-tests proving every invariant catches subtle broken mutants.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import pathlib
import random
import re
import string
import sys
import unittest

os.environ.setdefault("DISPATCH_NO_DEVICES", "1")

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
FLEET_DIR = REPO_ROOT / "fleet"
SYNC_DIR = REPO_ROOT / "sync"
for p in (str(FLEET_DIR), str(SYNC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import computer  # noqa: E402
import dispatch_shadow as ds  # noqa: E402
import butler_sync as bs  # noqa: E402
import relay_common as rc  # noqa: E402


SEEDS = (20261208, 42, 1956, 2822, 2836)


def _rand_token(rng: random.Random, n: int = 24, alphabet: str = string.ascii_letters + string.digits) -> str:
    return "".join(rng.choice(alphabet) for _ in range(n))


def _make_card_from_comments(
    comments: list[dict],
    asked: frozenset[str],
    runs: list[dict],
    steady_facts: list[str],
    active_agents: list[str],
    status: str = "in_progress",
    assignee: str = "Builder-Sol-M",
) -> dict:
    n_asks, said = ds.said_on(comments, asked)
    all_facts = list(steady_facts)
    if active_agents:
        all_facts.append(ds.RUNNING_FACT + "、".join(active_agents))
    return {
        "id": "TON-9901",
        "status": status,
        "assignee": assignee,
        "comments": [
            {"at": (c.get("created_at") or "")[:16], "text": c.get("content") or ""}
            for c in comments
        ],
        "n_comments": len(comments),
        "n_asks": n_asks,
        "said": said,
        "runs": runs,
        "n_ended": sum(1 for r in runs if r.get("status") not in ds.ACTIVE_RUN),
        "facts": "；".join(all_facts),
        "facts_steady": "；".join(steady_facts),
        "open_children": [],
        "decisions": [],
    }


def check_fingerprint_invariant(fp_fn, said_on_fn, rng: random.Random) -> None:
    """Verify fingerprint idempotency on core noise and 100% sensitivity on real changes."""
    base_comments = []
    for idx in range(rng.randint(2, 5)):
        # Make comments up to 1,800 chars so tail edits beyond 80/500 chars are tested!
        body = f"段落{idx}-" + _rand_token(rng, rng.randint(120, 1400))
        base_comments.append({
            "id": f"c-user-{idx}",
            "created_at": f"2026-12-08T0{idx}:15:00Z",
            "content": body,
        })
    asked: set[str] = set()
    steady_facts = ["机器：studio 在线", "关联 PR：#22 已合并"]
    done_runs = [{"id": "r1", "status": "completed", "agent": "Builder-Sol-M"}]

    def build(cs, ask_set, runs, active):
        n_asks, said = said_on_fn(cs, frozenset(ask_set))
        c = _make_card_from_comments(cs, frozenset(ask_set), runs, steady_facts, active)
        c["n_asks"] = n_asks
        c["said"] = said
        return c

    c0 = build(base_comments, asked, done_runs, [])
    fp0 = fp_fn(c0, "road-v1")

    # 1) Core's own handout comment + task starting MUST NOT alter fingerprint
    with_handout = list(base_comments) + [{
        "id": "c-handout-1",
        "created_at": "2026-12-08T06:20:00Z",
        "content": "【派单】请 QA-Carbon-S 独立复核 " + _rand_token(rng, 60),
    }]
    asked_with_handout = {"c-handout-1"}
    runs_started = list(done_runs) + [{"id": "r2", "status": "running", "agent": "QA-Carbon-S"}]
    c_noise = build(with_handout, asked_with_handout, runs_started, ["QA-Carbon-S"])
    if fp_fn(c_noise, "road-v1") != fp0:
        raise AssertionError("fingerprint changed on core handout comment or running task start")

    # 2) Any single-character edit at the very end of a long non-handout comment MUST alter fingerprint
    mutated_comments = [dict(x) for x in with_handout]
    target_idx = rng.randrange(len(base_comments))
    orig_body = mutated_comments[target_idx]["content"]
    flip_char = "Z" if orig_body[-1] != "Z" else "Y"
    mutated_comments[target_idx]["content"] = orig_body[:-1] + flip_char
    c_edited = build(mutated_comments, asked_with_handout, runs_started, ["QA-Carbon-S"])
    if fp_fn(c_edited, "road-v1") == fp0:
        raise AssertionError("fingerprint missed a tail character edit in a long comment")

    # 3) A running task finishing MUST alter fingerprint
    runs_finished = list(done_runs) + [{"id": "r2", "status": "completed", "agent": "QA-Carbon-S"}]
    c_ended = build(with_handout, asked_with_handout, runs_finished, [])
    if fp_fn(c_ended, "road-v1") == fp0:
        raise AssertionError("fingerprint missed a task transitioning from running to completed")


def check_time_gate_invariant(not_before_fn, rng: random.Random) -> None:
    """Verify exact-second hold/release boundary and work-product date immunity."""
    day = rng.randint(9, 27)
    hour = rng.randint(0, 23)
    minute = rng.randint(0, 59)
    second = rng.randint(1, 58)  # non-zero seconds to catch second-dropping mutants!
    target = dt.datetime(2026, 12, day, hour, minute, second, tzinfo=dt.timezone.utc)

    templates = [
        f"2026-12-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}Z 之后再验 72 小时观察窗口",
        f"12-{day:02d} {hour:02d}:{minute:02d}:{second:02d}Z 才到点，届时复核",
        f"2026年12月{day}日 {hour:02d}:{minute:02d}:{second:02d} UTC 后才能派单验收",
    ]
    phrase = rng.choice(templates)
    card = {"id": "TON-2822", "label": {"next_action": phrase, "evidence": ""}, "comments": []}

    before_1s = target - dt.timedelta(seconds=1)
    gate = not_before_fn(card, before_1s)
    if gate is None or gate[0] != target:
        raise AssertionError(f"expected exact gate {target} at t-1s for {phrase!r}, got {gate!r}")

    at_exact = not_before_fn(card, target)
    if at_exact is not None:
        raise AssertionError(f"expected gate release at exact timestamp {target}, got {at_exact!r}")

    # Work-product date phrases ("之后的记录", "之后的日志") MUST NOT lock the card
    non_gate_card = {
        "id": "TON-2823",
        "label": {
            "next_action": f"核对 2026-12-{day:02d} {hour:02d}:{minute:02d}:{second:02d}Z 之后的记录与之后的发布说明",
            "evidence": "补齐 12-25 后台监控指标",
        },
        "comments": [],
    }
    if not_before_fn(non_gate_card, before_1s) is not None:
        raise AssertionError("work-product phrase ('之后的记录' / '后台') falsely triggered time gate")


def check_redaction_invariant(redact_fn, rng: random.Random) -> None:
    """Verify zero credential/PII leakage while preserving card IDs, versions, and private/Tailscale IPs."""
    raw_sk = "sk-ant-api03-" + _rand_token(rng, 28)
    raw_ghp = "ghp_" + _rand_token(rng, 30)
    raw_bearer = _rand_token(rng, 26)
    raw_email = f"dev_{_rand_token(rng, 8).lower()}@corp-{_rand_token(rng, 5).lower()}.example.com"
    raw_sub_tok = _rand_token(rng, 22)
    raw_sub_url = f"https://sub.example.net/api/v1/client/subscribe?token={raw_sub_tok}&flag=clash"
    raw_ml_pw = f"MultiLine#{_rand_token(rng, 10)}"
    digit_cn = rng.choice(["八", "6", "六", "9"])
    val_cn = rng.choice(["8", "零", "0", "9"])
    spoken_secret = f"{digit_cn}个{val_cn}"
    pub_ip = f"{rng.randint(11, 99)}.{rng.randint(1, 250)}.{rng.randint(1, 250)}.{rng.randint(1, 250)}"
    while pub_ip.startswith("10."):
        pub_ip = f"45.{rng.randint(1, 250)}.{rng.randint(1, 250)}.{rng.randint(1, 250)}"

    payload = (
        f"巡检卡片 TON-2836 版本 v1.5.0 内网 127.0.0.1 与 Tailscale 100.92.14.8 正常。\n"
        f"联系人 {raw_email}，公网出口 {pub_ip}。\n"
        f"Key1={raw_sk} GH={raw_ghp} Authorization: Bearer {raw_bearer}\n"
        f"订阅链接：{raw_sub_url}\n"
        f'password = "{raw_ml_pw}\nsecond_line_secret"\n'
        f"测试账号密码是{spoken_secret}，请勿外传。\n"
    )
    out = redact_fn(payload)
    leaked = [
        ("sk-ant", raw_sk),
        ("ghp", raw_ghp),
        ("bearer", raw_bearer),
        ("email", raw_email),
        ("sub_token", raw_sub_tok),
        ("multiline_pw", raw_ml_pw),
        ("spoken_pw", spoken_secret),
        ("public_ip", pub_ip),
    ]
    for kind, secret in leaked:
        if secret in out:
            raise AssertionError(f"redactor leaked {kind}: {secret!r} remained in {out!r}")

    for keep in ("TON-2836", "v1.5.0", "127.0.0.1", "100.92.14.8"):
        if keep not in out:
            raise AssertionError(f"redactor over-masked safe operational token {keep!r}")


def check_d1956_auth_boundary_invariant(pkg_re, find_btn_fn, rng: random.Random) -> None:
    """Verify D1956 grant-test-auth strictly allows only com.orbitapp.android.<suffix> (never prod) and locates dialog buttons."""
    valid_suffix = rng.choice([".lab", ".debug", f".test_{_rand_token(rng, 5).lower()}"])
    valid_pkg = f"com.orbitapp.android{valid_suffix}"
    if not pkg_re.fullmatch(valid_pkg):
        raise AssertionError(f"valid test package rejected: {valid_pkg}")

    spoof_pkgs = [
        "com.orbitapp.android",  # production package must never be auto-authorized
        "com.tencent.mm",
        "com.android.settings",
        f"com.orbitapp.android{_rand_token(rng, 4).lower()}",  # missing dot boundary!
        f"evil.com.orbitapp.android{valid_suffix}",
        f"com.orbitapp.android.lab/../../evil",
    ]
    for bad in spoof_pkgs:
        if pkg_re.fullmatch(bad):
            raise AssertionError(f"spoofed/non-test package falsely matched allowlist: {bad!r}")
        if find_btn_fn("<hierarchy></hierarchy>", bad) is not None:
            raise AssertionError(f"find_test_auth_button failed to reject spoofed package: {bad!r}")

    x1, y1 = rng.randint(400, 700), rng.randint(800, 1200)
    w, h = rng.randint(120, 260), rng.randint(60, 120)
    x2, y2 = x1 + w, y1 + h
    app_label = rng.choice(["OrbitApp", "OrbitApp", valid_pkg])
    dialog_kind = rng.choice(["vpn", "perm", "coloros_install"])
    if dialog_kind == "vpn":
        expected_tag = "vpn_consent"
        xml = (
            f'<hierarchy><node package="com.android.vpndialogs" text="网络连接请求 ({app_label})" bounds="[0,0][1080,1920]"/>'
            f'<node package="com.android.vpndialogs" resource-id="android:id/button1" text="确定" '
            f'clickable="true" enabled="true" bounds="[{x1},{y1}][{x2},{y2}]"/></hierarchy>'
        )
    elif dialog_kind == "perm":
        expected_tag = "runtime_permission"
        xml = (
            f'<hierarchy><node package="com.android.permissioncontroller" text="允许 {app_label} 发送通知吗？" bounds="[0,0][1080,400]"/>'
            f'<node package="com.android.permissioncontroller" '
            f'resource-id="com.android.permissioncontroller:id/permission_allow_button" text="允许" '
            f'clickable="true" enabled="true" bounds="[{x1},{y1}][{x2},{y2}]"/></hierarchy>'
        )
    else:
        expected_tag = "installer_confirm"
        xml = (
            f'<hierarchy><node package="com.oplus.appdetail" text="{app_label} 发现新版本" bounds="[0,0][1080,1920]"/>'
            f'<node package="com.oplus.appdetail" text="继续安装" '
            f'clickable="true" enabled="true" bounds="[{x1},{y1}][{x2},{y2}]"/></hierarchy>'
        )

    hit = find_btn_fn(xml, valid_pkg)
    if hit is None:
        raise AssertionError(f"failed to locate {dialog_kind} confirm button for {valid_pkg}")
    kind_out, (cx, cy) = hit
    if kind_out != expected_tag or cx != (x1 + x2) // 2 or cy != (y1 + y2) // 2:
        raise AssertionError(f"button match mismatch: got {hit}, expected ({expected_tag}, ({(x1+x2)//2}, {(y1+y2)//2}))")

    # Cross-app & non-notification confusion defenses (even with background OrbitApp distractor text)
    foreign_cases = [
        (
            "foreign installer",
            f'<hierarchy><node package="com.orbitapp.android.lab" text="OrbitApp" bounds="[0,0][1080,1920]"/>'
            f'<node package="com.oplus.appdetail" text="陌生第三方应用 发现新版本" bounds="[0,0][1080,1920]"/>'
            f'<node package="com.oplus.appdetail" text="继续安装" clickable="true" enabled="true" bounds="[{x1},{y1}][{x2},{y2}]"/></hierarchy>',
        ),
        (
            "foreign vpn",
            f'<hierarchy><node package="com.orbitapp.android.lab" text="OrbitApp" bounds="[0,0][1080,1920]"/>'
            f'<node package="com.android.vpndialogs" text="陌生VPN 想要设置一个 VPN 连接" bounds="[0,0][1080,1920]"/>'
            f'<node package="com.android.vpndialogs" resource-id="android:id/button1" text="确定" clickable="true" enabled="true" bounds="[{x1},{y1}][{x2},{y2}]"/></hierarchy>',
        ),
        (
            "location permission",
            f'<hierarchy><node package="com.android.permissioncontroller" text="允许 {app_label} 获取此设备的位置信息吗？" bounds="[0,0][1080,400]"/>'
            f'<node package="com.android.permissioncontroller" resource-id="com.android.permissioncontroller:id/permission_allow_button" text="允许" clickable="true" enabled="true" bounds="[{x1},{y1}][{x2},{y2}]"/></hierarchy>',
        ),
        (
            "foreign contacts with distractor",
            f'<hierarchy><node package="com.orbitapp.android.lab" text="OrbitApp 发送通知" bounds="[0,0][1080,1920]"/>'
            f'<node package="com.android.permissioncontroller" text="允许 陌生通讯录应用 访问您的通讯录吗？" bounds="[0,0][1080,400]"/>'
            f'<node package="com.android.permissioncontroller" resource-id="com.android.permissioncontroller:id/permission_allow_button" text="允许" clickable="true" enabled="true" bounds="[{x1},{y1}][{x2},{y2}]"/></hierarchy>',
        ),
    ]
    for case_name, bad_xml in foreign_cases:
        if find_btn_fn(bad_xml, valid_pkg) is not None:
            raise AssertionError(f"find_test_auth_button clicked button on forbidden {case_name} dialog!")


class ButlerProductionInvariantsTest(unittest.TestCase):
    def test_01_fingerprint_idempotency_and_sensitivity_randomized(self):
        for seed in SEEDS:
            rng = random.Random(seed)
            for _ in range(25):
                check_fingerprint_invariant(ds.fingerprint, ds.said_on, rng)

    def test_02_not_before_exact_second_and_work_product_immunity_randomized(self):
        for seed in SEEDS:
            rng = random.Random(seed)
            for _ in range(30):
                check_time_gate_invariant(ds.not_before, rng)

    def test_03_redaction_firewall_zero_leak_randomized(self):
        for seed in SEEDS:
            rng = random.Random(seed)
            for _ in range(25):
                check_redaction_invariant(bs.redact_text, rng)
                check_redaction_invariant(rc.redact, rng)

    def test_04_d1956_test_auth_boundary_and_l3_guard_randomized(self):
        for seed in SEEDS:
            rng = random.Random(seed)
            for _ in range(25):
                check_d1956_auth_boundary_invariant(computer.TEST_PKG_RE, computer.find_test_auth_button, rng)

        # Also verify L3 computer.guard blocks Base64-encoded PowerShell physical/forbidden bypasses
        from unittest import mock
        sneaky_ps = "[System.Windows.Forms.Cursor]::Position = New-Object System.Drawing.Point(10,10)"
        b64 = base64.b64encode(sneaky_ps.encode("utf-16le")).decode("ascii")
        verdict = computer.guard("windows-app", ["powershell", "-EncodedCommand", b64])
        self.assertIsNotNone(verdict, "computer.guard must catch UTF-16LE Base64 -EncodedCommand mouse injection")
        sneaky_app = base64.b64encode("Start-Process discord".encode("utf-16le")).decode("ascii")
        self.assertIsNotNone(computer.guard("windows-app", ["powershell", "-ec", sneaky_app]))
        with mock.patch.object(computer, "android_state", return_value="locked"):
            self.assertIsNotNone(computer.guard("android", ["adb", "shell", "wm", "dismiss-keyguard"]))
        self.assertIsNotNone(computer.guard("ios-device", ["xcrun", "devicectl", "device", "reboot"]))

    def test_05_poison_pill_mutants_are_all_caught(self):
        """Meta-test ('故意塞错题验考官'): prove every invariant assertion catches realistic broken mutants."""
        rng = random.Random(SEEDS[0])

        # Mutant A: fingerprint clips comments at 80 chars (misses tail edits)
        def mutant_said_on_clipped(cs, asked=frozenset()):
            own = [x.get("id") in asked for x in cs]
            h = hashlib.sha256()
            for x, o in zip(cs, own):
                if not o:
                    h.update(((x.get("created_at") or "")[:16] + "|" + (x.get("content") or "")[:80]).encode())
            return sum(own), h.hexdigest()[:16]

        with self.assertRaises(AssertionError, msg="Poison-pill A (80-char clipped comment digest) was NOT caught!"):
            check_fingerprint_invariant(ds.fingerprint, mutant_said_on_clipped, random.Random(SEEDS[0]))

        # Mutant B: not_before drops ':second' precision (TON-2822 regression)
        def mutant_not_before_no_seconds(c, t):
            res = ds.not_before(c, t)
            if not res:
                return None
            at_no_sec = res[0].replace(second=0)
            return (at_no_sec, res[1]) if at_no_sec > t else None

        with self.assertRaises(AssertionError, msg="Poison-pill B (dropped seconds in not_before) was NOT caught!"):
            check_time_gate_invariant(mutant_not_before_no_seconds, random.Random(SEEDS[0]))

        # Mutant C: redactor forgets spoken Chinese repeated passwords ("八个8")
        def mutant_redact_no_spoken(text):
            s = re.sub(r"\bsk-ant-[A-Za-z0-9_-]+", "[MASK]", text)
            return s

        with self.assertRaises(AssertionError, msg="Poison-pill C (weak redactor) was NOT caught!"):
            check_redaction_invariant(mutant_redact_no_spoken, random.Random(SEEDS[0]))

        # Mutant D: sloppy regex allows com.orbitapp.androidevil (missing dot boundary)
        mutant_pkg_re = re.compile(r"^com\.orbitapp\.android.*$")
        with self.assertRaises(AssertionError, msg="Poison-pill D (sloppy package wildcard) was NOT caught!"):
            check_d1956_auth_boundary_invariant(mutant_pkg_re, computer.find_test_auth_button, rng)

        # Mutant E: blind installer clicker ignores whether dialog belongs to OrbitApp vs foreign app
        def mutant_find_btn_blind_foreign(xml_text, pkg="com.orbitapp.android.lab"):
            if not computer.TEST_PKG_RE.fullmatch(pkg or ""):
                return None
            if 'text="继续安装"' in xml_text:
                return ("installer_confirm", (500, 1000))
            return computer.find_test_auth_button(xml_text, pkg)

        with self.assertRaises(AssertionError, msg="Poison-pill E (foreign app installer click) was NOT caught!"):
            check_d1956_auth_boundary_invariant(computer.TEST_PKG_RE, mutant_find_btn_blind_foreign, random.Random(SEEDS[0]))

    def test_06_arena_three_round_circuit_breaker(self):
        """Enforce physical 3-round cap so runaway High/XHigh continuations never drain subscription pools."""
        from unittest import mock
        import arena_ops_worker as aow

        self.assertEqual(aow.MAX_ARENA_PASSES, 3)
        calls: list[int] = []
        posted: list[dict] = []

        def fake_stream(run_id, model_id, prompt, **kwargs):
            calls.append(1)
            return ("这是一段超过八十个字符的高推理档位分段输出内容，" * 5, True, "")

        def fake_post(url, payload):
            posted.append(payload)
            return {"ok": True}

        with mock.patch.object(aow, "_stream_single_pass", side_effect=fake_stream), \
             mock.patch.object(aow, "_post_json", side_effect=fake_post):
            out = aow._run_single_arena_model(
                "ar_test",
                "claude-opus-5-5",
                "测试多轮自动续写上限",
                auto_continue_passes=99,  # intentionally excessive
                start_passes=0,
            )
            self.assertTrue(len(out) > 100)
            self.assertEqual(len(calls), 3, "must physically cap CLI invocations at 3 passes")
            self.assertEqual(posted[-1].get("passCount"), 3)
            self.assertFalse(posted[-1].get("canContinue"), "canContinue must turn False at pass 3")

            # A subsequent continuation call at start_passes=3 must make ZERO CLI invocations
            calls.clear()
            aow._run_single_arena_model(
                "ar_test",
                "claude-opus-5-5",
                "测试多轮自动续写上限",
                existing_prefix=out,
                auto_continue_passes=5,
                start_passes=3,
            )
            self.assertEqual(len(calls), 0, "must refuse 4th pass without spawning any model CLI")
            self.assertFalse(posted[-1].get("canContinue"))

    def test_07_arena_anonymized_shuffled_council_invariants(self):
        """Verify llm-council Stage 2 strips speaker identity while preserving technical dependency terms."""
        import arena_ops_worker as aow

        def check_council_anonymizer(strip_fn):
            sample = (
                "**[Claude Opus 5.5]**: 我是 Claude Opus，建议复用现有 Claude CLI 登录态与 Codex config.toml 守护，"
                "不要在 Antigravity 之外另建派单器。"
            )
            cleaned = strip_fn(sample)
            if "我是 Claude Opus" in cleaned or "[Claude Opus" in cleaned:
                raise AssertionError("failed to strip speaker self-attribution")
            for tech_term in ("Claude CLI", "Codex config.toml", "Antigravity"):
                if tech_term not in cleaned:
                    raise AssertionError(f"over-stripped technical dependency term {tech_term!r}: {cleaned!r}")

        check_council_anonymizer(aow.strip_author_self_attribution)

        # Poison-pill Mutant F: naive global brand regex mutilates technical architecture terms!
        naive_re = re.compile(r"(?i)\b(claude|opus|codex|antigravity)\b")
        with self.assertRaises(AssertionError, msg="Poison-pill F (over-stripping technical terms) was NOT caught!"):
            check_council_anonymizer(lambda s: naive_re.sub("[匿名]", s))

        stage1 = {
            "claude-opus-5-5": "我是 Claude Opus，建议直接复用 Claude CLI 原生会话与 SQLite 状态机。",
            "gpt-6.2-sol": "作为 GPT-6.2 Sol 6.2，建议校验 Codex config.toml 并采用 WAL 单写锁。",
            "gemini-4-neon-xhigh": "站在 Gemini 4 Neon 视角，应当保留 Antigravity 额度池并净删冗余层。",
            "minimax-m4": "Speaking as MiniMax M4, pair mcode lightweight streaming with Grok fast triage.",
        }
        forbidden_self_claims = ("我是 claude", "作为 gpt-6.2", "站在 gemini", "speaking as minimax")

        orderings: set[tuple[str, ...]] = set()
        for idx, reviewer in enumerate(("claude-opus-5-5", "gpt-6.2-sol", "gemini-4-neon-xhigh", "minimax-m4")):
            prompt, lbl_map = aow.build_anonymized_council_packet(f"ar_council_{idx}", reviewer, stage1, "架构选型命题")
            self.assertEqual(set(lbl_map.keys()), {"候选方案 A", "候选方案 B", "候选方案 C", "候选方案 D"})
            self.assertEqual(set(lbl_map.values()), set(stage1.keys()))
            orderings.add(tuple(lbl_map[f"候选方案 {ch}"] for ch in ("A", "B", "C", "D")))

            low = prompt.lower()
            for claim in forbidden_self_claims:
                self.assertNotIn(claim, low, f"council prompt leaked author claim {claim!r}")
            # Technical subject nouns MUST survive!
            self.assertIn("Claude CLI", prompt)
            self.assertIn("Codex config.toml", prompt)

            sample_critique = "我认为 候选方案 A 优于 候选方案 C，但 候选方案 B 有死锁风险。"
            decoded = aow.decode_council_critique(sample_critique, lbl_map)
            self.assertIn("实为", decoded)
            self.assertIn(aow.ARENA_MODELS[lbl_map["候选方案 A"]]["label"], decoded)

        self.assertGreater(len(orderings), 1, "candidate order must shuffle across reviewers to defeat position bias")

    def test_08_live_callers_evals_seatbelt_and_digest_chore_decay(self):
        """Verify live production callers (`fleet/evals.py` & `sync/shared_chats_digest.py`) are wired in."""
        import evals
        import shared_chats_digest as scd

        task = {
            "id": "fix-demo",
            "kind": "fix",
            "level": 3,
            "file": "mod.py",
            "tests": (
                "import unittest, mod\n"
                "class T(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        self.assertEqual(mod.add(2, 3), 5)\n"
            ),
        }
        score_ok, _ = evals.run_tests(task, "def add(a, b):\n    return a + b\n")
        self.assertEqual(score_ok, 1.0)

        now_s = "2026-12-08T08:30:00Z"
        chores = [
            {
                "slug": "mac-chore-1",
                "host": "studio",
                "status": "进行中",
                "topic": "清理缓存",
                "chore_reminder": "清理 Xcode 旧缓存目录",
                "open_questions": [],
                "in_progress": [],
                "recent_done": [],
                "updated_at": "2026-12-08T08:00:00Z",
            },
            {
                "slug": "mac-chore-dup",
                "host": "studio",
                "status": "进行中",
                "topic": "清理缓存",
                "chore_reminder": "清理  Xcode  旧缓存目录",  # whitespace-duplicate reminder
                "open_questions": [],
                "in_progress": [],
                "recent_done": [],
                "updated_at": "2026-12-08T07:00:00Z",
            },
        ]
        md_out = scd.build_chores_md(chores, [], now_s)
        self.assertIn("mac-chore-1", md_out)
        self.assertNotIn("mac-chore-dup", md_out, "decay_rank_memories must deduplicate identical transient chores")


if __name__ == "__main__":
    unittest.main()
