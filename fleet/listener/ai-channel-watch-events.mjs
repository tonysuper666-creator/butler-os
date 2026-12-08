// One existing channel watcher, one native Multica realtime connection, one AP.
// No work queue or routing policy here: the Python watcher verifies event hints.
import fs from 'node:fs';
import os from 'node:os';
import {spawn} from 'node:child_process';
import {pathToFileURL} from 'node:url';
// Ids are not kept in the repository: read from a private file on this machine (see fleet/listener/README.md).
const ids=JSON.parse(fs.readFileSync(os.homedir()+'/.config/butler/ids.json','utf8'));
const project=ids.project_id;
const autopilot=ids.autopilot_id;
const home=os.homedir(), python='/opt/homebrew/bin/python3', watch=home+'/.local/bin/ai-channel-watch';
const profile=process.env.TONY_MULTICA_PROFILE||'desktop-api.multica.ai';
const uuid=/^[0-9a-f-]{36}$/i;
export function classify(m, at=Date.now()) {
  const p=m?.payload;
  if (!p || typeof p!=='object') return null;
  if (m.type==='issue:created'||m.type==='issue:updated') {
    const i=p.issue;
    if (!i||i.project_id!==project||!uuid.test(i.id)) return null;
    const s=i.status;
    if (m.type==='issue:created') return (['todo','in_review'].includes(s)||(s==='in_progress'&&!i.assignee_id))?{issue:i.id,kind:'new',at}:null;
    if(p.blockers_changed&&['todo','in_progress','in_review'].includes(s))return {issue:i.id,kind:'ready',at};
    if (!p.status_changed) return null;
    const kind={todo:'ready',in_review:'review',done:'closed',cancelled:'closed'}[s];
    return kind?{issue:i.id,kind,at}:null;
  }
  if (m.type==='task:completed'&&uuid.test(p.issue_id)&&uuid.test(p.task_id))
    return {issue:p.issue_id,task:p.task_id,kind:'finished',at};
  // A failed or cancelled run frees its card: the Butler dispatch core retries elsewhere (the AP path ignores this kind).
  if ((m.type==='task:failed'||m.type==='task:cancelled')&&uuid.test(p.issue_id)&&uuid.test(p.task_id))
    return {issue:p.issue_id,task:p.task_id,kind:'failed',at};
  // Failure recovery remains the existing watchdog; progress/comment noise and
  // our own AP completion aren't new work and must not create dispatch loops.
  return null;
}
async function main(){
  let socket, reconnect, debounce, health, eventChild, stopped=false, backoff=1000, lastAttempt=0, healthDue=false, wakeVersion=0;
  const pending=new Map();
  const dry=process.argv.includes('--passive');
  const log=(s)=>console.log(new Date().toISOString(),s);
  function arm(){
    if(stopped||dry||debounce||!pending.size||health||eventChild)return;
    debounce=setTimeout(()=>{debounce=null;kick()},Math.max(12000,60000-(Date.now()-lastAttempt)));
  }
  function kick(){
    if(stopped||dry||!pending.size||health||eventChild)return;
    const batch=[...pending.values()].slice(0,100);
    batch.forEach(e=>pending.delete(e.issue));
    const seenVersion=wakeVersion;lastAttempt=Date.now();
    let out='';
    eventChild=spawn(python,[watch],{env:{...process.env,ACW_EVENT_ONLY:'1'},stdio:['pipe','pipe','ignore']});
    eventChild.stdout.on('data',b=>{if(out.length<10000)out+=String(b)});
    eventChild.stdin.on('error',()=>{});
    eventChild.on('error',()=>{});
    eventChild.on('close',()=>{
      eventChild=null;let result;
      try{result=JSON.parse(out)}catch{result={action:'uncertain'}}
      log(`dispatch hint batch=${batch.length} action=${result.action}`+(result.run?` run=${result.run} status=${result.status}`:''));
      if(healthDue){healthDue=false;healthTick()}
      if(result.action==='wait'){
        // Retain the hint, but don't poll. A real run completion, agent status
        // change, next health read, or another work event will wake it again.
        for(const e of batch)if(!pending.has(e.issue))pending.set(e.issue,e);
        if(wakeVersion!==seenVersion)arm();
        return;
      }
      arm();
    });
    eventChild.stdin.end(JSON.stringify(batch));
  }
  function healthTick(){
    if(stopped||dry||health)return;
    if(eventChild){healthDue=true;return}
    health=spawn(python,[watch],{stdio:['ignore','inherit','inherit']});
    health.on('error',()=>{});
    health.on('close',(code)=>{health=null;if(code!==0)log(`health child exit=${code}`);arm()});
  }
  function connect(){
    if(stopped)return;
    let config;
    try{config=JSON.parse(fs.readFileSync(`${home}/.multica/profiles/${profile}/config.json`,'utf8'));
      const url=new URL('/ws',config.server_url);if(url.protocol!=='https:'&&url.protocol!=='http:')throw Error('scheme');
      url.protocol=url.protocol==='https:'?'wss:':'ws:';
      url.searchParams.set('workspace_slug',process.env.TONY_MULTICA_WORKSPACE_SLUG||ids.workspace_slug);
      const ws=new WebSocket(url);socket=ws;
      const authTimeout=setTimeout(()=>ws.close(),15000);
      ws.onopen=()=>ws.send(JSON.stringify({type:'auth',payload:{token:config.token}}));
      ws.onmessage=({data})=>{
        let m;try{m=JSON.parse(data)}catch{return}
        if(m?.type==='auth_ack'){clearTimeout(authTimeout);backoff=1000;log('workspace realtime authenticated');arm();return}
        if(m?.type==='autopilot:run_done'||m?.type==='agent:status') {wakeVersion++;if(pending.size)arm();return}
        const e=classify(m);if(!e)return;
        if(dry){log(`observed ${e.kind}`);return}
        wakeVersion++;pending.set(e.issue,e);if(pending.size>100)pending.delete(pending.keys().next().value);arm();
      };
      ws.onerror=()=>{};
      ws.onclose=()=>{clearTimeout(authTimeout);if(stopped)return;log('workspace realtime disconnected; fallback remains enabled');reconnect=setTimeout(connect,backoff);backoff=Math.min(30000,backoff*2)};
    }catch{log('workspace realtime connection unavailable');reconnect=setTimeout(connect,backoff);backoff=Math.min(30000,backoff*2)}
  }
  const interval=dry?null:setInterval(healthTick,600000);
  const stop=()=>{stopped=true;clearInterval(interval);clearTimeout(reconnect);clearTimeout(debounce);socket?.close();health?.kill();eventChild?.kill();process.exit(0)};
  process.on('SIGTERM',stop);process.on('SIGINT',stop);
  connect();healthTick();
}
if (process.argv[1]&&import.meta.url===pathToFileURL(process.argv[1]).href)main();
