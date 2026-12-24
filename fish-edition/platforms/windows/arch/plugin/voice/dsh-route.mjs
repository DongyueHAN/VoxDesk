import {fitsVoiceText} from './text-budget.mjs';
import {createHmac,randomBytes,randomUUID} from 'node:crypto';
import {parsePurplePendingCommand} from './pending-intent.mjs';
import {parsePurpleWorkCommand} from './work-intent.mjs';
import {localOwner,localOrigin,registerVoiceHost} from './service.mjs';
import {LIVE} from './settings.mjs';
import {voicePrompt} from './model.mjs';
import {localMediaConfig} from '../demo/media-config.mjs';

const root=LIVE+'/dsh/';
const routeId=value=>typeof value==='string'&&/^[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,159}$/u.test(value);
const catalogTtl=5*60*1000;
const budgets={voice:{chars:240,tokens:360},typed:{chars:1200,tokens:1500}};
const typedId=value=>typeof value==='string'&&/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/u.test(value);

export function privateWorkIntent(utterance){
  const text=utterance.normalize('NFKC').toLowerCase().replace(/[\s._-]+/g,'');
  // Keep direct typed POSTs and old replay pairs behind the same privacy gate.
  // A bare “继续” has no work meaning outside a local reading session.
  if(parsePurpleWorkCommand(utterance))return true;
  const intent=parsePurplePendingCommand(utterance);
  if(intent&&(intent.kind!=='resume'||intent.explicit))return true;
  return /(?:dsh|deepseekharness|待办|待處理|日报|日報|周报|週報|会话|會話|审批|審批|授权|授權|聊天记录|聊天紀錄|工作区|工作區|项目进度|項目進度|项目摘要|工作记录|上下文|聊天历史|文件内容|文件內容|密钥|金鑰|密码|密碼|api\s*key|approval|tasklist|dailyreport|sessionhistory|workspace|credential|password)/u.test(text)
    ||/(?:读取|打开|查看|整理|总结|同步|执行|检查|继续|读一下|读给我).{0,22}(?:项目|仓库|文件|终端|对话|聊天|权限|工具|会议|邮件|代码|进度|任务)/u.test(text);
}

const nativeErrors=new Set(['model-quota','model-rate-limit','model-signin','model-auth','model-access',
  'model-unavailable','model-network','model-stream','model-timeout','model-request','model-context',
  'dsh-route','dsh-route-provider','dsh-route-missing']);
export function safeModelError(source){
  // Consume only native structured failure facts, never provider message text,
  // endpoint URLs, credentials or body snippets.
  const fault=source?.failure??source;
  const kind=typeof fault?.code==='string'?fault.code.toUpperCase():'';
  const status=fault?.status??fault?.statusCode;
  if(['QUOTA','ACCOUNT_QUOTA','INSUFFICIENT_QUOTA','QUOTA_EXCEEDED'].includes(kind))return 'model-quota';
  if(['RATE_LIMIT','RATE_LIMITED','HTTP_429'].includes(kind)||status===429)return 'model-rate-limit';
  if(['ACCOUNT_SIGN_IN_REQUIRED','ACCOUNT_TOKEN_INVALID'].includes(kind))return 'model-signin';
  if(['AUTH','MISSING_CREDENTIAL','INVALID_CREDENTIAL','NO_CREDENTIAL_STORE','UNAUTHORIZED','HTTP_401'].includes(kind)||status===401)return 'model-auth';
  if(['FORBIDDEN','PERMISSION_DENIED','HTTP_403'].includes(kind)||status===403)return 'model-access';
  if(['NO_ADAPTER','REGISTRATION_DISPOSED','UNSTORABLE_PROVIDER_ID'].includes(kind))return 'dsh-route-provider';
  if(['MODEL_UNSUPPORTED','UNKNOWN_MODEL','MODEL_NOT_FOUND'].includes(kind))return 'dsh-route-missing';
  if(['TIMEOUT','ETIMEDOUT','HTTP_408','HTTP_504'].includes(kind)||status===408||status===504)return 'model-timeout';
  if(['TRANSPORT','NETWORK_ERROR','ECONNREFUSED','ECONNRESET','ENETUNREACH','ENOTFOUND','EAI_AGAIN'].includes(kind))return 'model-network';
  if(kind==='CONTEXT_WINDOW_EXCEEDED')return 'model-context';
  if(kind==='SERVER'||[402,404,500,502,503].includes(status)||/^HTTP_(?:402|404|5\d\d)$/.test(kind))return 'model-unavailable';
  if(kind==='ABORTED')return 'model-request';
  return 'model-stream';
}

