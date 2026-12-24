// Exercise the built renderer with isolated browser storage, real WebSocket events,
// and a mock endpoint which never issues a microphone-ready packet.
const {chromium}=require('playwright'),http=require('http'),fs=require('fs'),assert=require('node:assert/strict');
const wait=t=>new Promise(r=>setTimeout(r,t));
(async()=>{
  const {WebSocketServer}=await import('../vendor/ws/wrapper.mjs');
  const server=http.createServer((req,res)=>res.end('<!doctype html><body><div id="box"></div>'));
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const wss=new WebSocketServer({server});let pet,requests=[],states=[];
  wss.on('connection',(s,r)=>{
    if(r.url.endsWith('/fish')){pet=s;s.on('message',m=>states.push(JSON.parse(m)));s.send('connected')}
    else s.on('message',m=>requests.push(JSON.parse(m)));
  });
  const browser=await chromium.launch({channel:'chrome',args:['--autoplay-policy=no-user-gesture-required']});
  try{
    for(const remembered of [false,true]){
      const p=await browser.newPage();
      p.on('pageerror',e=>console.error(e.message.slice(0,150)));
      await p.goto('http://127.0.0.1:'+server.address().port);
      await p.evaluate(flag=>{
        window.__ModuleLoader__={load(){}};
        const route={provider:'test',model:'demo'};
        localStorage.setItem('voxPurple.dshSelectedRoute.v057',JSON.stringify(route));
        if(flag)localStorage.setItem('voxPurple.continuousVoiceNotice.voiceOnlyV1',JSON.stringify({...route,historyScope:'voice-only-v1'}));
      },remembered);
      await p.addScriptTag({path:__dirname+'/../client.js'});
      await p.evaluate(()=>{
        window.live=VoxPurpleLive.mount(document.querySelector('#box'),{localTest:true,dshModels:true,modelOnly:true,wakeWord:true,
          openSocket:path=>new WebSocket('ws://'+location.host+path)});
      });
      await wait(300);pet.send('toggle');await wait(350);
      if(!remembered){
        assert.equal(requests.length,0);assert.ok(states.at(-1).show);
        assert.ok((await p.locator('#box').textContent()).includes('你好大肥鱼'));
        await p.locator('[data-dsh-voice=model-wake]').click({timeout:2000});
        await wait(300);assert.equal(requests.length,1);assert.equal(requests[0].t,'arm');
        assert.equal(requests[0].duplex,'natural');assert.ok(!requests[0].workManual);
        pet.send('stop');await wait(200);requests=[];
        console.log('PASS fresh consent, explicit wake and stop');
      }
      else {
        assert.equal(requests.length,1);assert.equal(requests[0].duplex,'natural');assert.equal(requests[0].consent,true);
        assert.equal(requests[0].model,'demo');assert.ok(!requests[0].workManual);
        await p.evaluate(()=>{Object.defineProperty(document,'hidden',{value:true});document.dispatchEvent(new Event('visibilitychange'))});
        assert.ok(await p.evaluate(()=>live.snapshot().active));
        pet.send('toggle');await wait(200);assert.equal(await p.evaluate(()=>live.snapshot().active),false);
        pet.send('toggle');await wait(200);assert.ok(await p.evaluate(()=>live.snapshot().active));
        pet.close();await wait(200);assert.equal(await p.evaluate(()=>live.snapshot().active),false);
        console.log('PASS remembered route, natural start, hidden window, toggle off and disconnect');
      }
      await p.close();
    }
  }finally{await browser.close();server.close();wss.close()}
})().catch(e=>{console.error(e);process.exit(1)});
