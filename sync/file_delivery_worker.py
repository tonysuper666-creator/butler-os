#!/usr/bin/env python3
"""Single-owner file delivery worker. No AI invocations; only referenced project artifacts."""
from __future__ import annotations
import base64, concurrent.futures, json, os, pathlib, re, shlex, subprocess, sys, time, urllib.parse, urllib.request
sys.path.insert(0, str(pathlib.Path.home()/"brain-hub"))
from relay_common import BUTLER_BASE, _hmac_headers, redact

HOME=pathlib.Path.home()
MAX_BYTES=16*1024*1024
# Only generated or explicitly registered artifacts. Source repositories, personal folders,
# system data and shared chat logs are not general-purpose file servers.
TEXT={'.md','.txt','.csv','.html','.htm','.svg'}
ARTIFACTS={'.pdf','.png','.jpg','.jpeg','.webp','.gif','.docx','.xlsx','.pptx'}
EXTENSIONS=TEXT|ARTIFACTS
DENIED=re.compile(r'(?:secret|password|credential|cookie|private[_-]?key|keychain|\.env|auth(?:orization)?|token)',re.I)
SAFE_TOKEN_NAMES=set()
MAC_ROOTS={
 'newmbp':['/Users/dev_laptop/.gemini/antigravity/scratch/writing-lab/projects','/Users/dev_laptop/shared-chats/artifacts'],
 'oldmbp':['/Users/dev_host/shared-chats/artifacts'],
}
WINDOWS_ROOTS={'winbox':['D:/agent/artifacts'],'zenbook':['C:/agent/artifacts']}
LOCAL_ROOTS=[HOME/'dev/butler-panel/public/proto',HOME/'brain-hub/android-dev/artifacts',HOME/'brain-hub/uploads',HOME/'brain-hub/scratch/brainstorm-out',HOME/'shared-chats/artifacts']
# Already-deployed public frontend sources that appeared as explicit clickable links.
LOCAL_EXACT={HOME/'dev/butler-panel/public'/x for x in ['app.js','app.css','index.html','proto/map-control.js','proto/map-control.css','proto/brainstorm-18.js','proto/brainstorm-18.css','proto/brainstorm-18-data.js']}

def normalize(raw: str) -> str:
    p=re.sub(r'#L\d+(?:-L?\d+)?$','',str(raw).strip(),flags=re.I)
    if p.lower().startswith('file://'):
        u=urllib.parse.urlsplit(p)
        if u.netloc not in ('','localhost'):raise ValueError('不支持网络文件地址')
        p=u.path
    p=urllib.parse.unquote(p).replace('\\','/')
    if re.match(r'^/[A-Za-z]:/',p):p=p[1:]
    if not p or len(p)>600 or any(ord(x)<32 for x in p) or '..' in p.split('/') or not re.match(r'^(?:/|~/|[A-Za-z]:/)',p):raise ValueError('文件路径不受支持')
    return p

def allowed_parts(parts):
    return all(not s.startswith('.') and (not DENIED.search(s) or s in SAFE_TOKEN_NAMES) for s in parts)

def checked_local(p: pathlib.Path, limit=MAX_BYTES):
    # Check lexical roots before touching filesystem; re-check real path to exclude symlink escapes.
    p=p.expanduser();roots=[r for r in LOCAL_ROOTS if p.is_relative_to(r)]
    if not roots and p not in LOCAL_EXACT:raise ValueError('文件不在允许的项目产物目录')
    real=p.resolve(strict=True)
    valid=any(real.is_relative_to(r.resolve()) and allowed_parts(real.relative_to(r.resolve()).parts) and allowed_parts(p.relative_to(r).parts) for r in roots)
    if not valid and not (p in LOCAL_EXACT and real==p):raise ValueError('文件不在允许的项目产物目录')
    if not real.is_file() or (real.suffix.lower() not in EXTENSIONS and real not in LOCAL_EXACT):raise ValueError('不支持该文件类型')
    if real.stat().st_size>limit:raise ValueError('文件超过当前分发大小上限')
    return real

def read_local(p: pathlib.Path):
    real=checked_local(p)
    with real.open('rb') as f: data=f.read(MAX_BYTES+1)
    if len(data)>MAX_BYTES:raise ValueError('文件超过预览上限')
    return data

# A fixed read-only peer probe, never interpolating a clicked path into shell code.
# The peer independently validates resolved path, hidden/credential components and size.
MAC_READER=r'''
import sys,json,pathlib,re,base64
x=json.load(sys.stdin);p=pathlib.Path(x['path']);roots=[pathlib.Path(r) for r in x['roots']]
if not any(p.is_relative_to(r) for r in roots):sys.exit(3)
real=p.resolve(strict=True)
pat=re.compile(r'(?:secret|password|credential|cookie|private[_-]?key|keychain|\.env|auth(?:orization)?|token)',re.I)
def ok(parts):return all(not s.startswith('.') and (not pat.search(s) or s=='token_ledger.py') for s in parts)
if not any(p.is_relative_to(r) and real.is_relative_to(r.resolve()) and ok(p.relative_to(r).parts) and ok(real.relative_to(r.resolve()).parts) for r in roots):sys.exit(3)
if real.suffix.lower() not in x['extensions'] or not real.is_file() or real.stat().st_size>x['max']:sys.exit(3)
with real.open('rb') as f:b=f.read(x['max']+1)
if len(b)>x['max']:sys.exit(3)
sys.stdout.write(base64.b64encode(b).decode('ascii'))
'''