/** Only committed exchanges may precede the current utterance. */
export async function speakThroughDsh(llm,route,text,signal,onText,exchanges=[],mode='voice'){
  const policy=budgets[mode];if(!policy)throw Error('dsh-route');
  const modelLimit=policy.chars;
  if(signal.aborted)throw Error('model-request');
  if(!routeId(route?.provider)||!routeId(route?.model)||!fitsVoiceText(text)||!text.trim()||privateWorkIntent(text))
    throw Error('dsh-route');
  const messages=[];
  // DSH inspects assistant.source for provider-scoped replay. Never restore a
  // provider's private replayState or any tool/reasoning blocks.
  const line=(role,text)=>({role,content:[{type:'text',text}],
    ...(role==='assistant'?{source:{kind:'model',provider:route.provider,model:route.model}}:{})});
  if(!Array.isArray(exchanges)||exchanges.length>3)throw Error('dsh-route');
  for(const pair of exchanges){
    if(!pair||pair.source!==mode)throw Error('dsh-route');
    const {user,assistant}=pair;
    if(!fitsVoiceText(user)||!user.trim()||privateWorkIntent(user)
      ||typeof assistant!=='string'||!assistant.trim()||assistant.length>modelLimit||privateWorkIntent(assistant))
      throw Error('dsh-route');
    messages.push(line('user',user),line('assistant',assistant));
  }
  messages.push(line('user',text));
  const interrupt=new AbortController();
  const stopSignal=AbortSignal.any([signal,interrupt.signal]);
  let iterator,term=false,answer='',eventCount=0;
  const deltaBlocks=new Set(),closedBlocks=new Set();
  const onAbort=()=>interrupt.abort();
  signal.addEventListener('abort',onAbort,{once:true});
  let carry='';
  function chunkText(value){
    if(typeof value!=='string'||!value)return;
    const remaining=modelLimit-answer.length;
    let fragment=(carry+value).slice(0,remaining);
    // Some adapters split a supplementary character across two deltas.
    carry=/[\uD800-\uDBFF]$/.test(fragment)?fragment.slice(-1):'';
    if(carry)fragment=fragment.slice(0,-1);
    if(fragment){answer+=fragment;onText(fragment,answer)}
  }
  let cancelWait;
  const cancelled=new Promise((_,reject)=>{
    cancelWait=()=>reject(Error('model-request'));
    if(stopSignal.aborted)cancelWait();
    else stopSignal.addEventListener('abort',cancelWait,{once:true});
  });
  // Prevent an unhandled rejection if a synchronous stream bootstrap throws.
  cancelled.catch(()=>{});
  try{
    const config={provider:route.provider,model:route.model,maxTokens:policy.tokens};
    // DSH's ordinary turn takes a registration-bound prepared call. Resolve
    // just this authorized request, never a catalogue or a startup preflight.
    let stream;
    if(typeof llm.prepareCall==='function'){
      const prepared=await Promise.race([llm.prepareCall(config,stopSignal),cancelled]);
      if(stopSignal.aborted)throw Error('model-request');
      if(prepared?.config?.provider!==route.provider||prepared?.config?.model!==route.model||
        typeof prepared.stream!=='function')throw Error('dsh-route');
      const style=mode==='voice'?{system:[prepared.config.system,voicePrompt].filter(Boolean).join('\n\n')}:{};
      stream=prepared.stream({...prepared.config,...style,messages,signal:stopSignal});
    }else{
      // Older compatible hosts expose only the same exact-route stream API.
      stream=llm.stream({...config,...(mode==='voice'?{system:voicePrompt}:{}),messages,signal:stopSignal});
    }
    iterator=stream[Symbol.asyncIterator]();
    while(!stopSignal.aborted){
      const next=await Promise.race([iterator.next(),cancelled]);
      if(stopSignal.aborted)throw Error('model-request');
      if(next.done)break;
      const chunk=next.value;
      if(!chunk||++eventCount>30000)throw Error('model-stream');
      if(chunk.type==='finish'){
        term=true;
        const reason=chunk.reason?.kind;
        if(reason!=='stop'&&reason!=='max-tokens')throw Error(safeModelError(chunk.reason?.failure));
        break;
      }
      if(chunk.type==='text-delta'&&!closedBlocks.has(chunk.index)){
        if(typeof chunk.text==='string'&&chunk.text){
          deltaBlocks.add(chunk.index);chunkText(chunk.text);
        }
      }else if(chunk.type==='block-end'&&chunk.block?.type==='text'&&!closedBlocks.has(chunk.index)){
        closedBlocks.add(chunk.index);
        if(!deltaBlocks.has(chunk.index))chunkText(chunk.block.text);
      }
      // Tool and reasoning chunks are never forwarded, assembled or executed.
      if(answer.length>=modelLimit-1){term=true;interrupt.abort();break}
    }
    if(signal.aborted)throw Error('model-request');
    if(!term||!answer.trim())throw Error('model-stream');
    return answer.trim();
  }catch(error){
    if(signal.aborted)throw Error('model-request');
    if(nativeErrors.has(error?.message))throw error;
    throw Error(safeModelError(error));
  }finally{
    stopSignal.removeEventListener('abort',cancelWait);
    signal.removeEventListener('abort',onAbort);
    if(!term)interrupt.abort();
    // Some SDK streams release asynchronously; a late callback cannot keep a
    // spoken turn alive. The caller already fences it by turn ID and signal.
    try{void Promise.resolve(iterator?.return?.()).catch(()=>{})}catch{}
  }
}

