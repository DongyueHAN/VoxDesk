// Standalone local animation sampler. No host, media devices or model calls.
const fs=require('fs'),path=require('path');
const app=__dirname,out=process.argv[2];
const read=file=>fs.readFileSync(path.join(app,file),'utf8');
const imgs={};
for(const name of fs.readdirSync(path.join(app,'whale')).filter(x=>/\.(png|webp)$/.test(x))){
  imgs[name]='data:image/'+name.split('.')[1]+';base64,'+fs.readFileSync(path.join(app,'whale',name)).toString('base64');
}
const options=[
 ['hello','挥手','见到你啦！'],['listening','倾听','我在听，你说。'],['thinking','思考','让我想一想…'],
 ['speaking','回答','海边的风，吹起来有一点咸。'],['paused','让出话轮','嗯，你先说。'],
 ['recovering','恢复','我们接着说。'],['pat','摸头','嘿嘿，再摸一下？'],['sleep','打盹','']
];
const html=`<!doctype html><html lang="zh"><meta charset="utf-8"><title>大肥鱼 · 动作手册</title>
<style>
*{box-sizing:border-box}body{margin:0;color:#193759;font:15px 'Microsoft YaHei UI',sans-serif;background:linear-gradient(120deg,#f8fbff,#e2effd 65%,#d1f1ee);min-height:100vh}
main{width:min(1120px,95%);margin:auto;padding:44px 0 24px}
header{display:flex;align-items:center;gap:18px;margin:0 4px 26px}
h1{font-size:30px;letter-spacing:1px;margin:0 0 7px}
p{margin:0;color:#557393;font-size:14px}
button{margin-left:auto;padding:10px 21px;border:0;border-radius:24px;background:#224b80;color:white;font:inherit;cursor:pointer}
section{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}
article{display:flex;flex-direction:column;align-items:center;background:#ffffff8c;border:1px solid white;border-radius:25px;cursor:pointer;transition:.25s;padding:16px 0 10px}
article:hover{background:white;transform:translateY(-3px)}
h2{display:flex;align-items:center;width:100%;padding:0 20px;font-size:16px;margin:0}
em{font:italic 16px Georgia;color:#7393be;margin-right:9px}
img{width:94%;margin-top:-14px}footer{font-size:12px;color:#54718f;text-align:center;margin-top:24px}
dialog{border:1px solid white;border-radius:28px;background:#e5f1ff;color:inherit;box-shadow:0 20px 60px #10264e35;text-align:center}
dialog::backdrop{background:#10264e65;backdrop-filter:blur(6px)}
#scene{width:308px;height:354px;position:relative;overflow:hidden}
nav{display:flex;justify-content:space-around;gap:10px}nav button{margin:0;font-size:13px}
@media(max-width:850px){section{grid-template-columns:repeat(2,1fr)}header{flex-wrap:wrap}}
</style>
<main><header><div><h1>大肥鱼的桌面时光</h1><p>点一张卡片看动作 · 本地状态演示，不使用麦克风</p></div><button onclick="play(0,true)">▷　连续演示</button></header><section>
${options.map(([id,title],i)=>'<article onclick="play('+i+',false)"><h2><em>0'+(i+1)+'</em>'+title+'</h2><img alt="'+title+'" src="data:image/png;base64,'+fs.readFileSync(path.join(out,id+'.png')).toString('base64')+'"></article>').join('')}
</section><footer>桌宠原画　YunYueSama　·　github.com/YunYueSama/codex-deepseek-pet　 /　 本地改编 · 动作及口型联动</footer></main>
<dialog><div id="scene"></div><nav><button onclick="step()">下一动作</button><button onclick="closeDemo()">关闭演示</button></nav></dialog>
<script>
const options=${JSON.stringify(options)},dialog=document.querySelector('dialog'),root=document.querySelector('#scene').attachShadow({mode:'open'});
root.innerHTML=${JSON.stringify('<style>'+read('fish.css').replaceAll('body',':host').replace('html,','')+'</style>'+read('index.html').split('</title>')[1].split('<script')[0])};
let index=0,timer,pulse,fn;
window.companion={on:f=>fn=f,send(){}};
const images=${JSON.stringify(imgs)};
(()=>{
const document={body:root.host,querySelector:x=>root.querySelector(x)};
${read('fish.js').replace("img.src='./whale/'+file","img.src=images[file]").replace('first=true','first=false').replace("if(data.active&&!awake)touch('hello',820);",'').replace("if(!data.active&&awake)touch('',1500,'麦克风已关闭');",'').split('function over(e)')[0]}
})();
function closeDemo(){clearInterval(timer);clearInterval(pulse);dialog.close()}
dialog.oncancel=closeDemo;
function step(){
 clearInterval(pulse);
 const [state,,caption]=options[index];index=(index+1)%options.length;
 const show=level=>fn({state,caption,active:!['hello','pat','sleep'].includes(state),level});
 show(0);if(['speaking','recovering'].includes(state))pulse=setInterval(()=>show(Math.max(0,.23+.32*Math.sin(performance.now()/78)+.16*Math.cos(performance.now()/42))),48);
}
function play(i,auto){closeDemo();dialog.showModal();index=i;step();if(auto)timer=setInterval(step,2600)}
</script></html>`;
const file=path.resolve(out,'动作演示.html');fs.writeFileSync(file,html);
(async()=>{
 const b=await require('playwright').chromium.launch({channel:'chrome'});
 try{
  const page=await b.newPage({viewport:{width:1200,height:890}});
  page.on('pageerror',err=>console.error(err.message));
  await page.goto(require('url').pathToFileURL(file).href);
  await page.screenshot({path:path.join(out,'gallery.png'),fullPage:true});
  await page.locator('article').nth(3).click();await page.waitForTimeout(680);
  console.log('demo',await page.locator('#label').textContent());
 }finally{await b.close()}
})();
