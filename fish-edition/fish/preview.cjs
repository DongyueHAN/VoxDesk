const fs=require('fs'),path=require('path');
const delay=t=>new Promise(resolve=>setTimeout(resolve,t));
module.exports=async(win,emit,root)=>{
  win.setZoomFactor?.(1);win.webContents.setZoomFactor(1);win.setBounds({width:308,height:354});
  const frames=[
    ['hello','见到你啦！',0],['listening','我在听，你说。',0],
    ['thinking','让我想一想…',0],['speaking','海边的风，吹起来有一点咸。',.82],
    ['paused','嗯，你先说。',0],['recovering','我们接着说。',.23],
    ['pat','嘿嘿，再摸一下？',0],['sleep','',0]
  ];
  emit({state:'idle'});await delay(620);
  for(const [state,caption,level] of frames){
    emit({state,caption,level,active:!['pat','sleep','hello'].includes(state)});
    if(state==='recovering'){
      await delay(45);emit({state:'speaking',caption,level,active:true});
      await delay(220);
    }else await delay(state==='listening'?1100:state==='pat'?1650:450);
    const img=await win.webContents.capturePage();
    fs.writeFileSync(path.join(root,state+'.png'),img.toPNG());
  }
  const png=await win.webContents.executeJavaScript("draw(0,0,0);document.querySelector('canvas').toDataURL()");
  fs.writeFileSync(path.join(root,'portrait.png'),Buffer.from(png.split(',')[1],'base64'));
};
