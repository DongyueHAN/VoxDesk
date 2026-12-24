import {randomUUID} from 'node:crypto';

import {parsePurpleSpokenAction} from './pending-intent.mjs';
import {wire,writePcmHeader} from './wire-contract.mjs';
import {fitsVoiceText} from './text-budget.mjs';
import {acceptsNewHistoryText} from './history-v1.mjs';
import {senseLedger} from './sense-ledger.mjs';
import {restricted} from './duplex/continuation.mjs';
import {turnController} from './duplex/controller.mjs';
import {parsePurpleWorkCommand} from './work-intent.mjs';
import {readFileSync} from 'node:fs';
import {WebSocketServer,WebSocket} from '../vendor/ws/wrapper.mjs';
import {settings,LIVE} from './settings.mjs';
import {pipeWorker} from './process.mjs';
import {duplexWorker,options} from './duplex/worker.mjs';
import {interruptionController,stopCommand,classifyOverlap} from './duplex/interruption.mjs';
import {englishReadIntent,englishContextSpeechSpan} from './english-context.mjs';
import {filenameSpeechSpan,filenameReplyIntent} from './filename-speech.mjs';
import {numericSpeechSpan,numericReplyIntent,naturalNumericReplyKind} from './numeric-speech.mjs';
import {isWorkQuery,sentenceParts,spoken,streamReply,pronounceTerms} from './model.mjs';
import {textHistory} from './history.mjs';

