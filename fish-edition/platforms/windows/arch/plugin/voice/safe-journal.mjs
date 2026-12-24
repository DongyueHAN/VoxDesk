import {fitsVoiceText} from './text-budget.mjs';
import {boundedJournalWait,boundedLegacyRead,durableJournalLane,journalDomain,warmJournalQueue} from './journal-availability.mjs';
import {acceptsLegacyHistoryText,acceptsNewHistoryText} from './history-v1.mjs';
import {createHash,randomUUID} from 'node:crypto';
import {basename} from 'node:path';

const id=x=>typeof x==='string'&&/^[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,179}$/u.test(x);
const uuid=x=>typeof x==='string'&&/^[a-f0-9-]{36}$/u.test(x);
const hex=x=>typeof x==='string'&&/^[a-f0-9]{64}$/u.test(x);
const checksum=x=>createHash('sha256').update(JSON.stringify(x)).digest('hex');
const legacyScope=512*1024;
const exactCopy=(nativeId,throughSeq,rows)=>checksum({nativeId,throughSeq,rows});
const copyStorage={name:'purplevoicecopy',version:1,tables:{copies:{valueSchema:{parse(x){
  if(!id(x?.nativeId)||!Number.isSafeInteger(x.throughSeq)||x.throughSeq<0||!hex(x.digest)||
    !Array.isArray(x.rows)||x.rows.length>8000||Buffer.byteLength(JSON.stringify(x.rows))>legacyScope||
    !x.rows.every(r=>r&&typeof r.key==='string'&&Number.isSafeInteger(r.time)&&typeof r.user==='string'&&typeof r.assistant==='string'&&
      (r.source==='typed'||r.source==='voice'&&id(r.provider)&&id(r.model)))||
    exactCopy(x.nativeId,x.throughSeq,x.rows)!==x.digest)throw Error('purple-copy-invalid');
  return x;
}}}}};
const same=(a,b)=>a?.provider===b?.provider&&a?.model===b?.model;
const part=x=>fitsVoiceText(x)&&x.trim();
// Read old v1 rows and preserve any oversized rows already written by arch.1.
const readHistoryText=x=>acceptsLegacyHistoryText(x)||part(x);
const now=()=>Date.now();
const originTypes=new Set(['voice','typed']);
const pairStorage={name:'purplevoicehistory',version:1,tables:{
  pairs:{valueSchema:{parse(x){
    if(!x||!Number.isSafeInteger(x.time)||x.time<=0||!readHistoryText(x.user)||!readHistoryText(x.assistant)
      ||!id(x.provider)||!id(x.model)||!originTypes.has(x.source))throw Error('purple-history-shape');
    return {time:x.time,user:x.user,assistant:x.assistant,provider:x.provider,model:x.model,source:x.source};
  }}}
}};
function newHistoryPair(raw){
  const pair=pairStorage.tables.pairs.valueSchema.parse(raw);
  if(!acceptsNewHistoryText(pair.user)||!acceptsNewHistoryText(pair.assistant))throw Error('purple-history-v1-text');
  return pair;
}
const warmMaximum=12;
// This cache is derived; keep its old v1 shape readable on roll-back. Never
// infer a source for an untagged v1 pair (which mixed voice/typed).
const warmPair=({user,assistant,source})=>({user,assistant,...(originTypes.has(source)?{source}:{})});
const validWarmPairs=pairs=>Array.isArray(pairs)&&pairs.length<=3&&
  pairs.every(pair=>part(pair?.user)&&part(pair?.assistant));
