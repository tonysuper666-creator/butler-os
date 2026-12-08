#!/usr/bin/env python3
"""Fleet delivery dataplane. A trusted Studio worker transfers approved artifacts
without a new listener or VPS relay. The VPS only sees queue metadata, unless
the authenticated owner explicitly chooses a browser download.
"""
from __future__ import annotations
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import uuid

HOME = Path.home()
ROOT = HOME / 'brain-hub/file-delivery'
HOSTS = {'studio', 'oldmbp', 'newmbp', 'winbox', 'tonii', 'zenbook'}
WINDOWS = {'winbox', 'tonii', 'zenbook'}
RELEASE = re.compile(r'orbitapp-(?:android-\d{1,4}\.\d{1,4}\.\d{1,4}-\d{1,12}\.apk|windows-\d{1,4}\.\d{1,4}\.\d{1,4}-(?:x64|arm64)\.msi)')
JOB = re.compile(r'fl_[a-z0-9]+_[a-f0-9]+')
MAX_DIRECT = 1024**3
MAX_BROWSER = 256*1024**2
SSH = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=6']


def private_dir(p):
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    if p.is_symlink() or not p.is_dir(): raise ValueError('文件目录不可用')
    p.chmod(0o700)
    return p


def sha(p):
    with p.open('rb') as f: return hashlib.file_digest(f, 'sha256').hexdigest()


def register_release(p, digest, name=None):
    """Call only after the platform's build/QA validation has passed."""
    p = Path(p).absolute(); name = name or p.name
    if not RELEASE.fullmatch(name) or p != p.resolve(strict=True) or not p.is_file() or sha(p) != digest:
        raise ValueError('发布包注册校验失败')
    private_dir(ROOT); root = private_dir(ROOT / 'releases'); record = root / (name + '.json')
    if record.exists():
        old = json.loads(record.read_text())
        if old.get('sha256') != digest: raise ValueError('禁止覆盖同名不同内容的发布包')
    data = {'name': name, 'path': str(p), 'sha256': digest, 'bytes': p.stat().st_size}
    fd, tmp = tempfile.mkstemp(prefix='.register-', dir=root)
    try:
        with os.fdopen(fd, 'w') as f: json.dump(data, f, ensure_ascii=False)
        try: os.link(tmp, record)
        except FileExistsError:
            old = json.loads(record.read_text())
            if old.get('sha256') != digest: raise ValueError('禁止覆盖同名不同内容的发布包')
            # Only identical content may refresh its local source location.
            os.replace(tmp, record)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
    return 'https://butler.example.com/api/files/choose/' + name


def read_release(name):
    if not RELEASE.fullmatch(name): raise ValueError('无效发布包名称')
    record = ROOT / 'releases' / (name + '.json')
    if not record.is_file() or record.is_symlink(): raise ValueError('此发布包未登记到 Studio 本地分发目录')
    d = json.loads(record.read_text()); p = Path(d['path'])
    if p != p.resolve(strict=True) or not p.is_file() or p.stat().st_size != d['bytes'] or sha(p) != d['sha256']:
        raise ValueError('发布包已变化，须重新验证')
    return p, name, 'studio'


def safe_name(n):
    n = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', '_', n).strip(' .')
    if not n or len(n) > 145 or re.fullmatch(r'(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', n, re.I):
        raise ValueError('文件名不适合目标设备')
    return n


def route_type(host):
    if host == 'studio': return 'same-host'
    try:
        out = subprocess.run(['ssh','-G',host],capture_output=True,text=True,timeout=3,check=True).stdout
        target = next(x.split(' ',1)[1] for x in out.splitlines() if x.startswith('hostname '))
        addr=ipaddress.ip_address(target)
        if addr.version==4 and addr in ipaddress.ip_network('100.64.0.0/10'):
            cmd=shutil.which('tailscale') or '/Applications/Tailscale.app/Contents/MacOS/Tailscale'
            d=json.loads(subprocess.run([cmd,'status','--json'],capture_output=True,text=True,timeout=4,check=True).stdout)
            peer=next((p for p in (d.get('Peer') or {}).values() if target in p.get('TailscaleIPs',[])),{})
            ep=peer.get('CurAddr','')
            if ep:
                a=ipaddress.ip_address(ep.rsplit(':',1)[0].strip('[]'))
                return 'lan' if a.is_private else 'tailscale-direct'
            if peer.get('Relay'): return 'tailscale-relay'
        if addr.is_private: return 'lan'
    except Exception: pass
    return 'ssh'


def call_mac(host, code, payload):
    r=subprocess.run(SSH+[host,'python3 -c '+shlex.quote(code)],input=json.dumps(payload,ensure_ascii=False),capture_output=True,text=True,timeout=30)
    if r.returncode: raise ValueError('目标 Mac 目录或校验不可用')
    return json.loads(r.stdout)


