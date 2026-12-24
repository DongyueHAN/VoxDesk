import {createServer} from 'node:http';
import {setTimeout as delay} from 'node:timers/promises';
import {connectFish} from './bridge.mjs';
import WebSocket from '../vendor/ws/wrapper.mjs';
import assert from 'node:assert/strict';
const server=createServer();
// Run only in an isolated deployment with its own LOCALAPPDATA.
if(!process.env.FISH_ISOLATED_TEST)throw Error('Set up an isolated test profile first');
const off=connectFish({registerUpgrade({handler}){
  server.on('upgrade',(req,socket,head)=>handler(req,socket,head,{principal:{kind:'owner'}}));
  return ()=>{};
}});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const host='127.0.0.1:'+server.address().port;
const ws=new WebSocket('ws://'+host+'/dsh-purple-live/v1/fish',{origin:'http://'+host});
let ready=false;
ws.on('message',msg=>{
 if(msg.toString()==='connected'){
   ready=true;
   ws.send(JSON.stringify({state:'idle',active:false}));
 }
});
await delay(3800);
console.log('Electron ready',ready);
ws.terminate();off();server.close();assert.ok(ready);
