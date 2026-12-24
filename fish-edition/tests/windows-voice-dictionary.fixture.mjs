// SPDX-License-Identifier: GPL-3.0-only
// Source-only: real production Node entrypoints, in-memory DSH/WS/storage/workers.
import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import {cpSync,mkdirSync,mkdtempSync,realpathSync,rmSync,writeFileSync} from 'node:fs';
import {registerHooks} from 'node:module';
import {tmpdir} from 'node:os';
import {dirname,join,resolve} from 'node:path';
import {fileURLToPath,pathToFileURL} from 'node:url';

const root=resolve(process.argv[2]??fileURLToPath(new URL('../',import.meta.url)));
const scratch=realpathSync(mkdtempSync(join(tmpdir(),'vox-win-dictionary-')));
const plugin=join(scratch,'plugin'),voice=join(plugin,'voice');
const dictionary=join(voice,'studio','zipvoice','english-words.txt');
const live='/dsh-purple-live/v1',dsh=live+'/dsh/';
const route={provider:'fixture-provider',model:'fixture-model'},draft='今天天气怎么样';
const answer='Hello AI zxqz。';
const owner={principal:{kind:'owner'}};
const origin='http://127.0.0.1:19080';
const counters={media:0,stream:0,workers:0};
let passed=0;
const pass=()=>++passed;
const imported=relative=>import(pathToFileURL(join(plugin,relative)).href);
globalThis.fetch=()=>assert.fail('no fetch permitted in this fixture');
const wsStub='data:text/javascript,'+encodeURIComponent(`
  import {EventEmitter} from 'node:events';
  export const WebSocket={OPEN:1};
  export class WebSocketServer extends EventEmitter{
    handleUpgrade(_request,_socket,_head,accept){accept(_socket.fixtureWs)}
    close(){}
  }
`);
const hooks=registerHooks({resolve(spec,ctx,next){
  if(spec==='../vendor/ws/wrapper.mjs'&&(ctx.parentURL?.endsWith('/voice/service.mjs')||ctx.parentURL?.endsWith('/lib/bridge.mjs')))
    return {url:wsStub,shortCircuit:true};
  return next(spec,ctx);
}});

function host(){
  const http=new Map(),upgrade=new Map();
  return {http,upgrade,
    register({path,handler}){http.set(path,handler);return ()=>http.delete(path)},
    registerUpgrade({path,handler}){upgrade.set(path,handler);return ()=>upgrade.delete(path)},
  };
}
const mockLlm={
  listProviders:()=>[{id:route.provider,name:'Fixture'}],
  listModels:async()=>[{provider:route.provider,id:route.model,name:'Mock Model'}],
  prepareCall(config){
    assert.deepEqual([config.provider,config.model],[route.provider,route.model]);
    assert.equal(config.key,undefined);
    assert.equal(config.apiKey,undefined);
    return {config,async *stream({messages}){
      counters.stream++;
      assert.equal(messages.at(-1).content[0].text,draft);
      yield {type:'text-delta',index:0,text:answer};
      yield {type:'finish',reason:{kind:'stop'}};
    }};
  },
  stream(){assert.fail('unexpected fallback')}
};
function req(){return {headers:{host:new URL(origin).host,origin,'sec-fetch-site':'same-origin'},socket:{remoteAddress:'127.0.0.1'}}}
async function request(host,suffix,{data,intent,peer=owner,foreign=false}={}){
  const parts=req();
  if(foreign)parts.headers.origin='http://localhost:19081';
  const res=Object.assign(new EventEmitter(),{
    status:0,body:null,
    writeHead(status){this.status=status},
    end(data){this.body=JSON.parse(data);this.writableEnded=true}
  });
  await host.http.get(dsh+suffix.split("?")[0])({
    ...parts,method:data?'POST':'GET',url:dsh+suffix,
    headers:{...parts.headers,...(data?{'x-purple-intent':intent,'content-type':'application/json'}:{})},
    async *[Symbol.asyncIterator](){if(data)yield Buffer.from(JSON.stringify(data))}
  },res,peer);
  return res;
}
function connect(host,{peer=owner,crossOrigin=false,remote=false}={}){
  const ws=Object.assign(new EventEmitter(),{
    readyState:1,bufferedAmount:0,messages:[],
    send(data){this.messages.push(typeof data==='string'?JSON.parse(data):data)},
    terminate(){this.readyState=3},
    close(code){this.closeCode=code;this.terminate()}
  });
  const socket={fixtureWs:ws,end(data){this.rejection=data}};
  const request=req();
  if(crossOrigin)request.headers.origin='http://localhost:19081';
  if(remote)request.socket.remoteAddress='192.0.2.1';
  host.upgrade.get(live+'/call')(request,socket,Buffer.alloc(0),peer);
  return {ws,rejection:socket.rejection};
}
function msg(ws,payload){ws.emit('message',Buffer.from(JSON.stringify(payload)),false)}
const dictionaryWords=Array.from({length:100000},(_,i)=>{
  let key='zzfixture';
  for(let n=0;n<4;n++){key+=String.fromCharCode(97+i%26);i=Math.floor(i/26)}
  return key;
}).concat([...'abcdefghijklmnopqrstuvwxyz'],'hello');
function fakeFile(rel,contents=''){const path=join(voice,rel);mkdirSync(dirname(path),{recursive:true});writeFileSync(path,contents)}

