// The host's storage API cannot abort an open or prove whether a failed put committed.
// Retry only explicitly transient *opens*. Do not duplicate an outstanding open,
// retry journal writes, or invoke the model from these helpers.
const transientCodes=new Set([
  'EAGAIN','EBUSY','EINTR','ETIMEDOUT','SQLITE_BUSY','SQLITE_BUSY_RECOVERY',
  'SQLITE_BUSY_SNAPSHOT','SQLITE_BUSY_TIMEOUT','SQLITE_LOCKED','SQLITE_LOCKED_SHAREDCACHE',
]);
function transient(error){
  for(let depth=0;error&&depth<3;depth++,error=error.cause){
    if(transientCodes.has(error.code))return true;
  }
  return false;
}
const unavailable=()=>Error('purple-history-unavailable');
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
export function boundedJournalWait(task,ms,signal){
  let timer,onAbort;
  return Promise.race([task,new Promise((_,reject)=>{
    onAbort=()=>reject(unavailable());
    if(signal?.aborted){onAbort();return;}
    signal?.addEventListener('abort',onAbort,{once:true});
    timer=setTimeout(onAbort,ms);
  })]).finally(()=>{
    clearTimeout(timer);
    signal?.removeEventListener('abort',onAbort);
  });
}

export function journalDomain(open,{timeoutMs=800,retryMs=[30,90],cooldownMs=300}={}){
  let domain,active,opening,disposed=false,retryAt=0;
  const closeDomain=d=>Promise.resolve().then(()=>d?.close());
  function openOnce(){
    const p=Promise.resolve().then(()=>{
      if(disposed)throw unavailable();
      return open();
    }).then(d=>{
      if(!d||typeof d.table!=='function'||typeof d.close!=='function')throw unavailable();
      if(disposed){void closeDomain(d).catch(()=>{});throw unavailable();}
      domain=d;return d;
    });
    opening=p;
    const clear=()=>{if(opening===p)opening=undefined};
    void p.then(clear,clear);
    return p;
  }
  async function attempt(){
    const until=performance.now()+timeoutMs;
    for(let i=0;;i++){
      if(disposed)throw unavailable();
      if(domain)return domain;
      const remaining=until-performance.now();
      if(remaining<=0)throw unavailable();
      try{return await boundedJournalWait(opening??openOnce(),remaining)}
      catch(error){
        const delay=retryMs[i];
        if(disposed||!transient(error)||delay===undefined||performance.now()+delay>=until)throw error;
        await wait(delay);
      }
    }
  }
  return {
    get(){
      if(disposed)return Promise.reject(unavailable());
      if(domain)return Promise.resolve(domain);
      if(active)return active;
      if(performance.now()<retryAt)return Promise.reject(unavailable());
      const p=attempt();active=p;
      void p.then(()=>{if(active===p)active=undefined},()=>{
        if(active===p){active=undefined;retryAt=performance.now()+cooldownMs;}
      });
      return p;
    },
    async close(){
      if(disposed)return;
      disposed=true;const d=domain;domain=undefined;
      // Late-opening handles close themselves. In particular, don't wait for a
      // noncancellable host open that never resolves during shutdown.
      await closeDomain(d);
    },
  };
}

// The native reader may not support cancellation. A timed-out read keeps
// physical ownership until settlement and no caller extends its first budget.
const legacyReadsByHost=new WeakMap();
export function boundedLegacyRead(host,{timeoutMs=1200}={}){
  const budget=Number.isFinite(timeoutMs)&&timeoutMs>0?Math.min(timeoutMs,1200):1200;
  if(!legacyReadsByHost.has(host))legacyReadsByHost.set(host,{active:null});
  const lane=legacyReadsByHost.get(host),owner={};
  return async (key,work,signal)=>{
    if(signal?.aborted)throw unavailable();
    let active=lane.active;
    // A reloaded plugin may share the same native reader. Block parallel raw
    // work, but never hand its replacement the former owner's result.
    if(active&&(active.owner!==owner||active.key!==key))throw unavailable();
    if(!active){
      const until=performance.now()+budget;
      const task=Promise.resolve().then(()=>{if(signal?.aborted)throw unavailable();return work()});
      active={owner,key,until,task};lane.active=active;
      const clear=()=>{if(lane.active===active)lane.active=null};
      void task.then(clear,clear);
    }
    const remaining=active.until-performance.now();
    if(remaining<=0)throw unavailable();
    const value=await boundedJournalWait(active.task,remaining,signal);
    if(signal?.aborted||performance.now()>=active.until)throw unavailable();
    return value;
  };
}