function routes(llm,clock=Date.now,catalogTimeoutMs=9000){
  let generation=0,stopped=false;
  const shelves=new Map(),pending=new Map();
  const providerRows=()=>{
    if(stopped||typeof llm?.listProviders!=='function')return [];
    const all=llm.listProviders();
    return Array.isArray(all)?all.flatMap(x=>routeId(x?.id)&&typeof x.name==='string'&&x.name.trim()
      ?[{id:x.id,name:x.name.slice(0,100)}]:[]):[];
  };
  const providerOf=id=>providerRows().find(row=>row.id===id);
  function expire(){
    generation++;shelves.clear();
    for(const entry of pending.values())entry.finish(Error('dsh-catalog'));
  }
  function models(provider){
    if(!routeId(provider))throw Error('dsh-route');
    if(!providerOf(provider))throw Error('dsh-route-provider');
    const recent=shelves.get(provider);
    if(recent&&recent.until>=clock())return Promise.resolve(recent.rows);
    if(pending.has(provider))return pending.get(provider).task;
    if(pending.size>=2)throw Error('dsh-catalog-busy');
    const started=generation,entry={};
    const task=new Promise((resolve,reject)=>{
      let timer;
      entry.finish=(error,items)=>{
        if(pending.get(provider)!==entry)return;
        pending.delete(provider);clearTimeout(timer);
        if(error){reject(error);return}
        try{
          if(stopped||started!==generation||!providerOf(provider)||!Array.isArray(items)){
            reject(Error('dsh-catalog'));return;
          }
          const rows=items.flatMap(x=>x?.provider===provider&&routeId(x.id)&&typeof x.name==='string'&&x.name.trim()
            ?[{id:x.id,name:x.name.slice(0,100)}]:[]).slice(0,512);
          shelves.set(provider,{until:clock()+catalogTtl,rows});
          resolve(rows);
        }catch(problem){reject(problem)}
      };
      // listModels has no AbortSignal in this DSH build. Time out the owned
      // slot anyway. A late, unabortable callback cannot alter a new result.
      timer=setTimeout(()=>entry.finish(Error('dsh-catalog-timeout')),catalogTimeoutMs);
      timer.unref?.();
    });
    entry.task=task;pending.set(provider,entry);
    void Promise.resolve().then(()=>{
      if(pending.get(provider)===entry)return llm.listModels(provider);
    }).then(items=>entry.finish(null,items),error=>entry.finish(error));
    return task;
  }
  function select(provider,model){
    if(!routeId(provider)||!routeId(model))return {error:'dsh-route'};
    if(!providerOf(provider))return {error:'dsh-route-provider'};
    // Optional directory metadata is presentation only. The registered
    // adapter validates the exact model when the user asks to send.
    return {selection:Object.freeze({provider,model,generation})};
  }
  function inspect(provider,model){
    const {error}=select(provider,model);
    if(error)return {ok:false,code:error};
    const modelInfo=shelves.get(provider)?.rows.find(x=>x.id===model);
    return {ok:true,provider:providerOf(provider),model:modelInfo??{id:model,name:model}};
  }
  return {providerRows:()=>providerRows().slice(0,64),models,select,inspect,expire,
    active:r=>!stopped&&r?.generation===generation&&!!providerOf(r.provider),
    dispose(){stopped=true;expire()}};
}

