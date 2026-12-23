import {fitsVoiceText} from './text-budget.mjs';
import {runTurn} from './voxdesk.mjs';
import {parsePurplePendingCommand} from './pending-intent.mjs';
import {parsePurpleWorkCommand} from './work-intent.mjs';
import {localOwner,localOrigin,registerVoiceHost} from './service.mjs';
import {LIVE} from './settings.mjs';
import {localMediaConfig} from '../demo/media-config.mjs';
const root=LIVE+'/dsh/';
const routeId=value=>typeof value==='string'&&/^[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,159}$/u.test(value);
const catalogTtl=5*60*1000;
export function privateWorkIntent(utterance){
  const text=utterance.normalize('NFKC').toLowerCase().replace(/[\s._-]+/g,'');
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
export function registerDshModelHost(webServer,llm,{mediaConfig=localMediaConfig,clock,catalogTimeoutMs=9000,voiceOptions={},bridgeOptions}={}){
  const table=routes(llm,clock,catalogTimeoutMs),stop=[];
  let typedSession=null;
  async function chat(config,text,source,signal){
    if(!table.active(config.route)||!fitsVoiceText(text)||!text.trim()||privateWorkIntent(text))throw Error('dsh-route');
    try{
      const result=await runTurn(llm,config.route,{text,source,conversation:config.conversation??''},signal,bridgeOptions);
      if(!table.active(config.route)||signal.aborted)throw Error('model-request');
      config.conversation=result.conversation;
      return result;
    }catch(e){throw Error(nativeErrors.has(e?.message)?e.message:safeModelError(e))}
  }
  let disposed=false,typedFlight=null;
  const close=()=>{
    if(disposed)return;
    disposed=true;typedFlight?.controller.abort();table.dispose();for(const off of stop.splice(0).reverse())try{off()}catch{}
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
        return json(res,503,{code:nativeErrors.has(err?.message)?err.message:'model-stream'});
      }
    }}));
  }
  try{
    command('chat','voxdesk-chat',async(body,res)=>{
      if(body.consent!=='voxdesk-v1'||!fitsVoiceText(body.text)||!body.text.trim()||privateWorkIntent(body.text))
        return json(res,400,{code:'typed-invalid'});
      if(typedFlight)return json(res,409,{code:'busy'});
      const {selection,error}=table.select(body.provider,body.model);
      if(error)return json(res,400,{code:error});
      if(typedSession?.route.provider!==selection.provider||typedSession.route.model!==selection.model)
        typedSession={route:selection};
      const controller=new AbortController();
      typedFlight={controller};
      const cancel=()=>controller.abort();
      res.once('close',cancel);
      const timer=setTimeout(cancel,90000);
      try{
        const {text,usage,calls,toolRounds}=await chat(typedSession,body.text,'text',controller.signal);
        json(res,200,{text,usage,calls,toolRounds});
      }finally{
        clearTimeout(timer);res.off('close',cancel);typedFlight=null;
      }
    });
    route('providers',(_req,res)=>json(res,200,{providers:table.providerRows()}));
    route('check',(req,res)=>{
      const params=new URL(req.url,'http://127.0.0.1').searchParams;
      const providers=params.getAll('provider'),models=params.getAll('model');
      if(params.size!==2||providers.length!==1||models.length!==1||!routeId(providers[0])||!routeId(models[0]))
        return json(res,400,{ok:false,code:'dsh-route'});
      // Check local registration without invoking a provider.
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
          if(message.consent!==true||message.scope!=='voxdesk-v1')return {wakeHealth:()=> 'dsh-consent'};
          const {selection,error}=table.select(message.provider,message.model);
          if(error)return {wakeHealth:()=>error};
          return {...mediaConfig(),route:selection,model:selection.model,
            routeActive:()=>table.active(selection),privacyWork:privateWorkIntent};
        }
        return {wakeHealth:()=> 'dsh-model-required'};
      },
      configureSession(message){
        if(Object.hasOwn(message,'key'))return {health:()=> 'dsh-route'};
        if(message.mode!=='model')return {health:()=> 'dsh-model-required'};
        if(message.consent!==true||message.scope!=='voxdesk-v1')return {health:()=> 'dsh-consent'};
        // Pure local registration check before opening the microphone.
        // Provider credentials, quota and exact model resolve on the first
        // authorized text turn, not during setup or standby.
        const {selection,error}=table.select(message.provider,message.model);
        if(error)return {health:()=>error};
        return {...mediaConfig(),model:selection.model,route:selection,privacyWork:privateWorkIntent};
      },
      async reply(config,text,signal,write){
        const {text:answer}=await chat(config,text,'voice',signal);
        write(answer,answer);
        return answer;
      }
    });
    stop.push(voice.dispose);
    return {dispose:close,refresh(){
      // DSH supplies no affected provider or registration identity here. A
      // replacement can keep the same public provider ID and label.
      table.expire();typedSession=null;typedFlight?.controller.abort();voice.service.revokeModelRoute();
    }};
  }catch(e){close();throw e}
}
