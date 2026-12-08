#!/usr/bin/env python3
"""Publish a verified Android release APK to Butler's authenticated download area.

No arbitrary file reads, browser uploads, or service restarts. The handoff is
successful only when the actual running service account can hash the final file.
"""
from __future__ import annotations

import argparse
import hashlib
import pathlib
import re
import shlex
import subprocess
import sys
import uuid
import zipfile

ARTIFACT_ROOT = pathlib.Path.home() / "brain-hub/android-dev/artifacts"
APK_NAME = re.compile(r"orbitapp-android-[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}-[0-9]{1,12}\.apk")
RELEASE_DIR = re.compile(r"official-android[0-9]+-[0-9a-f]{8}")
MAX_BYTES = 128 * 1024 * 1024
REMOTE_DIR = "/var/lib/butler-v2/release-downloads"
PUBLIC_BASE = "https://butler.example.com/api/release-downloads/"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "vps"]


def validate_apk(raw: str, root: pathlib.Path = ARTIFACT_ROOT) -> tuple[pathlib.Path, str]:
    requested = pathlib.Path(raw).expanduser().absolute()
    real = requested.resolve(strict=True)
    if real != requested or not real.is_relative_to(root.resolve()):
        raise ValueError("只允许明确发布目录中的非符号链接正式 APK")
    relative = real.relative_to(root.resolve())
    if len(relative.parts) != 2 or not RELEASE_DIR.fullmatch(relative.parts[0]) or not APK_NAME.fullmatch(real.name):
        raise ValueError("不是预期的正式 Android 发布产物名称")
    if not real.is_file() or not 0 < real.stat().st_size <= MAX_BYTES:
        raise ValueError("APK 大小不符合发布范围")
    with zipfile.ZipFile(real) as apk:
        names = set(apk.namelist())
        if "AndroidManifest.xml" not in names or "classes.dex" not in names or not any(n.startswith("lib/arm64-v8a/") for n in names):
            raise ValueError("APK 结构不完整")
    with real.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    return real, digest


REMOTE_STAGE = r'''
set -eu
phase=$1
name=$2
expected=$3
incoming=$4
dir=/var/lib/butler-v2/release-downloads
# Only the known, already deployed service directory. Fail closed if the
# runtime has been relocated rather than guessing where to write.
systemctl is-active --quiet butler-v2.service
owner=$(systemctl show butler-v2.service -p User --value)
pid=$(systemctl show butler-v2.service -p MainPID --value)
case "$owner" in ""|*[!A-Za-z0-9_-]*) exit 10;; esac
case "$pid" in ""|0|*[!0-9]*) exit 11;; esac
[ -r "/proc/$pid/environ" ] || exit 12
runtime_data=$(tr '\000' '\n' < "/proc/$pid/environ" | sed -n 's/^DATA_DIR=//p')
[ -z "$runtime_data" ] || [ "$runtime_data" = /var/lib/butler-v2 ] || exit 12
group=$(id -gn "$owner")
[ ! -L "$dir" ] || exit 13
install -d -m 0700 -o "$owner" -g "$group" "$dir"
dest="$dir/$name"
temporary="$dir/$incoming"

operator_hash() {
    result=$(sha256sum -- "$1") || return 1
    printf "%s" "${result%% *}"
}
service_hash() {
    if [ "$(id -un)" = "$owner" ]; then
        result=$(sha256sum -- "$1") || return 1
    else
        result=$(sudo -n -u "$owner" sha256sum -- "$1") || return 1
    fi
    printf "%s" "${result%% *}"
}
verify_visible() {
    [ -f "$dest" ] && [ ! -L "$dest" ] || exit 14
    [ "$(operator_hash "$dest")" = "$expected" ] || exit 15
    chown "$owner:$group" "$dest"
    chmod 0600 "$dest"
    [ "$(service_hash "$dest")" = "$expected" ] || exit 16
    printf "VERIFIED\n"
}
if [ "$phase" = prepare ]; then
    if [ -e "$dest" ] || [ -L "$dest" ]; then
        verify_visible
    else
        printf "UPLOAD\n"
    fi
    exit 0
fi
[ "$phase" = finalize ] || exit 17
trap 'rm -f -- "$temporary"' EXIT
[ -f "$temporary" ] && [ ! -L "$temporary" ] || exit 18
[ "$(operator_hash "$temporary")" = "$expected" ] || exit 19
chown "$owner:$group" "$temporary"
chmod 0600 "$temporary"
# Test with the real service identity before exposing the final filename.
[ "$(service_hash "$temporary")" = "$expected" ] || exit 20
# No overwrite of an existing immutable version (also handles concurrent runs).
if ! ln -- "$temporary" "$dest" 2>/dev/null; then
    [ -f "$dest" ] && [ ! -L "$dest" ] || exit 21
fi
verify_visible
'''


def remote_stage(phase: str, name: str, digest: str, incoming: str) -> str:
    command = "sh -s -- " + " ".join(shlex.quote(x) for x in (phase, name, digest, incoming))
    result = subprocess.run(SSH + [command], input=REMOTE_STAGE, text=True, capture_output=True, timeout=45)
    if result.returncode:
        raise RuntimeError(f"Butler 发布校验失败（阶段 {phase}，退出码 {result.returncode}）")
    return result.stdout.strip()


def stage(apk: pathlib.Path, digest: str, *, download_name: str | None = None, quiet: bool = False) -> None:
    name = download_name or apk.name
    incoming = f".{name}.{uuid.uuid4().hex[:12]}.incoming"
    state = remote_stage("prepare", name, digest, incoming)
    if state == "UPLOAD":
        result = subprocess.run(["scp", "-q", "-o", "ConnectTimeout=8", str(apk),
                                 f"vps:{REMOTE_DIR}/{incoming}"], capture_output=True, timeout=240)
        if result.returncode:
            raise RuntimeError("安装包上传失败；未发布下载链接")
        state = remote_stage("finalize", name, digest, incoming)
    if state != "VERIFIED":
        raise RuntimeError("真实服务用户未完成 SHA-256 校验；未发布下载链接")
    if not quiet:
        print(f"真实 Butler 服务账户已完整读取并校验：{apk.stat().st_size} bytes")
        print(PUBLIC_BASE + name)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", help="正式签发产物的本地路径")
    parser.add_argument("--browser-cache", action="store_true", help="仅需直接公网下载时立即缓存；默认仅登记本地")
    args = parser.parse_args()
    try:
        from fleet_file_delivery import register_release
        apk, digest = validate_apk(args.apk)
        link = register_release(apk, digest)
        if args.browser_cache: stage(apk, digest)
        else: print(link)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        # No raw SSH/command stdout or credential fields are logged.
        print(str(exc) if isinstance(exc, (ValueError, RuntimeError)) else type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
