import {wire} from './plugin/voice/wire-contract.mjs';
import {createHash} from 'node:crypto';
import {lstatSync,readFileSync,writeFileSync} from 'node:fs';
import {resolve} from 'node:path';
const local=process.env.XIAOZI_ARCH_RENDER_ASSETS;
const hashes=local?JSON.parse(readFileSync(resolve(local,'manifest.json'),'utf8')):null;
const imageNames=['portrait.webp','mark.webp'];
const cueNames=['wake-1.pcm','wake-2.pcm','wake-3.pcm'];
const names=[...imageNames,...cueNames];
if(local&&(!hashes||Object.keys(hashes).sort().join()!==[...names].sort().join()))
  throw Error('invalid named renderer manifest');
const readAsset=name=>{
  const p=resolve(local,name), st=lstatSync(p);
  if(!st.isFile()||st.nlink!==1||st.size>1024*1024)throw Error('unsafe renderer asset');
  const b=readFileSync(p);
  if(createHash('sha256').update(b).digest('hex')!==hashes[name])throw Error('renderer SHA-256 mismatch: '+name);
  return b;
};
const image=name=>{
  if(!local){
    const svg='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96"><circle cx="48" cy="48" r="46" fill="#6445ac"/><path d="M22 44v8m13-22v36m13-47v58m13-42v26m13-18v10" stroke="white" stroke-width="6" stroke-linecap="round"/></svg>';
    return 'data:image/svg+xml;base64,'+Buffer.from(svg).toString('base64');
  }
  const b=readAsset(name);
  if(b.toString('ascii',0,4)!=='RIFF'||b.toString('ascii',8,12)!=='WEBP'||b.length<20)
    throw Error('invalid local WebP asset');
  return 'data:image/webp;base64,'+b.toString('base64');
};
const cues=local?cueNames.map(name=>{
  const b=readAsset(name);
  if(!b.length||b.length%2||b.length>144000)throw Error('invalid local s16le cue');
  return b.toString('base64');
}):[];
const files=['00-desktop-view.jsfrag', '10-media-session.jsfrag', '20-widget-and-work-state.jsfrag', '30-work-policy.generated', '40-workbench-and-chat-ui.jsfrag', '60-chat-delivery-and-view.jsfrag', '70-dsh-shell-adapter.jsfrag'];
const read=path=>readFileSync(new URL(path,import.meta.url),'utf8');
const source=files.map(name=>name.endsWith('.generated')
  ?read('./plugin/voice/work-intent.mjs').replace(/^export (?=function )/gmu,'').trimEnd()+'\n'
  :read('./renderer-src/'+name)).join('').replace('/*PURPLE_WIRE_CONTRACT*/','const purpleWire=Object.freeze('+JSON.stringify(wire)+');');
const render=source
  .replace('__XIAOZI_PORTRAIT__',()=>JSON.stringify(image('portrait.webp')))
  .replace('__XIAOZI_MARK__',()=>JSON.stringify(image('mark.webp')))
  .replace('__XIAOZI_CUES__',()=>JSON.stringify(cues));
if(render.includes('__XIAOZI_'))throw Error('unfilled renderer asset');
const output=process.env.XIAOZI_ARCH_CLIENT_OUT??new URL('./plugin/lib/client.js',import.meta.url);
if(process.argv.includes('--check')){
  if(render!==readFileSync(output,'utf8'))throw Error('renderer bundle differs from its sources');
  console.log('PASS: renderer bundle matches authorized inputs and source fragments');
}else writeFileSync(output,render);