def call_windows(host, code, payload):
    v=base64.b64encode(json.dumps(payload,ensure_ascii=False).encode()).decode()
    script="$ErrorActionPreference='Stop';$x=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('"+v+"'))|ConvertFrom-Json;"+code
    enc=base64.b64encode(script.encode('utf-16le')).decode()
    r=subprocess.run(SSH+[host,'powershell','-NoProfile','-NonInteractive','-EncodedCommand',enc],capture_output=True,timeout=30)
    if r.returncode: raise ValueError('目标 Windows 目录或校验不可用')
    # All output fields that could contain non-ASCII paths/names use base64.
    return json.loads(r.stdout.decode('gbk',errors='strict'))


MAC_DEST = r'''
import sys,pathlib,json,hashlib,base64,os
x=json.load(sys.stdin); d=pathlib.Path.home()/('Desktop' if x['folder']=='desktop' else 'Downloads')
if not d.is_dir() or d.is_symlink():sys.exit(2)
def h(p):
 if not p.is_file() or p.is_symlink():return ''
 z=hashlib.sha256()
 with p.open('rb') as f:
  for chunk in iter(lambda:f.read(1024*1024),b''):z.update(chunk)
 return z.hexdigest()
def b(p):return base64.b64encode(str(p).encode()).decode()
name=x['name']; p=d/name
if p.exists() or p.is_symlink():
 if h(p)==x['sha']:print(json.dumps({'done':True,'nameB64':b(p.name)}));sys.exit(0)
 p=d/(p.stem+'-'+x['sha'][:8]+p.suffix)
 if p.exists() or p.is_symlink():
  if h(p)==x['sha']:print(json.dumps({'done':True,'nameB64':b(p.name)}));sys.exit(0)
  sys.exit(3)
s=d/x['temp']
if x['phase']=='prepare':
 if s.exists() or s.is_symlink():sys.exit(3)
 print(json.dumps({'done':False,'pathB64':b(s)}))
else:
 if h(s)!=x['sha']:sys.exit(4)
 os.link(s,p);s.unlink()
 if h(p)!=x['sha']:sys.exit(5)
 print(json.dumps({'done':True,'nameB64':b(p.name)}))
'''
WINDOWS_DEST = r'''
$u=(Get-CimInstance Win32_ComputerSystem).UserName
if($u -ne [Security.Principal.WindowsIdentity]::GetCurrent().Name){exit 2}
$d=if($x.folder -eq 'desktop'){[Environment]::GetFolderPath('DesktopDirectory')}else{Join-Path $env:USERPROFILE 'Downloads'}
if(!$d -or !(Test-Path -LiteralPath $d -PathType Container)){exit 2}
function Hash-DeliveryFile($p){if(!(Test-Path -LiteralPath $p -PathType Leaf)){return ''};$o=Get-Item -LiteralPath $p -Force;if(($o.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0){return ''};return (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant()}
function Encode-DeliveryString($z){[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($z))}
$p=Join-Path $d $x.name
if(Test-Path -LiteralPath $p){
 if((Hash-DeliveryFile $p) -eq $x.sha){@{done=$true;nameB64=(Encode-DeliveryString ([IO.Path]::GetFileName($p)))}|ConvertTo-Json -Compress;exit 0}
 $p=Join-Path $d ([IO.Path]::GetFileNameWithoutExtension($p)+'-'+$x.sha.Substring(0,8)+[IO.Path]::GetExtension($p))
 if(Test-Path -LiteralPath $p){if((Hash-DeliveryFile $p) -eq $x.sha){@{done=$true;nameB64=(Encode-DeliveryString ([IO.Path]::GetFileName($p)))}|ConvertTo-Json -Compress;exit 0};exit 3}
}
$s=Join-Path $d $x.temp
if($x.phase -eq 'prepare'){
 if(Test-Path -LiteralPath $s){exit 3};@{done=$false;pathB64=(Encode-DeliveryString $s)}|ConvertTo-Json -Compress
}else{
 if((Hash-DeliveryFile $s) -ne $x.sha){exit 4};[IO.File]::Move($s,$p);if((Hash-DeliveryFile $p) -ne $x.sha){exit 5};@{done=$true;nameB64=(Encode-DeliveryString ([IO.Path]::GetFileName($p)))}|ConvertTo-Json -Compress
}
'''


def decode(v): return base64.b64decode(v, validate=True).decode('utf-8')


def local_dest(p, name, digest, folder):
    d=HOME/('Desktop' if folder=='desktop' else 'Downloads')
    if not d.is_dir() or d.is_symlink(): raise ValueError('本机目标目录不可用')
    dest=d/name
    if dest.exists() or dest.is_symlink():
        if dest.is_file() and not dest.is_symlink() and sha(dest)==digest:return dest.name
        dest=d/(dest.stem+'-'+digest[:8]+dest.suffix)
        if dest.exists() or dest.is_symlink():
            if dest.is_file() and not dest.is_symlink() and sha(dest)==digest:return dest.name
            raise ValueError('目标存在不同文件，未覆盖')
    fd,tmp=tempfile.mkstemp(prefix='.butler-receive-',dir=d); os.close(fd); tmp=Path(tmp)
    try:
        shutil.copyfile(p,tmp)
        if sha(tmp)!=digest:raise ValueError('目标文件校验失败')
        os.link(tmp,dest)
        return dest.name
    finally:tmp.unlink(missing_ok=True)


