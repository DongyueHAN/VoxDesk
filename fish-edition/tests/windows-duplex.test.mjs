// SPDX-License-Identifier: GPL-3.0-only
import test from 'node:test';
import assert from 'node:assert/strict';
import {setTimeout as sleep} from 'node:timers/promises';
import {interruptionController,stopCommand} from '../platforms/windows/arch/plugin/voice/duplex/interruption.mjs';
import {turnController} from '../platforms/windows/arch/plugin/voice/duplex/controller.mjs';
import {restricted} from '../platforms/windows/arch/plugin/voice/duplex/continuation.mjs';
import {options,duplexWorker} from '../platforms/windows/arch/plugin/voice/duplex/worker.mjs';
import {senseLedger} from '../platforms/windows/arch/plugin/voice/sense-ledger.mjs';

function fixture(){
  const sent=[],answers=[],jobs=[];
  const ctx={turn:3,speech:false,owner:{text:'继续',id:3,playbackId:1},natural:()=>true,
    later(fn){jobs.push(fn)},pump(){},settle(){},planInput:text=>({local:restricted(text)||text.includes('日报'),echo:text==='本机回声'}),
    send:(t,data)=>sent.push({t,...data}),answer:text=>answers.push(text),beginCapture:()=>sent.push({t:'capture'})};
  return {ctx,sent,answers,jobs,turns:turnController(ctx),barge:interruptionController(ctx)};
}

const continuations=[
  ['我最近在想一个问题','呃怎么提高 a i 的训练效率'],
  ['有件事想请教你','嗯，呃，为什么海水是咸的'],
  ['我一直在琢磨一件事','人能不能在月球上种菜'],
  ['我比较好奇','请问候鸟如何辨认方向'],
  ['我有个疑惑','如果冬天不开暖气','室内会不会结冰呢'],
  ['帮我挑一款耳机','预算在五百以内','嗯呃，最好能降噪'],
  ['推荐一条徒步路线','时间不要超过两小时','啊不对，改成一小时吧'],
];
test('prefaces, conditions and revisions keep original ASR text in one turn',()=>{
  for(const parts of continuations){
    const {turns,answers,jobs,sent}=fixture();
    for(const part of parts)turns.assemble(part);
    jobs.forEach(f=>f());
    assert.deepEqual(answers,[parts.join('，')]);
    assert.deepEqual(sent.map(e=>e.t),['heard']);
  }
});

test('a complete question following a preface commits immediately in either final order',()=>{
  for(const [a,b] of continuations.slice(0,4)){
    for(const reverse of [true,false]){
      const {turns,answers}=fixture();
      if(reverse){turns.cross(1,2);turns.collectPair(2,b);turns.collectPair(1,a)}
      else {turns.assemble(a);turns.assemble(b)}
      assert.deepEqual(answers,[a+'，'+b]);
    }
    const {turns,answers}=fixture();
    turns.assemble(b,a,700,true);
    assert.deepEqual(answers,[a+'，'+b]);
  }
});

test('topic changes, unrelated questions and protected finals never auto-join',()=>{
  for(const b of ['嗯，对了今天星期几','换个话题，如何做蛋糕','嗯，好','呃停','呃本机回声','如何查日报','怎么删除文件']){
    const {turns,sent,answers,jobs}=fixture();
    turns.assemble('我有个疑问');turns.assemble(b);
    assert.ok(sent.some(e=>e.t==='sense-review'||e.t==='sense-pair'));
    jobs.forEach(f=>f());assert.deepEqual(answers,[]);
  }
  const {turns,sent}=fixture();
  turns.cross(1,2);turns.collectPair(1,'今天的日');turns.collectPair(2,'呃报');
  assert.deepEqual(sent.map(x=>x.t),['sense-review','sense-review']);
});

test('multiple clauses stay ordered and a stale timer cannot duplicate them',()=>{
  const {turns,answers,jobs}=fixture();
  const parts=['推荐几首钢琴曲','最好轻快一点','不对，还是慢一点吧'];
  for(const part of parts)turns.assemble(part);
  jobs.forEach(f=>f());
  assert.deepEqual(answers,[parts.join('，')]);
});

test('late finals merge in onset order, including when B finishes first',()=>{
  const {turns,answers}=fixture();
  const input=senseLedger();
  input.start(1);input.endpoint(1);
  turns.cross(input.start(2).previous,2);input.endpoint(2);
  assert.equal(input.finish(2),'review');
  turns.collectPair(2,'不对，还是上海吧');
  assert.equal(input.finish(1),'review');
  turns.collectPair(1,'介绍一下杭州');
  assert.deepEqual(answers,['介绍一下杭州，不对，还是上海吧']);
  assert.equal(input.finish(1),'ignore');
});

test('cross-boundary sensitive text and local work remain unsent',()=>{
  for(const parts of [['今天的日','报'],['请帮我删','除这个文件'],['看看日报','最好简单一点']]){
    const {turns,sent,answers}=fixture();
    turns.cross(1,2);parts.forEach((s,i)=>turns.collectPair(i+1,s));
    assert.deepEqual(sent.map(x=>x.t),['sense-review','sense-review']);
    assert.deepEqual(answers,[]);
  }
});

test('ambiguous pair requires a matching, single-use choice',()=>{
  const {turns,sent,answers}=fixture();
  turns.cross(1,2);turns.collectPair(1,'周末去哪');turns.collectPair(2,'几点了');
  const {id,turn}=sent.find(e=>e.t==='sense-pair');
  const choice={id,turn,t:'sense-pair-choice',action:'merge'};
  turns.choosePair({...choice,turn:2});turns.choosePair({...choice,text:'替换'});
  assert.equal(answers.length,0);
  turns.choosePair(choice);turns.choosePair(choice);
  assert.deepEqual(answers,['周末去哪，几点了']);
});

test('unstable partial, acknowledgement, noise and echo preserve playback',()=>{
  for(const text of ['嗯','好','对','咳嗽','本机回声']){
    const {ctx,sent,barge}=fixture();
    barge.start(ctx.owner,null,1);
    barge.overlapDecision({senseId:1,t:'partial',text:'我想问',voicedMs:500});
    barge.overlapDecision({senseId:1,t:'final',text});
    assert.deepEqual(sent.map(e=>[e.t,e.soft]),[['gain',true],['gain',false]]);
  }
});

test('only explicit stop or a viable new final replaces the current owner',()=>{
  for(const [t,text] of [['partial','停下'],['final','请再解释一遍']]){
    const {barge,ctx,sent}=fixture();
    barge.start(ctx.owner,null,2);
    assert.ok(barge.overlapDecision({senseId:2,t,text}));
    assert.equal(sent.at(-1).t,'capture');
  }
  assert.ok(stopCommand('停！'));assert.ok(!stopCommand('停车场在哪里'));
});

test('failed child releases ready once, then forwards classic packets unchanged',async()=>{
  assert.equal(options('relative'),null);
  let emit,packet;
  const events=[];
  const worker=duplexWorker((_,cb)=>{
    emit=cb;return {send(p){packet=p;return true},close(){}};
  },{},e=>events.push(e),assert.fail,{python:process.execPath,models:'none',worker:'missing'});
  try{
    emit({t:'ready'});
    for(let i=0;!events.length&&i<100;i++)await sleep(30);
    assert.deepEqual(events.map(e=>e.t),['duplex-mode','ready']);
    assert.equal(events[0].mode,'classic');
    worker.send({pcm:'test'});assert.deepEqual(packet,{pcm:'test'});
  }finally{worker.close()}
});
