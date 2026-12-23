import assert from 'node:assert/strict';
import {test} from 'node:test';
import {cpSync,mkdtempSync,rmSync,readFileSync,readdirSync} from 'node:fs';
import {join,resolve} from 'node:path';
import {tmpdir} from 'node:os';
import {EventEmitter} from 'node:events';
import {Readable} from 'node:stream';
import {complete,runTurn} from '../platforms/windows/arch/plugin/voice/voxdesk.mjs';
import plugin from '../platforms/windows/arch/plugin/lib/index.js';

const route={provider:'mock',model:'local'};
const signal=new AbortController().signal;
const request={messages:[{role:'user',content:'测试'}],tools:[],maxTokens:80};
function host(stream){
  return {listProviders:()=>[{id:'mock',name:'Offline'}],prepareCall:async config=>({config,stream})};
}

test('DSH keeps only visible text and counts usage once',async()=>{
  const llm=host(async function*(){
    yield {type:'reasoning-delta',index:0,text:'private'};
    yield {type:'text-delta',index:1,text:'紫'};
    yield {type:'block-end',index:1,block:{type:'text',text:'紫'}};
    yield {type:'usage',usage:{inputTokens:7,outputTokens:3,cacheReadTokens:5,cacheWriteTokens:4,totalTokens:19}};
    yield {type:'finish',reason:{kind:'stop'}};
  });
  const reply=await complete(llm,route,request,signal);
  assert.equal(reply.text,'紫');
  assert.deepEqual(reply.usage,{prompt_tokens:16,completion_tokens:3,cache_hit_tokens:5,total_tokens:19});
});

test('no fallback on route change, incomplete stream, unknown tool or cancellation',async()=>{
  const bad=host(async function*(){yield {type:'text-delta',index:0,text:'partial'}});
  await assert.rejects(complete(bad,route,request,signal));
  await assert.rejects(complete(bad,route,request,AbortSignal.abort()));
  await assert.rejects(complete({prepareCall:()=>({config:{}})},route,request,signal));
  await assert.rejects(complete(host(async function*(){
    yield {type:'block-end',index:0,block:{type:'tool-call',id:'1',name:'unknown',arguments:'{}'}};
    yield {type:'finish',reason:{kind:'tool-calls'}};
  }),route,request,signal));
});

test('plugin registers only owner routes and rejects legacy consent',async t=>{
  const routes=new Map();
  const webServer={register(r){routes.set(r.path,r);return ()=>routes.delete(r.path)},registerUpgrade(r){return this.register(r)}};
  const ctx={webServer,llm:host(()=>assert.fail()),effect(fn){t.after(fn())},on(){}};
  plugin.apply({inject(names,fn){assert.deepEqual(names,['webServer','llm']);fn(ctx)}});
  assert.ok([...routes.values()].every(r=>r.auth==='required'));
  assert.ok(![...routes.keys()].some(p=>/journal|history|typed/.test(p)));
  const chat=routes.get('/voxdesk-live/v1/dsh/chat');
  for(const [kind,expected] of [['visitor',403],['owner',400]]){
    const req=Object.assign(Readable.from(['{"consent":true,"text":"hi"}']),{
      headers:{host:'localhost','x-purple-intent':'voxdesk-chat','content-type':'application/json'},
      socket:{remoteAddress:'127.0.0.1'},method:'POST',url:chat.path});
    const res=Object.assign(new EventEmitter(),{writeHead(code){this.status=code},end(){}});
    await chat.handler(req,res,{principal:{kind}});
    assert.equal(res.status,expected);
  }
});

