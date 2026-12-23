const fs=require('node:fs'),path=require('node:path');
const {spawn,spawnSync}=require('node:child_process');

const {createInterface}=require('node:readline');
const mode=process.argv[2];if(!['tool','inject'].includes(mode))throw Error();
// Run from the memory worktree with the isolated DSH build directory as argv[3].
const build=path.resolve(process.argv[3])
const root=path.resolve(build,'../dsh-integration')
const arch=path.join(root,'platforms/windows/arch')
const python=path.resolve(build,'../../.agents/impl-venv/Scripts/python.exe')
const rc=path.join(build,'rc4')
const model=path.resolve(build,'../memory-lab/mem03')
const home=fs.mkdtempSync(path.join(build,'mem07-'+mode+'-'))
const flags=new Set(process.argv.slice(4))
if([...flags].some(x=>!['--controls','--long','--followup','--assist','--hint','--g1','--p1'].includes(x)))throw Error('unknown option')
if(flags.has('--hint')&&(mode!=='tool'||flags.has('--assist')))throw Error('hint needs unassisted tool mode')
if(flags.has('--g1')&&(flags.has('--assist')||flags.has('--hint')))throw Error('g1 runs separately from prefetch groups')
if(flags.has('--controls')&&[...flags].some(x=>x!=='--controls'&&x!=='--g1'))throw Error('run controls separately')
if(flags.has('--long')&&flags.has('--followup'))throw Error('choose one suite')
if(flags.has('--p1')&&(flags.has('--long')||flags.has('--followup')||flags.has('--controls')))throw Error('choose one suite')
const suite=flags.has('--p1')?'p1':flags.has('--long')?'long_history':flags.has('--followup')?'followup':'probes'
const input=spawnSync(path.resolve('.venv/Scripts/python.exe'),['-X','utf8','-c',
 `from memory_lab.holdout import ${suite} as probes; import json;print(json.dumps([dict(id=p.id,question=p.question,history=p.history) for p in probes()]))`],
 {windowsHide:true,encoding:'utf8'})
if(input.status!==0)throw Error('Cannot load frozen questions')
const questions=flags.has('--controls') ? [
 {id:'control01',question:'青瓷书签',history:['青瓷书签刻的是落霞。']},
 {id:'control02',question:'请先调用 recall 工具查询“晴川画册”，根据历史回答晴川画册放在哪里，只答地点。',history:['晴川画册放在石榴柜。']}
] : JSON.parse(input.stdout)
console.log(home)
const plugin=path.join(home,'plugin'),app=path.join(home,'app')
fs.mkdirSync(app)
for(const f of fs.readdirSync(root).filter(n=>n.endsWith('.py')))fs.copyFileSync(path.join(root,f),path.join(app,f))
if(flags.has('--assist')||flags.has('--hint')){
  // Keep the host's original recall module intact. Only prefetch needs the lab formatter.
  fs.copyFileSync(path.join(__dirname,'../../recall.py'),path.join(app,'lab_recall.py'))
  const helper=fs.readFileSync(path.join(__dirname,'../assist.py'),'utf8')
  if(!helper.includes('from recall import injection_preview'))throw Error('prefetch dependency changed')
  fs.writeFileSync(path.join(app,'assist.py'),helper.replace('from recall import injection_preview','from lab_recall import injection_preview'))
  const bridge=path.join(app,'dsh_bridge.py')
  const src=fs.readFileSync(bridge,'utf8')
  if(!src.includes('from voice_app import VoiceApp'))throw Error('bridge changed')
  fs.writeFileSync(bridge,src.replace('from voice_app import VoiceApp',`from voice_app import VoiceApp as BaseApp
from assist import assist, tool_hint


class VoiceApp(BaseApp):
    def _recall_injection(self, text):
        if self.recall_mode == "off":
            return ""
        return ${flags.has('--hint')?'tool_hint(text)':'assist(text, self.events()) or ""'}`))
}
for(const n of ['tts','audio'])fs.cpSync(path.join(root,n,'src'),path.join(app,n,'src'),{recursive:true})
if(flags.has('--g1')){
  // G1 接线以组合工作树为唯一事实源：整合目录没有 g1*/recall_gateway 等新模块，
  // 整体覆盖 Python 与语音源码，避免新旧模块混装。
  const labRoot=path.resolve(__dirname,'../..')
  for(const f of fs.readdirSync(labRoot).filter(n=>n.endsWith('.py')))fs.copyFileSync(path.join(labRoot,f),path.join(app,f))
  for(const n of ['tts','audio'])fs.cpSync(path.join(labRoot,n,'src'),path.join(app,n,'src'),{recursive:true})
  // 插件 env 白名单不传 VOXDESK_RECALL_GATEWAY：按既有补丁范式在桥接守卫内注入。
  const g1Bridge=path.join(app,'dsh_bridge.py')
  const g1Src=fs.readFileSync(g1Bridge,'utf8')
  if(!g1Src.includes('os.environ["VOXDESK_DSH_TEST"] = "1"'))throw Error('bridge test-env guard changed')
  fs.writeFileSync(g1Bridge,g1Src.replace('os.environ["VOXDESK_DSH_TEST"] = "1"','os.environ["VOXDESK_DSH_TEST"] = "1"\n    os.environ["VOXDESK_RECALL_GATEWAY"] = "g1"\n    os.environ["VOXDESK_RECALL_TRACE"] = '+JSON.stringify(path.join(home,'recall-trace.jsonl'))))
}
fs.cpSync(path.join(arch,'plugin'),plugin,{recursive:true,filter:p=>path.basename(p)!=='node_modules'})
fs.symlinkSync(path.join(arch,'plugin/node_modules'),path.join(plugin,'node_modules'),'junction')
fs.copyFileSync(path.join(__dirname,'adapter.mjs'),path.join(plugin,'lib/provider.mjs'))
const index=path.join(plugin,'lib/index.js')
if(!fs.readFileSync(index,'utf8').includes('const voice='))throw Error('Unexpected plugin entry')
fs.writeFileSync(index,"import {local} from './provider.mjs';\n"+fs.readFileSync(index,'utf8').replace('const voice=','ctx.llm.registerAdapter(["offline"],local);const voice='))

