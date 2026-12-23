import {registerDshModelHost} from '../voice/dsh-route.mjs';
export default {
  name:'voxdesk-dsh',
  apply(root){
    root.inject(['webServer','llm'],ctx=>{
      ctx.effect(()=>{
        const voice=registerDshModelHost(ctx.webServer,ctx.llm,{});
        // Invalidate directory hints and close stale voice authorization on adapter changes.
        const off=ctx.on('llm/adapters-updated',()=>voice.refresh());
        return ()=>{try{off?.()}finally{voice.dispose()}};
      });
    });
  }
};
