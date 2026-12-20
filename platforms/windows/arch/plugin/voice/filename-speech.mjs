// Bounded audible labels for explicitly requested, simple filename replies only.
// This is not a path parser or Windows filename validation; it never touches the filesystem.
const request = /^(?:请)?(?:(?:把)?(?:这个)?文件名(?:原样)?(?:念给我|念一下|念一遍|是什么|叫什么)|原样念(?:一下)?(?:这个)?文件名|念(?:一下|一遍)?(?:这个)?文件名)(?:[，,]不要计算)?[。？！!?]?$/u;
const label = /^((?:这个)?文件名(?:(?:是|叫)[：:]?|[：:])[\t ]*)(.*)$/u;
const leaf = /^([A-Za-z0-9]{1,7}(?:[+~_][A-Za-z0-9]{1,7}){1,2})\.(txt|md|csv|pdf|wav|json)$/iu;
const paired = new Map([['“','”'],['「','」'],['《','》'],['"','"']]);
const digits = '零一二三四五六七八九';
const symbol = new Map([['+','加号'],['~','波浪号'],['_','下划线']]);

export function filenameReplyIntent(text){
  return typeof text==='string' && text.length<=48 && !/[\r\n]/u.test(text) && request.test(text.trim());
}
export function filenameSpeechSpan(part,whole,done,eligible){
  if(done!==true||eligible!==true||part!==whole||typeof part!=='string'||part.length>50||/[\r\n]/u.test(part))return part;
  let text=part.trim(),suffix='';
  if(/[。！？!?]$/u.test(text)){suffix=text.at(-1);text=text.slice(0,-1)}
  const m=label.exec(text);
  const intro=m?'文件名是':'';
  text=m?m[2].trim():text;
  // A delimiter is accepted only in an explicit filename declaration, not raw Markdown/code.
  if(m&&paired.has(text[0])&&text.at(-1)===paired.get(text[0]))text=text.slice(1,-1);
  const match=leaf.exec(text);
  if(!match||match[1].length>16)return part;
  // Windows reserves these base device names, including when an extension is present.
  if(/^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/iu.test(match[1]))return part;
  const read=[...match[1]].map(c=>symbol.get(c)??(/[0-9]/u.test(c)?digits[Number(c)]:c.toLowerCase())).join(' ');
  return [intro,read,'点',[...match[2].toLowerCase()].join(' ')].filter(Boolean).join(' ')+suffix;
}
