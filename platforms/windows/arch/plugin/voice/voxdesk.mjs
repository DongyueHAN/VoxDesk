import {spawn} from 'node:child_process';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';
import {join} from 'node:path';

const checkout=fileURLToPath(new URL('../../../../../',import.meta.url));

function message(row,route){
  const content=row.content?[{type:'text',text:row.content}]:[];
  const base={role:row.role,content};
  if(row.role==='assistant'){
    for(const call of row.tool_calls??[]){
      content.push({type:'tool-call',id:call.id,name:call.function.name,arguments:call.function.arguments});
    }
    base.source={kind:'model',provider:route.provider,model:route.model};
  }else if(row.role==='tool'){
    base.toolCallId=row.tool_call_id;
    base.source={kind:'tool',callId:row.tool_call_id};
  }else if(row.role!=='user')throw Error('model-request');
  return base;
}

// Only completed model blocks enter the existing Python tool loop.
export async function complete(llm,route,request,signal){
  const {provider,model}=route;
  const config={provider,model,maxTokens:request.maxTokens,temperature:request.temperature};
  const prepared=await llm.prepareCall(config,signal);
  signal.throwIfAborted();
  if(prepared.config.provider!==provider||prepared.config.model!==model)throw Error('dsh-route');
  const system=[prepared.config.system,...request.messages.filter(m=>m.role==='system').map(m=>m.content)]
    .filter(Boolean).join('\n\n');
  const messages=request.messages.filter(m=>m.role!=='system').map(m=>message(m,route));
  const tools=request.tools.map(tool=>tool.function);
  const stream=prepared.stream({...prepared.config,system,messages,tools,signal});
  const blocks=new Map(), closed=new Set();
  let usage=null, reason, events=0;
  for await(const chunk of stream){
    signal.throwIfAborted();
    if(++events>30000)throw Error('model-stream');
    const {index}=chunk;
    if(chunk.type==='finish'){
      reason=chunk.reason.kind;
      if(!['stop','tool-calls','max-tokens'].includes(reason))throw chunk.reason.failure??Error('model-stream');
      break;
    }
    if(chunk.type==='usage'){
      // DSH inputTokens excludes both cache reads and writes. Only pass reported totals.
      const {inputTokens,outputTokens,totalTokens,cacheReadTokens,cacheWriteTokens}=chunk.usage;
      const valid=n=>Number.isSafeInteger(n)&&n>=0;
      if([inputTokens,outputTokens,cacheReadTokens??0,cacheWriteTokens??0].every(valid)){
        usage={prompt_tokens:inputTokens+(cacheReadTokens??0)+(cacheWriteTokens??0),completion_tokens:outputTokens};
        if(valid(totalTokens))usage.total_tokens=totalTokens;
        if(valid(cacheReadTokens))usage.cache_hit_tokens=cacheReadTokens;
      }
    }
    if(closed.has(index))continue;
    if(chunk.type==='text-delta'){
      blocks.set(index,{type:'text',text:(blocks.get(index)?.text??'')+chunk.text});
    }else if(chunk.type==='tool-call-delta'){
      const prev=blocks.get(index);
      blocks.set(index,{type:'tool-call',id:chunk.id,name:chunk.name??prev?.name,
        arguments:(prev?.arguments??'')+chunk.argumentsDelta});
    }else if(chunk.type==='block-end'){
      closed.add(index);
      blocks.set(index,chunk.block);
    }
  }
  signal.throwIfAborted();
  if(!reason)throw Error('model-stream');
  const result={kind:'completion',model,usage,text:'',calls:[]};
  for(const [,block] of [...blocks].sort(([a],[b])=>a-b)){
    if(block.type==='text')result.text+=block.text;
    if(block.type==='tool-call'){
      if(reason!=='tool-calls'||!block.id||!tools.some(t=>t.name===block.name)
        ||result.calls.some(c=>c.id===block.id))throw Error('model-stream');
      const args=JSON.parse(block.arguments);
      if(!args||typeof args!=='object'||Array.isArray(args))throw Error('model-stream');
      result.calls.push({id:block.id,type:'function',function:{name:block.name,arguments:block.arguments}});
    }
  }
  if(reason==='tool-calls'&&!result.calls.length)throw Error('model-stream');
  return result;
}

export async function runTurn(llm,route,request,signal,{
  root=process.env.VOXDESK_ROOT??checkout,
  python=process.env.VOXDESK_PYTHON??join(root,'.venv','Scripts','python.exe')
}={}){
  signal.throwIfAborted();
  const env={};
  for(const key of ['SystemRoot','WINDIR','PATH','TEMP','TMP','USERPROFILE','LOCALAPPDATA','APPDATA','VOXDESK_RECALL_MODE']){
    if(process.env[key])env[key]=process.env[key];
  }
  const child=spawn(python,['-B','-X','utf8',join(root,'dsh_bridge.py')],{
    cwd:root,env,windowsHide:true,stdio:['pipe','pipe','ignore']
  });
  const closed=new Promise(resolve=>child.once('close',resolve));
  const lines=createInterface({input:child.stdout});
  const stop=()=>{lines.close();if(child.pid&&!child.killed)child.kill()};
  child.on('error',stop);
  child.stdin.on('error',stop);
  signal.addEventListener('abort',stop,{once:true});
  let cancel;
  const aborted=new Promise((_,reject)=>{
    cancel=()=>reject(Error('model-request'));
  });
  // Attach only while a model call is outstanding, including uncooperative adapters.
  const send=value=>child.stdin.write(JSON.stringify(value)+'\n');
  try{
    send(request);
    for await(const line of lines){
      signal.throwIfAborted();
      const frame=JSON.parse(line);
      if(frame.kind==='reply')return frame;
      if(frame.kind!=='model')throw Error('model-request');
      signal.addEventListener('abort',cancel,{once:true});
      let response;
      try{
        response=await Promise.race([complete(llm,route,frame,signal),aborted]);
      }finally{signal.removeEventListener('abort',cancel)}
      signal.throwIfAborted();
      send(response);
    }
    throw Error('model-request');
  }finally{
    signal.removeEventListener('abort',stop);
    stop();
    await closed;
  }
}