const warmStorage={name:'purplevoicewarm',version:1,tables:{routes:{valueSchema:{parse(x){
  if(!Array.isArray(x)||x.length>warmMaximum)throw Error('purple-warm-shape');
  return x.map(route=>{
    if(!id(route?.provider)||!id(route?.model)||!validWarmPairs(route.pairs))throw Error('purple-warm-shape');
    // Keep the v1 pairs slot readable on rollback. Unknown/mismatched
    // provenance is never replayed; durable history stays readable.
    const voicePairs=validWarmPairs(route.voicePairs)
      ?route.voicePairs.filter(pair=>pair.source==='voice').map(warmPair):[];
    return {provider:route.provider,model:route.model,pairs:route.pairs.map(warmPair),voicePairs};
  });
}}}}};
const oldStorage={name:'purplevoice',version:1,tables:{links:{valueSchema:{parse(x){
  if(!id(x?.sessionId)||!uuid(x.tag))throw Error('purple-legacy-link');
  return {sessionId:x.sessionId,tag:x.tag};
}}}}};
const pluginPrefix='plugin:dsh-purple-companion-p1a/recovered-voice-';
const isVoiceUser=e=>e?.type==='user/message'||e?.type===pluginPrefix+'user';
const isVoiceReply=e=>e?.type==='assistant/message'||e?.type===pluginPrefix+'assistant';
const textOf=m=>Array.isArray(m?.content)?m.content.filter(x=>x.type==='text'&&typeof x.text==='string').map(x=>x.text).join('\n'):'';
const hasOneText=m=>m?.content?.length===1&&m.content[0].type==='text';
const order=(a,b)=>a.time-b.time||a.key.localeCompare(b.key);
const typedReceipt=(key,{time,user,assistant,source})=>({key,time,user,assistant,source});
const pageSize=96,limit=24;
const legacyMissing=()=>({entries:[],unavailable:true,id:null});
const identity=value=>value;

function voicePair(userRow,assistantRow,legacy){
  if(!isVoiceUser(userRow)||!isVoiceReply(assistantRow)||assistantRow.seq!==userRow.seq+1)return null;
  const u=userRow.data,a=assistantRow.data.message,p='purple:'+legacy.tag+':';
  if(!hasOneText(u)||!hasOneText(a)||u.role!=='user'||u.source?.kind!=='user'||a.role!=='assistant'||a.source?.kind!=='model'||
    !u.id?.startsWith(p)||!a.id?.startsWith(p)||!a.id.endsWith(':a')||u.id!==a.id.slice(0,-1)+'u')return null;
  const user=textOf(u),assistant=textOf(a);
  if(!part(user)||!part(assistant)||assistant.length>240)return null;
  return {key:'old.'+assistantRow.seq,time:assistantRow.time,user,assistant,
    provider:a.source.provider,model:a.source.model,source:'voice'};
}