// An unabortable storage mutation owns its lane even after the request which
// started it times out. Share this fence across journals using the same host
// storage service. Status reads are independent and neither write nor replay.
const lanesByHost=new WeakMap();
export function durableJournalLane(host,name,{timeoutMs=1500,unconfirmedLimit=64}={}){
  let lanes=lanesByHost.get(host);
  if(!lanes){lanes=new Map();lanesByHost.set(host,lanes)}
  if(!lanes.has(name))lanes.set(name,{outstanding:null,unconfirmed:new Set(),unconfirmedWithoutKey:0});
  const lane=lanes.get(name);
  const ensureWritable=key=>{
    if(lane.outstanding||lane.unconfirmed.size>=unconfirmedLimit||
      (key!==undefined&&lane.unconfirmed.has(key)))throw unavailable();
  };
  return {
    ensureWritable,
    confirmedReceipt:key=>lane.unconfirmed.delete(key),
    get outstanding(){return lane.outstanding},
    get unconfirmedCount(){return lane.unconfirmed.size+lane.unconfirmedWithoutKey},
    async put(work,{receiptKey,signal,admit}={}){
      ensureWritable(receiptKey);
      if(signal?.aborted)throw unavailable();
      let enteredStore=false;
      const task=Promise.resolve().then(()=>{
        if(signal?.aborted)throw unavailable();
        // Recheck copy scope within the same JS stack as the actual put.
        // If admission rejects, the store has not run and cannot be unknown.
        admit?.();
        // Do not evict uncertain IDs or retry a put, even after it rejects:
        // a failing host call might already have committed.
        if(receiptKey!==undefined)lane.unconfirmed.add(receiptKey);
        enteredStore=true;
        return work();
      });
      lane.outstanding=task;
      const clear=()=>{if(lane.outstanding===task)lane.outstanding=null};
      void task.then(clear,()=>{
        // Voice and archive copy have no typed receipt ID. An ambiguous host
        // failure remains a rollback blocker, but does not alter admission.
        if(enteredStore&&receiptKey===undefined)
          lane.unconfirmedWithoutKey++;
        clear();
      });
      const result=await boundedJournalWait(task,timeoutMs,signal);
      if(receiptKey!==undefined)lane.unconfirmed.delete(receiptKey);
      return result;
    },
  };
}

export function warmJournalQueue({limit=12,timeoutMs=300}={}){
  const waiting=[];
  let active,fused=false;
  function settle(entry,success,value){
    clearTimeout(entry.timer);
    if(success)entry.resolve(value);else entry.reject(value);
  }
  function fuse(){
    if(fused)return;
    fused=true;
    const error=unavailable();
    if(active){settle(active,false,error);active=undefined;}
    for(const entry of waiting.splice(0))settle(entry,false,error);
  }
  function drain(){
    if(fused||active||!waiting.length)return;
    const entry=active=waiting.shift();
    const complete=(success,value)=>{
      if(active!==entry)return;
      active=undefined;settle(entry,success,value);drain();
    };
    Promise.resolve().then(()=>{
      if(fused)throw unavailable();
      return entry.work();
    }).then(value=>complete(true,value),error=>complete(false,error));
  }
  return {
    get available(){return !fused},
    run(work){
      if(fused)return Promise.reject(unavailable());
      if(waiting.length+Number(!!active)>=limit){
        fuse();return Promise.reject(unavailable());
      }
      return new Promise((resolve,reject)=>{
        const entry={work,resolve,reject,timer:setTimeout(fuse,timeoutMs)};
        waiting.push(entry);drain();
      });
    },
    close:fuse,
  };
}
