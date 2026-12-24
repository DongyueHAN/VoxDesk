// Local only. Never pass the host environment, audio, model route or transcript history to the companion.
import {spawn} from 'node:child_process';
import {join} from 'node:path';
import {createInterface} from 'node:readline';
import {connect} from 'node:net';
import {existsSync,writeFileSync} from 'node:fs';
import {WebSocketServer} from '../vendor/ws/wrapper.mjs';
import {localOrigin,localOwner} from '../voice/service.mjs';

export function connectFish(server){
  const dir=join(process.env.LOCALAPPDATA,'VoxAlpha21','Fish');
  if(!existsSync(join(dir,'enabled')))return ()=>{};
  const status=value=>{try{writeFileSync(join(dir,'host.state'),value)}catch{}};
  const wss=new WebSocketServer({noServer:true,maxPayload:4096,perMessageDeflate:false});
  let ws,child,channel,disposed=false,attempt=0,retry,ready=false,active=false;
  function send(cmd){
    if(ws?.readyState===1)ws.send(cmd);
  }
  function post(data){
    if(channel?.writable&&channel.writableLength<8192)channel.write(JSON.stringify(data)+'\n');
  }
  const off=server.registerUpgrade({path:'/dsh-purple-live/v1/fish',auth:'required',handler(req,socket,head,peer){
    if(!localOwner(req,peer)||!localOrigin(req)||ws||disposed){socket.destroy();return}
    wss.handleUpgrade(req,socket,head,c=>{
      ws=c;status('linked');if(ready)send('connected');else if(!child)launch();
      c.on('error',()=>c.terminate());
      c.on('close',()=>{if(ws===c){ws=null;status('detached');post({state:'offline'})}});
      c.on('message',buf=>{
        try{
          const v=JSON.parse(buf.toString());
          if(!/^[a-zA-Z]{1,24}$/.test(v.state))return;
          if(!active){status('receiving');active=true}
          post({state:v.state,active:!!v.active,level:Math.min(1,Math.max(0,+v.level||0)),caption:String(v.caption||'').slice(0,160),mode:v.mode==='natural'?'natural':'classic',show:!!v.show});
        }catch{}
      });
    });
  }});
  function launch(){
    if(disposed||child)return;
    status('launch');
    const env={};
    for(const k of ['APPDATA','LOCALAPPDATA','USERPROFILE','SystemRoot','TEMP','TMP','ProgramFiles','ProgramData','COMSPEC','WINDIR'])env[k]=process.env[k];
    const p=child=spawn(join(dir,'runtime','electron.exe'),[join(dir,'app','main.cjs')],{env,cwd:dir,windowsHide:true,stdio:['ignore','pipe','ignore']});
    p.on('error',e=>status('spawn-error '+e.code));
    p.on('spawn',()=>status('started '+p.pid));
    createInterface({input:p.stdout}).on('line',cmd=>{
      if(!disposed&&!channel&&/^fish-[0-9a-f]{48}$/.test(cmd)){
        const stream=channel=connect('\\\\.\\pipe\\'+cmd,()=>{
          if(channel!==stream||disposed)return stream.destroy();
          ready=true;status(ws?'linked':'waiting');send('connected');
        });
        stream.on('error',()=>stream.destroy());
        stream.on('close',()=>{if(channel===stream){ready=false;send('gone')}});
      }
      if(ready&&['toggle','stop','panel','chat','work'].includes(cmd))send(cmd);
    });
    p.once('close',code=>{
      channel?.destroy();channel=null;child=null;ready=active=false;send('gone');status('closed '+code);
      if(!disposed&&code!==0&&attempt++<2)retry=setTimeout(launch,1500);
    });
  }
  status('registered');
  return ()=>{disposed=true;clearTimeout(retry);off();ws?.terminate();wss.close();channel?.end()};
}
