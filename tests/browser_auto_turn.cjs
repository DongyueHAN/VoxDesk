/* Isolated Chrome/CDP regression with an existing WAV as fake microphone.
 * /api/chat is intercepted locally; actual DeepSeek/TTS is verified separately. */
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

async function main() {
  const port = process.env.CDP_PORT || '9336';
  const base = process.env.VOXDESK_TEST_URL || 'http://127.0.0.1:8802';
  const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  const target = targets.find(t => t.type === 'page');
  const socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  let sequence = 0;
  const pending = new Map(), requests = [], errors = [], evidence = { fake_microphone: true, chat_mocked: true, checks: [] };
  const command = (method, params={}) => new Promise((resolve,reject) => {
    const id = ++sequence; pending.set(id, {resolve,reject}); socket.send(JSON.stringify({id,method,params}));
  });
  socket.onmessage = async event => {
    const data = JSON.parse(event.data);
    if (data.id) {
      const call = pending.get(data.id); pending.delete(data.id);
      if (data.error) call.reject(new Error(JSON.stringify(data.error))); else call.resolve(data.result);
    } else if (data.method === 'Fetch.requestPaused') {
      const item = JSON.parse(data.params.request.postData);
      requests.push(item);
      await command('Fetch.fulfillRequest', { requestId: data.params.requestId, responseCode: 200,
        responseHeaders: [{name:'Content-Type',value:'application/json'}],
        body: Buffer.from(JSON.stringify({conversation_id:'browser-test',reply:'本地浏览器回归回答',sources:[],audio:null,web:false})).toString('base64') });
    } else if (data.method === 'Runtime.exceptionThrown') errors.push(data.params.exceptionDetails);
  };
  const evaluate = async expression => {
    const result = await command('Runtime.evaluate', {expression,awaitPromise:true,returnByValue:true});
    if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails));
    return result.result.value;
  };
  const until = async (expression, timeout=12000) => {
    const end = Date.now()+timeout;
    while (Date.now()<end) { const value = await evaluate(expression); if(value) return value; await delay(100); }
    throw new Error(`Timed out: ${expression}; status=${await evaluate('document.getElementById("autoTurnStatus")?.textContent')}`);
  };
  const click = id => evaluate(`document.getElementById(${JSON.stringify(id)}).click()`);
  try {
    await command('Page.enable'); await command('Runtime.enable');
    await command('Fetch.enable', {patterns:[{urlPattern:'*/api/chat',requestStage:'Request'}]});
    await command('Page.navigate', {url:base});
    await until('typeof autoTurn !== "undefined" && state.ready && document.readyState === "complete"');
    await evaluate('localStorage.clear(); newChat(); state.webOn=false; state.ttsOn=false; syncSettingsUI()');
    for (let round=0; round<2; round++) {
      const before = requests.length;
      await click('autoTurnStart');
      await until('autoTurn.current?.worklet != null');
      await evaluate('globalThis.__automaticTrack=autoTurn.current.stream.getAudioTracks()[0]');
      assert.equal(await evaluate('document.getElementById("textInput").disabled && document.getElementById("micBtn").disabled'),true);
      await until('!autoTurn.active && document.getElementById("autoTurnStatus").textContent.startsWith("已自动提交")');
      await until('!state.busy');
      assert.equal(requests.length, before+1);
      assert.ok(requests.at(-1).turn_id);
      assert.equal(await evaluate('__automaticTrack.readyState'),'ended');
      evidence.checks.push({name:`automatic_round_${round+1}`,passed:true,turn_id:requests.at(-1).turn_id,
        microphone_stopped:await evaluate('__automaticTrack.readyState === "ended"'),status:await evaluate('document.getElementById("autoTurnStatus").textContent')});
    }
    assert.notEqual(requests[0].turn_id,requests[1].turn_id);
    let before = requests.length;
    await click('autoTurnStart'); await until('autoTurn.current?.worklet != null');
    await delay(250); await click('autoTurnCancel'); await delay(400);
    assert.equal(await evaluate('autoTurn.active'),false); assert.equal(requests.length,before);
    evidence.checks.push({name:'cancel_no_chat',passed:true});
    // F2 remains the original whole-recording /api/asr flow.
    await command('Input.dispatchKeyEvent',{type:'keyDown',key:'F2',code:'F2',windowsVirtualKeyCode:113});
    await until('recorder.stream != null'); await delay(3150);
    await command('Input.dispatchKeyEvent',{type:'keyUp',key:'F2',code:'F2',windowsVirtualKeyCode:113});
    await until('!state.busy && !recorder.stream && document.getElementById("voicePanel").hidden');
    assert.equal(requests.length,before+1); assert.equal(requests.at(-1).source,'mic');
    assert.ok(!requests.at(-1).turn_id); assert.ok(requests.at(-1).text);
    evidence.checks.push({name:'F2_real_asr_regression',passed:true});
    // Hidden-page and chat-switch cancellation must invalidate pending callbacks.
    before=requests.length;
    await click('autoTurnStart'); await until('autoTurn.current?.worklet != null');
    await click('newChat'); await delay(200);
    assert.equal(await evaluate('autoTurn.active'),false); assert.equal(requests.length,before);
    evidence.checks.push({name:'chat_switch_cancels',passed:true});
    const real = JSON.parse(fs.readFileSync(path.join(__dirname,'../out/auto-turn-work/fixed-real-http.json'),'utf8'));
    await evaluate(`playAudio(${JSON.stringify(real.chat.audio)})`);
    await until('!PLAYER.paused && PLAYER.currentTime > .2');
    evidence.checks.push({name:'real_generated_wav_decodes_and_plays',passed:true,duration:await evaluate('PLAYER.duration')});
    await evaluate('stopAudio()');
    await command('Emulation.setDeviceMetricsOverride',{width:1280,height:900,deviceScaleFactor:1,mobile:false});
    const shot = await command('Page.captureScreenshot',{format:'png'});
    fs.writeFileSync(path.join(__dirname,'../out/auto-turn-work/browser.png'),Buffer.from(shot.data,'base64'));
    assert.deepEqual(errors,[]);
    evidence.passed=true;
  } finally {
    evidence.exceptions=errors;
    fs.writeFileSync(path.join(__dirname,'../out/auto-turn-work/browser.json'),JSON.stringify(evidence,null,2));
    socket.close();
  }
  console.log(JSON.stringify({passed:evidence.passed,checks:evidence.checks.map(x=>x.name)}));
}
main().catch(error=>{console.error(error);process.exitCode=1;});
