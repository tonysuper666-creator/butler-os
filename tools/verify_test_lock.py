#!/usr/bin/env python3
"""Test integrity and dead-branch check for Butler repositories.

Enforces three repository checks:
1. Test Integrity Check: existing test files under fleet/tests/, sync/test_*, and
   test_server.mjs cannot be deleted, nor can their test-function or assertion counts
   decrease against the base ref unless ALLOW_TEST_REMOVAL=1 is explicitly set.
2. Dead-Branch Check: when --require-net-deletion <paths> is passed,
   target paths must achieve net line reduction (deleted > added) without adding new
   dead-branch wrappers (e.g. `if False:`).
3. Secret Leak Check: blocks accidental hardcoded PEM private keys or live API PATs in
   changed non-test source files.
"""
from __future__ import annotations

import argparse
import fnmatch
import os
import re
import subprocess
import sys
from pathlib import Path

PROTECTED_TEST_PATTERNS = (
    "fleet/tests/test_*.py",
    "sync/test_*.py",
    "sync/test_*.ps1",
    "test_server.mjs",
)

PY_TEST_DEF_RE = re.compile(r"^\s*def\s+test_[A-Za-z0-9_]+\s*\(", re.M)
PY_ASSERT_RE = re.compile(
    r"\bself\.assert[A-Za-z_]+\s*\(|\bassert\s+[^#\n]+|\braise\s+AssertionError\b"
)
JS_TEST_DEF_RE = re.compile(r"""\b(?:test|it)\s*\(\s*['"`]""")
JS_ASSERT_RE = re.compile(r"\bassert(?:\.[A-Za-z_]+)?\s*\(")
PS_ASSERT_RE = re.compile(r"\bAssert-[A-Za-z]+\b|\bthrow\b", re.I)

FAKE_GUARD_RE = re.compile(r"^\+\s*(?:if\s+False\s*:|if\s*\(\s*false\s*\))", re.M)

