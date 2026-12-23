const graphemes=new Intl.Segmenter('zh',{granularity:'grapheme'});
const wordsZh=new Intl.Segmenter('zh',{granularity:'word'});
const clauseBreak=/[，：,:]/u;
const avoidEnd=/[的得地把被给从在向和或与及但而就也才还要很不没将对让为]$/u;
const strong=/[。！？!?；;\n]/u, soft=/[，、：,:\s]/u;
// ASCII tokens may include decimal points, versions, underscores and URLs.
// A shortened trailer at the end of a streaming delta is never split inside.
const tokens=/https?:\/\/[^\s。！？；、，]+|[A-Za-z0-9][A-Za-z0-9_.:+\-/%@]*/giu;
export function sentenceParts(buffer, end=false, limit=Infinity){
  const parts=[];
  while(buffer&&parts.length<limit){
    if(buffer.length>4096)throw Error('tts-text-budget');
    const pieces=[...graphemes.segment(buffer)];
    const spans=[...buffer.matchAll(tokens)].map(m=>[m.index,m.index+m[0].length]);
    const safe=i=>!spans.some(([lo,hi])=>lo<i&&(i<hi||i===hi&&hi===buffer.length&&!end));
    let cut=0, natural=0, fallback=0, clause=0, word=0, shortEnd=0;
    const long=pieces.length>=92;
    const boundaries=long?new Set([...wordsZh.segment(buffer)].map(x=>x.index)):null;
    const usable=end?pieces.length:Math.max(0,pieces.length-1);
    for(let j=0;j<usable;j++){
      const {segment,index}=pieces[j], next=index+segment.length;
      if(!safe(next))continue;
      if(strong.test(segment)&&!spans.some(([lo,hi])=>lo<=index&&index<hi)){
        // Combine a brief opening with a following short sentence to avoid
        // starving playback between two separately synthesized fragments.
        if(!shortEnd&&j<14&&segment!=='\n'){shortEnd=next;continue}
        cut=next;break
      }
      if(shortEnd&&j>=35){cut=shortEnd;break}
      const inToken=spans.some(([lo,hi])=>lo<=index&&index<hi);
      if(j>=18&&!inToken&&clauseBreak.test(segment))clause=next;
      if(j>=29&&!inToken&&soft.test(segment))natural=next;
      if(long&&j>=54&&j<89&&boundaries.has(next)&&!avoidEnd.test(segment)
        &&!/^[，。！？；：、,.!?;:]/u.test(buffer.slice(next)))word=next;
      if(j<92)fallback=next;
      // Prefer a complete clause over whitespace or an arbitrary character count.
      if(j>=59&&clause){cut=clause;break}
      if(j>=91&&(natural||fallback)){cut=natural||word||fallback;break}
    }
    if(!cut&&end)cut=buffer.length;
    if(!cut)break;
    parts.push(buffer.slice(0,cut));buffer=buffer.slice(cut);
  }
  return {parts,buffer};
}
export function spoken(text){
  return text.replace(/https?:\/\/[^\s。！？；、，]+/gu,'').replace(/[#+*_~<>\x60]/gu,'')
    .replace(/[\p{Extended_Pictographic}\ufe0f\u200d]/gu,'').replace(/\s+/gu,' ').trim();
}
export function isWorkQuery(text){
  return /(?:待办|日报|哪些会话|哪个会话).{0,18}(?:等我|授权|待办|今天|进度|完成|日报)?/.test(text)
    && !/(?:模板|格式|怎么写|示例|范文)/.test(text);
}
// Apply only to the worker input. An unknown word would otherwise be dropped.
export function pronounceTerms(text,words){
  const latin=/[A-Za-z]+(?:['’‐‑-][A-Za-z]+)*/g;
  const expanded=text.replace(latin,token=>{
    if(/['’‐‑-]/.test(token)){
      const alias='xzcompound'+token.toLowerCase().replace(/[‐‑-]/g,'xzdxz').replace(/['’]/g,'xzaxz');
      if(words.has(alias))return ' '+alias+' ';
    }
    const pieces=token.replace(/['’‐‑-]/g,' ').replace(/([a-z])([A-Z])/g,'$1 $2')
      .replace(/([A-Z])([A-Z][a-z])/g,'$1 $2').split(' ');
    const reading=pieces.map(piece=>{
      const w=piece.toLowerCase();
      if(/^(ai|api|cpu|gpu|ui|usb|html|pdf|sql|url|gpt|llm|sdk|http|https)$/.test(w)||!words.has(w))
        return [...w].join(' ');
      return w;
    }).join(' ');
    return ' '+reading+' ';
  });
  return expanded.replace(/\s+/gu,' ').replace(/ +([，。！？、,.;:!?])/gu,'$1')
    // Give a repeated syllable after an English clause a full prosodic boundary.
    .replace(/([a-z])[,，] *(?=([\p{Script=Han}])\2)/gu,'$1。').trim();
}