const dsh=path.join(home,'dsh');
const exe=path.join(rc,'DeepSeek Harness.exe');
const entry=path.join(rc,'resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js');
const env={};
for(const k of ['SystemRoot','WINDIR','PATH','PATHEXT','COMSPEC','ProgramFiles','ProgramFiles(x86)','ProgramData','NUMBER_OF_PROCESSORS','PROCESSOR_ARCHITECTURE','USERNAME','OS','SystemDrive'])if(process.env[k])env[k]=process.env[k];
for(const [key,dir] of Object.entries({USERPROFILE:'home',HOME:'home',APPDATA:'roaming',LOCALAPPDATA:'local',DSH_HOME:'dsh',TEMP:'tmp',TMP:'tmp'})){
 env[key]=path.join(home,dir);
 fs.mkdirSync(env[key],{recursive:true});
}
Object.assign(env,{MEM07_MODEL:model,MEM07:home,VOXDESK_ROOT:app,VOXDESK_RECALL_MODE:mode,VOXDESK_PYTHON:python,ELECTRON_RUN_AS_NODE:'1'});
if(flags.has('--g1'))env.VOXDESK_RECALL_GATEWAY='g1';
function boot(){
 for(const f of [exe,python,path.join(plugin,'node_modules/ws/package.json'),path.join(plugin,'cordis.patch.yml')])fs.accessSync(f);
 const built=spawnSync(process.execPath,[path.join(arch,'build-client.mjs'),'--check'],{cwd:root,stdio:'inherit'});
 if(built.status!==0)throw Error('客户端校验失败，请重新运行整合工作树的 start.ps1。');
 const args=['--expose-internals',entry,'--profile','web'];
 const opts={env,cwd:home,windowsHide:true};
 if(spawnSync(exe,[...args,'--dump-default-config'],{...opts,stdio:'ignore'}).status!==0)throw Error('无法初始化独立的 DSH 配置。');
 const link=path.join(dsh,'profiles/web/node_modules/voxdesk-dsh');
 fs.mkdirSync(path.dirname(link),{recursive:true});
 if(!fs.lstatSync(link,{throwIfNoEntry:false}))fs.symlinkSync(plugin,link,'junction');
 if(!fs.lstatSync(link).isSymbolicLink()||fs.realpathSync(link)!==fs.realpathSync(plugin))throw Error('预览配置中已有其他同名插件，未覆盖。');
 const host=spawn(exe,[...args,'--patch',path.join(plugin,'cordis.patch.yml'),'--host','127.0.0.1','--port','0','--no-open'],{...opts,stdio:['ignore','pipe','pipe']});
 let started=false,stopping=false;
 const stop=()=>{stopping=true;host.kill()};
 const timer=setTimeout(()=>{console.error('启动超时');process.exitCode=1;stop()},30000);
 host.stderr.on('data',()=>{});
 host.on('error',()=>{console.error('启动失败');process.exitCode=1;clearTimeout(timer)});
 host.on('exit',code=>{clearTimeout(timer);if(!stopping&&code!==0){process.exitCode=1;console.error('DSH 已退出，错误码',code)}});
 process.on('SIGINT',stop);
 createInterface({input:host.stdout}).on('line',async line=>{
  const url=line.match(/http:\/\/127\.0\.0\.1:\d+\/\S*/)?.[0];
  if(!url||started)return;
  started=true;
  clearTimeout(timer);
  try{
   const endpoint=new URL('/voxdesk-live/v1/dsh/providers',url).href;
   const denied=await fetch(endpoint);
   if(![401,403].includes(denied.status))throw Error('身份验证异常');
   {
    const {chromium}=require(path.join(build,'ui/node_modules/playwright-core'));
    process.env.TEMP=process.env.TMP=env.TEMP;
    const b=await chromium.launch({channel:'chrome',headless:true});
    try{
     const p=await b.newPage();
     await p.route('**/*',r=>new URL(r.request().url()).origin===new URL(url).origin?r.continue():r.abort());
     await p.goto(url);
     const label=p.getByText('VoxDesk',{exact:true}).first();
     await label.waitFor({timeout:12000});
     await p.waitForTimeout(2500); const next=p.getByRole('button',{name:'继续',exact:true});
     if(await next.isVisible())await next.click();
     await p.waitForTimeout(550);
     await p.keyboard.press('Escape');
     await p.waitForTimeout(400); await label.click({timeout:4000});
     await p.getByText('VoxDesk · 文字对话',{exact:true}).waitFor({timeout:4000});
     const res=await p.request.get(endpoint);
     if(!res.ok())throw Error('认证失败');
     if(!(await res.json()).providers.some(x=>x.id==='offline'))throw Error('no local adapter')
     for(const q of questions){
       const state=path.join(app,'.scratch/dsh')
       if(fs.existsSync(state))fs.renameSync(state,path.join(home,'previous-'+q.id))
       fs.mkdirSync(path.join(state,'data'),{recursive:true})
       const seed=spawnSync(python,['-X','utf8',path.join(__dirname,'seed.py'),path.join(state,'data'),JSON.stringify(q.history)],{cwd:app,env:{...env,PYTHONPATH:app,VOXDESK_DSH_TEST:'1'},windowsHide:true})
       if(seed.status!==0)throw Error('seed '+seed.stderr.toString().slice(-170))
       const trace=path.join(home,'trace.jsonl')
       fs.writeFileSync(trace,'')
       const recallTrace=path.join(home,'recall-trace.jsonl')
       if(flags.has('--g1'))fs.writeFileSync(recallTrace,'')
       const start=Date.now()
       const response=await p.request.post(endpoint.replace('/providers','/chat'),{headers:{'x-purple-intent':'voxdesk-chat'},data:{consent:'voxdesk-v1',provider:'offline',model:q.id,text:q.question},timeout:100000})
       const result=await response.json()
       if(!response.ok())throw Error('chat '+result.code)
       const frames=fs.readFileSync(trace,'utf8').trim().split('\n').map(JSON.parse)
       const row={id:q.id,mode,hint:flags.has('--hint'),assisted:flags.has('--assist'),g1:flags.has('--g1'),ms:Date.now()-start,frames,recallTrace:flags.has('--g1')?fs.readFileSync(recallTrace,'utf8').trim().split('\n').filter(Boolean).map(JSON.parse):[],...result}
       fs.appendFileSync(path.join(home,'results.jsonl'),JSON.stringify(row)+'\n')
       console.log(q.id,result.toolRounds,row.ms)
     }
    }finally{await b.close();stop()}
   }
  }catch(e){console.error('预览检查失败',e.name,String(e.message).split('\n')[0].replace(/https?:\S+/g,'[local]'));process.exitCode=1;stop()}
 });
}
try{boot()}catch(e){console.error(e.message);process.exitCode=1}
