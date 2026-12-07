const {test}=require('node:test'),assert=require('node:assert/strict');
const {ContinuousDialogue,RoundPlayback}=require('../static/continuous-dialogue.js');
const tick=()=>new Promise(r=>setImmediate(r));
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b});return{promise,resolve,reject}};
class AudioFake extends EventTarget{
 constructor(){super();this.currentTime=.5;this.duration=20;this.ended=false;this.paused=true;}
 play(){this.paused=false;return Promise.resolve();}pause(){this.paused=true;}removeAttribute(){}load(){}
}
function setup(){
 const calls={inputs:[],submits:[],marks:[],audios:[]};let dialogue,id=0,reply=0;
 const player=new RoundPlayback({audioFactory:()=>{const a=new AudioFake();calls.audios.push(a);return a;}});
 const options={canStart:()=>true,conversationId:()=>'',onState:()=>{},
  listen:async(policy,config)=>{const turnId=`t${++id}`;calls.inputs.push({turnId,policy,...config});dialogue.inputReady(turnId);return{turnId};},
  submit:async(text,turnId,context)=>{calls.submits.push({text,turnId,context});const responseId=`r${++reply}`;return{ok:true,conversationId:'c',responseId,startPlayback:()=>player.play('/reply',{responseId})};},
  cancelListening:()=>{},stopPlayback:()=>player.stop(),interruptPlayback:r=>player.interrupt(r),
  markInterruption:async d=>{calls.marks.push(d);return{ok:true};}};
 dialogue=new ContinuousDialogue(options);
 const speech=()=>dialogue.speechStarted({turnId:dialogue.run.inputTurnId,
  event:{audio_onset_ms:320,confirmed_audio_ms:416},clientReceivedMs:performance.now(),
  playbackRef:{conversation_id:'c',response_id:dialogue.run.response?.id}});
 return{dialogue,player,calls,options,speech};
}
test('three repeated interruptions, full text, unique turns and prepare-before-play',async()=>{
 const f=setup();f.dialogue.start('fixed1376','headphone');await tick();
 const pending=[];pending.push(f.dialogue.acceptTurn('first','t1'));await tick();
 for(let i=0;i<3;i++){
  assert.equal(f.dialogue.phase,'speaking');assert.equal(f.calls.inputs.length,i+2);
  assert.equal(f.calls.inputs.at(-1).captureMode,'headphone');
  const turn=f.dialogue.run.inputTurnId;f.speech();await tick();
  assert.equal(f.player.active,false);assert.equal(f.calls.inputs.length,i+2);
  f.calls.audios[i].dispatchEvent(new Event('ended'));
  pending.push(f.dialogue.acceptTurn(`完整插话${i}后半句`,turn));await tick();
 }
 assert.equal(f.calls.submits.length,4);assert.equal(f.calls.marks.length,3);
 assert.equal(new Set(f.calls.submits.map(x=>x.turnId)).size,4);
 assert.ok(f.calls.submits.slice(1).every(x=>x.context.conversationId==='c'));
 assert.ok(f.calls.marks.every(x=>x.pause_issued_ms-x.client_received_ms<200));
 f.dialogue.stop();await Promise.all(pending);
});
test('natural ended and speech in either order keep the same prepared input',async()=>{
 for(const speechFirst of [true,false]){
  const f=setup();f.dialogue.start('frozenB','headphone');await tick();const accepted=f.dialogue.acceptTurn('q','t1');await tick();
  const audio=f.calls.audios[0],input=f.dialogue.run.inputTurnId;
  if(speechFirst){f.speech();audio.dispatchEvent(new Event('ended'));}
  else{audio.ended=true;audio.dispatchEvent(new Event('ended'));f.speech();}
  await accepted;assert.equal(f.dialogue.run.inputTurnId,input);assert.equal(f.calls.inputs.length,2);
  assert.equal(f.calls.marks.length,speechFirst?1:0);assert.equal(f.dialogue.phase,'listening');f.dialogue.stop();
 }
});
test('new submit waits for old history marker and an old playback completion cannot overwrite waiting',async()=>{
 const f=setup(),mark=deferred(),next=deferred();f.options.markInterruption=()=>mark.promise;
 f.dialogue.start('fixed1376','headphone');await tick();const old=f.dialogue.acceptTurn('q','t1');await tick();
 f.speech();f.options.submit=()=>next.promise;const submitted=f.dialogue.acceptTurn('完整新请求','t2');await tick();
 assert.equal(f.dialogue.phase,'waiting');assert.equal(f.calls.submits.length,1);
 mark.resolve();await tick();assert.equal(f.dialogue.phase,'waiting');
 f.dialogue.stop();next.resolve({ok:true,conversationId:'c',responseId:'late'});await Promise.all([old,submitted]);
 assert.equal(f.calls.inputs.length,2);assert.equal(f.player.active,false);
});
test('speech while preparing skips audio without reopening or losing that input',async()=>{
 const f=setup(),ready=deferred();const original=f.options.listen;
 f.options.listen=async(p,c)=>{const r=await original(p,c);return c.playbackRef?ready.promise:r;};
 f.dialogue.start('fixed1376','headphone');await tick();const accepted=f.dialogue.acceptTurn('q','t1');await tick();
 assert.equal(f.dialogue.phase,'preparing');f.speech();ready.resolve({turnId:'t2'});await accepted;await tick();
 assert.equal(f.calls.audios.length,0);assert.equal(f.calls.inputs.length,2);assert.equal(f.calls.marks[0].reason,'speech_before_playback');
 assert.equal(f.dialogue.run.inputTurnId,'t2');f.dialogue.stop();
});
test('stale turn events and stopped run cannot stop or revive a newer reply',async()=>{
 const f=setup();f.dialogue.start('fixed1376','headphone');await tick();const accepted=f.dialogue.acceptTurn('q','t1');await tick();
 f.dialogue.speechStarted({turnId:'old',event:{},playbackRef:{},clientReceivedMs:0});assert.equal(f.player.active,true);
 f.dialogue.stop();f.calls.audios[0].dispatchEvent(new Event('ended'));await accepted;
 assert.equal(f.calls.inputs.length,2);assert.equal(f.dialogue.phase,'stopped');
});