export function createSafeVoiceJournal(ctx,{clock=now,random=randomUUID,availability}={}){
  let closing,tail=Promise.resolve(),archiveTail=Promise.resolve();
  const domain=def=>journalDomain(()=>ctx.storageDomain.open(def),availability?.open);
  const data=domain(pairStorage),old=domain(oldStorage),archive=domain(copyStorage),warm=domain(warmStorage);
  const warmQueue=warmJournalQueue(availability?.warm);
  const stopping=new AbortController();
  const readLegacy=boundedLegacyRead(ctx.storageDomain,availability?.legacyRead);
  const pairWrites=durableJournalLane(ctx.storageDomain,'pairs',availability?.durable);
  const copyWrites=durableJournalLane(ctx.storageDomain,'copies',availability?.durable);
  const archived=id=>ctx.workspaceRegistry.archivedSessionIds.includes(id);
  function serial(fn){
    if(closing)return Promise.reject(Error('purple-history-closed'));
    const p=tail.then(()=>{if(closing)throw Error('purple-history-closed');return fn();});
    tail=p.catch(()=>{});
    return p;
  }
  function archiveSerial(fn){
    if(closing)return Promise.reject(Error('purple-history-closed'));
    const p=archiveTail.then(()=>{if(closing)throw Error('purple-history-closed');return fn();});
    archiveTail=p.catch(()=>{});return p;
  }
  const warmSerial=work=>warmQueue.run(work);
  const warmWithin=(task,other)=>task.catch(()=>other);
  async function updateWarm(value){
    // Courtesy cache only; a failure never changes a durable send receipt.
    try{
      await warmSerial(async()=>{
        const rows=await warmTable(), before=rows.get('recent')??[];
        const prior=before.find(r=>same(r,value));
        const {provider,model,source}=value,pair=warmPair(value);
        const voicePairs=(prior?.voicePairs??[]).filter(row=>row?.source==='voice');
        if(source==='voice')voicePairs.push(pair);
        // Existing mixed/untagged cache rows remain readable by the v1
        // schema. Only typed commits may append to this slot from now on.
        const pairs=prior?.pairs??[];
        const nextPairs=source==='typed'?[...pairs,pair].slice(-3):pairs;
        await rows.put('recent',[{provider,model,pairs:nextPairs,
          voicePairs:voicePairs.slice(-3)},...before.filter(r=>!same(r,value))].slice(0,warmMaximum));
      });
    }catch{}
  }
  const table=async()=>(await data.get()).table('pairs');
  async function warmTable(){
    const opened=await warm.get();
    if(!warmQueue.available)throw Error('purple-history-unavailable');
    return opened.table('routes');
  }
  const copyTable=async()=>(await archive.get()).table('copies');
  // DSH's open storage-domain table has synchronous get(). Never accept a
  // thenable or malformed scope as an authoritative absence.
  function linkedRecord(links){
    const saved=links.get('voice');
    if(saved==null)return null;
    if(!id(saved.sessionId)||!uuid(saved.tag))throw Error('purple-legacy-unavailable');
    return {sessionId:saved.sessionId,tag:saved.tag};
  }
  async function linkScope(){
    const links=(await old.get()).table('links');
    return {links,link:linkedRecord(links)};
  }
  function stillLinked(scope,wasArchived){
    if(stopping.signal.aborted||!scope)return false;
    try{
      const current=linkedRecord(scope.links),expected=scope.link;
      if(!expected)return !current;
      return current?.sessionId===expected.sessionId&&current?.tag===expected.tag&&
        (wasArchived===undefined||archived(expected.sessionId)===wasArchived);
    }catch{return false}
  }
  async function existingCopy(link){
    if(!link)return null;
    const row=(await copyTable()).get(link.sessionId);
    // Only the one currently linked original belongs to the plugin. Copies
    // never grant access to a different native Session.
    return row?.nativeId===link.sessionId?row:null;
  }
  async function legacy(scope){
    const {link}=scope;
    if(!link)return null;
    if(!stillLinked(scope,false))throw Error('purple-legacy-unavailable');
    const found=await readLegacy(link.sessionId+'\0'+link.tag,()=>{
      // Physical read starts in a microtask: check again without any await
      // between the current scope and dispatch.
      if(!stillLinked(scope,false))throw Error('purple-legacy-unavailable');
      return ctx.sessionQuery.readSession(link.sessionId);
    },stopping.signal);
    if(found.session?.id!==link.sessionId||typeof found.session.cwd!=='string'||
      basename(found.session.cwd)!=='purple-voice-workspace'||!Array.isArray(found.events)||
      !stillLinked(scope,false))throw Error('purple-legacy-unavailable');
    return {...link,events:found.events};
  }
  async function visibleLegacy(){
    let scope,copied,row;
    try{
      scope=await linkScope();
      if(!scope.link)return {entries:[],unavailable:false,id:null,scope};
      copied=await existingCopy(scope.link);
      row=await legacy(scope);
    }catch{
      // A verified fallback still belongs only to the current native link.
      // Carry this private proof to the final synchronous publication seam.
      if(copied&&stillLinked(scope)){
        const wasArchived=archived(copied.nativeId);
        return {entries:copied.rows,unavailable:false,id:copied.nativeId,scope,wasArchived,migration:{
          status:wasArchived?'archived':'snapshot-only',rows:copied.rows.length
        }};
      }
      return legacyMissing();
    }
    const entries=[];let previous,typedQuestion,assistantText=[],typedSeq,typedTime,notPlain=false;
    const flush=()=>{
      if(typedQuestion)
        entries.push({key:'typed-legacy.'+typedSeq,time:typedTime,user:typedQuestion,assistant:assistantText.join('\n'),source:'typed'});
      typedQuestion=null;assistantText=[];
    };
    for(let from=0,end=row.events.length;from<end;from+=pageSize){
      for(const e of row.events.slice(from,Math.min(end,from+pageSize))){
        const pair=voicePair(previous,e,row);if(pair)entries.push(pair);
        if(e.type==='turn/start'||e.type==='turn/end')flush();
        if(e.type.startsWith('tool/'))notPlain=true;
        if(e.type==='user/message'&&e.data.source?.kind==='user'&&e.data.role==='user'&&!e.data.id?.startsWith('purple:')){
          if(!Array.isArray(e.data.content)||e.data.content.some(x=>x.type!=='text'))notPlain=true;
          const value=textOf(e.data);if(!value)continue;
          typedQuestion=typedQuestion?typedQuestion+'\n'+value:value;
          typedSeq=e.seq;typedTime=e.time;
        }
        if(typedQuestion&&e.type==='assistant/message'&&e.data.message?.source?.kind==='model'&&
          e.data.message.role==='assistant'&&!e.data.message.id?.startsWith('purple:')){
          if(!Array.isArray(e.data.message.content)||e.data.message.content.some(x=>x.type!=='text'))notPlain=true;
          const value=textOf(e.data.message);if(value)assistantText.push(value);
        }
        previous=e;
      }
    }
    // An interrupted/unanswered visible handwritten prompt still belongs to
    // history; it is not a new transmission or a recalled model-context turn.
    flush();
    if(archived(row.sessionId))return legacyMissing();
    const origin={scope,wasArchived:false};
    if(notPlain)return {entries,unavailable:false,id:row.sessionId,...origin,migration:{status:'non-text',rows:entries.length}};
    const throughSeq=row.events.at(-1)?.seq??0;
    const digest=exactCopy(row.sessionId,throughSeq,entries);
    const status=copied?.digest===digest?'verified':copied?'changed':'available';
    return {entries,unavailable:false,id:row.sessionId,...origin,copy:{nativeId:row.sessionId,throughSeq,rows:entries,digest},
      migration:{status,rows:entries.length,digest}};

  }
  return {
    // Snapshot only, after traffic has been stopped. A bounded close/healthy
    // shape scan is not proof that the native store or its host has exited.
    rollbackReadiness:()=>serial(async()=>{
      let rows=0,nonportable=0;
      for(const [,row] of (await table()).entries()){
        rows++;
        if(!acceptsLegacyHistoryText(row.user)||!acceptsLegacyHistoryText(row.assistant))nonportable++;
      }
      const pendingWrites=Number(!!pairWrites.outstanding)+Number(!!copyWrites.outstanding);
      const unconfirmedWrites=pairWrites.unconfirmedCount+copyWrites.unconfirmedCount;
      return {ready:nonportable===0&&pendingWrites===0&&unconfirmedWrites===0,
        rows,nonportable,pendingWrites,unconfirmedWrites};
    }),
    find:(publish=identity)=>archiveSerial(async()=>{
      let scope,row;
      try{scope=await linkScope();row=await legacy(scope)}catch{}
      return publish(row&&stillLinked(scope,false)?row.sessionId:null);
    }),
    recent:(route,mode='typed')=>warmWithin(warmSerial(async()=>{
      const rows=await warmTable();
      const recent=(rows.get('recent')??[]).find(r=>same(r,route));
      if(mode==='voice')return (recent?.voicePairs??[]).filter(pair=>pair?.source==='voice').map(warmPair);
      if(mode==='typed')return (recent?.pairs??[]).filter(pair=>pair?.source==='typed').map(warmPair);
      return [];
    }),[]),
    save:(route,pair,source='voice')=>serial(async()=>{
      const value=newHistoryPair({...route,...pair,source,time:clock()});
      // Never mutate or enqueue a normal DSH Agent.
      const rows=await table(),key=String(value.time).padStart(15,'0')+'.'+random();
      await pairWrites.put(()=>rows.put(key,value),{signal:stopping.signal});
      void updateWarm(value);
    }),
    async typedStatus(requestId,route){
      if(closing)throw Error('purple-history-closed');
      if(!uuid(requestId))throw Error('typed-invalid');
      const key='typed.'+requestId,row=(await table()).get(key);
      if(!row||!same(row,route)||row.source!=='typed')return null;
      pairWrites.confirmedReceipt(key);
      return typedReceipt(key,row);
    },
    previousTyped:(requestId,route,user)=>serial(async()=>{
      if(!uuid(requestId))throw Error('typed-invalid');
      const key='typed.'+requestId,row=(await table()).get(key);
      if(row&&(!same(row,route)||row.source!=='typed'||row.user!==user))throw Error('typed-conflict');
      if(row){pairWrites.confirmedReceipt(key);return typedReceipt(key,row);}
      // A new model call must not start while its durable receipt cannot be
      // written, or while this exact request still has no confirmed result.
      pairWrites.ensureWritable(key);
      return null;
    }),
    saveTyped:(requestId,route,user,assistant,signal)=>serial(async()=>{
      if(!uuid(requestId))throw Error('typed-invalid');
      signal.throwIfAborted();
      const rows=await table(),key='typed.'+requestId,later=rows.get(key);
      if(later){
        if(!same(later,route)||later.source!=='typed'||later.user!==user)throw Error('typed-conflict');
        pairWrites.confirmedReceipt(key);
        return typedReceipt(key,later);
      }
      const value=newHistoryPair({...route,user,assistant,source:'typed',time:clock()});
      await pairWrites.put(()=>rows.put(key,value),{receiptKey:key,signal:AbortSignal.any([signal,stopping.signal])});
      void updateWarm(value);
      return typedReceipt(key,value);
    }),
    copyLegacy:(nativeId,digest,publish=identity)=>archiveSerial(async()=>{
      if(!id(nativeId)||!hex(digest))throw Error('copy-invalid');
      const latest=await visibleLegacy();
      const admit=()=>{
        if(!stillLinked(latest.scope,false))throw Error('copy-changed');
      };
      if(latest.id!==nativeId||latest.copy?.digest!==digest)throw Error('copy-changed');
      admit();
      if(!latest.copy.rows.length)throw Error('copy-empty');
      const copy=copyStorage.tables.copies.valueSchema.parse(latest.copy);
      const copies=await copyTable();
      if(copies.get(nativeId)?.digest!==copy.digest)
        await copyWrites.put(()=>copies.put(nativeId,copy),{signal:stopping.signal,admit});
      const saved=copies.get(nativeId);
      if(saved?.digest!==digest||exactCopy(nativeId,saved.throughSeq,saved.rows)!==digest)throw Error('copy-mismatch');
      const verified=await visibleLegacy();
      if(verified.id!==nativeId||verified.copy?.digest!==digest||
        verified.scope?.link?.tag!==latest.scope.link.tag||!stillLinked(verified.scope,false))
        throw Error('copy-changed');
      return publish({status:'verified',rows:saved.rows.length});
    }),
    timeline:(before,publish=identity)=>archiveSerial(async()=>{
      // A real current-store failure stays an error, not an empty/degraded
      // success. Observe current rows after the bounded old lookup.
      const current=await table();
      const candidate=await visibleLegacy();
      const latest=[...current.entries()].map(([key,v])=>({key,...v}));
      // This last read and HTTP publication are kept in one JS execution
      // sequence. A detached result must never be published after an await.
      const result=stillLinked(candidate.scope,candidate.wasArchived)?candidate:legacyMissing();
      const all=[...result.entries,...latest].sort(order);
      let end=all.length;
      if(before){
        const exact=all.findIndex(x=>x.key===before);
        if(exact<0)throw Error('purple-history-cursor');
        end=exact;
      }
      const first=Math.max(0,end-limit);
      const rows=all.slice(first,end).map(({key,time,user,assistant,source})=>({key,time,user,assistant,source}));
      return publish({rows,before:first>0?rows[0]?.key:null,legacyUnavailable:result.unavailable,nativeSessionId:result.id,migration:result.migration??null});
    }),
    close(){
      if(closing)return closing;
      stopping.abort();
      warmQueue.close();
      void warm.close().catch(()=>{});
      const until=performance.now()+(availability?.closeMs??600);
      const within=task=>boundedJournalWait(task,Math.max(0,until-performance.now())).catch(()=>{});
      // Don't close a handle under an uncertain write. Arrange cleanup if
      // the native operation settles later, without making shutdown wait.
      const closeAfter=(handle,lane)=>{
        const task=lane.outstanding,done=()=>handle.close();
        return task?task.then(done,done):done();
      };
      closing=(async()=>{
        await within(Promise.all([tail,archiveTail]));
        await within(Promise.allSettled([closeAfter(data,pairWrites),old.close(),closeAfter(archive,copyWrites)]));
      })();
      return closing;
    }
  };
}
