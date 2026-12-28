#!/usr/bin/env python3
"""Pre-PR & CI verification gate for the public Butler repository.

Runs:
1. LF line-ending verification on changed text files;
2. Test lock & secret leak scan (tools/verify_test_lock.py);
3. The decision-core unit suite (core/tests/test_*.py);
4. The logic page's scenes against core/decide.py (tools/build_logic_scenes.py --check);
5. The showcase check (scripts/check-showcase.mjs, read-only).

The last line is always "PRE-PR-CHECK: PASS" or "PRE-PR-CHECK: FAIL ...".
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BINARY_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".icns", ".pdf", ".zip",
    ".gz", ".tar", ".bz2", ".xz", ".ttf", ".woff", ".woff2", ".mp4", ".mov",
    ".p12", ".crt", ".cer", ".apk", ".ipa", ".dmg", ".exe", ".msi", ".bin",
})

PYTHON_DISCOVER_DIRS = (
    ("core/tests", "test_*.py"),
)


def _tail(text: str, max_lines: int = 20) -> str:
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    if len(lines) <= max_lines:
        return "\n".join(lines)
    return "\n".join(lines[-max_lines:])


def _run(cmd: list[str], cwd: Path, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )


def detect_repo_root(repo_arg: str | None = None) -> Path:
    if repo_arg:
        return Path(repo_arg).resolve()
    proc = _run(["git", "rev-parse", "--show-toplevel"], Path.cwd())
    if proc.returncode == 0 and proc.stdout.strip():
        return Path(proc.stdout.strip()).resolve()
    return Path(__file__).resolve().parents[1]


def collect_changed_files(repo_root: Path, base_ref: str) -> list[str]:
    merge_base = ""
    for candidate in (base_ref, "HEAD~1", "HEAD"):
        proc = _run(["git", "-C", str(repo_root), "merge-base", candidate, "HEAD"], repo_root)
        if proc.returncode == 0 and proc.stdout.strip():
            merge_base = proc.stdout.strip()
            break
    if not merge_base:
        return []
    changed: set[str] = set()
    for args in (
        ["diff", "-z", "--no-renames", "--name-only", merge_base, "HEAD"],
        ["diff", "-z", "--no-renames", "--name-only"],
        ["ls-files", "-z", "--others", "--exclude-standard"],
    ):
        out = _run(["git", "-C", str(repo_root), *args], repo_root).stdout
        for raw in out.split("\x00"):
            if raw:
                changed.add(raw.replace("\\", "/"))
    return sorted(changed)


def check_crlf(repo_root: Path, changed: list[str]) -> tuple[bool, str]:
    bad: list[str] = []
    for rel in changed:
        path = repo_root / rel
        if not path.is_file() or path.suffix.lower() in BINARY_SUFFIXES:
            continue
        data = path.read_bytes()
        if b"\x00" in data:
            continue
        if b"\r\n" in data:
            bad.append(rel)
    if bad:
        return False, "CRLF line endings found (this repo uses LF):\n" + "\n".join(bad)
    return True, ""


def run_test_lock(repo_root: Path, base_ref: str) -> tuple[bool, str, float]:
    lock_script = repo_root / "tools" / "verify_test_lock.py"
    if not lock_script.is_file():
        return True, "verify_test_lock.py not present", 0.0
    started = time.monotonic()
    proc = _run([sys.executable, str(lock_script), "--repo", str(repo_root), "--base", base_ref], repo_root)
    elapsed = time.monotonic() - started
    if proc.returncode != 0:
        return False, _tail((proc.stdout or "") + "\n" + (proc.stderr or "")), elapsed
    return True, "TEST-LOCK: PASS", elapsed


def run_python_discover(repo_root: Path, rel_dir: str, pattern: str) -> tuple[bool, str, float]:
    target_dir = repo_root / rel_dir
    if not target_dir.is_dir():
        return False, f"missing {rel_dir}", 0.0
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="butler-test-state-") as tmp_state:
        proc = _run(
            [sys.executable, "-m", "unittest", "discover", "-s", rel_dir, "-p", pattern],
            repo_root,
            extra_env={
                "PYTHONDONTWRITEBYTECODE": "1",
                "DISPATCH_NO_DEVICES": "1",
                "DISPATCH_SHADOW_STATE": tmp_state,
                "DISPATCH_SHADOW_OUT": tmp_state,
            },
        )
    elapsed = time.monotonic() - started
    if proc.returncode != 0:
        detail = _tail((proc.stdout or "") + "\n" + (proc.stderr or ""))
        return False, detail or f"exit code {proc.returncode}", elapsed
    return True, f"{rel_dir} OK", elapsed


def run_node_checks(repo_root: Path) -> tuple[bool, str, float]:
    node = shutil.which("node")
    if not node:
        return False, "node not installed", 0.0
    started = time.monotonic()
    proc = _run([node, "scripts/check-showcase.mjs"], repo_root)
    if proc.returncode != 0:
        return False, "node scripts/check-showcase.mjs failed:\n" + _tail((proc.stdout or "") + "\n" + (proc.stderr or "")), time.monotonic() - started
    return True, "showcase OK", time.monotonic() - started


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Butler public repository PR & CI verification gate")
    parser.add_argument("--repo", help="repository root (default: autodetect)")
    parser.add_argument("--base", default="origin/main", help="comparison base ref")
    args = parser.parse_args(argv)
    repo_root = detect_repo_root(args.repo)

    changed = collect_changed_files(repo_root, args.base)
    failures: list[str] = []

    ok, detail = check_crlf(repo_root, changed)
    print(("PASS" if ok else "FAIL"), "crlf", f"{len(changed)} changed file(s)")
    if not ok:
        failures.append("crlf")
        for line in detail.splitlines():
            print("  " + line)

    ok, detail, elapsed = run_test_lock(repo_root, args.base)
    print(("PASS" if ok else "FAIL"), "test-lock", f"{elapsed:.2f}s")
    if not ok:
        failures.append("test-lock")
        for line in detail.splitlines():
            print("  " + line)

    for rel_dir, pat in PYTHON_DISCOVER_DIRS:
        ok, detail, elapsed = run_python_discover(repo_root, rel_dir, pat)
        print(("PASS" if ok else "FAIL"), f"py-suite({rel_dir})", f"{elapsed:.2f}s")
        if not ok:
            failures.append(rel_dir)
            for line in detail.splitlines():
                print("  " + line)

    proc = _run([sys.executable, "-B", "tools/build_logic_scenes.py", "--check"], repo_root)
    print(("PASS" if proc.returncode == 0 else "FAIL"), "logic-scenes")
    if proc.returncode != 0:
        failures.append("logic-scenes")
        for line in _tail((proc.stdout or "") + "\n" + (proc.stderr or "")).splitlines():
            print("  " + line)

    ok, detail, elapsed = run_node_checks(repo_root)
    print(("PASS" if ok else "FAIL"), "node-suite(showcase)", f"{elapsed:.2f}s")
    if not ok:
        failures.append("node-suite")
        for line in detail.splitlines():
            print("  " + line)

    if failures:
        print("PRE-PR-CHECK: FAIL " + ", ".join(failures))
        return 1
    print("PRE-PR-CHECK: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