LIVE_SECRET_PATTERNS = (
    ("pem_private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("anthropic_key", re.compile(r"\bsk-ant-api\d{2}-[A-Za-z0-9_-]{20,}\b")),
    ("github_pat", re.compile(r"\b(?:ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9]{8,}-[A-Za-z0-9-]{16,}\b")),
)


def _git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def is_protected_test(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/")
    return any(fnmatch.fnmatch(norm, pat) for pat in PROTECTED_TEST_PATTERNS)


def count_test_strength(rel_path: str, content: str) -> tuple[int, int]:
    """Return (test_case_count, assertion_count) excluding comment lines."""
    norm = rel_path.replace("\\", "/")
    if norm.endswith(".py"):
        active = "\n".join(
            ln for ln in content.splitlines() if not ln.lstrip().startswith("#")
        )
        return len(PY_TEST_DEF_RE.findall(active)), len(PY_ASSERT_RE.findall(active))
    if norm.endswith((".mjs", ".js")):
        active = "\n".join(
            ln for ln in content.splitlines() if not ln.lstrip().startswith("//")
        )
        return len(JS_TEST_DEF_RE.findall(active)), len(JS_ASSERT_RE.findall(active))
    if norm.endswith(".ps1"):
        active = "\n".join(
            ln for ln in content.splitlines() if not ln.lstrip().startswith("#")
        )
        asserts = len(PS_ASSERT_RE.findall(active))
        return asserts, asserts
    return 0, 0


def compare_test_content(rel_path: str, old_text: str, new_text: str | None) -> list[str]:
    """Pure comparison helper (fuzzed/tested directly without spawning git)."""
    if not is_protected_test(rel_path):
        return []
    if new_text is None:
        return [f"{rel_path}: protected test file was deleted (set ALLOW_TEST_REMOVAL=1 to override)"]
    old_tests, old_asserts = count_test_strength(rel_path, old_text)
    new_tests, new_asserts = count_test_strength(rel_path, new_text)
    issues: list[str] = []
    if new_tests < old_tests:
        issues.append(
            f"{rel_path}: test count decreased from {old_tests} to {new_tests} (exam tampering blocked)"
        )
    if new_asserts < old_asserts:
        issues.append(
            f"{rel_path}: assertion count decreased from {old_asserts} to {new_asserts} (exam weakening blocked)"
        )
    return issues


def scan_source_for_secrets(rel_path: str, text: str) -> list[str]:
    norm = rel_path.replace("\\", "/")
    if is_protected_test(norm) or "/tests/" in f"/{norm}":
        return []
    hits: list[str] = []
    for label, pat in LIVE_SECRET_PATTERNS:
        if pat.search(text):
            hits.append(f"{rel_path}: detected potential hardcoded secret ({label})")
    return hits


def resolve_merge_base(repo_root: Path, base_ref: str) -> str | None:
    for candidate in (base_ref, "HEAD~1", "HEAD"):
        if not candidate:
            continue
        p = _git(repo_root, "merge-base", candidate, "HEAD")
        if p.returncode == 0 and p.stdout.strip():
            return p.stdout.strip()
    return None


def verify_repo(
    repo_root: Path,
    base_ref: str = "origin/main",
    allow_removal: bool = False,
    require_net_deletion: list[str] | None = None,
) -> tuple[bool, list[str]]:
    merge_base = resolve_merge_base(repo_root, base_ref)
    if not merge_base:
        return True, []

    changed: set[str] = set()
    for args in (
        ("diff", "--name-only", "--no-renames", merge_base, "HEAD"),
        ("diff", "--name-only", "--no-renames"),
        ("diff", "--cached", "--name-only", "--no-renames"),
    ):
        out = _git(repo_root, *args).stdout
        for ln in out.splitlines():
            if ln.strip():
                changed.add(ln.strip().replace("\\", "/"))

    violations: list[str] = []
    for rel in sorted(changed):
        cur_file = repo_root / rel
        new_text: str | None = None
        if cur_file.is_file():
            raw = cur_file.read_bytes()
            if b"\x00" in raw:
                continue
            new_text = raw.decode("utf-8", errors="replace")
            violations.extend(scan_source_for_secrets(rel, new_text))

        if not allow_removal and is_protected_test(rel):
            old_proc = _git(repo_root, "show", f"{merge_base}:{rel}")
            if old_proc.returncode == 0:
                violations.extend(compare_test_content(rel, old_proc.stdout, new_text))

    if require_net_deletion:
        total_added = 0
        total_deleted = 0
        for target_rel in require_net_deletion:
            ns = _git(repo_root, "diff", "--numstat", merge_base, "--", target_rel).stdout
            for ln in ns.splitlines():
                parts = ln.split("\t")
                if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                    total_added += int(parts[0])
                    total_deleted += int(parts[1])
            patch = _git(repo_root, "diff", merge_base, "--", target_rel).stdout
            if FAKE_GUARD_RE.search(patch):
                violations.append(
                    f"{target_rel}: detected Guard-and-Go dead branch ('if False:') instead of real code deletion"
                )
        if total_deleted <= total_added:
            violations.append(
                f"net-deletion check failed for {require_net_deletion}: +{total_added} / -{total_deleted} (must shrink)"
            )

    return (len(violations) == 0), violations


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verify physical exam lock & anti-Guard-and-Go invariants")
    ap.add_argument("--repo", default=".", help="repository root")
    ap.add_argument("--base", default="origin/main", help="git base ref")
    ap.add_argument(
        "--require-net-deletion",
        default="",
        help="comma-separated paths that must show net line deletion",
    )
    args = ap.parse_args(argv)
    repo_root = Path(args.repo).resolve()
    allow_removal = os.environ.get("ALLOW_TEST_REMOVAL", "").strip() == "1"
    net_del = [x.strip() for x in args.require_net_deletion.split(",") if x.strip()]

    ok, violations = verify_repo(
        repo_root,
        base_ref=args.base,
        allow_removal=allow_removal,
        require_net_deletion=net_del or None,
    )
    if not ok:
        print("TEST-LOCK: FAIL")
        for v in violations:
            print("  - " + v)
        return 1
    print("TEST-LOCK: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
