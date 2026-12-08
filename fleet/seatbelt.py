#!/usr/bin/env python3
"""Zero-image kernel process sandbox for local coding & verification agents.

Clean-room absorption of the local filesystem-isolation architecture popularized by
`mattpocock/sandcastle` (MIT): wraps untrusted or semi-autonomous CLI commands in
macOS Apple Seatbelt (`/usr/bin/sandbox-exec`) or Linux Bubblewrap (`bwrap`) with
zero container image build and ~0ms startup overhead.

Guarantees enforced at OS kernel level:
1. Secret Vault Blackout: `~/.ssh`, `~/.gnupg`, `~/.aws`, `~/Library/Keychains`,
   `~/.config/butler*`, `~/.multica`, and board/ingest secret files are unreadable
   and unwritable (`EPERM`).
2. Worktree Write Confinement: writes inside `$HOME` are denied everywhere except
   the explicitly authorized `worktree` (and optional `extra_write` paths), while
   `/tmp`, `/private/tmp`, and `/var/folders` scratch dirs remain writable.
3. Optional Network Airgap (`allow_network=False`): blocks all outbound/inbound IP
   network sockets for pure offline unit-test and static-verification runs (Unix
   domain IPC sockets remain allowed for local runtime operation).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SANDBOX_EXEC = "/usr/bin/sandbox-exec"

DEFAULT_SECRET_REL_PATHS = (
    ".ssh",
    ".gnupg",
    ".aws",
    ".kube",
    "Library/Keychains",
    ".config/butler",
    ".config/butler-sync",
    ".local/state/ai-channel-board-key",
    ".netrc",
)


def _sbpl_quote(path_str: str) -> str:
    escaped = path_str.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _resolved_variants(p: Path) -> list[str]:
    """Return both lexical absolute path and realpath (e.g. /tmp vs /private/tmp on macOS)."""
    raw = str(p.expanduser().absolute())
    real = str(p.expanduser().resolve())
    out = [raw]
    if real != raw:
        out.append(real)
    return out


def build_seatbelt_profile(
    worktree: Path | str,
    *,
    home: Path | str | None = None,
    extra_write: tuple[Path | str, ...] | list[Path | str] = (),
    extra_deny_read: tuple[Path | str, ...] | list[Path | str] = (),
    allow_network: bool = True,
) -> str:
    """Compile a macOS Seatbelt SBPL profile confining writes to `worktree` and masking secrets."""
    home_path = Path(home).expanduser() if home else Path.home()
    wt_path = Path(worktree).expanduser()

    lines = [
        "(version 1)",
        "(allow default)",
    ]

    if not allow_network:
        lines.append("(deny network-outbound (remote ip))")
        lines.append("(deny network-inbound (local ip))")

    # 1. Scratch temp roots remain writable globally; then lock down $HOME writes;
    #    then carve out ONLY the authorized `worktree` (+ explicit `extra_write` dirs).
    scratch_targets = [
        Path("/tmp"),
        Path("/private/tmp"),
        Path("/var/folders"),
        Path("/private/var/folders"),
    ]
    tmpdir_env = os.environ.get("TMPDIR")
    if tmpdir_env:
        scratch_targets.append(Path(tmpdir_env))

    seen_scratch: set[str] = set()
    for st in scratch_targets:
        for variant in _resolved_variants(st):
            if variant not in seen_scratch:
                seen_scratch.add(variant)
                lines.append(f"(allow file-write* (subpath {_sbpl_quote(variant)}))")

    for h_var in _resolved_variants(home_path):
        lines.append(f"(deny file-write* (subpath {_sbpl_quote(h_var)}))")

    seen_w: set[str] = set()
    for target in [wt_path, *(Path(x).expanduser() for x in extra_write)]:
        for variant in _resolved_variants(target):
            if variant not in seen_w:
                seen_w.add(variant)
                lines.append(f"(allow file-write* (subpath {_sbpl_quote(variant)}))")

    # 2. Hard-deny BOTH read and write on sensitive credential paths last (highest precedence!).
    secret_paths = [home_path / rel for rel in DEFAULT_SECRET_REL_PATHS] + [
        Path(x).expanduser() for x in extra_deny_read
    ]
    seen_s: set[str] = set()
    for sp in secret_paths:
        for variant in _resolved_variants(sp):
            if variant not in seen_s:
                seen_s.add(variant)
                lines.append(f"(deny file-read* file-write* (subpath {_sbpl_quote(variant)}))")
                lines.append(f"(deny file-read* file-write* (literal {_sbpl_quote(variant)}))")

    return "\n".join(lines) + "\n"


def can_use_seatbelt() -> bool:
    """Return True when `/usr/bin/sandbox-exec` exists and is not blocked by outer Seatbelt nesting."""
    if sys.platform != "darwin" or not os.path.isfile(SANDBOX_EXEC) or not os.access(SANDBOX_EXEC, os.X_OK):
        return False
    try:
        probe = subprocess.run(
            [SANDBOX_EXEC, "-p", "(version 1)\n(allow default)\n", "/usr/bin/true"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=3,
        )
        return probe.returncode == 0
    except OSError:
        return False


def build_bwrap_argv(
    cmd: list[str],
    worktree: Path | str,
    *,
    home: Path | str | None = None,
    extra_write: tuple[Path | str, ...] | list[Path | str] = (),
    extra_deny_read: tuple[Path | str, ...] | list[Path | str] = (),
    allow_network: bool = True,
) -> list[str]:
    """Build Linux Bubblewrap (`bwrap`) argv with equivalent $HOME read-only + secret tmpfs masking."""
    bwrap = shutil.which("bwrap") or "bwrap"
    home_path = Path(home).expanduser().resolve() if home else Path.home().resolve()
    wt_path = Path(worktree).expanduser().resolve()

    argv = [
        bwrap,
        "--die-with-parent",
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",
    ]
    if not allow_network:
        argv.append("--unshare-net")

    for target in [wt_path, *(Path(x).expanduser().resolve() for x in extra_write)]:
        if target.exists():
            argv.extend(["--bind", str(target), str(target)])

    secret_paths = [home_path / rel for rel in DEFAULT_SECRET_REL_PATHS] + [
        Path(x).expanduser().resolve() for x in extra_deny_read
    ]
    for sp in secret_paths:
        if sp.is_dir():
            argv.extend(["--tmpfs", str(sp)])
        elif sp.is_file():
            argv.extend(["--ro-bind", "/dev/null", str(sp)])

    argv.extend(["--", *cmd])
    return argv


def run_sandboxed(
    cmd: list[str],
    worktree: Path | str,
    *,
    home: Path | str | None = None,
    extra_write: tuple[Path | str, ...] | list[Path | str] = (),
    extra_deny_read: tuple[Path | str, ...] | list[Path | str] = (),
    allow_network: bool = True,
    timeout: int = 300,
    require_sandbox: bool = False,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Execute `cmd` inside Seatbelt (macOS) or Bubblewrap (Linux), confined to `worktree`."""
    wt = Path(worktree).expanduser().resolve()
    wt.mkdir(parents=True, exist_ok=True)

    if can_use_seatbelt():
        profile = build_seatbelt_profile(
            wt,
            home=home,
            extra_write=extra_write,
            extra_deny_read=extra_deny_read,
            allow_network=allow_network,
        )
        full_cmd = [SANDBOX_EXEC, "-p", profile, *cmd]
    elif sys.platform.startswith("linux") and shutil.which("bwrap"):
        full_cmd = build_bwrap_argv(
            cmd,
            wt,
            home=home,
            extra_write=extra_write,
            extra_deny_read=extra_deny_read,
            allow_network=allow_network,
        )
    else:
        if require_sandbox:
            raise RuntimeError("No supported kernel sandbox (Seatbelt / bwrap) available on this host")
        full_cmd = list(cmd)

    return subprocess.run(
        full_cmd,
        cwd=str(wt),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run a command inside Butler's zero-image kernel sandbox")
    ap.add_argument("--worktree", required=True, help="authorized writable worktree directory")
    ap.add_argument("--no-network", action="store_true", help="block IP network access")
    ap.add_argument("--print-profile", action="store_true", help="print compiled Seatbelt profile and exit")
    ap.add_argument("cmd", nargs=argparse.REMAINDER, help="command after '--'")
    args = ap.parse_args(argv)

    if args.print_profile:
        print(build_seatbelt_profile(args.worktree, allow_network=not args.no_network), end="")
        return 0

    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print(json.dumps({"error": "missing command after --"}), file=sys.stderr)
        return 2

    res = run_sandboxed(cmd, args.worktree, allow_network=not args.no_network)
    if res.stdout:
        sys.stdout.write(res.stdout)
    if res.stderr:
        sys.stderr.write(res.stderr)
    return res.returncode


if __name__ == "__main__":
    sys.exit(main())