const englishWordsPath=new URL('./studio/zipvoice/english-words.txt',import.meta.url);
function loadEnglishWords(){
  const lines=readFileSync(englishWordsPath,'utf8').trimEnd().split(/\r?\n/);
  if(!lines.every(word=>/^[a-z]+$/.test(word)))throw Error('tts-dictionary');
  const words=new Set(lines);
  // Match build-english.mjs: the generated table includes the 26 letters
  // (used for unknown terms) plus at least 100,000 distinct entries.
  if(words.size<100000||[...'abcdefghijklmnopqrstuvwxyz'].some(letter=>!words.has(letter)))throw Error('tts-dictionary');
  return words;
}
const LOOPBACK=new Set(['127.0.0.1','::1','::ffff:127.0.0.1']);
const LOOP_HOST=/^(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?$/;
export const localOwner=(req,peer)=>peer?.principal?.kind==='owner'&&
  LOOPBACK.has(req.socket?.remoteAddress)&&LOOP_HOST.test(req.headers.host||'');
export function localOrigin(req){
  const host=req.headers.host;
  return req.headers.origin===(req.socket.encrypted?'https://':'http://')+host
    && req.headers['sec-fetch-site']!=='cross-site';
}
// 24 kHz mono s16: transport budget limits queued PCM to about two seconds.
const PCM_TRANSPORT_LIMIT=96000;
const WS_BUFFER_LIMIT=393216;
const PLAYBACK_RECEIPT_GRACE_MS=3000;
const TTS_CANCEL_TIMEOUT_MS=6000;
function playbackReceiptMs(protocol){
  const lead=protocol?wire.playbackLeadMs:wire.legacyPlaybackLeadMs;
  const bytes=protocol?PCM_TRANSPORT_LIMIT:WS_BUFFER_LIMIT;
  return lead+Math.ceil(bytes*1000/(wire.rateHz*wire.channels*wire.bytesPerSample))+PLAYBACK_RECEIPT_GRACE_MS;
}
// SenseVoice's native cap is 3,750 active 32 ms frames (120 s). Bound the
// frontend's wait even if the worker stops progressing without an endpoint.
const SENSE_ONSET_DEADLINE_MS=120000+5000;
const SENSE_DECODER_DEADLINE_MS=12000;
const serverLink=new URL('./input.js',import.meta.url);
export const VOICE_HISTORY_SCOPE='voice-only-v1';

function reject(socket,status){
  const reason=({403:'Forbidden',409:'Conflict',503:'Service Unavailable'})[status];
  if(!socket.destroyed)socket.end('HTTP/1.1 '+status+' '+reason+'\r\nConnection: close\r\nContent-Length: 0\r\nCache-Control: no-store\r\n\r\n');
}

export function makeVoiceService({configure=(key)=>settings(key?{...process.env,
  PURPLE_MODEL_KEY:key,PURPLE_MODEL_URL:'https://api.deepseek.com',PURPLE_MODEL:'deepseek-flash'}:process.env),startWorker=pipeWorker,createHistory=textHistory,reply=streamReply,configureSession,configureWake,
  pendingQueryMs=2500,startupMs=45000,beatMs=10000,turnMs=30000,ttsMs=35000,maxMs=45*60000,wakeQuietMs=30000,wakeCooldownMs=900,modelGateMs=12000,modelGateFrames=12,wakeCueMaxMs=2800,localCueDecisionMs=1800}={}){
  const wss=new WebSocketServer({noServer:true,maxPayload:4096,perMessageDeflate:false});
  let owner=null,disposed=false;
  const later=(fn,n,repeat=false)=>{const timer=(repeat?setInterval:setTimeout)(fn,n);timer.unref?.();return timer};

  function upgrade(req,socket,head,peer){
    if(!localOwner(req,peer)||!localOrigin(req))return reject(socket,403);
    if(disposed)return reject(socket,503);
    if(owner)return reject(socket,409);
    wss.handleUpgrade(req,socket,head,ws=>{owner=open(ws)});
  }

  function open(ws){
    let closed=false,receivedStart=false,ready=false,asr,tts,config,history,englishWords;
    let duplex=null,requested=false;
    let protocol=0;const epoch=randomUUID();
    let captureId=0,playbackId=0;
    function startAsr(aid){
      const receive=e=>{
        if(aid!==asrGeneration||closed)return;
        if(e.t==='duplex-mode'){
          if(e.mode==='classic'){
            duplex=null;
            // Finish the in-flight overlap against its own playback owner.
            // Dropping it here could submit a final over a still-live reply.
            barge.restore();turns.reset();
          }
          send('duplex-mode',{mode:e.mode});return;
        }
        onAsr(e);
      };
      const fault=e=>{if(aid===asrGeneration)fail(e)};
      if(requested){
        duplex=senseEnabled()?options():null;
        if(!duplex)send('duplex-mode',{mode:'classic'});
      }
      if(!duplex)return startWorker(config.asr,receive,fault);
      return duplexWorker(startWorker,config.asr,receive,fault,duplex,()=>({
        epoch,turn,captureId,playbackId,generating:!!activity&&!activity.modelDone
      }));
    }
    const sense=senseLedger({timeoutMs:SENSE_DECODER_DEADLINE_MS}),senseDeadlines=new Map();
    // Local-only opt-in. No text, provider, or persistent trace.
    const timing=process.env.PURPLE_TIMING==='1';
    let timeline=null;
    function trace(phase,value){
      if(!timing||!timeline||timeline.turn!==turn)return;
      send('sense-clock',{turn,phase,ms:Math.round(performance.now()-timeline.start),...(Number.isFinite(value)?{value}: {})});
    }
    function senseEnabled(){return config?.asr?.native===true&&config.asr.args?.[0]==='sense'}
    function firstAudible(data){
      for(let offset=0;offset+480<=data.length;offset+=480){
        let sum=0;
        for(let i=offset;i<offset+480;i+=2){const a=data.readInt16LE(i);sum+=a*a}
        if(sum/240>=107374)return offset/48;
      }
      return null;
    }
    let senseCapture=0,overlapId=0;
    const natural=()=>!!duplex;
    let duckTimer;
    const turns=turnController({
      get turn(){return turn},get closed(){return closed},get speech(){return speech},
      get busy(){return !!(activity||playing)},get journal(){return !!config?.journal},
      planInput,send,answer,beginCapture,later,natural
    });
    const {dropDraft,commitInput,assemble,clearPair,collectPair,submitReviewed,choosePair,detachFollowUp}=turns;
    const barge=interruptionController({
      get turn(){return turn},get owner(){return activity||playing},get journal(){return !!config?.journal},
      settle(){speech=false;standbyAfterSilence()},beginCapture,send,later,pump,planInput
    });
    const {clearCandidate,overlapDecision}=barge;
    function beginCapture(e){
      const interrupted=abort('插话结束上一轮');
      if(closed)return;
      ++turn;
      if(timing&&senseEnabled()){
        timeline={turn,senseId:e.senseId,start:performance.now(),interrupted};
        trace('capture',interrupted?1:0);
      }
      ++captureId;send('capture',{turn,interrupted,...(protocol?{captureId}:{})});
    }
    function resetSense(){
      clearTimeout(duckTimer);
      dropDraft();
      clearPair(false);
      for(const deadline of senseDeadlines.values())clearTimeout(deadline.timer);
      barge.reset();overlapId=0;
      senseDeadlines.clear();sense.clear();senseCapture=0;timeline=null;
    }
    function clearSenseDeadline(id){
      clearTimeout(senseDeadlines.get(id)?.timer);
      senseDeadlines.delete(id);
    }
    function expireSense(id,deadline){
      if(closed||senseDeadlines.get(id)!==deadline)return;
      if(turns.contains(id))clearPair();
      clearSenseDeadline(id);
      sense.discard(id);
      if(senseCapture!==id)return;
      settleSenseCapture(id);
      send('notice',{code:'sense-expired'});
    }
    function armSenseDeadline(id,ms,quiet=700){
      clearSenseDeadline(id);
      const deadline={by:performance.now()+ms,timer:null,quiet};
      deadline.timer=later(()=>expireSense(id,deadline),ms);
      senseDeadlines.set(id,deadline);
    }
    function senseExpired(id){
      const deadline=senseDeadlines.get(id);
      if(!deadline||performance.now()<deadline.by)return false;
      expireSense(id,deadline);
      return true;
    }
    function settleSenseCapture(id){
      if(senseCapture!==id)return;
      if(!turns.pending)dropDraft(true);
      senseCapture=0;speech=false;wakeText='';wakePrefix=false;wakeTooLong=false;
      if(barge.current){clearCandidate();standbyAfterSilence();return}
      if(wake==='warming')settleLocalCue();
      else {send('listening',{turn});standbyAfterSilence()}
    }
    let asrReady=false,ttsReady=false,turn=0,activity=null,playing=null,speech=false;
    let ttsRecoveryCount=0;
    let job=null,workerTimer=null,cancelWatch=null,modelTimer=null,bootTimer=null,playbackTimer=null,pingOK=true,historyWarned=false;
    let wake='off',wakeMuteUntil=0,wakeQuiet=null,wakeText='',wakePrefix=false,wakeTooLong=false;
    let kws,frames=0,ring=[],replay=[],kwsGeneration=0,asrGeneration=0,ttsGeneration=0;
    let modelGate=null,gateTimer=null;
    let cueEnabled=false,cueSerial=0,pendingCue=null,cueTimer=null,localCueWaiting=false,localCueTimer=null;
    // Conversation state belongs to one socket, never to the DSH adapter or renderer.
    let pendingRequest=null,pendingUntil=0,inChatManualWork=false;
    const retainPending=()=>{pendingUntil=Date.now()+120000};
    // Acoustic cancellation already runs in the renderer. As a second fence,
    // don't reinterpret a recognized fragment of local playback as a question
    // or a command. A bounded, in-memory echo tail is never conversation memory.
    const echoes=[];
    const normalizeEcho=value=>value.normalize('NFKC').toLowerCase().replace(/[\s\p{P}\p{S}\p{Cf}]/gu,'');
    function cacheEcho(text){
      const title=text.match(/「([^」]+)」/u)?.[1];
      echoes.push({line:normalizeEcho(text),title:title?normalizeEcho(title):'',until:Date.now()+90000});
      if(echoes.length>8)echoes.shift();
    }
    function isPendingEcho(text,command){
      const value=normalizeEcho(text);
      return !!value&&echoes.some(e=>e.until>Date.now()&&(
        e.title&&value===e.title||
        value.length>=4&&(e.line.includes(value)||value.includes(e.line)||
          !command&&e.title.length>=3&&value.includes(e.title))));
    }
    function askPending(h,step,mode){
      if(closed||pendingRequest||h.controller.signal.aborted||activity!==h)return null;
      return new Promise(resolve=>{
        const id=randomUUID(),until=Date.now()+pendingQueryMs;
        const cancel=()=>end(null);
        const timer=later(cancel,pendingQueryMs);
        function end(value){
          if(pendingRequest?.id!==id)return;
          pendingRequest=null;clearTimeout(timer);
          h.controller.signal.removeEventListener('abort',cancel);
          resolve(value);
        }
        pendingRequest={id,turn:h.id,accept(m){
          if(closed||activity!==h||h.controller.signal.aborted||Date.now()>=until||
            Object.keys(m).length!==5||typeof m.more!=='boolean'||mode==='work'&&m.more!==false||
            typeof m.text!=='string'||!m.text.trim()||m.text.length>360||
            /[\p{Cc}\p{Cf}\p{Cs}]/u.test(m.text)||!spoken(m.text))return cancel();
          end({id,text:m.text,more:m.more});
        }};
        h.controller.signal.addEventListener('abort',cancel,{once:true});
        send('pending-query',{turn:h.id,id,step,until,...(mode==='work'?{mode}: {})});
      });
    }

    const exchanges=[];
    function clearDialogue(){exchanges.length=0;speechText.length=0}
    function remember(completed){
      if(completed?.local || !config?.memory || !completed?.question || !completed.text?.trim()
        || config.privacyWork?.(completed.text) || isWorkQuery(completed.text))return;
      const pair=Object.freeze({user:completed.question,assistant:completed.text,source:'voice'});
      if(config.journal){
        config.journal.save(config.route,pair).then(()=>send('journal-saved')).catch(()=>send('notice',{code:'journal'}));
        return;
      }
      exchanges.push(pair);
      if(exchanges.length>3)exchanges.shift();
    }
    const early=later(()=>fail('start-timeout'),8000);
    const max=later(()=>fail('session-limit'),maxMs);
    const heartbeat=later(()=>{
      if(!pingOK){close();return}
      pingOK=false;
      if(ws.readyState===WebSocket.OPEN)try{ws.ping()}catch{close()}
    },beatMs,true);
    ws.on('pong',()=>{pingOK=true});
    ws.on('error',()=>close());
    ws.once('close',cleanup);

    function cleanup(){
      if(closed)return;
      closed=true;resetSense();
      clearTimeout(early);clearTimeout(max);clearInterval(heartbeat);clearCue();
      clearTimeout(bootTimer);clearTtsWatchdog();clearTimeout(modelTimer);clearTimeout(wakeQuiet);clearTimeout(gateTimer);modelGate=null;
      ++ttsGeneration;++asrGeneration;++kwsGeneration;wake='off';wakeText='';wakePrefix=false;wakeTooLong=false;
      ring=[];replay=[];kws?.close();kws=null;
      activity?.controller.abort();activity=null;takePlaying();job=null;
      asr?.close();tts?.close();asr=tts=null;
      try{history?.close()}catch{}
      clearDialogue();pendingUntil=0;echoes.length=0;history=null;config=null;englishWords=null;
      if(owner?.socket===ws)owner=null;
    }
    function close(){
      cleanup();
      ws.terminate();
    }
    function send(t,fields={}){
      if(closed||ws.readyState!==WebSocket.OPEN)return;
      if(ws.bufferedAmount>WS_BUFFER_LIMIT){close();return}
      try{ws.send(JSON.stringify(protocol?{t,...fields,epoch}: {t,...fields}))}catch{close()}
    }
    function fail(code){
      if(closed)return;
      send('error',{code});
      // Close the engines immediately; only the already-queued error may drain.
      cleanup();
      try{ws.close(1011,'local voice unavailable')}catch{ws.terminate()}
    }
    function write(role,text){
      try{history?.add(role,text)}
      catch{if(!historyWarned){historyWarned=true;send('notice',{code:'history'})}}
    }
    function pcm(m){
      if(closed||ws.readyState!==WebSocket.OPEN||m.turn!==activity?.id||
        typeof m.pcm!=='string'||m.pcm.length>13000||!job||job.piece!==m.piece||job.turn!==m.turn)return;
      const data=Buffer.from(m.pcm,'base64');
      if(!data.length||data.length>wire.maxPcmBytes||data.length%2)return fail('tts-engine');
      if(protocol&&ws.bufferedAmount+data.length>PCM_TRANSPORT_LIMIT){
        return brokenTurn(activity,'playback-overload');
      }
      if(ws.bufferedAmount>WS_BUFFER_LIMIT)return close();
      const header=protocol?wire.headerBytes:wire.legacyHeaderBytes,frame=Buffer.allocUnsafe(header+data.length);
      writePcmHeader(frame,m.turn,protocol?activity.playbackId:null);
      data.copy(frame,header);
      if(!job.announced){
        job.announced=true;
        send('sentence',{turn:m.turn,text:job.text,...(protocol?{playbackId:activity.playbackId}:{})});
      }
      if(timeline?.turn===m.turn&&!timeline.firstSonorous){
        const offset=firstAudible(data);
        if(offset!==null){timeline.firstSonorous=true;trace('first-sonorous-pcm',offset)}
      }
      if(!activity.hasAudio){activity.hasAudio=true;send('speaking',{turn:m.turn,...(protocol?{playbackId:activity.playbackId}:{})})}
      try{ws.send(frame,{binary:true})}catch{close()}
    }
    function takePlaying(){
      clearTimeout(playbackTimer);playbackTimer=null;
      const done=playing;playing=null;
      return done;
    }
    function expirePlayback(complete){
      if(closed||playing!==complete)return;
      detachFollowUp(complete);
      takePlaying();
      send('turn-error',{turn:complete.id,code:'playback-unconfirmed',...(protocol?{playbackId:complete.playbackId}:{})});
      standbyAfterSilence();
    }
    function finishAudio(){
      if(!activity?.modelDone||activity.segments.length||job?.turn===activity.id)return;
      const complete=activity;
      if(!complete.hasAudio)return brokenTurn(complete,'tts-turn');
      activity=null;takePlaying();playing=complete;
      const wait=playbackReceiptMs(protocol);
      complete.playedBy=performance.now()+wait;
      playbackTimer=later(()=>expirePlayback(complete),wait);
      send('finished',{turn:complete.id,text:complete.text,...(protocol?{playbackId:complete.playbackId}:{}),...(complete.pendingId?{pendingId:complete.pendingId}:{})});
    }
    function fillSpeech(h){
      const slots=2-h.segments.length;
      if(slots<=0||!h.speechBuffer)return;
      const batch=sentenceParts(h.speechBuffer,h.modelDone,slots);
      h.speechBuffer=batch.buffer;
      h.segments.push(...batch.parts.map(part=>spoken(filenameSpeechSpan(englishContextSpeechSpan(numericSpeechSpan(part,h.text,h.modelDone,h.numericIntent),h.text,h.modelDone,h.englishReadMode),h.text,h.modelDone,h.filenameIntent))).filter(Boolean));
    }
    function pump(){
      if(closed||job||!activity||!ttsReady||barge.current?.soft)return;
      // Prepare at most two pieces behind the one active synthesis job.
      // Successful model finish releases the tail; error never does.
      try {
        while(!activity.segments.length&&activity.speechBuffer){
          const prior=activity.speechBuffer.length;fillSpeech(activity);
          if(prior===activity.speechBuffer.length)break;
        }
      }catch{return brokenTurn(activity,'tts-turn')}
      const next=activity.segments.shift();
      if(!next){finishAudio();return}
      const reading=pronounceTerms(next,englishWords);
      if(!fitsVoiceText(reading,220))return brokenTurn(activity,'tts-turn');
      job={turn:activity.id,piece:++activity.piece,text:next};
      workerTimer=later(()=>fail('tts-timeout'),ttsMs);
      if(!tts?.send({t:'say',...job,text:reading}))fail('tts-engine');
    }
    function clearTtsWatchdog(){
      clearTimeout(workerTimer);workerTimer=null;cancelWatch=null;
    }
    function recoverCancelledTts(watch){
      if(closed||cancelWatch!==watch||job!==watch.job||ttsGeneration!==watch.generation)return;
      const remaining=watch.by-performance.now();
      if(remaining>0){
        workerTimer=later(()=>recoverCancelledTts(watch),Math.ceil(remaining));return;
      }
      // The route authorization and microphone belong to the existing manual
      // call. Restart only its playback worker, never the prior text request.
      if(wake!=='off'||ttsRecoveryCount>=1)return fail('tts-timeout');
      ttsRecoveryCount++;
      clearTtsWatchdog();
      const tid=++ttsGeneration;ttsReady=false;job=null;
      clearTimeout(bootTimer);tts?.close();
      send('notice',{code:'tts-recovering'});
      if(closed)return;
      bootTimer=later(()=>fail('tts-timeout'),startupMs);
      try{tts=startWorker(config.tts,e=>{if(tid===ttsGeneration)onTts(e)},e=>{if(tid===ttsGeneration)fail(e)})}
      catch{fail('tts-engine')}
    }
    function cancelTtsJob(){
      if(!job)return true;
      if(cancelWatch?.job===job&&cancelWatch.generation===ttsGeneration){
        // Further interruptions replace the pending turn, not this worker job.
        if(performance.now()>=cancelWatch.by)recoverCancelledTts(cancelWatch);
        return !closed;
      }
      clearTtsWatchdog();
      const watch={job,generation:ttsGeneration,by:performance.now()+TTS_CANCEL_TIMEOUT_MS};
      cancelWatch=watch;
      workerTimer=later(()=>recoverCancelledTts(watch),TTS_CANCEL_TIMEOUT_MS);
      if(!tts?.send({t:'cancel'}))fail('tts-engine');
      return !closed;
    }
    function abort(reason){
      if(!activity&&!playing&&!job)return false;
      detachFollowUp(activity||playing);
      if((activity||playing)&&!(activity||playing).local)write('interrupted',reason);
      clearTimeout(modelTimer);modelTimer=null;
      activity?.controller.abort();activity=null;takePlaying();
      return cancelTtsJob();
    }
    function brokenTurn(current,code){
      if(current!==activity||closed)return;
      detachFollowUp(current);
      // Never silently downgrade an armed model wake after an adapter or media
      // failure. A new authorization is needed after the failure ends the arm.
      if(wake!=='off'&&config.route){fail(code);return}
      clearTimeout(modelTimer);modelTimer=null;
      current.controller.abort();
      activity=null;
      if(job?.turn===current.id&&!cancelTtsJob())return;
      send('turn-error',{turn:current.id,code,...(protocol?{playbackId:current.playbackId}:{})});
      standbyAfterSilence();
    }
    function enforceAudioModelError(error){
      const mapped=['model-signin','model-auth','model-access','model-quota','model-rate-limit','model-unavailable',
        'model-network','model-context','model-stream','model-timeout','model-request',
        'dsh-route','dsh-route-provider','dsh-route-missing','dsh-consent'];
      return mapped.includes(error?.message)?error.message:'model-request';
    }
    function planInput(text,previous=null){
      // Only a completed local ASR final or an ACK of the prior spoken row
      // can enter this branch. Never classify model output as an instruction.
      // Report/progress never activate a different microphone mode. Blocked private work cannot fall through.
      const report=previous?null:parsePurpleWorkCommand(text);
      const command=previous||report?null:parsePurpleSpokenAction(text,pendingUntil>Date.now());
      const echo=!previous&&isPendingEcho(text,command||report);
      const pendingScopeDenied=command?.kind==='blocked'&&command.reason==='scope';
      const blocked=natural()&&restricted(text);
      const localQuery=!blocked&&!echo&&!pendingScopeDenied&&!!config.route&&!!(previous||command);
      const localReport=!blocked&&!echo&&!!report&&report.kind!=='blocked'&&inChatManualWork&&wake==='off'&&!!config.route;
      const taskLookup=duplex?.smart&&wake==='off'&&/(?:看看|看下|看一下|查一下|有哪些|今天的).{0,18}(?:任务|任務|待办|代办)/u.test(text);
      const local=echo||localQuery||pendingScopeDenied||!!report||taskLookup||
        blocked||isWorkQuery(text)||!!config.privacyWork?.(text);
      return {report,echo,pendingScopeDenied,localQuery,localReport,local};
    }
    async function answer(text,previous=null,followUp=null){
      const {report,echo,pendingScopeDenied,localQuery,localReport,local}=planInput(text,previous);
      if(localQuery)retainPending();
      else if(!local||report||pendingScopeDenied)pendingUntil=0;
      if(!local&&config.journal&&!acceptsNewHistoryText(text)){
        // Preserve the whole locally recognized sentence instead of sending a
        // turn we cannot safely commit to the rollback-compatible v1 journal.
        send('sense-review',{turn,text});
        send('notice',{code:'voice-history-v1-limit'});
        send('listening',{turn});standbyAfterSilence();
        return;
      }
      if(!local&&wake==='off')write('user',text);
      const h={id:turn,captureId,playbackId:++playbackId,local,numericIntent:!local && (numericReplyIntent(text)||naturalNumericReplyKind(text)),filenameIntent:!local && filenameReplyIntent(text),englishReadMode:!local && englishReadIntent(text),controller:new AbortController(),piece:previous?.piece||0,segments:[],speechBuffer:'',hasAudio:false,modelDone:false,text:''};
      h.followUp=followUp;
      if(!local&&natural()&&!followUp){h.input=text;h.started=performance.now()}
      activity=h;
      send('thinking',{turn:h.id,...(protocol?{captureId:h.captureId,playbackId:h.playbackId}:{}),...(!local?{ordinary:true}:{})});
      function feed(fragment,all){
        if(closed||activity!==h||h.controller.signal.aborted)return;
        if(!local&&timeline?.turn===h.id&&!timeline.firstText&&typeof fragment==='string'&&fragment.trim()){
          timeline.firstText=true;trace('first-text');
        }
        h.text=all;
        send('caption',{turn:h.id,text:all,...(protocol?{playbackId:h.playbackId}:{})});
        h.speechBuffer+=fragment;
        if(h.speechBuffer.length>4096)throw Error('tts-text-budget');
        fillSpeech(h);
        pump();
      }
      modelTimer=later(()=>brokenTurn(h,'model-timeout'),turnMs);
      try{
        if(echo){
          clearTimeout(modelTimer);modelTimer=null;activity=null;
          send('listening',{turn});standbyAfterSilence();return;
        }
        if(localQuery||localReport){
          const item=await askPending(h,previous?'next':'begin',localReport?'work':undefined);
          if(closed||activity!==h||h.controller.signal.aborted)return;
          const line=item?.text||(localReport?'暂时无法核实工作情况。请打开大肥鱼工作台。':'当前无法核实待办，请稍后再问。');
          if(item){h.pendingId=item.id;h.more=item.more;h.work=localReport}
          cacheEcho(line);
          feed(line,line);
        }else if(local){
          const clarification=report?.kind==='blocked'&&(report.localNotice||({
            clarify:'你想查待办、今日日报，还是哪个会话的进度？',
            date:'日报目前只能查今天，按这台电脑的时间计算。你想查今天的吗？'
          })[report.reason]);
          const line=pendingScopeDenied?'我只能查你有权访问的个人待办，不能查全组或他人的待办。':report
            ?(clarification||(inChatManualWork?'这个请求我只能在本机查日报和进度。':'请到大肥鱼工作台查看，或在大肥鱼聊天页主动开启语音后再问。'))
            :'这句话涉及工作内容，我没有把文字发给模型。工作相关的操作请回到 DSH 原会话。';
          if(report||pendingScopeDenied)cacheEcho(line);
          feed(line,line);
        }else{
          if(config.memory){
            // Stage the question. Only the matching renderer playback ACK commits this pair.
            h.question=text;
            let prior=exchanges.slice();
            if(config.journal){
              try{prior=await config.journal.recent(config.route,'voice')}
              catch{send('notice',{code:'journal'});prior=[]}
              if(closed||activity!==h||h.controller.signal.aborted)return;
            }
            h.text=await reply(config,[text],h.controller.signal,feed,prior);
          }else if(config.singleTurn){
            h.text=await reply(config,[text],h.controller.signal,feed);
          }else{
            speechText.push(text);
            while(speechText.length>5)speechText.shift();
            h.text=await reply(config,speechText.slice(),h.controller.signal,feed);
          }
        }
        if(activity!==h||closed)return;
        clearTimeout(modelTimer);modelTimer=null;
        h.modelDone=true;pump();
      }catch(e){brokenTurn(h,enforceAudioModelError(e))}
    }
    const speechText=[];
    function cleanWakeText(text){
      let value=String(text||'').replace(/\s+/gu,' ').trim();
      if(wakePrefix&&value){
        wakePrefix=false;
        // Only strips aliases from a replay confirmed by acoustic KWS.
        value=value.replace(/^你好[\s，,、。.!！?？:：；;…]*大肥[鱼魚][\s，,、。.!！?？:：；;…]*/u,'').trim();
      }
      // Merely calling the name again while listening is not a query.
      if(/^(?:你好)?大肥[鱼魚]$/u.test(value.replace(/[\s\p{P}]/gu,'')))return '';
      return value;
    }
    function addWakeText(text){
      const value=cleanWakeText(text);
      const next=value?(wakeText?wakeText+'，'+value:value):wakeText;
      if(wakeTooLong||!fitsVoiceText(next)){wakeTooLong=true;wakeText='';wakePrefix=false;return;}
      wakeText=next;
    }
    function clearCue(){
      clearTimeout(cueTimer);clearTimeout(localCueTimer);
      pendingCue=null;localCueWaiting=false;
    }
    function endCue(id){
      if(pendingCue!==id||closed)return;
      clearTimeout(cueTimer);pendingCue=null;
      send('wake-open',{turn});maybeReady();
    }
    function startCue(){
      if(closed||wake!=='warming'||pendingCue!==null)return;
      clearTimeout(localCueTimer);localCueWaiting=false;
      const id=++cueSerial;pendingCue=id;
      // Fresh audio is neither queued nor sent to ASR during acknowledgement.
      // The owner renderer acknowledges after playback/tail. Time out safely
      // if the bundled cue cannot play or the acknowledgement is lost.
      cueTimer=later(()=>endCue(id),wakeCueMaxMs);
      send('wake-cue',{id,turn});
    }
    function settleLocalCue(){
      if(!localCueWaiting)return;
      clearTimeout(localCueTimer);localCueWaiting=false;
      if(!speech&&!wakeText)startCue();
      else maybeReady();  // Preserve a meaningful, same-breath local question.
    }
    function standbyAfterSilence(){
      clearTimeout(wakeQuiet);wakeQuiet=null;
      if(wake!=='dialogue'||speech||activity||playing||closed)return;
      wakeQuiet=later(()=>{
        if(wake==='dialogue'&&!speech&&!activity&&!playing)returnStandby();
      },wakeQuietMs);
    }
    function returnStandby(){
      if(!['warming','dialogue'].includes(wake)||closed)return;
      clearDialogue();
      resetSense();wake='rearming';wakeText='';wakePrefix=false;wakeTooLong=false;speech=false;ttsReady=asrReady=false;clearCue();
      clearTimeout(bootTimer);clearTimeout(wakeQuiet);clearTimeout(modelTimer);clearTtsWatchdog();clearTimeout(gateTimer);modelGate=null;
      ++ttsGeneration;++asrGeneration;activity?.controller.abort();activity=job=null;takePlaying();
      tts?.close();asr?.close();tts=asr=duplex=null;replay=[];ring=[];
      ++turn;wakeMuteUntil=Date.now()+wakeCooldownMs;
      send('standby-loading',{turn});bootKws();
    }
    function finishWakeQuery(){
      if(wake!=='dialogue'||speech||closed)return;
      const text=wakeText;wakeText='';
      if(wakeTooLong){wakeTooLong=false;send('notice',{code:'too-long'});send('listening',{turn});standbyAfterSilence();return;}
      if(!text){send('listening',{turn});standbyAfterSilence();return}
      clearTimeout(wakeQuiet);
      ++turn;++captureId;send('capture',{turn,interrupted:false,...(protocol?{captureId}:{})});
      send('heard',{turn,text});
      void answer(text);
    }
    function bootKws(){
      const kid=++kwsGeneration;frames=0;ring=[];
      bootTimer=later(()=>fail('wake-timeout'),startupMs);
      try{
        kws=startWorker(config.kws,e=>{
          if(kid!==kwsGeneration||closed)return;
          if(e.t==='error')return fail('wake-engine');
          if(e.t==='ready'&&(wake==='arming'||wake==='rearming')){
            const first=wake==='arming';ready=true;wake='standby';
            clearTimeout(bootTimer);
            if(first)send('ready',{wake:true});else send('standby',{turn});
          }else if(e.t==='wake'&&wake==='standby'&&Date.now()>=wakeMuteUntil){
            if(!Number.isSafeInteger(e.from)||e.from<1||e.from>frames)return fail('wake-engine');
            activateWake(e.from);
          }
        },()=>{if(kid===kwsGeneration)fail('wake-engine')});
      }catch{fail('wake-engine')}
    }
    function activateWake(from){
      wake='warming';
      const hasModel=!!config.route;
      wakePrefix=!hasModel;
      localCueWaiting=cueEnabled&&!hasModel;
      if(hasModel){
        // In model wake mode no part of the locally matched audio segment is
        // replayed to ASR. Require fresh, continuous quiet after the KWS event
        // and begin a new utterance, rather than guessing what ASR transcribed
        // the user's spoken wake prefix as.
        if(!config.routeActive?.())return fail('dsh-wake-route');
        replay=[];modelGate={open:false,quiet:0};
        gateTimer=later(()=>{if(modelGate&&!modelGate.open)fail('wake-boundary')},modelGateMs);
      }else{
        replay=ring.filter(e=>e.id>=from).map(e=>e.buf);
      }
      ring=[];
      ++kwsGeneration;kws?.close();kws=null;
      send('awoken',{turn,model:hasModel});
      const invalid=config.health();if(invalid)return fail(invalid);
      const aid=++asrGeneration,tid=++ttsGeneration;
      bootTimer=later(()=>fail('engine-timeout'),startupMs);
      try{
        asr=startAsr(aid);
        tts=startWorker(config.tts,e=>{if(tid===ttsGeneration)onTts(e)},e=>{if(tid===ttsGeneration)fail(e)});
      }catch{fail('engine-start')}
    }
    function onAsr(e){
      if(e.t==='ready'){
        asrReady=true;
        if(wake==='warming'){
          const buffered=replay;replay=[];
          if(buffered.length&&!asr?.send({t:'replay',pcm:Buffer.concat(buffered).toString('base64')}))return fail('asr-engine');
          if(localCueWaiting)localCueTimer=later(settleLocalCue,localCueDecisionMs);
        }
        maybeReady();return;
      }
      if(e.t==='error'){fail('asr-engine');return}
      if(!ready||closed||pendingCue!==null)return;
      const senseMode=senseEnabled();
      let quiet=700;
      if(e.t==='hint'&&duplex){
        const owner=activity||playing;
        if(!owner||barge.current||speech||!protocol)return;
        clearTimeout(duckTimer);
        const hint={turn:owner.id,playbackId:owner.playbackId};
        send('gain',{...hint,soft:true});
        duckTimer=later(()=>{
          if(!barge.current&&owner===(activity||playing))send('gain',{...hint,soft:false});
        },180);
        return;
      }
      let replacing=false;
      if(senseMode){
        const id=e.senseId;
        if(e.t==='onset'){
          for(const previous of senseDeadlines.keys())senseExpired(previous);
          if(closed)return;
          const {status,previous}=sense.start(id);
          if(status==='invalid')return;
          clearTimeout(duckTimer);
          turns.hold();
          if(status==='full')dropDraft(true);
          clearPair();
          detachFollowUp(activity||playing);
          if(previous&&protocol&&duplex?.smart&&!barge.earlyStop){
            turns.cross(previous,id);
          }
          barge.reset();
          // A saturated onset has no ledger slot. Only the newest such
          // onset needs a timer; neither it nor duplicate events extend an
          // older tracked utterance's deadline.
          if(senseCapture&&!sense.has(senseCapture))clearSenseDeadline(senseCapture);
          senseCapture=id;
          armSenseDeadline(id,SENSE_ONSET_DEADLINE_MS);
          replacing=speech;
          if(replacing){wakeText='';wakePrefix=false}
          if(status==='full')send('notice',{code:'asr-overload'});
        }else if(e.t==='partial'){
          if(senseCapture===id&&sense.has(id)&&!senseExpired(id))overlapDecision(e);
          return;
        }else if(e.t==='endpoint'){
          if(senseExpired(id))return;
          if(sense.endpoint(id)){
            if(timeline?.senseId===id){
              timeline.endpoint=performance.now();
              timeline.quiet=Number.isSafeInteger(e.quietMs)&&e.quietMs>=0&&e.quietMs<=3000?e.quietMs:null;
              trace('endpoint',timeline.quiet);
            }
            armSenseDeadline(id,SENSE_DECODER_DEADLINE_MS,Number.isSafeInteger(e.quietMs)?e.quietMs:700);
          }
          return;
        }else if(e.t==='final'){
          if(senseExpired(id))return;
          quiet=senseDeadlines.get(id)?.quiet??700;
          const decision=sense.finish(id);
          // A duplicate final for an already collected row must have no effect.
          if(turns.contains(id)&&decision!=='ignore'&&
            (decision!=='review'||e.reason||!fitsVoiceText(e.text)||!e.text.trim()))clearPair();
          if(decision==='ignore'){
            // An untracked saturated onset has only its absolute timeout.
            // Ignore unexpected finals without clearing that timer; only a
            // tracked premature final or explicit current overload can settle.
            const premature=sense.discard(id);
            if(!premature&&(id!==senseCapture||e.reason!=='asr-overload'))return;
            if(turns.contains(id))clearPair();
            clearSenseDeadline(id);
            settleSenseCapture(id);
            send('notice',{code:premature?'segment-failed':'asr-overload'});
            return;
          }
          clearSenseDeadline(id);
          if(decision==='expired'){
            settleSenseCapture(id);send('notice',{code:'sense-expired'});return;
          }
          if(['too-long','asr-overload','segment-failed'].includes(e.reason)){
            settleSenseCapture(id);send('notice',{code:e.reason});return;
          }
          if(decision==='review'||e.reason==='unverified-boundary'){
            settleSenseCapture(id);
            const text=fitsVoiceText(e.text)?e.text.replace(/\s+/gu,' ').trim():'';
            if(e.reason==='unverified-boundary')send('notice',{code:'unverified-boundary'});
            if(text){
              if(!collectPair(id,text))send('sense-review',{turn,text});
            }
            else send('notice',{code:'sense-review-empty'});
            return;
          }
          if(senseCapture!==id)return;
          if(timeline?.senseId===id)trace('final');
          senseCapture=0;
        }else return;
      }
      if(wake!=='off'){
        if(wake==='warming'){
          if(e.t==='onset')speech=true;
          if(e.t==='final'){speech=false;addWakeText(e.text);settleLocalCue()}
          return;
        }
        if(wakeText||wakeTooLong){
          if(e.t==='onset')speech=true;
          if(e.t==='final'){speech=false;addWakeText(e.text);finishWakeQuery()}
          return;
        }
      }
      if(e.t==='onset'&&(!speech||replacing)){
        clearTimeout(wakeQuiet);
        speech=true;
        const owner=activity||playing;
        if(owner&&protocol&&senseMode&&duplex?.smart){
          overlapId=e.senseId;
          const prior=natural()&&owner.input&&performance.now()-owner.started<4000?owner.input:null;
          barge.start(owner,prior,e.senseId);
          return;
        }
        beginCapture(e);
      }else if(e.t==='final'&&speech){
        const text=fitsVoiceText(e.text)?(wake==='off'?e.text.replace(/\s+/gu,' ').trim():cleanWakeText(e.text)):'';
        if(typeof e.text==='string'&&!fitsVoiceText(e.text))send('notice',{code:'too-long'});
        const prior=barge.current?.prior;
        if(barge.current&&!overlapDecision({...e,text}))return;
        speech=false;
        const control=overlapId===e.senseId&&(stopCommand(text)||/^等一[。！!，,？?]*$/u.test(text));
        // A revised final cannot undo an abort, but must not route an acknowledgement.
        const revised=barge.earlyStop&&barge.earlyStop.id===e.senseId&&
          classifyOverlap({phase:'final',text,question:barge.earlyStop.question})!=='stop';
        if(!text||control||revised){dropDraft(true);send('listening',{turn});standbyAfterSilence();return}
        if(!natural())return commitInput(text);
        assemble(text,prior,quiet,overlapId===e.senseId);
        // A held draft or review can end without a playback receipt.
        if(wake==='dialogue')standbyAfterSilence();
      }
    }
    function onTts(e){
      // An already-queued terminal cannot bypass the absolute watchdog if
      // the event loop has not yet delivered its timer callback.
      if(cancelWatch&&performance.now()>=cancelWatch.by){
        recoverCancelledTts(cancelWatch);return;
      }
      if(e.t==='ready'){
        ttsReady=true;
        if(wake==='dialogue'||(wake==='off'&&ready))clearTimeout(bootTimer);
        maybeReady();pump();return
      }
      if(e.t==='error'&&!Object.hasOwn(e,'turn')&&!Object.hasOwn(e,'piece')){fail('tts-engine');return}
      if(!ready||closed)return;
      if(e.t==='pcm'){pcm(e);return}
      if(!job||job.turn!==e.turn||job.piece!==e.piece)return;
      if(e.t==='error'||e.t==='done'){
        const completed=job;
        clearTtsWatchdog();job=null;
        if((e.t==='error'||e.aborted)&&activity?.id===completed.turn){brokenTurn(activity,'tts-turn');return}
        pump();
      }
    }
    function maybeReady(){
      if(closed)return;
      // Recognize a new sentence and stream its reply while the local voice is
      // still loading. Keep the startup watchdog until that worker is ready.
      if(wake==='warming'&&asrReady&&(ttsReady||config.route)&&(!modelGate||modelGate.open)&&pendingCue===null&&!localCueWaiting){
        wake='dialogue';if(ttsReady)clearTimeout(bootTimer);
        send('wake-ready',{turn,hearing:speech});
        if(!speech)finishWakeQuery();
        return;
      }
      if(wake!=='off'||ready||!asrReady||(!ttsReady&&!senseEnabled()))return;
      // SenseVoice can listen and stream the same request while TTS warms.
      // Keep the startup watchdog until synthesis is actually ready.
      ready=true;if(ttsReady)clearTimeout(bootTimer);
      send('ready',{model:config.model});
    }
    function arm(m){
      receivedStart=true;clearTimeout(early);clearTimeout(max);
      if(Object.hasOwn(m,'cue')&&m.cue!==true)return fail('protocol');
      cueEnabled=m.cue===true;
      if(!validMemory(m))return fail('dsh-history-consent');
      const fields=Object.keys(m).filter(k=>!['cue','memory','journal','historyScope'].includes(k));
      const local=fields.length===1;
      const wantsModel=m.mode==='model'&&fields.length===5&&
        fields.every(k=>['t','mode','provider','model','consent'].includes(k))&&
        typeof m.provider==='string'&&typeof m.model==='string';
      if(!configureWake||!local&&!wantsModel)return fail('protocol');
      try{
        config=configureWake(m);const invalid=config.wakeHealth();if(invalid)return fail(invalid);
        if(m.memory&&!config.memory)return fail('dsh-consent');
        if(m.journal&&!config.journal)return fail('journal');
        if(!prepareSpeech())return;
        wake='arming';send('warming',{wake:true});bootKws();
      }catch{fail('engine-start')}
    }
    function validMemory(m){
      if(!['historyScope','memory','journal'].some(key=>Object.hasOwn(m,key)))return true;
      return m.historyScope===VOICE_HISTORY_SCOPE&&m.memory===true&&m.mode==='model'&&m.consent===true&&
        (!Object.hasOwn(m,'journal')||m.journal===true)&&(!Object.hasOwn(m,'history')||m.history===false);
    }
    function prepareSpeech(){
      // Do not load voice assets at plugin registration or on an unauthorized request.
      // Manual/wake setup must fail before starting workers if pronunciation is unavailable.
      try{englishWords=loadEnglishWords();return true}
      catch{fail('tts-dictionary');return false}
    }
    function start(m){
      receivedStart=true;clearTimeout(early);
      if(!validMemory(m))return fail('dsh-history-consent');
      if(m.memory&&!configureSession)return fail('protocol');
      try{
        if(configureSession)config=configureSession(m);
        else{
          const key=typeof m.key==='string'?m.key.trim():'';
          if(key.length>250||/[\x00-\x20\x7F]/u.test(key))return fail('model-config');
          config=configure(key);
        }
        const invalid=config.health();if(invalid)return fail(invalid);
        if(m.memory&&!config.memory)return fail('dsh-consent');
        if(m.journal&&!config.journal)return fail('journal');
        if(!prepareSpeech())return;
        if(!config.memory&&m.history!==false)history=createHistory(config.history);
        send('warming',{model:config.model});
        bootTimer=later(()=>fail('engine-timeout'),startupMs);
        const aid=++asrGeneration,tid=++ttsGeneration;
        asr=startAsr(aid);
        tts=startWorker(config.tts,e=>{if(tid===ttsGeneration)onTts(e)},e=>{if(tid===ttsGeneration)fail(e)});
      }catch{fail('engine-start')}
    }
    ws.on('message',(buf,isBinary)=>{
      if(closed)return;
      if(isBinary){
        if(!ready||buf.length!==1024)return fail('protocol');
        if(wake==='rearming'||pendingCue!==null)return;
        if(wake==='standby'){
          if(Date.now()<wakeMuteUntil)return;
          ++frames;
          if(!config.route){
            ring.push({id:frames,buf:Buffer.from(buf)});
            if(ring.length>100)ring.shift();  // 3.2 s, only for local dialogue.
          }
          if(!kws?.send({pcm:buf.toString('base64')}))return fail('wake-engine');
          return;
        }
        if(modelGate&&!modelGate.open){
          let squares=0;
          for(let i=0;i<buf.length;i+=2){const sample=buf.readInt16LE(i);squares+=sample*sample}
          modelGate.quiet=squares<=512*255*255?modelGate.quiet+1:0;
          if(modelGate.quiet>=modelGateFrames){
            modelGate.open=true;clearTimeout(gateTimer);
            if(cueEnabled)startCue();else{send('wake-open',{turn});maybeReady()}
          }
          return;
        }
        if(wake==='warming'&&!asrReady){
          if(replay.length>=250)return fail('engine-timeout');
          replay.push(Buffer.from(buf));return;
        }
        const packet={pcm:buf.toString('base64')};
        if(activity?.hasAudio||playing)packet.playing=true;
        if(!asr?.send(packet))fail('asr-engine');
        return;
      }
      let m;try{m=JSON.parse(buf.toString('utf8'))}catch{return fail('protocol')}
      if(!m||typeof m.t!=='string')return fail('protocol');
      if(protocol){
        if(m.epoch!==epoch)return;
        delete m.epoch;
      }else if(!receivedStart&&(m.t==='start'||m.t==='arm')&&m.protocol===wire.version){
        protocol=wire.version;delete m.protocol;send('hello',{protocol});
      }
      if(!receivedStart&&(m.t==='start'||m.t==='arm')&&Object.hasOwn(m,'pendingResume')){
        // Renderer-local cursor presence only; no project metadata or access capability.
        if(m.pendingResume!==true||m.mode!=='model'||m.consent!==true)return fail('protocol');
        retainPending();delete m.pendingResume;
      }
      if(!receivedStart&&(m.t==='start'||m.t==='arm')&&Object.hasOwn(m,'workManual')){
        if(m.t!=='start'||m.workManual!==true||m.mode!=='model'||m.consent!==true)return fail('protocol');
        inChatManualWork=true;delete m.workManual;
      }
      if(!receivedStart&&protocol&&m.duplex==='natural'&&
          (m.t==='start'||(m.t==='arm'&&m.mode==='model'&&m.consent===true))){
        requested=true;delete m.duplex;
      }
      if(m.t==='start'&&!receivedStart){start(m);return}
      if(m.t==='arm'&&!receivedStart){arm(m);return}
      if(m.t==='stop'){close();return}
      if(!ready)return fail('protocol');
      if(protocol&&m.t==='sense-pair-choice'){choosePair(m);return}
      if(m.t==='sleep'&&wake!=='off'){returnStandby();return}
      if(m.t==='cue-done'){
        if(Number.isSafeInteger(m.id)&&m.id===pendingCue)endCue(m.id);
        return;
      }
      if(m.t==='pending-reply'){
        // A reply cannot create a request, trigger navigation, or choose a model.
        if(pendingRequest&&m.id===pendingRequest.id&&m.turn===pendingRequest.turn)pendingRequest.accept(m);
        return;
      }
      if(protocol&&m.t==='playback-error'){
        if(m.turn===activity?.id&&m.playbackId===activity.playbackId)brokenTurn(activity,'playback-overload');
        else if(m.turn===playing?.id&&m.playbackId===playing.playbackId){
          const dropped=takePlaying();
          detachFollowUp(dropped);
          send('turn-error',{turn:dropped.id,playbackId:dropped.playbackId,code:'playback-overload'});
          standbyAfterSilence();
        }
        return;
      }
      if(m.t==='played'&&playing?.id===m.turn){
        if(playing.pendingId!==m.pendingId||(protocol&&playing.playbackId!==m.playbackId))return;
        if(performance.now()>=playing.playedBy){expirePlayback(playing);return}
        const completed=takePlaying();
        if(completed.pendingId&&!completed.work)retainPending();
        if(!completed.local){
          remember(completed);write('assistant',completed.text);
          if(completed.followUp&&!speech&&completed.id===turn){
            submitReviewed(completed.followUp);return;
          }
        }else if(completed.pendingId&&completed.more){
          void answer('',completed);return;
        }
        standbyAfterSilence();
      }else if(m.t==='interrupt'&&m.turn===turn&&barge.current&&barge.current.owner===(activity||playing)){
        barge.manual();
      }else if(m.t==='interrupt'&&m.turn===turn&&!speech&&(activity||playing)){
        clearPair();
        abort('手动打断上一轮');if(closed)return;
        ++turn;send('listening',{turn});standbyAfterSilence();
      }
    });
    function revokeModelRoute(){
      // A registered route's authorization belongs to the bound generation,
      // not to its displayed name or to whether this call remembers history.
      if(closed||!config?.route)return;
      // Do not deliberately drain already queued PCM/captions ahead of a
      // revocation notice. With an empty queue keep the route-specific notice.
      if(ws.bufferedAmount>0){close();return}
      fail(wake==='off'?'dsh-route':'dsh-wake-route');
    }
    return {socket:ws,close,revokeModelRoute};
  }
  return {upgrade,active:()=>!!owner,revokeModelRoute(){owner?.revokeModelRoute()},dispose(){disposed=true;owner?.close();wss.close()}};
}

export function registerVoiceHost(webServer,options={}){
  if(typeof webServer?.registerUpgrade!=='function')throw Error('DSH has no local WebSocket routes');
  const service=makeVoiceService(options), stops=[];
  const dispose=()=>{service.dispose();for(const off of stops.splice(0).reverse())try{off()}catch{}};
  try{
    const source=readFileSync(serverLink);
    stops.push(webServer.register({kind:'exact',path:LIVE+'/input.js',auth:'required',handler(req,res,peer){
      if(!localOwner(req,peer)){res.writeHead(403);res.end();return}
      if(!['GET','HEAD'].includes(req.method)){res.writeHead(405);res.end();return}
      res.writeHead(200,{'Content-Type':'text/javascript; charset=utf-8','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'});
      res.end(req.method==='HEAD'?undefined:source);
    }}));
    stops.push(webServer.registerUpgrade({path:LIVE+'/call',auth:'required',handler:service.upgrade}));
    return {service,dispose};
  }catch(e){dispose();throw e}
}
