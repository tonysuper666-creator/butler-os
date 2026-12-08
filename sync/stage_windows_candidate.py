#!/usr/bin/env python3
"""Stage a QA-verified Windows MSI from the local release gate for private download.

Requires the SHA-256 recorded by QA. Does not publish or sign an OTA release.
"""
import argparse
import hashlib
import pathlib
import re
import subprocess
import sys

from stage_android_release import stage

ROOT = pathlib.Path.home() / '.orbitapp-root/release-gate/candidates'
NAME = re.compile(r'OrbitApp-([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4})-(x64|arm64)\.msi')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('msi')
    parser.add_argument('sha256', help='QA-recorded SHA-256')
    parser.add_argument("--browser-cache", action="store_true", help="仅需直接公网下载时立即缓存；默认仅登记本地")
    args = parser.parse_args()
    try:
        p = pathlib.Path(args.msi).expanduser().absolute()
        real = p.resolve(strict=True)
        relative = real.relative_to(ROOT.resolve(strict=True))
        match = NAME.fullmatch(p.name)
        if (real != p or not match or len(relative.parts) != 3 or
                not re.fullmatch(r'win-[0-9.]+-[0-9a-f]{6,40}', relative.parts[0]) or
                relative.parts[1] != match[2] or not p.is_file() or not 8 < p.stat().st_size <= 256 * 1024**2):
            raise ValueError('安装包不在指定 Windows 候选目录或格式不符')
        with p.open('rb') as f:
            if f.read(8) != bytes.fromhex('d0cf11e0a1b11ae1'):
                raise ValueError('MSI 文件头错误')
            f.seek(0)
            digest = hashlib.file_digest(f, 'sha256').hexdigest()
        if digest != args.sha256.lower() or not re.fullmatch('[0-9a-f]{64}', digest):
            raise ValueError('QA 摘要核对未通过')
        from fleet_file_delivery import register_release
        name = f'orbitapp-windows-{match[1]}-{match[2]}.msi'
        link = register_release(p, digest, name)
        if args.browser_cache: stage(p, digest, download_name=name)
        else: print(link)
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        print('Windows 安装包校验或交付失败；不返回下载链接', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