test('JS → real Python VoiceApp → recall tool → DSH → same VoxDesk conversation',async t=>{
  const root=mkdtempSync(join(tmpdir(),'voxdesk-test-'));
  t.after(()=>rmSync(root,{recursive:true,force:true}));
  for(const name of readdirSync('.').filter(n=>n.endsWith('.py')).concat(['tts/src','audio/src'])){
    cpSync(name,join(root,name),{recursive:true});
  }
  let calls=0,followup=false;
  const llm=host(async function*({messages,tools,maxTokens}){
    yield {type:'usage',usage:{inputTokens:8,outputTokens:2}};
    const last=messages.at(-1);
    if(maxTokens!==8){
      calls++;
      if(calls===1){
        assert.ok(tools.some(t=>t.name==='recall'));
        assert.ok(!tools.some(t=>t.name==='web_search'));
        yield {type:'block-end',index:0,block:{type:'tool-call',name:'recall',id:'t1',arguments:'{"query":"蓝莓"}'}};
        yield {type:'finish',reason:{kind:'tool-calls'}};
        return;
      }
      if(calls===2){
        assert.equal(last.role,'tool');
        assert.equal(last.toolCallId,'t1');
        assert.equal(messages.at(-2).content.at(-1).name,'recall');
      }else followup=JSON.stringify(messages).includes('蓝莓');
    }
    yield {type:'text-delta',index:0,text:maxTokens===8?'neutral':'记住了。'};
    yield {type:'finish',reason:{kind:'stop'}};
  });
  const options={root,python:resolve(process.env.VOXDESK_PYTHON??'.venv/Scripts/python.exe')};
  const first=await runTurn(llm,route,{text:'我喜欢蓝莓。',source:'voice'},signal,options);
  assert.equal(first.text,'记住了。');
  assert.equal(first.toolRounds,1);
  assert.equal(first.calls,3);
  assert.deepEqual(first.usage,{prompt_tokens:24,completion_tokens:6});
  const next=await runTurn(llm,route,{text:'我喜欢什么？',source:'text',conversation:first.conversation},signal,options);
  assert.equal(next.conversation,first.conversation);
  assert.ok(followup);
  const files=readdirSync(join(root,'data/chats')).filter(x=>x.endsWith('.json'));
  assert.equal(files.length,1);
  assert.ok(readFileSync(join(root,'data/chats',files[0]),'utf8').includes('蓝莓'));
});
import {createServer} from 'node:http';
import {once} from 'node:events';
import {createRequire} from 'node:module';
import {registerDshModelHost} from '../platforms/windows/arch/plugin/voice/dsh-route.mjs';

test('loopback audio: synthetic ASR → VoxDesk → caption → PCM → played', {timeout:15000},async t=>{
  const root=mkdtempSync(join(tmpdir(),'voxdesk-audio-'));
  const WebSocket=createRequire(new URL('../platforms/windows/arch/plugin/package.json',import.meta.url))('ws');
  const server=createServer();
  const endpoints=new Map();
  const web={register(r){endpoints.set(r.path,r);return ()=>endpoints.delete(r.path)},
    registerUpgrade(r){server.on('upgrade',(req,sock,head)=>r.handler(req,sock,head,{principal:{kind:'owner'}}));return ()=>server.removeAllListeners('upgrade')}};
  for(const name of readdirSync('.').filter(n=>n.endsWith('.py')).concat(['tts/src','audio/src'])){
    cpSync(name,join(root,name),{recursive:true});
  }
  const llm=host(async function*({maxTokens}){
    yield {type:'text-delta',index:0,text:maxTokens===8?'neutral':'早上好。'};
    yield {type:'finish',reason:{kind:'stop'}};
  });
  const instance=registerDshModelHost(web,llm,{
    bridgeOptions:{root,python:resolve(process.env.VOXDESK_PYTHON??'.venv/Scripts/python.exe')},
    mediaConfig:()=>({health:()=>'',asr:'asr',tts:'tts'}),
    voiceOptions:{words:()=>new Set(),startWorker(role,emit){
      queueMicrotask(()=>emit({t:'ready'}));
      return {close(){},send(frame){
        if(role==='asr'&&frame.pcm){
          emit({t:'onset'});emit({t:'final',text:'早安'});
        }else if(role==='tts'&&frame.t==='say'){
          queueMicrotask(()=>{
            emit({...frame,t:'pcm',pcm:'AQACAA=='});
            emit({...frame,t:'done'});
          });
        }
        return true;
      }};
    }}
  });
  server.listen(0,'127.0.0.1');
  await once(server,'listening');
  const addr='127.0.0.1:'+server.address().port;
  const socket=new WebSocket('ws://'+addr+'/voxdesk-live/v1/call',{origin:'http://'+addr});
  t.after(()=>{socket.terminate();instance.dispose();server.close();rmSync(root,{recursive:true,force:true,maxRetries:3})});
  await once(socket,'open');
  let pcm,caption;
  const finished=new Promise((resolve,reject)=>{
    socket.on('message',(buf,binary)=>{
      if(binary){pcm=buf;return}
      const msg=JSON.parse(buf);
      if(msg.t==='ready')socket.send(Buffer.alloc(1024));
      if(msg.t==='caption')caption=msg.text;
      if(msg.t==='error'||msg.t==='turn-error')reject(Error(msg.code));
      if(msg.t==='finished')resolve(msg);
    });
    socket.on('close',()=>reject(Error('closed')));
  });
  socket.send(JSON.stringify({t:'start',protocol:1,...route,mode:'model',scope:'voxdesk-v1',consent:true}));
  const msg=await finished;
  assert.equal(caption,'早上好。');
  assert.equal(pcm.readUInt32BE(0),msg.turn);
  assert.equal(pcm.readUInt32BE(4),msg.playbackId);
  const file=join(root,'data/chats',readdirSync(join(root,'data/chats')).find(n=>n.endsWith('.json')));
  const before=readFileSync(file,'utf8');
  assert.ok(before.includes(caption));
  for(const playbackId of [msg.playbackId+1,msg.playbackId,msg.playbackId]){
    socket.send(JSON.stringify({t:'played',turn:msg.turn,epoch:msg.epoch,playbackId}));
  }
  socket.ping();
  await once(socket,'pong');
  assert.equal(readFileSync(file,'utf8'),before);
});

