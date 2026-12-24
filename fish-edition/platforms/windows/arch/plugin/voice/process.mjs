import {spawn} from 'node:child_process';
import {join} from 'node:path';

// No provider credentials, dynamic library overrides or inherited proxy config.
export function pipeWorker(config,receive,onFault){
  const {script,args,cwd,role:label}=config;
  if (!config.native || !cwd || !['asr','wake','tts'].includes(label)) throw Error('native worker required');
  const {SystemRoot,WINDIR,TEMP,TMP}=process.env;
  const env={SystemRoot,WINDIR,TEMP,TMP,PATH:join(SystemRoot,'System32'),OMP_NUM_THREADS:'2'};
  const p=spawn(script,args,{cwd,env,stdio:['pipe','pipe','ignore'],shell:false,windowsHide:true});
  let stopped=false, faultReported=false, carry='', kill;
  let replaying=false,replayed=false;
  const fault=(code='engine')=>{if(!stopped&&!faultReported){faultReported=true;onFault(label+'-'+(typeof code==='string'?code:'engine'))}};
  p.stdout.setEncoding('utf8');
  p.stdout.on('data',chunk=>{
    if(stopped)return;
    carry+=chunk;
    if(carry.length>131072){fault('output-blocked');return}
    for(let n;(n=carry.indexOf('\n'))>=0;){
      const raw=carry.slice(0,n);carry=carry.slice(n+1);
      if(!raw)continue;
      let event;try{event=JSON.parse(raw)}catch{fault('output-invalid');return}
      if(!event||typeof event.t!=='string'){fault();return}
      receive(event);
      if(stopped)return;
    }
  });
  p.once('error',fault);
  p.once('exit',code=>fault(code===74&&label==='asr'?'output-blocked':'engine'));
  p.once('close',()=>clearTimeout(kill));
  p.stdin.on('error',fault);
  p.stdout.on('error',fault);
  return {
    get pid(){return p.pid},
    send(value){
      if(stopped||p.stdin.destroyed)return false;
      if(value.t==='replay'){
        if(label!=='asr'||replayed||typeof value.pcm!=='string'||value.pcm.length>342000||p.stdin.writableLength){fault();return false}
        replayed=replaying=true;
        try{p.stdin.write(JSON.stringify(value)+'\n',()=>{replaying=false});return true}catch{fault();return false}
      }
      if(p.stdin.writableLength>(replaying?440*1024:64*1024)){fault();return false}
      try{p.stdin.write(JSON.stringify(value)+'\n');return true}catch{fault();return false}
    },
    close(){
      if(stopped)return;
      stopped=true;carry='';
      p.stdin.end();
      try{p.kill('SIGTERM')}catch{}
      kill=setTimeout(()=>{if(p.exitCode===null&&p.signalCode===null)try{p.kill('SIGKILL')}catch{}},800);
      kill.unref?.();
    }
  };
}