try {
  cpSync(join(root,'platforms','windows','arch','plugin'),plugin,{recursive:true});
  const [{default:plug},{registerDshModelHost},{settings}]=await Promise.all([
    imported('lib/index.js'),imported('voice/dsh-route.mjs'),imported('voice/settings.mjs'),
  ]);

  const production=host(),domains=new Map();
  let clean;
  const ctx={webServer:production,llm:mockLlm,
    storageDomain:{async open(def){
      if(!domains.has(def.name))domains.set(def.name,new Map());
      const domain=domains.get(def.name);
      return {table(name){
        if(!domain.has(name))domain.set(name,new Map());
        const table=domain.get(name);
        return {get:key=>table.get(key),entries:()=>table.entries(),async put(key,value){
          table.set(key,def.tables[name].valueSchema.parse(value));
        }};
      },async close(){}};
    }},
    workspaceRegistry:{archivedSessionIds:[]},
    sessionQuery:{readSession(){assert.fail('must not read the existing DSH session')}},
    on(){return ()=>{}}
  };
  plug.apply({inject(_deps,apply){apply({...ctx,effect(fn){clean=fn()}})}});
  try {
    assert.equal((await request(production,'providers',{peer:{principal:{kind:'guest'}}})).status,403);pass();
    assert.equal((await request(production,'providers',{foreign:true})).status,403);pass();
    assert.equal((await request(production,'providers')).body.providers[0].id,route.provider);pass();
    assert.equal((await request(production,'models?provider='+route.provider)).body.models[0].id,route.model);pass();
    const prepared=await request(production,'typed-lease',{data:{...route,consent:true},intent:'prepare-typed'});
    assert.equal(prepared.status,200);pass();
    const body={...route,consent:true,requestId:prepared.body.requestId,text:draft};
    const wrong=await request(production,'typed',{data:{...body,model:'another-model'},intent:'send-typed'});
    assert.equal(wrong.status,409);assert.equal(counters.stream,0);pass();
    const response=await request(production,'typed',{data:body,intent:'send-typed'});
    assert.equal(response.status,200);assert.equal(response.body.row.assistant,answer);assert.equal(counters.stream,1);pass();
    const retry=await request(production,'typed',{data:body,intent:'send-typed'});
    assert.equal(retry.status,200);assert.equal(counters.stream,1);pass();
  } finally {clean?.()}

  // These runtime stubs are only presence markers. Nothing spawns or synthesizes.
  const fixture=host();
  const workers=[];
  const runtime=registerDshModelHost(fixture,mockLlm,{
    mediaConfig(){counters.media++;return settings({},{platform:'win32',arch:'x64',home:scratch,localTest:true})},
    voiceOptions:{
      createHistory(){assert.fail('no voice history requested')},
      startWorker(config,emit){
        counters.workers++;
        const worker={config,emit,say:[],closed:false,
          send(value){if(value.t==='say')this.say.push(value);return true},
          close(){this.closed=true}};
        workers.push(worker);
        return worker;
      }
    },
  });
  const enable=(ws,t='start',override={})=>msg(ws,{t,mode:'model',...route,consent:true,...(t==='start'?{history:false}:{}),...override});
  function fails(code,t='start',patch={}){
    const before=[counters.workers,counters.stream];
    const {ws}=connect(fixture);
    enable(ws,t,patch);
    assert.deepEqual(ws.messages,[{t:'error',code}]);
    assert.equal(ws.closeCode,1011);
    assert.deepEqual([counters.workers,counters.stream],before);
    pass();
  }
  try {
    for(const rejection of [{crossOrigin:true},{remote:true},{peer:{principal:{kind:'guest'}}}]){
      assert.match(connect(fixture,rejection).rejection,/^HTTP\/1.1 403 /u);pass();
    }
    fails('dsh-consent','start',{consent:false});
    fails('dsh-consent','arm',{consent:false});
    fails('dsh-route-provider','start',{provider:'invalid'});
    fails('dsh-route-provider','arm',{provider:'invalid'});
    fails('dsh-route','start',{key:'forbidden-provider-key'});
    assert.equal(counters.media,0);pass();
    fails('asr-config');
    for(const file of ['native/xiaoziears.exe','native/xiaozitts.exe','native/onnxruntime.dll','native/sherpa-onnx-c-api.dll',
      'silero_vad.onnx','asr/tokens.txt','asr/encoder.int8.onnx','asr/decoder.int8.onnx','studio/reference.wav',
      'kws-wenetspeech/tokens.txt','kws-wenetspeech/encoder.int8.onnx','kws-wenetspeech/decoder.int8.onnx',
      'kws-wenetspeech/joiner.int8.onnx','kws-wenetspeech/keywords.txt',
      'studio/zipvoice/tokens.txt','studio/zipvoice/encoder.int8.onnx','studio/zipvoice/decoder.int8.onnx',
      'studio/zipvoice/lexicon.txt','studio/zipvoice/vocos_24khz.onnx'])fakeFile(file);
    fails('tts-config');fails('tts-config','arm');
    fakeFile('studio/reference.txt','仅用于测试');
    fakeFile('studio/profile.json','{}');
    fails('tts-dictionary');fails('tts-dictionary','arm');
    mkdirSync(dictionary);fails('tts-dictionary');rmSync(dictionary,{recursive:true});
    for(const bad of ['', 'a\nb\nhello\n',dictionaryWords.filter(word=>word!=='z').join('\n'),
      [...dictionaryWords,'not a valid token'].join('\n')]){
      writeFileSync(dictionary,bad);fails('tts-dictionary');
    }
    // A corrected package is picked up without restarting the service. CRLF is also valid.
    writeFileSync(dictionary,dictionaryWords.join('\r\n'));
    const manual=connect(fixture).ws;
    enable(manual);
    assert.deepEqual(workers.map(w=>w.config.role),['asr','tts']);
    assert.equal(workers[1].config.script,join(voice,'native','xiaozitts.exe'));
    assert.equal(workers[1].config.args[0],'studio/zipvoice');pass();
    workers[0].emit({t:'ready'});workers[1].emit({t:'ready'});
    assert.ok(manual.messages.some(m=>m.t==='ready'));pass();
    workers[0].emit({t:'onset'});workers[0].emit({t:'final',text:draft});
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(workers[1].say[0]?.text,'hello a i z x q z。');
    assert.equal(counters.stream,2);pass();
    msg(manual,{t:'stop'});

    const armed=connect(fixture).ws;
    enable(armed,'arm');
    assert.deepEqual(workers.map(w=>w.config.role),['asr','tts','wake']);
    workers[2].emit({t:'ready'});
    assert.ok(armed.messages.some(m=>m.t==='ready'&&m.wake===true));
    assert.equal(counters.stream,2);pass();
    msg(armed,{t:'stop'});
    assert.ok(workers.every(w=>w.closed));pass();
  } finally {runtime.dispose()}
  console.log(`PASS: ${passed} Windows dictionary/session checks. No DSH, real media, network or credentials accessed.`);
} finally {
  hooks.deregister();
  rmSync(scratch,{recursive:true,force:true});
}