test('history failure pauses without submitting or retrying and releases playback',async()=>{
 const f=setup();f.options.markInterruption=async()=>{throw new Error('history unavailable')};
 f.dialogue.start('fixed1376','headphone');await tick();const old=f.dialogue.acceptTurn('q','t1');await tick();
 f.speech();await tick();await old;
 assert.equal(f.dialogue.phase,'paused');assert.equal(f.player.active,false);
 await f.dialogue.acceptTurn('must not send','t2');assert.equal(f.calls.submits.length,1);
});

test('headphone text-only reply listens without a playback reference or interruption marker',async()=>{
 const f=setup();f.options.submit=async()=>({ok:true,conversationId:'c',responseId:'text-only',startPlayback:null});
 f.dialogue.start('fixed1376','headphone');await tick();await f.dialogue.acceptTurn('q','t1');
 assert.equal(f.dialogue.phase,'listening');assert.equal(f.dialogue.run.response,null);
 assert.equal(f.calls.inputs.at(-1).playbackRef,null);f.speech();await tick();
 assert.equal(f.calls.marks.length,0);assert.equal(f.calls.audios.length,0);f.dialogue.stop();
});

test('disabling read-aloud during preparation does not mark or play an unspoken reply',async()=>{
 const f=setup(),ready=deferred(),original=f.options.listen;
 f.options.listen=async(p,c)=>{const r=await original(p,c);return c.playbackRef?ready.promise:r;};
 f.dialogue.start('fixed1376','headphone');await tick();const accepted=f.dialogue.acceptTurn('q','t1');await tick();
 f.options.playbackEnabled=()=>false;f.speech();ready.resolve({turnId:'t2'});await accepted;await tick();
 assert.equal(f.calls.audios.length,0);assert.equal(f.calls.marks.length,0);assert.equal(f.dialogue.run.inputTurnId,'t2');
 assert.equal(f.dialogue.phase,'listening');f.dialogue.stop();
});

test('playback or preparation failure pauses; stale readiness cannot reopen a stopped run',async()=>{
 const f=setup();f.dialogue.start('fixed1376','headphone');await tick();const old=f.dialogue.acceptTurn('q','t1');await tick();
 f.calls.audios[0].dispatchEvent(new Event('error'));await old;
 assert.equal(f.dialogue.phase,'paused');assert.equal(f.calls.inputs.length,2);assert.equal(f.player.active,false);
 const g=setup(),ready=deferred();g.dialogue.start('fixed1376','headphone');await tick();
 g.options.listen=()=>ready.promise;const pending=g.dialogue.acceptTurn('q','t1');await tick();
 g.dialogue.stop();ready.resolve({turnId:'late'});await pending;
 assert.equal(g.dialogue.phase,'stopped');assert.equal(g.calls.audios.length,0);
});
