import {constants as C,openSync,writeSync,mkdirSync,closeSync,lstatSync} from 'node:fs';
import {randomUUID} from 'node:crypto';
import {fitsVoiceText} from './text-budget.mjs';
import {join} from 'node:path';

// Create one private text file per explicitly opened voice session, lazily.
// Neither captured PCM nor provider credentials are accepted by this API.
export function textHistory(directory){
  let fd;
  return {
    add(role,text){
      if(!['user','assistant','interrupted'].includes(role)||!fitsVoiceText(text))return;
      if(fd===undefined){
        mkdirSync(directory,{recursive:true,mode:0o700});
        const info=lstatSync(directory);
        if(!info.isDirectory()||info.isSymbolicLink()||
          (typeof process.getuid==='function' && info.uid!==process.getuid()) ||
          (info.mode&0o077)!==0)throw Error('history-permissions');
        const stamp=new Date().toISOString().replace(/[:.]/g,'-');
        fd=openSync(join(directory,stamp+'-'+randomUUID()+'.jsonl'),
          C.O_WRONLY|C.O_CREAT|C.O_EXCL|C.O_NOFOLLOW,0o600);
      }
      writeSync(fd, JSON.stringify({at:new Date().toISOString(),role,text})+'\n');
    },
    close(){
      if(fd!==undefined){closeSync(fd);fd=undefined}
    }
  };
}
