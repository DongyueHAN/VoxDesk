const {app,BrowserWindow,screen,Menu,ipcMain,session}=require('electron');
const fs=require('fs'),path=require('path'),{spawn}=require('child_process');
const root=path.dirname(__dirname),test=process.argv.includes('--preview');
const dest=path.join(root,'prefs.json');
app.setPath('userData',path.join(root,test?'preview-data':'profile'));
app.disableHardwareAcceleration();
let win,drag,online=false,voice=false,ignored=false,showing=0,paint;
const painted=new Promise(resolve=>paint=resolve);
const prefs={scale:1,top:true,bubbles:true,motion:true};
try{Object.assign(prefs,JSON.parse(fs.readFileSync(dest,'utf8')))}catch{}
const save=()=>{if(!test)fs.writeFileSync(dest,JSON.stringify(prefs))};
const emit=data=>{if(win&&!win.isDestroyed())win.webContents.send('update',data)};
function layout(){
  const s=prefs.scale=Math.min(1.6,Math.max(.7,prefs.scale||1));
  const width=Math.round(308*s),height=Math.round(354*s);
  let d=screen.getPrimaryDisplay().workArea;
  if(Number.isFinite(prefs.x)&&Number.isFinite(prefs.y))d=screen.getDisplayNearestPoint({x:prefs.x,y:prefs.y}).workArea;
  const x=Math.round(Math.max(d.x,Math.min(d.x+d.width-width,(prefs.x??d.x+d.width-155)-width/2)));
  const y=Math.round(Math.max(d.y,Math.min(d.y+d.height-height,(prefs.y??d.y+d.height-12)-height)));
  win.setBounds({x,y,width,height});win.webContents.setZoomFactor(s);
  win.setAlwaysOnTop(prefs.top,'floating');emit({prefs});
}
function showDSH(){
  if(test||Date.now()-showing<1800)return;
  showing=Date.now();
  const p=spawn(path.join(process.env.LOCALAPPDATA,'Programs','DeepSeek Harness','DeepSeek Harness.exe'),[],{detached:true,stdio:'ignore'});
  p.on('error',()=>{});p.unref();
}
function command(k){
  if(test)return;
  if(['panel','chat','work'].includes(k))showDSH();
  if(online)process.stdout.write(k+'\n');
  else showDSH();
}
function menu(){
  const option=(label,k)=>({label,type:'checkbox',checked:prefs[k],click(){prefs[k]=!prefs[k];layout();save()}});
  Menu.buildFromTemplate([
    {label:voice?'结束语音':'开启语音',click:()=>command('toggle')},
    {label:'语音、唤醒与模型设置',click:()=>command('panel')},
    {label:'打开完整聊天',click:()=>command('chat')},
    {label:'打开大肥鱼工作台',click:()=>command('work')},
    {type:'separator'},option('始终置顶','top'),option('显示字幕气泡','bubbles'),option('漂浮与动作','motion'),
    {label:'大小',submenu:[.75,1,1.25,1.5].map(s=>({label:Math.round(s*100)+'%',type:'radio',checked:Math.abs(s-prefs.scale)<.01,click(){prefs.scale=s;layout();save()}}))},
    {label:'回到右下角',click(){delete prefs.x;delete prefs.y;layout();save()}},
    {type:'separator'},{label:'收起桌宠并结束语音',click(){command('stop');app.quit()}}
  ]).popup({window:win});
}
function hit(on){
  if(ignored===!on)return;
  ignored=!on;win.setIgnoreMouseEvents(ignored,{forward:true});
}
ipcMain.on('pet',(e,k,v)=>{
  if(e.sender!==win.webContents)return;
  if(k==='painted')paint();
  if(k==='hit'&&!drag)hit(!!v);
  if(k==='down'){drag={start:screen.getCursorScreenPoint(),bounds:win.getBounds()};hit(true)}
  if(k==='move'&&drag){
    const p=screen.getCursorScreenPoint(),b=drag.bounds;
    win.setPosition(b.x+p.x-drag.start.x,b.y+p.y-drag.start.y);
  }
  if(k==='up'&&drag){
    drag=null;const b=win.getBounds();prefs.x=Math.round(b.x+b.width/2);prefs.y=b.y+b.height;layout();save();
  }
  if(k==='scale'){prefs.scale+=v>0?.05:-.05;layout();save()}
  if(k==='toggle'||k==='panel')command(k);
  if(k==='menu')menu();
});
app.whenReady().then(async()=>{
  session.defaultSession.setPermissionRequestHandler((_,__,cb)=>cb(false));
  win=new BrowserWindow({width:308,height:354,show:false,transparent:true,frame:false,hasShadow:false,
    resizable:false,skipTaskbar:true,focusable:false,backgroundColor:'#00000000',webPreferences:{
      preload:path.join(__dirname,'preload.cjs'),sandbox:true,contextIsolation:true,nodeIntegration:false,backgroundThrottling:false}});
  win.webContents.setWindowOpenHandler(()=>({action:'deny'}));
  win.webContents.on('will-navigate',e=>e.preventDefault());
  win.webContents.on('render-process-gone',()=>app.exit(2));
  win.webContents.on('unresponsive',()=>app.exit(2));
  await win.loadFile(path.join(__dirname,'index.html'));
  layout();win.showInactive();await painted;
  screen.on('display-metrics-changed',layout);screen.on('display-removed',layout);
  if(test){await require('./preview.cjs')(win,emit,root);app.quit();return}
  const name='fish-'+require('crypto').randomBytes(24).toString('hex');
  const timeout=setTimeout(()=>app.exit(2),8000);
  const input=await new Promise((resolve,reject)=>{
    const server=require('net').createServer(socket=>{
      server.close();clearTimeout(timeout);socket.on('error',()=>app.exit(2));resolve(socket);
    });
    server.once('error',reject);
    server.listen('\\\\.\\pipe\\'+name,()=>process.stdout.write(name+'\n'));
  });
  const lines=require('readline').createInterface({input});
  lines.on('close',()=>app.quit());
  lines.on('line',line=>{
    try{
      const msg=JSON.parse(line);online=msg.state!=='offline';voice=!!msg.active;
      if(msg.show)showDSH();emit(msg);
    }catch{}
  });
}).catch(()=>app.exit(2));
app.on('window-all-closed',()=>app.quit());