export function registerDshModelHost(webServer,llm,{mediaConfig=localMediaConfig,clock,catalogTimeoutMs=9000,voiceOptions={},journal,
  typedLeaseMs=15000,typedLeaseMax=16,typedLeaseClock=()=>performance.now()}={}){
  const table=routes(llm,clock,catalogTimeoutMs),stop=[],typedAttempts=new Map(),typedLeases=new Map();
  const attemptKey=randomBytes(32);
  const leaseWindow=Number.isSafeInteger(typedLeaseMs)&&typedLeaseMs>0?Math.min(typedLeaseMs,15000):15000;
  const leaseCapacity=Number.isSafeInteger(typedLeaseMax)&&typedLeaseMax>0?Math.min(typedLeaseMax,16):16;
  let lastLeaseTime=0;
  function pruneLeases(){
    let now;
    try{now=typedLeaseClock()}catch{typedLeases.clear();return null;}
    if(!Number.isFinite(now)||now<lastLeaseTime){typedLeases.clear();return null;}
    lastLeaseTime=now;
    for(const [key,lease] of typedLeases)if(lease.expires<=now)typedLeases.delete(key);
    return now;
  }
  let disposed=false,typedFlight=null;
  const close=()=>{
    if(disposed)return;
    disposed=true;typedFlight?.controller.abort();typedAttempts.clear();typedLeases.clear();table.dispose();for(const off of stop.splice(0).reverse())try{off()}catch{}
  };
  const json=(res,status,payload)=>{
    if(res.destroyed||res.writableEnded)return;
    res.writeHead(status,{'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'});
    res.end(JSON.stringify(payload));
  };
  function route(path,handler){
    stop.push(webServer.register({kind:'exact',path:root+path,auth:'required',async handler(req,res,peer){
      if(!localOwner(req,peer)||req.headers.origin&&!localOrigin(req))return json(res,403,{code:'forbidden'});
      if(req.method!=='GET')return json(res,405,{code:'method'});
      try{await handler(req,res)}
      catch(err){
        const raw=err?.message;
        const native=safeModelError(err);
        const code=['dsh-route','dsh-route-provider','dsh-catalog-timeout','dsh-catalog-busy','dsh-catalog'].includes(raw)
          ?raw:native==='model-stream'?'dsh-catalog':native;
        json(res,code==='dsh-route'||code==='dsh-route-provider'?404:503,{code});
      }
    }}));
  }
  const memoryFor=(pairs,mode='voice')=>Array.isArray(pairs)?pairs.filter(pair=>
    pair&&pair.source===mode&&typeof pair.user==='string'&&
    typeof pair.assistant==='string'&&pair.assistant.length<=budgets[mode].chars&&
    !privateWorkIntent(pair.user)&&!privateWorkIntent(pair.assistant)).slice(-3):[];
  function command(path,intent,handler){
    stop.push(webServer.register({kind:'exact',path:root+path,auth:'required',async handler(req,res,peer){
      if(!localOwner(req,peer)||req.headers.origin&&!localOrigin(req)||
        req.headers['sec-fetch-site']==='cross-site')return json(res,403,{code:'forbidden'});
      if(req.method!=='POST')return json(res,405,{code:'method'});
      // Electron's signed same-origin protocol broker removes Origin while
      // forwarding the authenticated body. JSON AND a non-simple custom
      // header keep untrusted website forms and cross-origin fetch out.
      if(req.headers['x-purple-intent']!==intent||!/^application\/json(?:\s*;\s*charset=utf-8)?$/iu.test(req.headers['content-type']??''))
        return json(res,403,{code:'forbidden'});
      if(new URL(req.url,'http://127.0.0.1').searchParams.size)return json(res,400,{code:'typed-invalid'});
      let request;
      try{
        const buffers=[];let bytes=0;
        for await(const chunk of req){
          const b=Buffer.from(chunk);bytes+=b.length;
          if(bytes>9216)throw Error('typed-invalid');
          buffers.push(b);
        }
        request=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(Buffer.concat(buffers)));
        if(!request||typeof request!=='object'||Array.isArray(request))throw Error('typed-invalid');
      }catch{return json(res,400,{code:'typed-invalid'})}
      try{await handler(request,res,req)}
      catch(err){
        if(res.headersSent){if(!res.writableEnded)res.destroy();return}
        const whitelist=new Set(['copy-changed','copy-empty','copy-invalid','copy-mismatch','typed-conflict',...nativeErrors]);
        const code=whitelist.has(err?.message)?err.message:'journal';
        return json(res,['typed-conflict','copy-changed','copy-empty','copy-invalid','copy-mismatch'].includes(code)?409:503,{code});
      }
    }}));
  }
  try{
    if(journal?.find)route('journal',async(_req,res)=>{
      // Final scope check and publication inside the same journal call stack.
      try {await journal.find(sessionId=>json(res,200,{sessionId}))}
      catch {json(res,409,{code:'journal'})}
    });
    if(journal?.timeline)route('history',async(req,res)=>{
      const parsed=new URL(req.url,'http://127.0.0.1').searchParams;
      const before=parsed.get('before');
      if(parsed.size>(before===null?0:1)||before!==null&&!/^[a-z0-9.-]{1,100}$/u.test(before))
        return json(res,400,{code:'journal'});
      try {await journal.timeline(before,page=>json(res,200,page))}
      catch(error){json(res,409,{code:error?.message==='purple-history-cursor'?'history-cursor':'journal'})}
    });
    if(journal?.copyLegacy)command('copy-legacy','copy-legacy',async(body,res)=>{
      if(Object.keys(body).length!==2||!routeId(body.nativeId)||!(/^[a-f0-9]{64}$/u.test(body.digest??'')))
        return json(res,400,{code:'copy-invalid'});
      await journal.copyLegacy(body.nativeId,body.digest,result=>json(res,200,result));
    });
    if(journal?.typedStatus)command('typed-status','check-typed',async(body,res)=>{
      if(Object.keys(body).length!==3||!typedId(body.requestId)||!routeId(body.provider)||!routeId(body.model))
        return json(res,400,{code:'typed-invalid'});
      const row=await journal.typedStatus(body.requestId,{provider:body.provider,model:body.model});
      if(row)return json(res,200,{ok:true,state:'committed',row});
      const pending=typedFlight?.id===body.requestId&&typedFlight.route.provider===body.provider&&typedFlight.route.model===body.model;
      return json(res,200,{ok:true,state:pending?'pending':'unknown'});
    });
    if(journal?.saveTyped)command('typed-lease','prepare-typed',async(body,res,req)=>{
      if(Object.keys(body).length!==3||body.consent!==true||!routeId(body.provider)||!routeId(body.model))
        return json(res,400,{code:'typed-invalid'});
      if(disposed)return json(res,409,{code:'typed-lease'});
      const {selection,error}=table.select(body.provider,body.model);
      if(error)return json(res,409,{code:error});
      const now=pruneLeases();
      if(now===null)return json(res,409,{code:'typed-lease'});
      if(typedLeases.size>=leaseCapacity)return json(res,429,{code:'typed-lease-busy'});
      const requestId=randomUUID();
      // The host-issued ID is a one-use admission ticket, not authorization
      // to switch models or a proof of delivery. Nothing is written to disk.
      typedLeases.set(requestId,{selection,authority:req.headers.host,expires:now+leaseWindow});
      return json(res,200,{ok:true,requestId});
    });
    if(journal?.saveTyped)command('typed-stop','stop-typed',async(body,res)=>{
      if(Object.keys(body).length!==1||!typedId(body.requestId))return json(res,400,{code:'typed-invalid'});
      const active=typedFlight;
      const stopped=!!active&&active.id===body.requestId&&!active.committing&&!active.controller.signal.aborted;
      if(stopped)active.controller.abort('typed-stopped');
      json(res,200,{stopped});
    });
    if(journal?.saveTyped)command('typed','send-typed',async(body,res,req)=>{
      if(Object.keys(body).length!==5||body.consent!==true||!routeId(body.provider)||!routeId(body.model)||
        typeof body.text!=='string'||body.text.length>2000||!body.text.trim()||!typedId(body.requestId))
        return json(res,400,{code:'typed-invalid'});
      const text=body.text.trim();
      if(privateWorkIntent(text))return json(res,422,{code:'typed-private'});
      const {selection,error}=table.select(body.provider,body.model);
      if(error)return json(res,409,{code:error});
      const now=Date.now(),attemptId=body.requestId;
      const digest=createHmac('sha256',attemptKey).update(JSON.stringify([selection.provider,selection.model,text])).digest('hex');
      for(const [id,attempt] of typedAttempts)if(attempt.until<now&&!attempt.inFlight)typedAttempts.delete(id);
      const prior=typedAttempts.get(attemptId);
      if(prior&&prior.digest!==digest)return json(res,409,{code:'typed-conflict'});
      if(prior?.inFlight)return json(res,409,{code:'typed-busy'});
      pruneLeases();
      const lease=typedLeases.get(attemptId);
      if(prior||!lease||lease.authority!==req.headers.host||
        lease.selection.provider!==selection.provider||lease.selection.model!==selection.model||
        lease.selection.generation!==selection.generation){
        // Previous hosts, expired tickets and consumed attempts are receipt-
        // only. A durable match remains readable, but absence grants nothing.
        const row=await journal.typedStatus?.(attemptId,selection);
        if(row){
          if(row.user!==text)return json(res,409,{code:'typed-conflict'});
          return json(res,200,{ok:true,row});
        }
        return json(res,prior?.code?prior.status:409,{code:prior?.code??'typed-lease'});
      }
      if(res.destroyed||res.writableEnded||disposed)return;
      // Burn synchronously before the first await: concurrent POSTs cannot
      // both pass this gate. A fresh transmission requires a new user action.
      typedLeases.delete(attemptId);
      if(typedFlight)return json(res,409,{code:'typed-busy'});
      const existing=await journal.previousTyped(attemptId,selection,text);
      if(existing)return json(res,200,{ok:true,row:existing});
      if(typedFlight)return json(res,409,{code:'typed-busy'});
      if(res.destroyed||res.writableEnded||disposed)return;
      const ctrl=new AbortController(),attempt={digest,inFlight:true,until:now+10*60000};
      const flight=typedFlight={controller:ctrl,id:attemptId,route:selection,committing:false};
      if(typedAttempts.size>=128)typedAttempts.delete(typedAttempts.keys().next().value);
      typedAttempts.set(attemptId,attempt);
      // One POST owns the whole turn. Clients without this opt-in still receive
      // a plain JSON receipt, as do validation errors and idempotent replays.
      const streaming=req.headers.accept==='application/x-ndjson';
      const frame=event=>JSON.stringify(event)+'\n';
      function settle(status,result){
        attempt.inFlight=false;attempt.status=status;attempt.code=result.code;
        if(streaming){
          if(!res.destroyed&&!res.writableEnded)
            res.end(frame(result.ok?{type:'done',row:result.row}:{type:'error',code:result.code}));
          return;
        }
        return json(res,status,result);
      }
      const cancel=()=>ctrl.abort();
      res.once('close',cancel);
      const timer=setTimeout(()=>ctrl.abort('model-timeout'),28000);timer.unref?.();
      try{
        if(streaming){
          res.writeHead(200,{'Content-Type':'application/x-ndjson; charset=utf-8',
            'Cache-Control':'no-store, no-transform','X-Content-Type-Options':'nosniff'});
          res.flushHeaders?.();
        }
        const pairs=memoryFor(await journal.recent(selection,'typed'),'typed');
        if(!table.active(selection))throw Error('dsh-route-provider');
        if(ctrl.signal.aborted)throw Error('model-request');
        const answer=await speakThroughDsh(llm,selection,text,ctrl.signal,fragment=>{
          if(!streaming||ctrl.signal.aborted)return;
          if(res.destroyed||res.writableEnded){cancel();return}
          // speakThroughDsh filters tools, hidden reasoning and repeated blocks.
          res.write(frame({type:'delta',text:fragment}));
        },pairs,'typed');
        if(!table.active(selection))throw Error('dsh-route-provider');
        if(ctrl.signal.aborted)throw Error('model-request');
        flight.committing=true;
        const row=await journal.saveTyped(attemptId,selection,text,answer,ctrl.signal);
        return settle(200,{ok:true,row});
      }catch(e){
        const code=ctrl.signal.aborted?(['model-timeout','typed-stopped'].includes(ctrl.signal.reason)?ctrl.signal.reason:'model-request'):
          nativeErrors.has(e?.message)?e.message:'journal';
        return settle(503,{code});
      }finally{clearTimeout(timer);res.off('close',cancel);if(typedFlight===flight)typedFlight=null}
    });
    route('providers',(_req,res)=>json(res,200,{providers:table.providerRows()}));
    route('check',(req,res)=>{
      const params=new URL(req.url,'http://127.0.0.1').searchParams;
      const providers=params.getAll('provider'),models=params.getAll('model');
      if(params.size!==2||providers.length!==1||models.length!==1||!routeId(providers[0])||!routeId(models[0]))
        return json(res,400,{ok:false,code:'dsh-route'});
      // Local memory and registration only: never call listModels/prepareCall.
      json(res,200,table.inspect(providers[0],models[0]));
    });
    route('models',async(req,res)=>{
      const query=new URL(req.url,'http://127.0.0.1').searchParams;
      const value=query.getAll('provider');
      if(query.size!==1||value.length!==1)throw Error('dsh-route');
      json(res,200,{models:await table.models(value[0])});
    });
    const voice=registerVoiceHost(webServer,{
      ...voiceOptions,
      configureWake(message){
        if(message.mode==='model'){
          if(message.consent!==true)return {wakeHealth:()=> 'dsh-consent'};
          const {selection,error}=table.select(message.provider,message.model);
          if(error)return {wakeHealth:()=>error};
          return {...mediaConfig(),route:selection,model:selection.model,
            routeActive:()=>table.active(selection),singleTurn:true,memory:message.memory===true,journal:message.journal===true?journal:null,privacyWork:privateWorkIntent};
        }
        return {wakeHealth:()=> 'dsh-model-required'};
      },
      configureSession(message){
        if(Object.hasOwn(message,'key'))return {health:()=> 'dsh-route'};
        if(message.mode!=='model')return {health:()=> 'dsh-model-required'};
        if(message.consent!==true)return {health:()=> 'dsh-consent'};
        // Pure local registration check before opening the microphone.
        // Provider credentials, quota and exact model resolve on the first
        // authorized text turn, not during setup or standby.
        const {selection,error}=table.select(message.provider,message.model);
        if(error)return {health:()=>error};
        return {...mediaConfig(),model:selection.model,route:selection,singleTurn:true,memory:message.memory===true,journal:message.journal===true?journal:null,privacyWork:privateWorkIntent};
      },
      reply(config,history,signal,write,exchanges){
        if(!config.route)throw Error('dsh-route');
        if(!table.active(config.route))throw Error('dsh-route-provider');
        return speakThroughDsh(llm,config.route,history.at(-1),signal,write,config.memory?memoryFor(exchanges):[]);
      }
    });
    stop.push(voice.dispose);
    return {dispose:close,refresh(){
      // DSH supplies no affected provider or registration identity here. A
      // replacement can keep the same public provider ID and label.
      table.expire();typedLeases.clear();typedFlight?.controller.abort();voice.service.revokeModelRoute();
    }};
  }catch(e){close();throw e}
}
