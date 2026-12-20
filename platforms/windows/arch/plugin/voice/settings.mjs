// The isolated Windows candidate resolves all media relative to its own plugin.
import {existsSync,readFileSync} from 'node:fs';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
export const LIVE='/voxdesk-live/v1';
const here=fileURLToPath(new URL('.',import.meta.url));
const bin=join(here,'native');
const asrDir=join(here,'asr'),vad=join(here,'silero_vad.onnx');
const kwsDir=join(here,'kws-wenetspeech');
const model=join(here,'studio/zipvoice'),ref=join(here,'studio/reference.wav');
const encoder=['tokens.txt','encoder.int8.onnx','decoder.int8.onnx'];
const complete=(dir,files)=>files.every(f=>existsSync(join(dir,f)));
export function settings({platform=process.platform,arch=process.arch}={}){
 const profile=readFileSync(join(here,'studio/profile.json'),'utf8').trim();
 const transcript=readFileSync(join(here,'studio/reference.txt'),'utf8').trim();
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
 function health(){
  const err=asrHealth();if(err)return err;
  if(!existsSync(tts.script)||!existsSync(ref)||!transcript||!complete(model,[...encoder,'english-words.txt','lexicon.txt','vocos_24khz.onnx']))return 'tts-config';
  return '';
 }
 return {asr,kws,tts,health,asrHealth,wakeHealth};
}
