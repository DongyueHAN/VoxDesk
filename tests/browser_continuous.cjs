/* Actual Worklet/ASR/VAD/policy/store/Piper, fake microphone and a scripted local
 * LLM. Only explicit failure/late-response cases intercept /api/chat. */
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const delay=ms=>new Promise(r=>setTimeout(r,ms));
async function main(){
  const base=process.env.VOXDESK_TEST_URL||'http://127.0.0.1:8814';
  const targets=await(await fetch(`http://127.0.0.1:${process.env.CDP_PORT||9338}/json/list`)).json();
  const socket=new WebSocket(targets.find(x=>x.type==='page').webSocketDebuggerUrl);
  await new Promise((resolve,reject)=>{socket.onopen=resolve;socket.onerror=reject;});
  let serial=0,mode='real';const pending=new Map(),requests=[],starts=[],held=[],errors=[];
  const evidence={fake_microphone:true,scripted_local_llm:true,actual_asr_vad_policy_store_piper:true,checks:[]};
  const command=(method,params={})=>new Promise((resolve,reject)=>{
    const id=++serial;const timer=setTimeout(()=>{pending.delete(id);reject(new Error(`CDP timeout ${method}`));},20000);
    pending.set(id,{resolve,reject,timer});socket.send(JSON.stringify({id,method,params}));
  });
  const fulfill=(id,data,status=200)=>command('Fetch.fulfillRequest',{requestId:id,responseCode:status,
    responseHeaders:[{name:'Content-Type',value:'application/json'}],body:Buffer.from(JSON.stringify(data)).toString('base64')});
  socket.onmessage=async event=>{
    const data=JSON.parse(event.data);
    if(data.id){const p=pending.get(data.id);if(!p)return;pending.delete(data.id);clearTimeout(p.timer);data.error?p.reject(new Error(JSON.stringify(data.error))):p.resolve(data.result);}
    else if(data.method==='Runtime.exceptionThrown')errors.push(data.params.exceptionDetails);
    else if(data.method==='Network.requestWillBeSent'){
      const r=data.params.request;
      if(r.url===base+'/api/chat')requests.push(JSON.parse(r.postData));
      if(r.url===base+'/api/turn/start')starts.push({at:Date.now(),policy:JSON.parse(r.postData).policy});
    }else if(data.method==='Fetch.requestPaused'){
      const id=data.params.requestId;
      try{
        if(mode==='hold')held.push(id);
        else if(mode==='fail')await fulfill(id,{error:'测试网络错误'},503);
        else if(mode==='bad-audio')await fulfill(id,{conversation_id:'bad-audio-chat',reply:'播放失败测试',audio:'/missing-test-audio.wav',sources:[],web:false});
        else await command('Fetch.continueRequest',{requestId:id});
      }catch(e){errors.push({infrastructure:e.message});}
    }
  };
  const evaluate=async expression=>{
    const r=await command('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});
    if(r.exceptionDetails)throw new Error(JSON.stringify(r.exceptionDetails));return r.result.value;
  };
  const until=async(expression,timeout=15000)=>{
    const end=Date.now()+timeout;while(Date.now()<end){const r=await evaluate(expression);if(r)return r;await delay(50);}
    throw new Error(`Timed out ${expression}: ${await evaluate('JSON.stringify({phase:continuous.phase,auto:document.getElementById("autoTurnStatus").textContent,message:continuous.message})')}`);
  };
  const click=id=>evaluate(`document.getElementById(${JSON.stringify(id)}).click()`);
  async function reset(label,tts=true){
    mode='real';await evaluate(`continuous.stop();newChat();state.webOn=false;state.ttsOn=${tts};syncSettingsUI();globalThis.__label=${JSON.stringify(label)};globalThis.__stopAt=0;`);
    await until('!state.busy && !autoTurn.active');await delay(120);
  }
  async function triple(policy,tts){
    const label=`${policy}_${tts?'tts':'text'}`;await reset(label,tts);
    const before=requests.length;await evaluate(`document.getElementById('autoTurnPolicy').value=${JSON.stringify(policy)};__stopAt=3;`);
    await click('continuousStart');await until('continuous.phase==="stopped" && continuous.rounds===3',35000);await until('!state.busy');
    const sent=requests.slice(before);assert.equal(sent.length,3);assert.equal(new Set(sent.map(x=>x.turn_id)).size,3);
    assert.ok(sent.every(x=>x.speak===tts));
    const id=await evaluate('state.currentId');assert.ok(id);assert.equal(sent[0].conversation_id,'');
    assert.ok(sent.slice(1).every(x=>x.conversation_id===id));
    const stored=await(await fetch(`${base}/api/chats/${id}`)).json();assert.equal(stored.messages.length,6);
    const user=stored.messages.filter(x=>x.role==='user');assert.deepEqual(user.map(x=>x.auto_turn.turn_id),sent.map(x=>x.turn_id));
    const events=await evaluate(`__events.filter(x=>x.label===${JSON.stringify(label)})`);
    assert.equal(events.filter(x=>x.kind==='capture').length,3);
    assert.ok(events.filter(x=>x.kind==='capture').every(x=>x.phase==='listening'&&!x.busy&&!x.playing));
    assert.ok(events.filter(x=>x.kind==='state'&&['waiting','speaking'].includes(x.phase)).every(x=>x.live===0));
    assert.equal(events.filter(x=>x.kind==='audio-ended').length,tts?3:0);
    assert.ok(events.filter(x=>x.kind==='audio-created'||x.kind==='audio-ended').every(x=>x.live===0));
    evidence.checks.push({name:`three_rounds_${label}`,passed:true,conversation_id:id,turn_ids:sent.map(x=>x.turn_id),events});
  }
  try{
    await command('Page.enable');await command('Runtime.enable');await command('Network.enable');
    await command('Fetch.enable',{patterns:[{urlPattern:'*/api/chat',requestStage:'Request'}]});
    await command('Page.navigate',{url:base});await until('typeof continuous!=="undefined" && state.ready && document.readyState==="complete"');
    await evaluate(`globalThis.__events=[];globalThis.__tracks=[];globalThis.__audios=[];globalThis.__label='';globalThis.__stopAt=0;
      globalThis.__getMedia=navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
      navigator.mediaDevices.getUserMedia=async(...a)=>{const stream=await __getMedia(...a);__tracks.push(...stream.getAudioTracks());__events.push({kind:'capture',label:__label,phase:continuous.phase,busy:state.busy,playing:roundPlayback.active});return stream;};
      globalThis.__live=()=>__tracks.filter(t=>t.readyState==='live').length;
      const originalState=continuous.options.onState;continuous.options.onState=d=>{__events.push({kind:'state',label:__label,phase:d.phase,round:d.rounds,live:__live()});originalState(d);if(d.phase==='listening'&&__stopAt&&d.rounds>=__stopAt)d.stop('三轮验证完成');};
      roundPlayback.audioFactory=()=>{const a=new Audio();__audios.push(a);__events.push({kind:'audio-created',label:__label,live:__live()});a.addEventListener('ended',()=>__events.push({kind:'audio-ended',label:__label,live:__live()}));return a;};`);
    await triple('fixed1376',true);await triple('fixed1376',false);await triple('frozenB',true);
    await reset('late-reply');mode='hold';const before=requests.length;const startCount=starts.length;
    await click('continuousStart');await until('continuous.phase==="waiting" && state.busy');
    while(!held.length)await delay(10);
    await evaluate('continuous.stop();newChat()');
    await fulfill(held.shift(),{conversation_id:'late-chat',reply:'迟到回答',audio:'/late.wav',sources:[]});
    await until('!state.busy');await delay(250);
    assert.equal(await evaluate('state.currentId'),null);assert.equal(await evaluate('continuous.phase'),'stopped');
    assert.equal(starts.length,startCount+1);assert.equal(requests.length,before+1);
    evidence.checks.push({name:'stop_switch_late_reply_no_rearm_or_view_overwrite',passed:true});
    await reset('network-failure');mode='fail';let count=starts.length;
    await click('continuousStart');await until('continuous.phase==="paused"');await delay(200);
    assert.equal(starts.length,count+1);mode='real';await click('continuousResume');await until('autoTurn.current?.worklet!=null');
    await click('continuousStop');await delay(150);evidence.checks.push({name:'network_failure_pauses_and_explicit_resume',passed:true});
    await reset('playback-failure');mode='bad-audio';count=starts.length;
    await click('continuousStart');await until('continuous.phase==="paused"');await delay(200);
    assert.equal(starts.length,count+1);assert.equal(await evaluate('__live()'),0);evidence.checks.push({name:'playback_error_pauses_without_capture_or_retry',passed:true});
    for(const action of ['stop','escape','switch','hidden']){
      await reset(action);const sent=requests.length;count=starts.length;
      await click('continuousStart');await until('autoTurn.current?.worklet!=null');
      if(action==='stop')await click('continuousStop');
      if(action==='escape')await command('Input.dispatchKeyEvent',{type:'keyDown',key:'Escape',code:'Escape',windowsVirtualKeyCode:27});
      if(action==='switch')await click('newChat');
      if(action==='hidden')await evaluate("Object.defineProperty(document,'hidden',{configurable:true,get:()=>true});document.dispatchEvent(new Event('visibilitychange'));delete document.hidden;");
      await delay(200);await evaluate('__audios.forEach(a=>a.dispatchEvent(new Event("ended")))');await delay(150);
      assert.equal(await evaluate('continuous.phase'),'stopped');assert.equal(await evaluate('__live()'),0);
      assert.equal(starts.length,count+1);assert.equal(requests.length,sent);evidence.checks.push({name:`${action}_and_late_ended_no_rearm`,passed:true});
    }
    await reset('device-error');count=starts.length;
    await evaluate("navigator.mediaDevices.getUserMedia=async()=>{throw new Error('test device failure')}");
    await click('continuousStart');await until('continuous.phase==="paused"');await delay(200);assert.equal(starts.length,count+1);
    await evaluate('navigator.mediaDevices.getUserMedia=__getMedia;continuous.stop()');evidence.checks.push({name:'device_error_pauses_no_retry',passed:true});
    await command('Emulation.setDeviceMetricsOverride',{width:1360,height:900,deviceScaleFactor:1,mobile:false});
    const shot=await command('Page.captureScreenshot',{format:'png'});fs.writeFileSync(path.join(__dirname,'../out/continuous-work/browser.png'),Buffer.from(shot.data,'base64'));
    assert.deepEqual(errors,[]);evidence.passed=true;
  }finally{
    evidence.exceptions=errors;evidence.requests=requests.map(({turn_id,conversation_id,speak})=>({turn_id,conversation_id,speak}));
    fs.mkdirSync(path.join(__dirname,'../out/continuous-work'),{recursive:true});
    fs.writeFileSync(path.join(__dirname,'../out/continuous-work/browser.json'),JSON.stringify(evidence,null,2));
    socket.close();for(const p of pending.values())clearTimeout(p.timer);
  }
  console.log(JSON.stringify({passed:evidence.passed,checks:evidence.checks.map(x=>x.name)}));
}
main().catch(e=>{console.error(e);process.exitCode=1;});
