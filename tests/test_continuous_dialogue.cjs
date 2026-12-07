const {test} = require('node:test');
const assert = require('node:assert/strict');
const {ContinuousDialogue, RoundPlayback} = require('../static/continuous-dialogue.js');
const deferred = () => { let resolve,reject; const promise=new Promise((a,b)=>{resolve=a;reject=b;}); return {promise,resolve,reject}; };
const flush = () => new Promise(resolve=>setImmediate(resolve));

function fixture(overrides={}) {
  const calls={listen:[],submit:[],cancel:0,stop:0,states:[]};
  const dialogue=new ContinuousDialogue({
    canStart:()=>true, conversationId:()=>'',
    listen:async policy=>{calls.listen.push(policy);return true;},
    submit:async (text,id,context)=>{calls.submit.push({text,id,context});return {ok:true,conversationId:'chat-1'};},
    cancelListening:()=>calls.cancel++, stopPlayback:()=>calls.stop++,
    onState:d=>calls.states.push(d.phase), ...overrides,
  });
  return {dialogue,calls};
}

test('three rounds keep conversation, submit once, and never listen before the matching playback ends',async()=>{
  const replies=[];
  const {dialogue,calls}=fixture({submit:async(text,id,context)=>{
    calls.submit.push({id,context});const playback=deferred();replies.push(playback);
    return {ok:true,conversationId:'chat-1',playback:playback.promise};
  }});
  dialogue.start('fixed1376'); await flush();
  for(let round=0;round<3;round++) {
    const accepted=dialogue.acceptTurn('文字',`turn-${round}`);
    await flush();
    assert.equal(dialogue.phase,'speaking');
    await dialogue.acceptTurn('重复',`turn-${round}`);
    assert.equal(calls.submit.length,round+1);
    assert.equal(calls.listen.length,round+1);
    assert.equal(calls.submit[round].context.conversationId,round===0?'':'chat-1');
    replies[round].resolve();await accepted;
    assert.equal(calls.listen.length,round+2);
  }
  assert.equal(new Set(calls.submit.map(x=>x.id)).size,3);
  dialogue.stop();
});

test('TTS off resumes only after a successful text reply, fixed and dynamic turn detection',async()=>{
  for(const policy of ['fixed1376','frozenB']) {
    const response=deferred();const {dialogue,calls}=fixture({submit:()=>response.promise});
    dialogue.start(policy);await flush();
    const accepted=dialogue.acceptTurn('文字','one');await flush();
    assert.equal(dialogue.phase,'waiting');assert.equal(calls.listen.length,1);
    response.resolve({ok:true,conversationId:'chat-1',playback:null});await accepted;
    assert.deepEqual(calls.listen,[policy,policy]);dialogue.stop();
  }
});

test('stop makes late replies and an older run harmless',async()=>{
  const response=deferred();const {dialogue,calls}=fixture({submit:()=>response.promise});
  dialogue.start('fixed1376');await flush();
  const accepted=dialogue.acceptTurn('文字','old');await flush();
  dialogue.stop();dialogue.start('frozenB');await flush();
  response.resolve({ok:true,conversationId:'old-chat'});await accepted;
  assert.equal(dialogue.phase,'listening');assert.equal(dialogue.run.conversationId,'');
  assert.deepEqual(calls.listen,['fixed1376','frozenB']);dialogue.stop();
});

test('stop during playback and a late ended event cannot rearm',async()=>{
  const playback=deferred();const {dialogue,calls}=fixture({submit:async()=>({ok:true,conversationId:'chat-1',playback:playback.promise})});
  dialogue.start('fixed1376');await flush();
  const accepted=dialogue.acceptTurn('文字','old');await flush();dialogue.stop();
  playback.resolve();await accepted;
  assert.equal(calls.listen.length,1);assert.equal(dialogue.phase,'stopped');
});

test('request failure pauses, does not retry, and resumes only when available',async()=>{
  let available=true;
  const {dialogue,calls}=fixture({canStart:()=>available,submit:async()=>({ok:false,error:'网络失败'})});
  dialogue.start('frozenB');await flush();await dialogue.acceptTurn('文字','one');
  assert.equal(dialogue.phase,'paused');assert.equal(calls.listen.length,1);
  available=false;assert.equal(dialogue.resume(),false);assert.equal(calls.listen.length,1);
  available=true;assert.equal(dialogue.resume(),true);await flush();
  assert.deepEqual(calls.listen,['frozenB','frozenB']);dialogue.stop();
});

test('device and playback failures pause without retry; wrong conversation is rejected',async()=>{
  const first=fixture({listen:async()=>{throw new Error('设备失败');}});
  first.dialogue.start('fixed1376');await flush();assert.equal(first.dialogue.phase,'paused');first.dialogue.stop();
  const failure=deferred();const second=fixture({submit:async()=>({ok:true,conversationId:'chat-1',playback:failure.promise})});
  second.dialogue.start('fixed1376');await flush();const accepted=second.dialogue.acceptTurn('文字','id');await flush();
  failure.reject(new Error('播放失败'));await accepted;
  assert.equal(second.dialogue.phase,'paused');assert.equal(second.calls.listen.length,1);second.dialogue.stop();
  const third=fixture({conversationId:()=> 'known',submit:async()=>({ok:true,conversationId:'different'})});
  third.dialogue.start('fixed1376');await flush();await third.dialogue.acceptTurn('文字','id');
  assert.equal(third.dialogue.phase,'paused');assert.equal(third.calls.listen.length,1);third.dialogue.stop();
});

class FakeAudio extends EventTarget {
  constructor(){super();this.paused=true;this.src='';}
  play(){this.paused=false;return Promise.resolve();}
  pause(){if(!this.paused){this.paused=true;this.dispatchEvent(new Event('pause'));}}
  removeAttribute(){this.src='';} load(){}
}
test('per-round audio isolates stale events and explicit skip completes playback',async()=>{
  const audios=[];const player=new RoundPlayback({audioFactory:()=>{const a=new FakeAudio();audios.push(a);return a;}});
  const one=player.play('/one');player.skip();await one;
  const two=player.play('/two');let done=false;two.then(()=>done=true);
  audios[0].dispatchEvent(new Event('ended'));await flush();assert.equal(done,false);assert.equal(player.active,true);
  audios[1].dispatchEvent(new Event('ended'));await two;assert.equal(player.active,false);
});
test('play rejection, pause, media error and timeout all reject completion',async()=>{
  for(const kind of ['rejection','pause','error','timeout']) {
    const audio=new FakeAudio();if(kind==='rejection')audio.play=()=>Promise.reject(new Error('denied'));
    const player=new RoundPlayback({audioFactory:()=>audio,timeoutMs:kind==='timeout'?10:1000});
    const promise=player.play('/reply');
    if(kind==='pause')audio.pause();if(kind==='error')audio.dispatchEvent(new Event('error'));
    await assert.rejects(promise);assert.equal(player.active,false);
  }
});
test('native natural-end pause is ignored until that same audio emits ended',async()=>{
  const audio=new FakeAudio();const player=new RoundPlayback({audioFactory:()=>audio});
  const promise=player.play('/reply');let done=false;promise.then(()=>done=true);
  audio.ended=true;audio.dispatchEvent(new Event('pause'));await flush();
  assert.equal(done,false);assert.equal(player.active,true);
  audio.dispatchEvent(new Event('ended'));await promise;assert.equal(player.active,false);
});
