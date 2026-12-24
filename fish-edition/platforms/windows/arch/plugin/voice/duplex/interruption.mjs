import {acceptsNewHistoryText} from '../history-v1.mjs';

// Keep the preview and final control vocabulary identical. A classifier
// "stop" on a longer question does not imply a playback command.
export function stopCommand(text){
  return typeof text==='string'&&/^(停|先停|暂停|停下|别说了|等一下|停止|停一下|停止播报)$/u.test(
    text.replace(/[\s，,。！？!?、…~～]/gu,''));
}

// The acoustic detector only proposes speech. This policy also owns the final.
export const compact=text=>(text||'').replace(/[\s，,。！？!?、…~～]/g,'')
export function classifyOverlap({phase,text,voicedMs,rms,question}){
  const word=compact(text)
  if(phase==='empty')return 'ignore'
  if(phase==='speech')return 'pending'
  if(!word)return phase==='final'?'ignore':'pending'
  if(/^(停|等一|等一下|暂停|停止播报|别说了|先停|停一下)$/.test(word))return 'stop'
  if(/^(嗯+|恩+|对+|噢+|哦+|啊+|好(的)?|没错|是的|知道了|明白了|嗯好|嗯对)$/.test(word)){
    return question&&phase==='final'?'stop':'backchannel'
  }
  if(/^(咳+|咳嗽|呃+|唔+|哼+|嘶+)$/.test(word) ||
      (voicedMs<192 && rms<0.007 && word.length===1))return 'ignore'
  if(!question&&word.length===1&&voicedMs<=352)return 'ignore'
  if(phase==='final')return 'stop'
  // Never irreversibly cut a spoken "嗯…" on a single unstable character.
  if(word.length>=3&&(voicedMs==null||voicedMs>=256))return 'stop'
  if(voicedMs>=512&&rms>=.009&&!/^[嗯哦啊唔恩呃]+$/.test(word))return 'stop'
  return 'pending'
}

// All decisions are scoped to the same playback owner. Only the host may
// abort a task or dispatch a question.
export function interruptionController(ctx){
  const {send,later,pump,settle,beginCapture,planInput}=ctx;
  let candidate=null,earlyStop=null;
  function gain(soft){
    if(!candidate||candidate.soft===soft)return;
    const {owner}=candidate;
    candidate.soft=soft;
    send('gain',{turn:owner.id,playbackId:owner.playbackId,soft,pause:true});
    if(!soft)queueMicrotask(pump);
  }
  function clearCandidate(cancel=false){
    clearTimeout(candidate?.timer);
    if(!cancel)gain(false);
    candidate=null;
  }
  function overlapDecision(e){
    const c=candidate;
    if(!c||c.id!==e.senseId)return;
    const final=e.t==='final';
    if(!final)c.features={rms:e.rms,voicedMs:e.voicedMs,partial:e.text};
    const word=typeof e.text==='string'?e.text.trim():'';
    // A very short CJK fragment may acquire an unrelated Latin prefix
    // during offline decoding. Preserve explicit stop commands.
    const conflict=final && c.features?.voicedMs<=160 &&
      /^[a-z]+\p{Script=Han}$/iu.test(word) && !word.endsWith('停') &&
      c.features.partial===word.slice(-1);
    const question=c.owner.modelDone&&/[？?]$/.test(c.owner.text.trim());
    const control=stopCommand(word);
    const owner=ctx.owner;
    const choice=(owner&&owner!==c.owner)||conflict?'ignore':control?'stop':
      classifyOverlap({...c.features,phase:e.t,text:word,question});
    if(choice==='stop'){
      if(!control){
        // A partial can still be revised to an acknowledgement. Keep the
        // same WebAudio sources and abort only on an admissible final.
        if(!final){
          clearTimeout(c.timer);gain(true);
          c.timer=later(()=>gain(false),4200);
          return false;
        }
        const plan=planInput(word);
        if(plan.echo||(!plan.local&&ctx.journal&&!acceptsNewHistoryText(word))){
          if(!plan.echo){
            send('sense-review',{turn:ctx.turn,text:word});
            send('notice',{code:'voice-history-v1-limit'});
          }
          clearCandidate();settle();return false;
        }
      }
      if(!final)earlyStop={id:c.id,question};
      clearCandidate(true);
      beginCapture(e);
      return true;
    }
    if(final)gain(false);
    if(final){clearCandidate();settle()}
    return false;
  }

  return {clearCandidate,overlapDecision,
    restore(){clearTimeout(candidate?.timer);gain(false)},
    get current(){return candidate},
    get earlyStop(){return earlyStop},
    reset(){clearCandidate();earlyStop=null},
    start(owner,prior,id){
      candidate={owner,prior,id,soft:false,timer:later(()=>gain(false),4200)};
      gain(true);
    },
    manual(){
      earlyStop={id:candidate.id,question:false};
      clearCandidate(true);
      beginCapture({senseId:earlyStop.id});
    }
  };
}
