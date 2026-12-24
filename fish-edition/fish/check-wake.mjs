// Staged plugin + live Python and native ASR. Inject wake and text events only.
// No microphone, credentials, online model or audio device.
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {setTimeout as delay} from 'node:timers/promises';
import {pathToFileURL} from 'node:url';
import {resolve} from 'node:path';
const load=(base,file)=>import(pathToFileURL(resolve(base,file)));
const {makeVoiceService}=await load(process.argv[2],'voice/service.mjs');
const {pipeWorker}=await load(process.argv[2],'voice/process.mjs');
const {default:WS}=await load(process.argv[2],'vendor/ws/wrapper.mjs');
const {localMediaConfig}=await load(process.argv[3],'demo/media-config.mjs');
const media=localMediaConfig(),home=process.env.VOX_DUPLEX_HOME;
const events=[],calls=[],live=new Set(),frame=Buffer.alloc(1024);
let emit,previous,trigger,packets=[];
const idle=450;
const realIdle=process.argv.includes('--idle');
const service=makeVoiceService({
  wakeQuietMs:realIdle?undefined:idle,wakeCooldownMs:realIdle?undefined:0,
  configureWake:()=>({...media,route:{},routeActive:()=>true,memory:true}),
  async reply(_,texts,signal,feed){
    calls.push(texts[0]);await delay(idle+50);
    feed('好的。','好的。');return '好的。';
  },
  startWorker(config,receive,fault){
    const role=config.role;
    assert.ok(!live.has(role));live.add(role);
    if(role==='wake'){
      const native=pipeWorker(config,receive,fault);
      return {send(p){
        if(trigger){trigger=false;queueMicrotask(()=>receive({t:'wake',from:1}));return true}
        return native.send(p);
      },close(){live.delete(role);native.close()}};
    }
    if(role==='asr'){
      previous=emit;emit=receive;
      const native=pipeWorker(config,receive,fault);
      return {send(p){packets.push(p);return native.send(p)},close(){live.delete(role);native.close()}};
    }
    queueMicrotask(()=>receive({t:'ready'}));
    return {close(){live.delete(role)},send(p){
      if(p.t==='say')queueMicrotask(()=>{
        receive({...p,t:'pcm',pcm:frame.toString('base64')});receive({...p,t:'done'});
      });
      return true;
    }};
  }
});
const server=createServer();
server.on('upgrade',(r,s,h)=>service.upgrade(r,s,h,{principal:{kind:'owner'}}));
await new Promise(ok=>server.listen(0,'127.0.0.1',ok));
const addr='127.0.0.1:'+server.address().port;
const ws=new WS('ws://'+addr+'/dsh-purple-live/v1/call',{origin:'http://'+addr});
ws.on('message',(buf,binary)=>{if(!binary)events.push(JSON.parse(buf))});
async function wait(t){
  for(let i=0;i<2400;i++){
    const k=events.findIndex(e=>e.t===t);
    if(k>=0)return events.splice(k,1)[0];
    if(events.some(e=>e.t==='error')||ws.readyState===3)break;
    await delay(15);
  }
  throw Error('Missing '+t+': '+events.map(e=>e.t+' '+(e.code||'')).join(','));
}
function say(senseId,text){
  emit({t:'onset',senseId});emit({t:'endpoint',senseId,quietMs:700});emit({t:'final',senseId,text});
}
try{
  await new Promise(ok=>ws.once('open',ok));
  ws.send(JSON.stringify({t:'arm',protocol:1,mode:'model',provider:'mock',model:'mock',consent:true,duplex:'natural'}));
  const {epoch}=await wait('hello');await wait('ready');
  for(const mode of realIdle?['natural']:['natural','classic','natural']){
    assert.deepEqual([...live],['wake']);
    if(mode==='classic')delete process.env.VOX_DUPLEX_HOME;else process.env.VOX_DUPLEX_HOME=home;
    packets=[];trigger=true;ws.send(frame);await wait('awoken');
    for(let i=0;i<12;i++)ws.send(frame);
    await wait('wake-open');
    for(let i=0;i<38;i++)ws.send(frame);
    assert.equal((await wait('duplex-mode')).mode,mode);await wait('wake-ready');await wait('listening');
    if(realIdle){
      const start=performance.now(),silence=setInterval(()=>ws.send(frame),32);
      let ms;
      try{await wait('standby');ms=performance.now()-start;await delay(1500)}finally{clearInterval(silence)}
      assert.ok(ms>29500&&ms<33500);assert.deepEqual([...live],['wake']);
      assert.ok(!events.some(e=>e.t==='duplex-mode'));
      console.log('PASS idle with silence',Math.round(ms),'ms, only wake remains');break;
    }
    await delay(110);
    assert.ok(packets.length&&packets.every(p=>(p.duplex||'classic')===mode));
    assert.ok(!events.some(e=>e.t==='duplex-mode'));
    previous?.({t:'onset',senseId:99});
    if(mode==='natural'&&!calls.length){
      say(1,'我有个疑惑');say(2,'为什么海水是咸的');
      const out=await wait('finished');assert.deepEqual(calls,['我有个疑惑，为什么海水是咸的']);
      await delay(idle+80);assert.ok(live.has('asr'));
      say(3,'嗯');assert.equal((await wait('gain')).soft,true);assert.equal((await wait('gain')).soft,false);
      ws.send(JSON.stringify({t:'played',epoch,turn:out.turn,playbackId:out.playbackId}));
      await delay(90);say(4,'那湖水呢');await wait('finished');assert.equal(calls[1],'那湖水呢');
      say(5,'停');await wait('listening');assert.equal(calls.length,2);
    }
    await wait('standby');assert.deepEqual([...live],['wake']);
    console.log('PASS',mode,'wake → dialogue → standby');
  }
  assert.equal(calls.length,realIdle?0:2);
}finally{ws.terminate();service.dispose();server.close()}
