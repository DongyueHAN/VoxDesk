/* CDP integration: controlled WebAudio microphone from an existing WAV;
 * real Worklet, streaming ASR, Silero, end policy, store and Piper. Local LLM.
 * No claim about physical headset latency or human interruption quality. */
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const delay=ms=>new Promise(r=>setTimeout(r,ms));
async function main(){
  const base=process.env.VOXDESK_TEST_URL||'http://127.0.0.1:8820';
  const targets=await(await fetch(`http://127.0.0.1:${process.env.CDP_PORT||9340}/json/list`)).json();
  const socket=new WebSocket(targets.find(x=>x.type==='page').webSocketDebuggerUrl);
  await new Promise((r,j)=>{socket.onopen=r;socket.onerror=j;});
  let serial=0;const pending=new Map(),errors=[],requests=[],starts=[];
  const realSmoke=process.argv.includes('--real-smoke');
  const evidence={controlled_web_audio_microphone:true,scripted_local_llm:!realSmoke,real_asr_vad_policy_store_piper:true,checks:[]};
  const command=(method,params={})=>new Promise((resolve,reject)=>{
    const id=++serial,timer=setTimeout(()=>{pending.delete(id);reject(new Error(`CDP timeout: ${method}`));},20000);
    pending.set(id,{resolve,reject,timer});socket.send(JSON.stringify({id,method,params}));
  });
  socket.onmessage=event=>{
    const d=JSON.parse(event.data);
    if(d.id){const p=pending.get(d.id);if(!p)return;pending.delete(d.id);clearTimeout(p.timer);d.error?p.reject(new Error(JSON.stringify(d.error))):p.resolve(d.result);}
    else if(d.method==='Runtime.exceptionThrown')errors.push(d.params.exceptionDetails);
    else if(d.method==='Network.requestWillBeSent'){
      const r=d.params.request;
      if(r.url===base+'/api/chat')requests.push(JSON.parse(r.postData));
      if(r.url===base+'/api/turn/start')starts.push(JSON.parse(r.postData));
    }
  };
  const evaluate=async expression=>{const r=await command('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});if(r.exceptionDetails)throw new Error(JSON.stringify(r.exceptionDetails));return r.result.value;};
  const until=async(expression,timeout=20000)=>{
    const end=Date.now()+timeout;
    while(Date.now()<end){const r=await evaluate(expression);if(r)return r;await delay(40);}
    throw new Error(`Timeout ${expression}: ${await evaluate('JSON.stringify({phase:continuous.phase,message:continuous.message,status:document.getElementById("autoTurnStatus").textContent,events:continuous.events.slice(-5)})')}`);
  };
  const click=id=>evaluate(`document.getElementById(${JSON.stringify(id)}).click()`);
  async function reset(label,tts=true){
    await evaluate(`continuous.stop();newChat();state.webOn=false;state.ttsOn=${tts};syncSettingsUI();__label=${JSON.stringify(label)};__autoSay=false;`);
    await until('!state.busy&&!autoTurn.active');await delay(160);
    await evaluate('for(const i of __inputs)if(i.stream.getTracks().every(t=>t.readyState==="ended"))i.ctx.close().catch(()=>{});');
  }
  async function say(){await until('autoTurn.active&&autoTurn.current.worklet!=null');await evaluate('__say(__inputs.length-1)');}
  async function start(policy='fixed1376'){
    await evaluate(`document.getElementById('autoTurnPolicy').value=${JSON.stringify(policy)}`);
    await click('headphoneStart');await say();
  }
  async function repeat(policy){
    await reset(policy);const before=requests.length,startBefore=starts.length;
    await start(policy);
    for(let round=1;round<=3;round++){
      await until(`continuous.rounds===${round}&&continuous.phase==='speaking'&&roundPlayback.current?.audio.duration>0`,30000);
      const fraction=round===1?.02:round===2?.35:.65;
      await until(`roundPlayback.current?.audio.currentTime>=roundPlayback.current?.audio.duration*${fraction}`,20000);
      await say();
      await until(`continuous.events.filter(e=>e.kind==='playback_interrupted').length>=${round}`,10000);
      assert.equal(await evaluate('roundPlayback.active'),false);
      assert.equal(await evaluate('autoTurn.active'),true);
    }
    await until('continuous.rounds===4&&continuous.phase==="speaking"',30000);
    const id=await evaluate('state.currentId');
    const events=await evaluate('continuous.events');
    const interrupted=events.filter(x=>x.kind==='playback_interrupted');assert.equal(interrupted.length,3);
    assert.ok(interrupted.every(x=>x.pause_issued_ms-x.client_received_ms>=0&&x.pause_issued_ms-x.client_received_ms<200));
    const sent=requests.slice(before);assert.equal(sent.length,4);assert.equal(new Set(sent.map(x=>x.turn_id)).size,4);
    assert.ok(sent.slice(1).every(x=>x.conversation_id===id));assert.ok(sent.every(x=>x.track_playback));
    const stored=await(await fetch(`${base}/api/chats/${id}`)).json();
    const answers=stored.messages.filter(x=>x.role==='assistant'),users=stored.messages.filter(x=>x.role==='user');
    assert.equal(answers.length,4);
    for(let i=0;i<3;i++){
      assert.equal(answers[i].playback.response_id,answers[i].response_id);
      assert.equal(answers[i].playback.interrupting_turn_id,users[i+1].auto_turn.turn_id);
      assert.ok(answers[i].text.endsWith('您可以随时说出新的请求。'));
    }
    assert.ok(users.every(x=>x.text===users[0].text)); // identical WAV, including its first word
    assert.ok(starts.slice(startBefore).every(x=>x.capture_mode==='headphone'));
    assert.ok(await evaluate('__observations.filter(x=>x.label===__label&&x.kind==="audio").every(x=>x.live===1)'));
    assert.ok(await evaluate('__observations.filter(x=>x.label===__label&&x.phase==="waiting").every(x=>x.live===0)'));
    evidence.checks.push({name:`${policy}_three_repeated_interruptions`,passed:true,conversation_id:id,turn_ids:sent.map(x=>x.turn_id),interrupted,transcripts:users.map(x=>x.text)});
    await evaluate('continuous.stop()');assert.equal(await evaluate('__live()'),0);
  }
  try{
    await command('Page.enable');await command('Runtime.enable');await command('Network.enable');
    await command('Page.navigate',{url:base});await until('typeof continuous!=="undefined"&&state.ready&&document.readyState==="complete"');
    const wav=fs.readFileSync(process.env.VOXDESK_TEST_WAV||path.join(__dirname,'../../recordings/pilot/wav16k/01_normal.wav')).toString('base64');
    await evaluate(`globalThis.__inputs=[];globalThis.__observations=[];globalThis.__label='';globalThis.__autoSay=false;
      globalThis.__wav=Uint8Array.from(atob(${JSON.stringify(wav)}),c=>c.charCodeAt(0)).buffer;
      globalThis.__say=async index=>{const i=__inputs[index];const b=await i.ctx.decodeAudioData(__wav.slice(0));const src=i.ctx.createBufferSource();src.buffer=b;src.connect(i.dest);src.start();};
      navigator.mediaDevices.getUserMedia=async()=>{const ctx=new AudioContext();await ctx.resume();const dest=ctx.createMediaStreamDestination();const zero=ctx.createConstantSource();zero.offset.value=0;zero.connect(dest);zero.start();const i={ctx,dest,zero,stream:dest.stream};__inputs.push(i);if(__autoSay)setTimeout(()=>__say(__inputs.indexOf(i)),200);return dest.stream;};
      globalThis.__live=()=>__inputs.flatMap(i=>i.stream.getTracks()).filter(t=>t.readyState==='live').length;
      const originalState=continuous.options.onState;continuous.options.onState=d=>{__observations.push({label:__label,kind:'state',phase:d.phase,live:__live()});originalState(d);};
      roundPlayback.audioFactory=()=>{const a=new Audio();__observations.push({label:__label,kind:'audio',live:__live()});return a;};`);
    if(realSmoke){
      await reset('real-provider');const before=requests.length;await start();
      await until('continuous.rounds===1&&continuous.phase==="speaking"&&roundPlayback.current?.audio.currentTime>.2',50000);
      await say();await until('continuous.rounds===2&&continuous.phase==="speaking"&&roundPlayback.current?.audio.currentTime>.2',50000);
      const id=await evaluate('state.currentId'),stored=await(await fetch(`${base}/api/chats/${id}`)).json();
      const answers=stored.messages.filter(x=>x.role==='assistant'),users=stored.messages.filter(x=>x.role==='user');
      assert.equal(answers.length,2);assert.equal(requests.length,before+2);
      assert.equal(answers[0].playback.interrupting_turn_id,users[1].auto_turn.turn_id);
      assert.ok(answers.every(x=>x.model!=='local-scripted-test'&&x.text));
      evidence.checks.push({name:'real_deepseek_piper_interruption_and_new_answer',passed:true,conversation_id:id,models:answers.map(x=>x.model),turn_ids:users.map(x=>x.auto_turn.turn_id)});
      await evaluate('continuous.stop()');
    }else{
    if(!process.argv.includes('--budget-only')){
    if(!process.argv.includes('--text-only')){
    await repeat('fixed1376');
    await evaluate('continuous.events=[]');await repeat('frozenB');
    await reset('standard-half-duplex');await evaluate("document.getElementById('autoTurnPolicy').value='fixed1376'");const standardBefore=requests.length;
    await click('continuousStart');
    for(let round=1;round<=3;round++){
      await say();await until(`continuous.rounds===${round}&&continuous.phase==='speaking'`);
      assert.equal(await evaluate('__live()'),0);
      await until(`continuous.rounds===${round}&&continuous.phase==='listening'&&autoTurn.current?.worklet!=null`);
    }
    const standardSent=requests.slice(standardBefore);assert.equal(standardSent.length,3);
    assert.equal(new Set(standardSent.map(x=>x.turn_id)).size,3);assert.ok(standardSent.slice(1).every(x=>x.conversation_id===standardSent[1].conversation_id));
    evidence.checks.push({name:'original_half_duplex_three_rounds_same_chat_no_capture_during_playback',passed:true});
    }
    await reset('text-only',false);const before=requests.length;await start();
    await until('continuous.rounds===1&&continuous.phase==="listening"&&autoTurn.current.worklet!=null');
    await say();await until('continuous.rounds===2&&continuous.phase==="listening"&&autoTurn.current.worklet!=null');
    assert.equal(requests.length,before+2);assert.equal(await evaluate('roundPlayback.active'),false);
    assert.equal(await evaluate('continuous.run.response'),null);
    assert.equal(await evaluate('autoTurn.current!=null&&continuous.run.inputTurnId===autoTurn.current.id'),true);
    assert.equal(await evaluate('continuous.events.filter(x=>x.run_id===continuous.run.runId&&x.kind==="playback_interrupted").length'),0);
    evidence.checks.push({name:'text_only_next_input_no_playback',passed:true});
    if(!process.argv.includes('--text-only')){
    for(const action of ['stop','escape','switch','hidden']){
      await reset(action);await start();await until('continuous.phase==="speaking"');const count=starts.length;
      if(action==='stop')await click('continuousStop');
      if(action==='escape')await command('Input.dispatchKeyEvent',{type:'keyDown',key:'Escape',code:'Escape',windowsVirtualKeyCode:27});
      if(action==='switch')await click('newChat');
      if(action==='hidden')await evaluate("Object.defineProperty(document,'hidden',{configurable:true,get:()=>true});document.dispatchEvent(new Event('visibilitychange'));delete document.hidden;");
      await evaluate('__inputs.forEach(i=>i.stream.getTracks().forEach(t=>t.dispatchEvent(new Event("ended"))));');
      await delay(250);assert.equal(await evaluate('continuous.phase'),'stopped');assert.equal(await evaluate('__live()'),0);assert.equal(starts.length,count);
      evidence.checks.push({name:`headphone_${action}_no_rearm`,passed:true});
    }
    }
    }
    // A 40s silence playback fixture exercises real render/capture wall clocks.
    // It is a budget/race test, not a TTS quality measurement.
    if(!process.argv.includes('--core-only')&&!process.argv.includes('--text-only')){
    await reset('long-playback');
    await evaluate(`globalThis.__originalPlay=roundPlayback.play.bind(roundPlayback);
      const b=new ArrayBuffer(44+16000*40*2),v=new DataView(b);const put=(o,s)=>{for(let i=0;i<s.length;i++)v.setUint8(o+i,s.charCodeAt(i));};
      put(0,'RIFF');v.setUint32(4,b.byteLength-8,true);put(8,'WAVEfmt ');v.setUint32(16,16,true);v.setUint16(20,1,true);v.setUint16(22,1,true);v.setUint32(24,16000,true);v.setUint32(28,32000,true);v.setUint16(32,2,true);v.setUint16(34,16,true);put(36,'data');v.setUint32(40,b.byteLength-44,true);
      globalThis.__longURL=URL.createObjectURL(new Blob([b],{type:'audio/wav'}));
      roundPlayback.play=(url,options)=>{roundPlayback.play=__originalPlay;return __originalPlay(__longURL,options);};`);
    await start();await until('continuous.phase==="speaking"');
    const preparedId=await evaluate('autoTurn.current.id'),inputCount=await evaluate('__inputs.length');
    await until('roundPlayback.current?.audio.currentTime>35',40000);
    const snapshot=await(await fetch(`${base}/api/turn/status`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({turn_id:preparedId})})).json();
    assert.equal(snapshot.phase,'listening');assert.ok(snapshot.audio_ms>35000);assert.equal(snapshot.speech_started,null);
    await evaluate('roundPlayback.current.audio.currentTime=39.95');await until('continuous.phase==="listening"');
    assert.equal(await evaluate('autoTurn.current.id'),preparedId);assert.equal(await evaluate('__inputs.length'),inputCount);
    await say();await until('continuous.rounds===2&&continuous.phase==="speaking"');
    const chat=await(await fetch(`${base}/api/chats/${await evaluate('state.currentId')}`)).json();
    assert.ok(!chat.messages.find(x=>x.role==='assistant').playback);
    evidence.checks.push({name:'35s_prepared_input_survives_natural_end_and_receives_full_next_request',passed:true,turn_id:preparedId,audio_ms:snapshot.audio_ms});
    await evaluate('continuous.stop();URL.revokeObjectURL(__longURL)');
    }
    // Original F2 whole-recording flow uses the same controlled fixture.
    await reset('F2',false);await evaluate('__autoSay=true');const count=requests.length;
    await command('Input.dispatchKeyEvent',{type:'keyDown',key:'F2',code:'F2',windowsVirtualKeyCode:113});
    await until('recorder.stream!=null');await delay(3650);
    await command('Input.dispatchKeyEvent',{type:'keyUp',key:'F2',code:'F2',windowsVirtualKeyCode:113});
    await until('!state.busy&&!recorder.stream&&document.getElementById("voicePanel").hidden');
    assert.equal(requests.length,count+1);assert.equal(requests.at(-1).source,'mic');assert.ok(!requests.at(-1).turn_id);
    evidence.checks.push({name:'F2_real_asr_preserved',passed:true});
    }
    assert.deepEqual(errors,[]);evidence.passed=true;
  }finally{
    evidence.exceptions=errors;evidence.requests=requests.map(x=>({turn_id:x.turn_id,conversation_id:x.conversation_id,speak:x.speak}));
    evidence.turns=[];
    for(const request of requests){if(request.turn_id)try{evidence.turns.push(await(await fetch(`${base}/api/turn/status`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({turn_id:request.turn_id})})).json());}catch{}}
    try{evidence.last_state=await evaluate('({phase:continuous.phase,message:continuous.message,status:document.getElementById("autoTurnStatus").textContent,events:continuous.events})');await evaluate('continuous.stop();for(const i of __inputs)i.ctx.close().catch(()=>{})');}catch{}
    const dir=path.join(__dirname,'../out/headphone-work');fs.mkdirSync(dir,{recursive:true});
    const name=realSmoke?'browser-real.json':process.argv.includes('--text-only')?'browser-text.json':process.argv.includes('--core-only')?'browser-core.json':process.argv.includes('--budget-only')?'browser-budget.json':'browser.json';
    fs.writeFileSync(path.join(dir,name),JSON.stringify(evidence,null,2));
    socket.close();for(const p of pending.values())clearTimeout(p.timer);
  }
  console.log(JSON.stringify({passed:evidence.passed,checks:evidence.checks.map(x=>x.name)}));
}
main().catch(e=>{console.error(e);process.exitCode=1;});
