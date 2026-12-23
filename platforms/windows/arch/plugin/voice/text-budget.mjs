// Match Rust char::count with Unicode scalars; never truncate an utterance.
export function fitsVoiceText(value, max=2000){
  if(typeof value!=='string')return false;
  let count=0;
  for(const cp of value){
    const x=cp.codePointAt(0);
    if(++count>max||x>=0xD800&&x<=0xDFFF)return false;
  }
  return true;
}
