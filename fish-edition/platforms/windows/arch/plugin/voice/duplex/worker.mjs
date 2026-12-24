import {spawn} from 'node:child_process';
import {join,isAbsolute} from 'node:path';
import {existsSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import {stopCommand} from './interruption.mjs';

// The renderer can opt in but cannot specify a program, model path or flags.
export function options(home=process.env.VOX_DUPLEX_HOME){
  if(!home||!isAbsolute(home))return null;
  const python=join(home,'Scripts','python.exe'),models=join(home,'models');
  if(!existsSync(python)||!existsSync(models))return null;
  return {python,models,worker:fileURLToPath(new URL('./worker.py',import.meta.url)),
    smart:true};
}

// One instance per native ASR process. No shared state across wake/epoch resets.
export function duplexWorker(start, config, receive, fault, options, context=()=>({})){
  const {python,worker,models}=options;
  let watchdog;
  let proc,failed=false,closed=false,ready=false,boot,latest=0,active=0,sealed=false;
  let vote=null,carry='',nativeReady,delivered=false,hits=0,replayEnd=0;
  const pending=new Map();

  function release(){
    if(!delivered&&nativeReady&&(ready||failed)){
      delivered=true;receive(nativeReady);
    }
  }
  function fallback(reason){
    if(failed||closed)return;
    failed=true;vote=null;clearTimeout(boot);
    clearInterval(watchdog);
    receive({t:'duplex-mode',mode:'classic',reason});
    pending.clear();proc?.kill();release();
  }
  function reply(e){
    if(failed||closed)return;
    if(!e||typeof e!=='object')return fallback('protocol');
    if(e.t==='ready'&&!ready){
      ready=true;clearTimeout(boot);receive({t:'duplex-mode',mode:'natural'});release();return;
    }
    const item=pending.get(e.seq);
    if(!ready||!['WAIT','SUBMIT'].includes(e.action)||typeof e.partial!=='string'||e.partial.length>4096||
      !Number.isFinite(e.voicedMs)||!Number.isFinite(e.voiceRms))return fallback('protocol');
    if(!item||e.seq!==pending.keys().next().value||item.id!==e.senseId||e.t!=='vote')
      return fallback('order');
    pending.delete(e.seq);
    const ms=performance.now()-item.time;
    const stale=sealed||active!==e.senseId||latest-e.seq>8||ms>300;

    if(!active||stale)return;
    vote=e.action==='SUBMIT'?{id:active,seq:e.seq}:null;
    if(e.partial)receive({t:'partial',senseId:active,text:e.partial,voicedMs:e.voicedMs,rms:e.voiceRms});
  }
  const native=start(config,e=>{
    if(closed)return;
    if(e.t==='ready'){nativeReady=e;release();return}
    if(e.t==='onset'){active=e.senseId;vote=null;sealed=false}
    if(e.t==='endpoint'){sealed=true;vote=null}
    if(e.t==='preview'){
      if(failed)return;
      if(!sealed&&active===e.senseId&&latest>=e.seq&&latest-e.seq<=10&&stopCommand(e.text)){
        receive({...e,t:'partial',text:e.text.replace(/[。！]$/u,'')});
      }
      return;
    }
    if(e.t!=='frame'){receive(e);return}
    if(failed)return;
    if(e.seq!==++latest)return fallback('frame-gap');
    // Two strong frames may duck, never pause, end a turn or trigger ASR.
    hits=options.smart&&e.playing&&!e.senseId&&e.p>=.62&&e.rms>=.009?hits+1:0;
    if(hits===2)receive({t:'hint'});

    if(!e.quietMs)vote=null;
    // Wake startup can replay one bounded batch. Still limit live frames
    // behind it to 12 and keep the same reply deadline and stale vote checks.
    const replaying=pending.keys().next().value<=replayEnd;
    if(replaying?latest-replayEnd>12:pending.size>=12||proc.stdin.writableLength>32768)return fallback('backlog');
    pending.set(latest,{time:performance.now(),id:e.senseId});
    try{proc.stdin.write(JSON.stringify(e)+'\n')}catch{fallback('pipe')}
  },fault);
  const {SystemRoot,WINDIR,TEMP,TMP}=process.env;
  watchdog=setInterval(()=>{
    const first=pending.values().next().value;
    if(first&&performance.now()-first.time>900)fallback('timeout');
  },250);
  watchdog.unref();
  boot=setTimeout(()=>fallback('startup-timeout'),10000);
  try{
    proc=spawn(python,['-I','-B','-u','-X','utf8',worker,models],{
      windowsHide:true,stdio:['pipe','pipe','ignore'],env:{SystemRoot,WINDIR,TEMP,TMP,
        PATH:join(SystemRoot,'System32'),OPENBLAS_NUM_THREADS:'1',OMP_NUM_THREADS:'1'}});
    proc.on('error',()=>fallback('spawn'));
    proc.on('exit',()=>fallback('exit'));
    proc.stdin.on('error',()=>fallback('pipe'));
    proc.stdout.on('error',()=>fallback('output'));
    proc.stdout.setEncoding('utf8').on('data',chunk=>{
      if(closed||failed)return;
      carry+=chunk;
      if(carry.length>131072)return fallback('oversize');
      let end;
      while(!failed&&!closed&&(end=carry.indexOf('\n'))>=0){
        const line=carry.slice(0,end);carry=carry.slice(end+1);
        let msg;
        try{msg=JSON.parse(line)}catch{return fallback('json')}
        reply(msg);
      }
    });
  }catch{fallback('spawn')}
  return {
    send(packet){
      if(failed)return native.send(packet);
      if(packet.t==='replay')replayEnd=Math.min(250,Buffer.byteLength(packet.pcm,'base64')/1024);
      return native.send({...packet,duplex:'natural',preview:options.smart&&!!(packet.playing||context().generating),generating:!!context().generating,
        submit:vote});
    },
    close(){
      closed=true;clearTimeout(boot);clearInterval(watchdog);pending.clear();proc?.kill();native.close();
    }
  };
}