def deliver_to_host(p, name, digest, host, folder):
    if host not in HOSTS or folder not in {'desktop','downloads'}:raise ValueError('目标设备不受支持')
    if host=='studio': return local_dest(p,name,digest,folder),'same-host'
    temp='.butler-'+uuid.uuid4().hex+'.incoming'
    payload={'name':name,'sha':digest,'folder':folder,'temp':temp,'phase':'prepare'}
    run=call_windows if host in WINDOWS else call_mac; code=WINDOWS_DEST if host in WINDOWS else MAC_DEST
    result=run(host,code,payload)
    if result.get('done'):return decode(result['nameB64']),route_type(host)
    remote=decode(result['pathB64']).replace('\\','/')
    if not remote.endswith('/'+temp):raise ValueError('无效接收位置')
    try:
        r=subprocess.run(['scp','-q','-o','BatchMode=yes','-o','ConnectTimeout=6',str(p),host+':'+remote],capture_output=True,timeout=420)
        if r.returncode:raise ValueError('设备传输未完成；可重试或选择浏览器下载')
        payload['phase']='finalize'; result=run(host,code,payload)
        if not result.get('done'):raise ValueError('设备完整性校验未通过')
        return decode(result['nameB64']),route_type(host)
    finally:
        # Remove only our exact randomly named staging file, never other user data.
        try:
            if host in WINDOWS:
                call_windows(host, r"$d=if($x.folder -eq 'desktop'){[Environment]::GetFolderPath('DesktopDirectory')}else{Join-Path $env:USERPROFILE 'Downloads'};$p=Join-Path $d $x.temp;if(Test-Path -LiteralPath $p -PathType Leaf){Remove-Item -LiteralPath $p -Force};@{ok=$true}|ConvertTo-Json -Compress",payload)
            else:call_mac(host,"import json,sys,pathlib;x=json.load(sys.stdin);p=pathlib.Path.home()/('Desktop' if x['folder']=='desktop' else 'Downloads')/x['temp'];p.unlink(missing_ok=True);print('{\"ok\":true}')",payload)
        except Exception:pass


def audit(result):
    try:
        root=private_dir(ROOT);p=root/'audit.jsonl'
        # No source paths, network addresses, commands or credentials in logs.
        fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_APPEND|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'a') as f:f.write(json.dumps(result,ensure_ascii=False,separators=(',',':'))+'\n')
    except OSError:pass


def run_job(task, resolve_source):
    rid=str(task.get('id','')); target=str(task.get('target','')); folder=str(task.get('folder','desktop'))
    if not JOB.fullmatch(rid) or target not in HOSTS|{'browser'} or folder not in {'desktop','downloads'}: raise ValueError('无效传输任务')
    started=time.monotonic(); result={'id':rid,'target':target,'folder':folder,'ok':False}
    try:
        with tempfile.TemporaryDirectory(prefix='butler-file-') as td:
            if task.get('release'):p,name,src=read_release(str(task['release']))
            else:p,name,src=resolve_source(str(task.get('path','')),Path(td))
            name=safe_name(name); size=p.stat().st_size
            if not 0<size<=MAX_DIRECT:raise ValueError('文件为空或超过 1 GiB 分发上限')
            digest=sha(p)
            if target=='browser':
                if size>MAX_BROWSER:raise ValueError('超过公网兜底 256 MiB 上限，请直接传到设备')
                from stage_android_release import stage
                stage(p,digest,download_name=name if task.get('release') else 'artifact-'+rid+'.bin',quiet=True)
                route='vps'
            else:
                # Match the existing Windows desktop installer naming, avoiding a
                # second copy of the already delivered exact release.
                if target in WINDOWS and task.get('release') and name.startswith('orbitapp-windows-'):
                    name='OrbitApp-'+name.removeprefix('orbitapp-windows-')
                name,route=deliver_to_host(p,name,digest,target,folder)
            result.update(ok=True,name=name,bytes=size,sha256=digest,route=route,source=src,sourceRoute=route_type(src))
    except Exception as e:
        result['error']=str(e) if isinstance(e,ValueError) else '文件分发失败（'+type(e).__name__+'）'
    result['elapsedMs']=round((time.monotonic()-started)*1000);result['at']=int(time.time())
    audit(result)
    return result


if __name__ == '__main__':
    import argparse
    from file_delivery_worker import resolve_direct
    cli=argparse.ArgumentParser(description='Butler: 只向明确授权的设备直传项目产物（不走公网 VPS）')
    source=cli.add_mutually_exclusive_group(required=True)
    source.add_argument('--release');source.add_argument('--path')
    cli.add_argument('--target',required=True,choices=sorted(HOSTS));cli.add_argument('--folder',choices=['desktop','downloads'],default='desktop')
    a=cli.parse_args()
    job={'id':'fl_'+format(int(time.time()),'x')+'_'+uuid.uuid4().hex[:12],'release':a.release,'path':a.path,'target':a.target,'folder':a.folder}
    r=run_job(job,resolve_direct)
    print(json.dumps(r,ensure_ascii=False));raise SystemExit(0 if r['ok'] else 1)
