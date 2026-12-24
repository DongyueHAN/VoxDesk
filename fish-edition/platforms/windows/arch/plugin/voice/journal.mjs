import {randomUUID} from 'node:crypto';
import {mkdir} from 'node:fs/promises';
import {homedir} from 'node:os';
import {join} from 'node:path';

// The profile stores a pointer, not a second transcript. Never discover the
// journal by title or trust a session ID from the renderer.
const spec={name:'purplevoice',version:1,tables:{links:{valueSchema:{
  parse(value){
    if(typeof value?.sessionId!=='string'||!value.sessionId||value.sessionId.length>180||
      typeof value.tag!=='string'||!/^[a-f0-9-]{36}$/.test(value.tag))throw Error('journal-invalid');
    return {sessionId:value.sessionId,tag:value.tag};
  }
}}}};
const pageSize=96;
const line=m=>m?.content?.length===1&&m.content[0].type==='text'?m.content[0].text:null;
const title='大肥鱼语音';
function message(id,role,text,source){
  return {id,role,source,content:[{type:'text',text}]};
}

export function createVoiceJournal(ctx){
  let handle,tail=Promise.resolve(),closed=false;
  function serial(fn){
    const result=tail.then(async()=>{
      if(closed)throw Error('journal-off');
      handle??=await ctx.storageDomain.open(spec);
      return fn(handle.table('links'));
    });
    tail=result.catch(()=>{});
    return result;
  }
  const archived=id=>ctx.workspaceRegistry.archivedSessionIds.includes(id);
  async function resolve(links,create){
    let link=links.get('voice');
    if(link&&archived(link.sessionId))throw Error('journal-archived');
    if(link){
      const result=await ctx.sessionController.resolveAgent(link.sessionId);
      if(result.agent?.session?.id===link.sessionId)return {...link,agent:result.agent};
      // An unavailable or locked session is never replaced by another chat.
      if(result.error?.rpcError?.code!=='session/not-found'&&result.error?.code!=='session/not-found')
        throw Error('journal-unavailable');
      if(create)await links.delete('voice');
    }
    if(!create)return null;
    const cwd=join(process.env.DSH_HOME||join(homedir(),'.dsh'),'purple-voice-workspace');
    await mkdir(cwd,{recursive:true,mode:0o700});
    const {sessionId}=await ctx.sessionController.create({cwd});
    const agent=ctx.agents.get(sessionId);
    if(!agent?.session)throw Error('journal-create');
    ctx.sessionTitle.rename(agent.session,title);
    link={sessionId,tag:randomUUID()};
    await links.put('voice',link);
    return {...link,agent,created:true};
  }
  function allowed(row){
    return !closed&&!archived(row.sessionId)&&ctx.agents.get(row.sessionId)===row.agent;
  }
  return {
    find(){return serial(async links=>{
      const row=await resolve(links,false);
      return row&&allowed(row)?row.sessionId:null;
    })},
    recent(route){return serial(async links=>{
      const row=await resolve(links,false);
      if(!row)return [];
      const s=row.agent.session,prefix='purple:'+row.tag+':';
      const pairs=[];
      let next=null;
      // Stop at three pairs, including across page boundaries. The tag and
      // role checks exclude normal DSH messages, tool results and other models.
      for(let end=s.seq;end>0&&pairs.length<3;){
        const from=Math.max(0,end-pageSize);
        const events=await s.readEvents(from,end);
        for(let i=events.length-1;i>=0&&pairs.length<3;i--){
          const e=events[i],m=e.data?.message;
          if(next&&e.type==='user/message'&&e.data.source?.kind==='user'&&e.data.id===next.id){
            const user=line(e.data);
            if(typeof user==='string'&&user.trim()&&user.length<=2000)pairs.unshift({user,assistant:next.text});
          }
          next=null;
          if(e.type!=='assistant/message'||m?.source?.kind!=='model'||m.source.provider!==route.provider||
            m.source.model!==route.model||!m.id?.startsWith(prefix)||!m.id.endsWith(':a'))continue;
          const text=line(m);
          if(typeof text==='string'&&text.trim()&&text.length<=240)next={id:m.id.slice(0,-1)+'u',text};
        }
        end=from;
      }
      if(!allowed(row))throw Error('journal-inactive');
      return pairs;
    })},
    save(route,pair){return serial(async links=>{
      const row=await resolve(links,true);
      const {agent,sessionId,tag}=row,s=agent.session;
      const boundary=ctx.agents.turnBoundaryOf(s);
      if(!allowed(row)||agent.status!=='idle'||agent.inbox?.hasPending||boundary.openTurnStartSeq!==null||
        boundary.lastStepBoundary?.kind==='start')throw Error('journal-busy');
      const turn=boundary.lastTurn+1,pos={turn,step:1},op={surfaceOp:'append'};
      const id='purple:'+tag+':'+randomUUID();
      const user=message(id+':u','user',pair.user,{kind:'user'});
      const assistant=message(id+':a','assistant',pair.assistant,
        {kind:'model',provider:route.provider,model:route.model});
      // Persist an already delivered answer as one native event batch. Do not
      // enqueue a prompt, wake the agent or bill a second inference.
      s.append([
        ['turn/start',{turn}],['step/start',pos],['user/message',user,op],
        ['assistant/message',{...pos,stream:[],message:assistant},op],
        ['step/end',pos],['turn/end',{turn,reason:{kind:'completed'}}]
      ]);
      await ctx.sessions.flush(s);
      if(row.created&&!archived(sessionId))await ctx.workspaceRegistry.pinSession(sessionId);
      return sessionId;
    })},
    async close(){await tail;closed=true;await handle?.close()}
  };
}
