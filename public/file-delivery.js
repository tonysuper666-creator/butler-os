/* One authenticated file chooser for chat references and release links. */
(() => {
  'use strict';
  const hosts = [['studio','Mac Studio'],['tonii','5090（Windows）'],['winbox','WinBox'],['zenbook','骁龙本'],['newmbp','新 MacBook Pro'],['oldmbp','旧 MacBook Pro']];
  const labels = { 'same-host':'本机复制', lan:'局域网直连', 'tailscale-direct':'Tailscale 点对点直连', 'tailscale-relay':'Tailscale 中继', ssh:'SSH 直传', vps:'公网 VPS' };
  const releasePattern = /^orbitapp-(?:android-\d{1,4}\.\d{1,4}\.\d{1,4}-\d{1,12}\.apk|windows-\d{1,4}\.\d{1,4}\.\d{1,4}-(?:x64|arm64)\.msi)$/;
  const node = (tag, text, cls) => { const e = document.createElement(tag); if (text) e.textContent = text; if (cls) e.className = cls; return e; };
  async function api(url, data) {
    const r = await fetch(url, { credentials:'same-origin', headers:{'x-butler':'1', ...(data ? {'content-type':'application/json'}:{})}, cache:'no-store', ...(data ? {method:'POST',body:JSON.stringify(data)}:{}) });
    if (r.status===401) { location.href='/login.html'; throw Error('请先登录 Butler'); }
    const j=await r.json(); if(!r.ok) throw Error(j.error || '传输服务暂不可用'); return j;
  }
  const sleep=ms=>new Promise(r=>setTimeout(r,ms));
  // Keep browser downloads on our authenticated attachment endpoints only.
  const nativeDownloadPath = raw => {
    try {
      const u=new URL(raw,location.origin);
      if(u.origin!==location.origin) return '';
      const release=u.pathname.match(/^\/api\/release-downloads\/([^/]+)$/);
      if(release&&releasePattern.test(release[1]))return u.pathname;
      if(/^\/api\/files\/delivery-download\/fl_[a-z0-9]+_[a-f0-9]+$/.test(u.pathname))return u.pathname;
      if(/^\/api\/vault\/file\/[A-Za-z0-9_-]+$/.test(u.pathname))return u.pathname+'?dl=1';
    }catch{} return '';
  };
  const storage=(key,value)=>{try { if(value!==undefined) localStorage.setItem(key,value); else return localStorage.getItem(key); } catch{} return null;};
  function open(spec) {
    if (!spec || (!spec.path && !releasePattern.test(spec.release || ''))) return;
    const old=document.getElementById('butler-delivery-dialog'); if(old) old.remove();
    const dialog=node('dialog','', 'butler-delivery-dialog'); dialog.id='butler-delivery-dialog';
    const heading=node('h2','文件分发'); const name=node('p',spec.name || spec.release || '项目产物','delivery-filename');
    const desc=node('p','优先直接传到你选定的设备，不经过 Butler 的公网文件服务。','delivery-description');
    const select=node('select'); select.setAttribute('aria-label','目标设备');
    const placeholder=node('option','请选择目标设备'); placeholder.value=''; select.append(placeholder);
    for(const [value,label] of hosts){const o=node('option',label);o.value=value;select.append(o);}
    const pref=storage('butler.delivery.host'); if(hosts.some(h=>h[0]===pref))select.value=pref;
    const folder=node('select'); folder.setAttribute('aria-label','保存位置');
    for(const [value,label] of [['desktop','桌面'],['downloads','下载文件夹']]){const o=node('option',label);o.value=value;folder.append(o);}
    if(storage('butler.delivery.folder')==='downloads')folder.value='downloads';
    const line=node('div','','delivery-select'); line.append(select,folder);
    const direct=node('button','直接传到设备','delivery-primary'); direct.type='button';
    const browser=node('button','准备浏览器下载','delivery-secondary');browser.type='button';
    const close=node('button','关闭','delivery-secondary');close.type='button';close.onclick=()=>dialog.close();
    // A genuine, same-window anchor, not a delayed synthetic .click() or
    // new-window navigation. Chrome installed apps retain the actual click.
    const download=node('a','浏览器下载 · 保存文件','delivery-download');download.hidden=true;
    const actions=node('div','','delivery-actions');actions.append(direct,browser,download,close);
    const status=node('p','','delivery-status');status.setAttribute('role','status'); status.setAttribute('aria-live','polite');
    dialog.append(heading,name,desc,line,actions,status);document.body.append(dialog);
    dialog.addEventListener('close',()=>dialog.remove(),{once:true});
    let busy=false, readyPath='';
    function ready(raw,fileName,size) {
      const path=nativeDownloadPath(raw); if(!path)return false;
      readyPath=path;download.href=path;download.download=fileName||spec.name||spec.release||'file';
      browser.hidden=true;download.hidden=false;
      download.textContent='浏览器下载 · 保存文件';
      if(size)download.title=`${(size/1024/1024).toFixed(1)} MiB · 通过浏览器保存`;
      return true;
    }
    download.addEventListener('click',event=>{
      if(busy || !readyPath){event.preventDefault();return;}
      status.textContent='已向 Chrome 发起下载；可在系统下载文件夹或浏览器下载记录中查看。';
      // Intentionally let the browser handle the trusted anchor click itself.
    });
    const candidate=spec.download || (spec.release?'/api/release-downloads/'+spec.release:'');
    if(candidate){
      const path=nativeDownloadPath(candidate);
      if(path)void fetch(path,{method:'HEAD',credentials:'same-origin',cache:'no-store'}).then(r=>{
        if(r.ok&&!busy&&dialog.isConnected)ready(path,spec.name||spec.release,Number(r.headers.get('content-length'))||0);
      }).catch(()=>{});
    }
    async function start(target) {
      if(busy)return;
      if(target!=='browser' && !target){status.textContent='请先选择目标设备。';return;}
      busy=true;direct.disabled=browser.disabled=select.disabled=folder.disabled=true;download.setAttribute('aria-disabled','true');
      if(target!=='browser'){storage('butler.delivery.host',target);storage('butler.delivery.folder',folder.value);}
      status.textContent=target==='browser'?'准备浏览器下载（需要公网流量）…':'正在安排直传，完成后自动校验 SHA-256…';
      try {
        let j=await api('/api/files/deliver',{...(spec.release?{release:spec.release}:{path:spec.path}),target,folder:folder.value});
        while(['queued','running'].includes(j.status)){
          if(!dialog.isConnected)return;
          await sleep(1100);j=await api('/api/files/delivery/'+encodeURIComponent(j.id));
          status.textContent=j.status==='queued'?'正在等待文件分发器…':'正在传输并校验文件，完成后会显示实际链路…';
        }
        if(j.status!=='done')throw Error(j.error || '文件传输未完成');
        const size=j.bytes?` · ${(j.bytes/1024/1024).toFixed(1)} MiB`:'';
        if(j.download){
          if(!ready(j.download,j.name,j.bytes))throw Error('无效的下载地址');
          status.textContent=`文件已就绪${size}，请点击「浏览器下载 · 保存文件」。`;
        }else{
          status.textContent=`已送达 ${hosts.find(h=>h[0]===target)?.[1] || target} 的${folder.value==='desktop'?'桌面':'下载文件夹'}：${j.name || spec.name}${size} · ${j.source&&j.source!=='studio'?`${hosts.find(h=>h[0]===j.source)?.[1]||j.source} → Studio（${labels[j.sourceRoute]||'直传'}） → `:''}${labels[j.route]||'直传'} · 完整性校验通过`;
        }
      }catch(e){status.textContent=(e.message||'传输失败')+'。可重试，或自行选择浏览器下载。';}
      finally{busy=false;direct.disabled=browser.disabled=select.disabled=folder.disabled=false;download.removeAttribute('aria-disabled');}
    }
    direct.onclick=()=>void start(select.value);browser.onclick=()=>void start('browser');
    dialog.showModal();
  }
  window.openFileDelivery=open;
  document.addEventListener('click',ev=>{
    const a=ev.target.closest?.('a[href]');if(!a||ev.defaultPrevented||ev.button!==0||ev.ctrlKey||ev.metaKey||ev.shiftKey||ev.altKey||a.classList.contains('delivery-download'))return;
    let u;try{u=new URL(a.href,location.href);}catch{return;}
    if(u.origin!==location.origin)return;
    const m=u.pathname.match(/^\/api\/(?:release-downloads|files\/choose)\/([^/]+)$/);
    if(m&&releasePattern.test(m[1])){ev.preventDefault();open({release:m[1],name:m[1]});}
  });
  if(document.body?.dataset.release)open({release:document.body.dataset.release});
})();
