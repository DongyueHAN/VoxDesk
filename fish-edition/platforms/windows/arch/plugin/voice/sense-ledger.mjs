// Tracks input identities separately from service/PCM playback turns.
// Nothing in this module executes, journals, or transmits a draft.
export function senseLedger({now=()=>performance.now(),timeoutMs=12000,max=2}={}){
 const rows=new Map();
 const valid=id=>Number.isSafeInteger(id)&&id>0;
 let highest=0;
 function start(id){
  if(!valid(id)||id<=highest)return {status:'invalid'};
  highest=id;
  const overlap=rows.size>0;
  // Offer review only for one recent sealed input. A third input, an
  // open segment or a decoder timeout must never form a new pair.
  let previous;
  if(rows.size===1){
   const [[key,row]]=rows,at=now();
   if(!row.hold&&at<row.deadline&&at-row.sealedAt<=1500)previous=key;
  }
  if(overlap)for(const row of rows.values())row.hold=true;
  if(rows.size===max)return {status:'full',overlap};
  rows.set(id,{hold:overlap,deadline:0});
  return {status:'ok',overlap,...(previous?{previous}:{})};
 }
 function endpoint(id){
  const row=rows.get(id);
  if(!row||row.deadline)return false;
  row.sealedAt=now();
  row.deadline=row.sealedAt+timeoutMs;
  return true;
 }
 function finish(id){
  const row=rows.get(id);
  if(!row||!row.deadline)return 'ignore';
  rows.delete(id);
  return now()>=row.deadline?'expired':row.hold?'review':'deliver';
 }
 function expire(id){const r=rows.get(id);return !!r?.deadline&&rows.delete(id)}
 function has(id){return rows.has(id)}
 function clear(){rows.clear();highest=0}
 return {start,endpoint,finish,expire,has,clear,discard:id=>rows.delete(id)};
}
