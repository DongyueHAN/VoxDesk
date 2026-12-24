// The isolated Windows candidate resolves all media relative to its own plugin.
import {existsSync,readFileSync} from 'node:fs';
import {join,resolve} from 'node:path';
import {homedir} from 'node:os';
import {fileURLToPath} from 'node:url';
import {providerSettings} from './provider-settings.mjs';
export const LIVE='/dsh-purple-live/v1';
const here=fileURLToPath(new URL('.',import.meta.url));
const bin=join(here,'native');
const asrDir=join(here,'asr'),vad=join(here,'silero_vad.onnx');
const kwsDir=join(here,'kws-wenetspeech');
const model=join(here,'studio/zipvoice'),ref=join(here,'studio/reference.wav');
const encoder=['tokens.txt','encoder.int8.onnx','decoder.int8.onnx'];
const complete=(dir,files)=>files.every(f=>existsSync(join(dir,f)));
function readRequiredText(path){
 try{return readFileSync(path,'utf8').trim()}
 catch{return ''}
}
export function settings(env=process.env,{localTest=false,platform=process.platform,arch=process.arch,home=homedir()}={}){
 const own=k=>typeof env[k]==='string'&&env[k].trim()||'';
 const provider=providerSettings(own,localTest);
 const history=resolve(own('PURPLE_HISTORY_DIR')||join(home,'AppData','Local','VoxDesk','History'));
 const profile=readRequiredText(join(here,'studio/profile.json'));
 const transcript=readRequiredText(join(here,'studio/reference.txt'));
 const ears=join(bin,'xiaoziears.exe');
 const sense=existsSync(join(asrDir,'model.int8.onnx'));
 const asr={native:true,cwd:here,role:'asr',script:ears,args:[sense?'sense':'asr','asr','silero_vad.onnx']};
 const kws={native:true,cwd:here,role:'wake',script:ears,args:['wake','kws-wenetspeech']};
 const tts={native:true,cwd:here,role:'tts',script:join(bin,'xiaozitts.exe'),args:['studio/zipvoice','studio/reference.wav',transcript,profile]};
 function shared(){
  if(platform!=='win32'||arch!=='x64')return 'platform';
  if(!complete(bin,['xiaoziears.exe','onnxruntime.dll','sherpa-onnx-c-api.dll']))return 'asr-config';
  return '';
 }
 const asrHealth=()=>shared()||(!complete(asrDir,sense?['model.int8.onnx','tokens.txt']:encoder)||!existsSync(vad)?'asr-config':'');
 const wakeHealth=()=>shared()||(!complete(kwsDir,[...encoder,'joiner.int8.onnx','keywords.txt'])?'wake-config':'');
 const ttsHealth=()=>!existsSync(tts.script)||!existsSync(ref)||!transcript||!profile||
  !complete(model,[...encoder,'lexicon.txt','vocos_24khz.onnx'])?'tts-config':'';
 function health(){
  const err=asrHealth()||ttsHealth();if(err)return err;
  if(!localTest&&(!provider.endpoint||!provider.model||provider.deepseek&&!provider.key))return 'model-config';
  return '';
 }
 return {asr,kws,tts,history,...provider,health,asrHealth,wakeHealth:()=>wakeHealth()||ttsHealth()};
}