def peer_read_mac(host,p, output=None, limit=MAX_BYTES):
    roots=MAC_ROOTS[host];root=next((r for r in roots if p.startswith(r+'/')),None)
    if not root or not allowed_parts(pathlib.PurePosixPath(p).relative_to(root).parts):raise ValueError('文件不在允许的项目产物目录')
    # Desktop is only for explicit generated document/image artifacts, never arbitrary source files.
    if root.endswith('/Desktop') and pathlib.PurePosixPath(p).suffix.lower() not in ARTIFACTS:raise ValueError('桌面仅支持明确引用的文档或图片产物')
    payload=json.dumps({'path':p,'roots':[root],'extensions':list(EXTENSIONS),'max':limit})
    if output is not None:
        code=MAC_READER[:MAC_READER.index("with real.open('rb')")]+"import shutil\nwith real.open('rb') as f:shutil.copyfileobj(f,sys.stdout.buffer,1024*1024)\n"
        with output.open('wb') as f:
            r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=4',host,'python3 -c '+shlex.quote(code)],input=payload.encode(),stdout=f,stderr=subprocess.DEVNULL,timeout=240)
        if r.returncode or not 0<output.stat().st_size<=limit:raise ValueError('来源机器上的文件不符合安全范围或传输失败')
        return output
    r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=4',host,'python3 -c '+shlex.quote(MAC_READER)],input=payload,capture_output=True,text=True,timeout=10)
    if r.returncode!=0:raise ValueError('来源机器上的文件不存在或不符合安全范围')
    return base64.b64decode(r.stdout.strip(),validate=True)

def peer_read_windows(host,p, output=None, limit=MAX_BYTES):
    roots=WINDOWS_ROOTS[host];root=next((r for r in roots if p.lower().startswith(r.lower()+'/')),None)
    if not root or not allowed_parts(pathlib.PurePosixPath(p[len(root)+1:]).parts):raise ValueError('文件不在允许的工程工作目录')
    # Path is data in a base64 JSON value, not a PowerShell expression. Deny
    # reparse points throughout the approved project tree (junctions/symlinks).
    payload=base64.b64encode(json.dumps({'path':p,'root':root,'max':limit}).encode()).decode()
    ps=r'''$ErrorActionPreference='Stop';$x=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__DATA__'))|ConvertFrom-Json;
$p=[IO.Path]::GetFullPath($x.path);$r=[IO.Path]::GetFullPath($x.root).TrimEnd('\')+'\';
if(!$p.StartsWith($r,[StringComparison]::OrdinalIgnoreCase)){exit 3};$f=Get-Item -LiteralPath $p -Force;
if($f.PSIsContainer -or $f.Length -gt $x.max){exit 3};$cur=$f;
while($cur -and $cur.FullName.StartsWith($r,[StringComparison]::OrdinalIgnoreCase)){if(($cur.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0){exit 3};$cur=if($cur.PSIsContainer){$cur.Parent}else{$cur.Directory}};
$rr=Get-Item -LiteralPath $r -Force;if(($rr.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0){exit 3};
$b=[IO.File]::ReadAllBytes($f.FullName);if($b.Length -gt $x.max){exit 3};[Console]::Write([Convert]::ToBase64String($b));'''.replace('__DATA__',payload)
    if output is not None:
        ps=ps[:ps.index('$b=[IO.File]::ReadAllBytes')]+"$fs=[IO.File]::OpenRead($f.FullName);try{$fs.CopyTo([Console]::OpenStandardOutput())}finally{$fs.Dispose()};"
        enc=base64.b64encode(ps.encode('utf-16le')).decode()
        with output.open('wb') as f:
            r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=4',host,'powershell -NoProfile -NonInteractive -EncodedCommand '+enc],stdout=f,stderr=subprocess.DEVNULL,timeout=240)
        if r.returncode or not 0<output.stat().st_size<=limit:raise ValueError('来源机器上的文件不符合安全范围或传输失败')
        return output
    enc=base64.b64encode(ps.encode('utf-16le')).decode()
    r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=4',host,'powershell -NoProfile -NonInteractive -EncodedCommand '+enc],capture_output=True,timeout=10)
    if r.returncode!=0:raise ValueError('来源机器上的文件不存在或不符合安全范围')
    return base64.b64decode(r.stdout.strip(),validate=True)

