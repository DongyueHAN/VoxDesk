// Conservative spelling fixes for two demonstrated problems. Input is in memory only.
export function englishReadIntent(text) {
  if(typeof text!=='string'||text.length>48||/[\r\n]/u.test(text))return false;
  const q=text.trim();
  if(/^(?:请)?(?:告诉我|说说)(?:怎么|如何)(?:联网|连网|连接无线网|打开无线网)[。？！.!?]?$/u.test(q))return 'network';
  const a=/^(?:请)?(?:说说|告诉我)(美国和信息技术|信息技术和美国|美国|信息技术)的(?:英文)?缩写(?:怎么读|是什么)?[。？！.!?]?$/u.exec(q);
  if(a)return a[1]==='美国'?'initial-us':a[1]==='信息技术'?'initial-it':'initial-both';
  return false;
}
const networkReply = /^((?:(?:请|先|记得|现在)\s*)?(?:开|打开|开启|连|连上|连接|重新连接|检查|关掉|关闭)\s*)Wi–Fi((?:\s*(?:[，,]\s*)?再\s*(?:试试|重试|开\s*Bluetooth|打开\s*Bluetooth|连接\s*Bluetooth))?\s*[。？！.!?]?)$/u;
const initialsBoth = /^(?:US\s*(?:和|与|、)\s*IT|IT\s*(?:和|与|、)\s*US)\s*是(?:两个(?:不同的)?)?(?:英文)?缩写\s*[。！？.!?]?$/u;
const initialsUS = /^美国的(?:英文)?缩写(?:是|为|[：:])?\s*US\s*[。！？.!?]?$/u;
const initialsIT = /^信息技术的(?:英文)?缩写(?:是|为|[：:])?\s*IT\s*[。！？.!?]?$/u;
export function englishContextSpeechSpan(part,whole,done,mode){
 if(done!==true||part!==whole||typeof part!=='string'||part.length>64||/[\r\n]/u.test(part))return part;
 const text=part.trim();
 if(mode==='network'){
  const m=networkReply.exec(text);if(m)return m[1]+'Wi-Fi'+m[2];
 }
 if((mode==='initial-both'&&initialsBoth.test(text))||(mode==='initial-us'&&initialsUS.test(text))||(mode==='initial-it'&&initialsIT.test(text))){
  return text.replace(/\b(?:US|IT)\b/g,t=>[...t].join(' '));
 }
 return part;
}
