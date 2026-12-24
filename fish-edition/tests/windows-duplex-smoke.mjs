// SPDX-License-Identifier: GPL-3.0-only
// Optional offline smoke: pass the assembled plugin directory. Real native
// synthesis + recognition, synthetic input only, no credentials or network model.
import assert from 'node:assert/strict';
import {join,resolve} from 'node:path';
import {pathToFileURL} from 'node:url';
import {createServer} from 'node:http';
import {setTimeout as sleep} from 'node:timers/promises';

const root=resolve(process.argv[2]);
const load=file=>import(pathToFileURL(join(root,file)));
const {registerDshModelHost}=await load('voice/dsh-route.mjs');
const {localMediaConfig}=await load('demo/media-config.mjs');
const {pipeWorker}=await load('voice/process.mjs');
const {default:WebSocket}=await load('vendor/ws/wrapper.mjs');

async function synthesize(text){
  const chunks=[];
  let tts;
  try{
    await new Promise((done,fail)=>{
      const timeout=setTimeout(()=>fail(Error('synthesis timeout')),30000);
      timeout.unref();
      tts=pipeWorker(localMediaConfig().tts,e=>{
        if(e.t==='ready')tts.send({t:'say',turn:1,piece:1,text});
        if(e.t==='pcm')chunks.push(Buffer.from(e.pcm,'base64'));
        if(e.t==='done'){clearTimeout(timeout);done()}
      },fail);
    });
  }finally{tts?.close()}
  const raw=Buffer.concat(chunks);
  assert.ok(raw.length>4800);
  const pcm=Buffer.alloc(Math.ceil(raw.length*2/3/1024)*1024+100*1024);
  for(let i=0;i+5<raw.length;i+=6){
    pcm.writeInt16LE(raw.readInt16LE(i),i*2/3);
    pcm.writeInt16LE((raw.readInt16LE(i+2)+raw.readInt16LE(i+4))>>1,i*2/3+2);
  }
  return pcm;
}

const question=await synthesize('今天天气怎么样？');
const home=process.env.VOX_DUPLEX_HOME;
async function exercise(mode,pcm=question,work=false){
  const events=[],calls=[],saved=[];
  const server=createServer();
  const host=registerDshModelHost({
    register(){return ()=>{}},
    registerUpgrade({handler}){
      server.on('upgrade',(req,socket,head)=>handler(req,socket,head,{principal:{kind:'owner'}}));
      return ()=>{};
    }
  },{
    listProviders:()=>[{id:'fixture',name:'Synthetic'}],
    async *stream({messages}){
      calls.push(messages);
      yield {type:'text-delta',index:0,text:'这是一条合成的测试回答。'};
      yield {type:'finish',reason:{kind:'stop'}};
    }
  },{journal:{recent:async()=>[],save:async(_,row)=>saved.push(row)}});
  let ws;
  try{
    await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
    const address='127.0.0.1:'+server.address().port;
    ws=new WebSocket('ws://'+address+'/dsh-purple-live/v1/call',{origin:'http://'+address});
    const wait=async t=>{
      const until=performance.now()+35000;
      while(!events.some(e=>e.t===t)){
        assert.ok(performance.now()<until&&ws.readyState!==3&&!events.some(e=>e.t.endsWith('error')),
          mode+' missing '+t+' '+events.slice(-4).map(e=>e.t+' '+(e.code||'')));
        await sleep(15);
      }
      return events.find(e=>e.t===t);
    };
    ws.on('message',(buf,binary)=>events.push(binary?{t:'pcm'}:JSON.parse(buf)));
    ws.on('open',()=>ws.send(JSON.stringify({t:'start',protocol:1,mode:'model',
      provider:'fixture',model:'fixture',consent:true,memory:true,journal:true,...(work?{workManual:true}:{}),
      historyScope:'voice-only-v1',history:false,...(mode==='classic'?{}:{duplex:'natural'})})));
    await wait('ready');
    if(mode==='classic')assert.ok(!events.some(e=>e.t==='duplex-mode'));
    else assert.equal((await wait('duplex-mode')).mode,mode==='missing'?'classic':'natural');
    const start=performance.now();
    for(let i=0;i<pcm.length;i+=1024){
      await sleep(Math.max(0,start+i/32-performance.now()));
      ws.send(pcm.subarray(i,i+1024));
    }
    if(work){
      const query=await wait('pending-query');
      assert.equal(query.mode,'work');
      assert.equal(calls.length,0);
      assert.equal(saved.length,0);
      console.log('PASS local work query, no model or journal write');
      return;
    }
    const out=await wait('finished');
    assert.equal(calls.length,1);
    assert.equal(saved.length,0);
    assert.ok(events.some(e=>e.t==='pcm'));
    const ack={t:'played',turn:out.turn,epoch:out.epoch,playbackId:out.playbackId};
    ws.send(JSON.stringify({...ack,playbackId:0}));await sleep(70);
    assert.equal(saved.length,0);
    ws.send(JSON.stringify(ack));await wait('journal-saved');
    assert.equal(saved.length,1);
    assert.equal(events.filter(e=>e.t==='heard').length,1);
    if(mode==='natural')assert.ok(!events.some(e=>e.mode==='classic'));
    console.log('PASS',mode,'ASR → fixture model → ZipVoice → ACK');
  }finally{ws?.terminate();host.dispose();server.close()}
}
delete process.env.VOX_DUPLEX_HOME;
await exercise('classic');
await exercise('missing');
if(home){
  process.env.VOX_DUPLEX_HOME=home;
  await exercise('natural');
  await exercise('natural',await synthesize('今天的日报。'),true);
}
