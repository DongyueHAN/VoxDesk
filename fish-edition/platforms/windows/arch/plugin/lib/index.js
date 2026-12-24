import {registerDshModelHost} from '../voice/dsh-route.mjs';
import {connectFish} from './bridge.mjs';

import {createSafeVoiceJournal} from '../voice/safe-journal.mjs';

export default {
  name:'dsh-purple-companion-p1a',
  apply(root){
    root.inject(['webServer','llm','sessionQuery','storageDomain','workspaceRegistry'],ctx=>{
      ctx.effect(()=>{
        const journal=createSafeVoiceJournal(ctx);
        const voice=registerDshModelHost(ctx.webServer,ctx.llm,{journal});
        let detach;
        try{detach=connectFish(ctx.webServer)}catch{}
        // Invalidate directory hints and close stale voice authorization on adapter changes.
        const off=ctx.on('llm/adapters-updated',()=>voice.refresh());
        return ()=>{try{detach?.();off?.()}finally{voice.dispose();void journal.close().catch(()=>{})}};
      });
    });
  }
};
