import {execFileSync} from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
const base=process.env.MEM07
export const local={
 providerInfo:id=>({id,name:id}),providerRetryPolicy:()=>undefined,
 listModels:async()=>[], resolveModel:async(provider,id)=>({provider,id,name:id}),
 async prepareCall(provider,id){return {model:{provider,id,name:id},stream:o=>this.stream(o)}},
 async *stream(o){
 const tools=o.tools||[]
 const instruction=tools.length?'\n# Tools\nYou may call one or more functions to assist with the user query.\n<tools>\n'+tools.map(t=>JSON.stringify({type:'function',function:t})).join('\n')+'\n</tools>\nFor each function call, return a json object with function name and arguments within <tool_call></tool_call> XML tags:\n<tool_call>\n{"name": <function-name>, "arguments": <args-json-object>}\n</tool_call>':''
 const msg=(role,text)=>'<|im_start|>'+role+'\n'+text+'<|im_end|>\n'
 let prompt=msg('system',(o.system||'')+instruction)
 let called=false
 for(const row of o.messages){
 const text=row.content.map(c=>c.type==='tool-call'?'<tool_call>\n'+JSON.stringify({name:c.name,arguments:JSON.parse(c.arguments)})+'\n</tool_call>':c.text).join('')
 if(row.role==='tool'){
 called ||= o.messages.some(m=>m.content.some(c=>c.type==='tool-call'&&c.name==='recall'&&c.id===row.toolCallId))
 prompt+=msg('user','<tool_response>\n'+text+'\n</tool_response>')
 }else prompt+=msg(row.role,text)
 }
 prompt+='<|im_start|>assistant\n<think>\n\n</think>\n\n'
 const trace=x=>fs.appendFileSync(path.join(base,'trace.jsonl'),JSON.stringify(x)+'\n')
  trace({called,injected:/【相关回忆】|本轮个人历史证据不足/.test(o.system||''),chars:prompt.length})
 const m=process.env.MEM07_MODEL
 const answer=execFileSync(path.join(m,'llama/llama-completion.exe'),['-m',path.join(m,'qwen.gguf'),'-ngl','0','-t','8','-c','8192','--no-conversation','--no-display-prompt','--temp','0','-n','96','--simple-io','-p',prompt],{encoding:'utf8',windowsHide:true,timeout:65000,stdio:['ignore','pipe','ignore']}).replace(/ \[end of text\]\s*$/,'').trim()
 const match=answer.match(/<tool_call>\s*(.*?)\s*<\/tool_call>/s)
 let block={type:'text',text:answer}
 if(match){try{const v=JSON.parse(match[1]);block={type:'tool-call',id:'lookup'+o.messages.length,name:v.name,arguments:JSON.stringify(v.arguments)}}catch{}}
 yield {type:'block-end',index:0,block}
 yield {type:'finish',reason:{kind:block.type==='text'?'stop':'tool-calls'}}
 }}