def read_ref(raw):
    p=normalize(raw);name=pathlib.PurePosixPath(p).name;ext=pathlib.PurePosixPath(p).suffix.lower()
    if (ext not in EXTENSIONS and pathlib.Path(p).expanduser() not in LOCAL_EXACT) or not allowed_parts([name]):raise ValueError('此文件类型或名称不允许在线读取')
    if p.startswith(str(HOME)+'/') or p.startswith('~/'):
        return read_local(pathlib.Path(p)),name,'studio'
    for host,roots in MAC_ROOTS.items():
        if any(p.startswith(r+'/') for r in roots):return peer_read_mac(host,p),name,host
    for host,roots in WINDOWS_ROOTS.items():
        if any(p.lower().startswith(r.lower()+'/') for r in roots):return peer_read_windows(host,p),name,host
    raise ValueError('没有明确的受支持来源目录，拒绝盲搜其他设备')

def request(path,data=None,extra=None,timeout=8):
    body=data if data is not None else b'';headers=_hmac_headers(body);headers.update(extra or {})
    req=urllib.request.Request(BUTLER_BASE+path,data=data,headers=headers,method='POST' if data is not None else 'GET')
    with urllib.request.urlopen(req,timeout=timeout) as r:return json.loads(r.read())

def resolve_direct(raw, tmp):
    from fleet_file_delivery import MAX_DIRECT
    p=normalize(raw);name=pathlib.PurePosixPath(p).name;ext=pathlib.PurePosixPath(p).suffix.lower()
    if (ext not in EXTENSIONS and pathlib.Path(p).expanduser() not in LOCAL_EXACT) or not allowed_parts([name]):raise ValueError('此文件类型或名称不允许跨机读取')
    text=ext in TEXT|{'.js','.css'}
    limit=MAX_BYTES if text else MAX_DIRECT
    if p.startswith(str(HOME)+'/') or p.startswith('~/'):
        source=checked_local(pathlib.Path(p),limit);host='studio'
    else:
        source=tmp/'source.bin';host=None
        for h,roots in MAC_ROOTS.items():
            if any(p.startswith(r+'/') for r in roots):peer_read_mac(h,p,source,limit);host=h;break
        if not host:
            for h,roots in WINDOWS_ROOTS.items():
                if any(p.lower().startswith(r.lower()+'/') for r in roots):peer_read_windows(h,p,source,limit);host=h;break
        if not host:raise ValueError('没有明确的受支持来源目录')
    if text:
        dest=tmp/'redacted.bin';dest.write_bytes(redact(source.read_text(errors='replace')).encode('utf-8'));source=dest
    return source,name,host


def deliver_fleet(task):
    from fleet_file_delivery import run_job
    try:
        result=run_job(task,resolve_direct)
        body=json.dumps(result,ensure_ascii=False).encode()
        for attempt in range(4):
            try:
                request('/api/relay/file-delivery-result',body,timeout=8);break
            except Exception:
                if attempt==3:raise
                time.sleep(1+attempt)
        print('fleet file delivery '+str(result['id'])+' '+('done' if result['ok'] else 'failed'),flush=True)
    except Exception as e:
        print('fleet delivery result unavailable '+type(e).__name__,flush=True)


def deliver(task):
    rid=str(task.get('id') or '');raw=str(task.get('path') or '');
    if not re.fullmatch(r'fl_[a-z0-9]+_[a-f0-9]+',rid):return
    try:
        data,name,host=read_ref(raw)
        if pathlib.Path(name).suffix.lower() in TEXT|{'.js','.css'}:data=redact(data.decode('utf-8',errors='replace')).encode('utf-8')
        if not data or len(data)>MAX_BYTES:raise ValueError('文件为空或超过预览上限')
        meta=base64.b64encode(json.dumps({'reqId':rid,'name':name,'sourcePath':raw,'kind':'deliverable','project':'other','sourceHost':host},ensure_ascii=False).encode()).decode()
        r=request('/api/vault/ingest',data,{'Content-Type':'application/octet-stream','x-vault-meta':meta},timeout=10)
        if not r.get('ok') or not r.get('id'):raise ValueError('文件缓存未成功写入')
        print('file delivery completed '+rid,flush=True)
    except Exception as e:
        print('file delivery rejected '+rid+' '+type(e).__name__,flush=True)
        error=str(e) if isinstance(e,ValueError) else '文件中转失败（'+type(e).__name__+'）'
        try:request('/api/relay/file-error',json.dumps({'reqId':rid,'error':error},ensure_ascii=False).encode(),timeout=5)
        except Exception:pass

def main():
    print('file delivery worker ready (no model calls)',flush=True)
    connected=False
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as exe:
        while True:
            try:
                d=request('/api/relay/file-tasks',timeout=5)
                if not connected:
                    print('file delivery queue authenticated',flush=True)
                    connected=True
                for job in d.get('fileReqs',[]):exe.submit(deliver_fleet if job.get('mode')=='fleet-delivery' else deliver,job)
            except Exception:
                if connected:print('file delivery queue offline; retrying',flush=True)
                connected=False
            time.sleep(0.8)

if __name__=='__main__':main()
