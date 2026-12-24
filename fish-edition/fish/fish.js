'use strict';
const api=window.companion,$=s=>document.querySelector(s),canvas=$('canvas'),ctx=canvas.getContext('2d',{willReadFrequently:true});
const skin=['expressions.webp','dense-wave.webp','work-think.webp','work-feedback.webp','idle-front.png'].map(file=>{
  const img=new Image();img.src='./whale/'+file;return img;
});
const loaded=Promise.all(skin.map(x=>x.decode()));
let prefs={motion:true,bubbles:true},msg={state:'offline'},last=performance.now(),gesture='',until=0,
  level=0,frame='',down,hover=false,awake=false,first=true,rest=false,petAt=0,nodAt=-Infinity,flash='',expires=0;
const labels={idle:'大肥鱼',offline:'正在连接',listening:'在听',thinking:'想一想',speaking:'回答中',paused:'先听你说',sleep:'打个盹',pat:'大肥鱼',hello:'你好呀',starting:'准备语音',error:'语音已停',review:'待确认'};
const icons={pat:'♥',thinking:'···',sleep:'Z ᶻ',hello:'✦',paused:'?',review:'!',error:'!',standby:'◌'};
labels.standby='唤醒待命';labels.modelWait='听到啦';labels.modelReady='在听';
const poses={idle:[0,0],offline:[0,0],starting:[1,9],listening:[0,1],thinking:[2,3],speaking:[2,3],paused:[0,3],sleep:[4,1],error:[3,2],review:[0,3],pat:[3,10]};
function normalize(s){
  if(s==='rearming')return 'standby';
  if(['ducking','interrupted','paused'].includes(s))return 'paused';
  if(['recovering','speaking'].includes(s))return 'speaking';
  return labels[s]?s:'listening';
}
function touch(g,ms,text=''){
  last=performance.now();gesture=g;until=last+ms;flash=text;expires=until;
}
api.on(data=>{
  if(data.prefs){prefs=data.prefs;document.body.classList.toggle('still',!prefs.motion);return}
  if(data.state==='offline'){gesture='';first=true}
  else if(first){first=false;touch('hello',2350,'嗨，点我就能开始聊天。')}
  if(data.active&&!awake)touch('hello',820);
  if(data.show){touch('',6000,data.caption);data.caption=''}
  if(!data.active&&awake)touch('',1500,'麦克风已关闭');
  if(data.state!==msg.state||data.active)last=performance.now();
  if(['thinking','speaking','paused','error','review'].includes(data.state))until=expires=0;
  // The next audio level arrives as speaking. Keep one visual nod across those updates.
  if(data.state==='recovering'&&msg.state!=='recovering')nodAt=performance.now();
  if(normalize(data.state)!=='speaking')nodAt=-Infinity;
  awake=data.active;msg=data;
});
function draw(sheet,id,mouth){
  const key=[sheet,id,mouth].join('-');if(key===frame)return;
  const img=skin[sheet],cols=sheet===4?2:4,size=img.naturalWidth/cols;
  if(!size)return;
  ctx.clearRect(0,0,512,512);
  ctx.drawImage(img,id%cols*size,Math.floor(id/cols)*size,size,size,0,0,512,512);
  if(sheet===2&&(id===3||id===4)&&mouth){
    const m=mouth/10;
    ctx.save();
    if(id===3){ctx.translate(208,244);ctx.rotate(.19)}
    else ctx.translate(211,246);
    ctx.beginPath();ctx.ellipse(0,0,5.4+2*m,1.1+5.6*m,0,0,Math.PI*2);
    ctx.fillStyle='#b95a60';ctx.fill();ctx.clip();
    ctx.beginPath();ctx.ellipse(0,2+3*m,6,1+3*m,0,0,Math.PI*2);
    ctx.fillStyle='#ff9993';ctx.fill();
    ctx.restore();
  }
  frame=key;
}
let previous=0,tilt=0,y=0;
function animate(t){
  if(t-previous<31)return requestAnimationFrame(animate);
  previous=t;
  rest=!awake&&msg.state==='idle'&&t-last>90000;
  let state=rest?'sleep':t<until&&gesture?gesture:normalize(msg.state);
  const moving=prefs.motion;
  if(document.body.dataset.state!==state){
    document.body.dataset.state=state;$('#accent').textContent=icons[state]||'';
  }
  const text=rest?'':(t<expires&&flash)||msg.caption||'';
  $('#bubble').classList.toggle('off',!text||(!prefs.bubbles&&!['review','error'].includes(state)));
  if($('#line').textContent!==text)$('#line').textContent=text;
  const label=labels[state]+(awake?' · 关麦':'');
  if($('#label').textContent!==label)$('#label').textContent=label;
  level=state==='speaking'?level*.54+(Number(msg.level)||0)*.46:0;
  let [sheet,id]=state==='hello'?[1,moving?Math.floor(Math.max(0,t-last)/65)%20:9]:
    state==='modelWait'?[1,9]:state==='modelReady'?poses.listening:poses[state]||poses.idle;
  if(!moving&&state==='idle'){sheet=4;id=0}
  const wave=t*.0016;
  const progress=(t-nodAt)/530;
  const nod=moving&&progress>0&&progress<1?Math.sin(Math.PI*progress):0;
  if(nod>.55)id=4;
  const target=state==='listening'?-3:state==='paused'?3:down?.moving?5:state==='pat'?-5:0;
  tilt+=(target-tilt)*.17;y+=((state==='pat'?-8:state==='sleep'?4:0)-y)*.19;
  const rise=moving?Math.sin(wave)*(rest?1.2:3.8)+.65*Math.sin(wave*2.7)-level*3:0;
  if(moving)canvas.style.transform='translate('+Math.sin(wave*.67)*2.5+'px,'+(y+rise+4*nod)+'px) rotate('+(tilt+.95*Math.sin(wave*.88)+1.25*nod)+'deg) scaleY('+(1+.012*Math.sin(wave*1.37))+')';
  else canvas.style.transform='none';
  $('#shadow').style.opacity=String(.62+rise*.055);
  draw(sheet,Math.max(0,id),Math.min(10,Math.round(level*17)));
  requestAnimationFrame(animate);
}
loaded.then(()=>{requestAnimationFrame(animate);api.send('painted')});
function over(e){
  if($('#pill').contains(e.target))return true;
  const b=canvas.getBoundingClientRect(),x=Math.floor((e.clientX-b.left)*512/b.width),y=Math.floor((e.clientY-b.top)*512/b.height);
  return x>=0&&y>=0&&x<512&&y<512&&ctx.getImageData(x,y,1,1).data[3]>22;
}
addEventListener('mousemove',e=>{
  if(down){
    if(Math.hypot(e.screenX-down.x,e.screenY-down.y)>5)down.moving=true;
    if(down.moving)api.send('move');return;
  }
  const h=over(e);if(h!==hover){hover=h;api.send('hit',h)}
  if(h&&e.clientY<193&&Math.abs(e.movementX)>3&&!awake&&performance.now()-petAt>3300){
    petAt=performance.now();touch('pat',1150,'嘿嘿，再摸一下？');
  }
});
addEventListener('pointerdown',e=>{
  if(!e.isTrusted||e.button!==0||!over(e))return;
  down={x:e.screenX,y:e.screenY,t:performance.now(),moving:false};e.target.setPointerCapture(e.pointerId);
  api.send('down');
});
function release(e){
  if(!down)return;
  const old=down;down=null;api.send('up');
  if(e.type==='pointercancel'||old.moving)return;
  if(performance.now()-old.t>420&&!awake)touch('pat',1700,'今天也辛苦啦。');
  else {touch('',0);api.send('toggle')}
}
addEventListener('pointerup',release);addEventListener('pointercancel',release);
addEventListener('contextmenu',e=>{e.preventDefault();if(over(e))api.send('menu')});
addEventListener('wheel',e=>{if(over(e))api.send('scale',-e.deltaY)});
api.send('hit',false);