test('typed request releases its slot on model revocation, even if the adapter stalls',{timeout:12000},async t=>{
  const root=mkdtempSync(join(tmpdir(),'voxdesk-revoke-'));
  for(const name of readdirSync('.').filter(n=>n.endsWith('.py')).concat(['tts/src','audio/src'])){
    cpSync(name,join(root,name),{recursive:true});
  }
  const endpoints=new Map();
  const web={register(r){endpoints.set(r.path,r);return ()=>endpoints.delete(r.path)},registerUpgrade(r){return this.register(r)}};
  let started;
  const preparing=new Promise(resolve=>{started=resolve});
  const llm=host(async function*({maxTokens}){
    yield {type:'text-delta',index:0,text:maxTokens===8?'neutral':'第二次请求成功。'};
    yield {type:'finish',reason:{kind:'stop'}};
  });
  const original=llm.prepareCall;
  llm.prepareCall=()=>{started();return new Promise(()=>{})};
  const instance=registerDshModelHost(web,llm,{bridgeOptions:{root,python:resolve(process.env.VOXDESK_PYTHON??'.venv/Scripts/python.exe')}});
  t.after(()=>{instance.dispose();rmSync(root,{recursive:true,force:true,maxRetries:3})});
  const endpoint=endpoints.get('/voxdesk-live/v1/dsh/chat');
  async function send(){
    const body={...route,text:'你好',consent:'voxdesk-v1'};
    const req=Object.assign(Readable.from([JSON.stringify(body)]),{
      headers:{host:'localhost','x-purple-intent':'voxdesk-chat','content-type':'application/json'},
      socket:{remoteAddress:'127.0.0.1'},method:'POST',url:endpoint.path});
    const res=Object.assign(new EventEmitter(),{writeHead(code){this.status=code},end(raw){this.json=JSON.parse(raw)}});
    await endpoint.handler(req,res,{principal:{kind:'owner'}});
    return res;
  }
  const first=send();
  await preparing;
  instance.refresh();
  assert.equal((await first).status,503);
  llm.prepareCall=original;
  const second=await send();
  assert.equal(second.status,200);
  assert.equal(second.json.text,'第二次请求成功。');
  assert.equal(second.json.usage,null);
  assert.equal(second.json.conversation,undefined);
});
