import {randomUUID} from 'node:crypto';
import {fitsVoiceText} from '../text-budget.mjs';
import {acceptsNewHistoryText} from '../history-v1.mjs';
import {content,holdMs,related} from './continuation.mjs';
import {stopCommand} from './interruption.mjs';

// One pending draft and at most two unresolved finals per owner socket.
// Routing, history and cancellation authority stay with the host.
export function turnController(ctx){
  const {planInput,send,answer,beginCapture,later,natural}=ctx;
  let draft=null,pair=null;
  function dropDraft(review=false){
    const prev=draft;draft=null;clearTimeout(prev?.timer);
    if(prev&&review)send('sense-review',{turn:ctx.turn,text:prev.text});
    return prev;
  }
  function commitInput(text){
    send('heard',{turn:ctx.turn,text});
    void answer(text);
  }
  function assemble(text,prior=null,quiet=700,interrupting=false,count=1){
    const prev=dropDraft();
    if(prev){
      if(related(prev.text,text)&&safePair([prev.text,text])){
        text=combined([prev.text,text]);count+=prev.count;
      }else{
        if(safePair([prev.text,text])){
          pair={ids:[],parts:[prev.text,text]};
          offerPair(pair);
          send('listening',{turn:ctx.turn});
        }else{
          send('sense-review',{turn:ctx.turn,text:prev.text});
          send('sense-review',{turn:ctx.turn,text});
          send('listening',{turn:ctx.turn});
        }
        return;
      }
    }else if(prior&&related(prior,text,true)){
      if(safePair([prior,text])){
        text=combined([prior,text]);count=2;
      }else if(ordinary(text)){
        send('sense-review',{turn:ctx.turn,text});send('listening',{turn:ctx.turn});return;
      }
    }
    const ms=!interrupting&&count<6&&ordinary(text)?holdMs(text,quiet,count):0;

    if(!ms){commitInput(text);return}
    const item=draft={text,count,turn:ctx.turn};
    item.timer=later(()=>{
      if(ctx.closed||draft!==item||ctx.speech||ctx.turn!==item.turn)return;
      dropDraft();commitInput(text);
    },ms);
  }
  // One bounded proposal per connection. The client can choose an action,
  // never supply or edit ASR text. Untrusted boundaries stay copy-only.

  function clearPair(keep=true){
    const p=pair;
    if(!p)return;
    pair=null;clearTimeout(p.timer);
    if(p.token)send('sense-pair-end',{id:p.token,turn:ctx.turn});
    if(keep)for(const text of p.parts)if(text)send('sense-review',{turn:ctx.turn,text});
  }
  function ordinary(text){
    return !!text&&fitsVoiceText(text)&&!stopCommand(text)&&!planInput(text).local&&
      (!ctx.journal||acceptsNewHistoryText(text));
  }
  function combined([a,b]){
    return a+(/[\p{P}]$/u.test(a)?'':'，')+b;
  }
  function collectPair(id,text){
    const p=pair;
    if(!p?.ids.includes(id))return false;
    p.parts[p.ids.indexOf(id)]=text;
    if(!p.parts.every(Boolean))return true;
    if(!safePair(p.parts)||ctx.speech){
      dropDraft(true);clearPair();return true;
    }
    if(natural()&&related(...p.parts)){
      clearPair(false);
      if(ctx.busy)beginCapture({senseId:id});
      if(!ctx.closed)assemble(combined(p.parts),null,700,false,2);
      return true;
    }
    dropDraft(true);offerPair(p);return true;
  }
  function offerPair(p){
    p.token=randomUUID();p.turn=ctx.turn;p.until=performance.now()+25000;
    p.timer=later(()=>{if(pair===p)clearPair()},25000);

    send('sense-pair',{turn:ctx.turn,id:p.token,parts:p.parts});
  }
  function safePair(parts){
    // Check both sides of the boundary and the unpunctuated join too,
    // so e.g. “日” + “报” cannot be disguised by a separator.
    if(!parts.every(ordinary)||!ordinary(combined(parts))||!ordinary(parts.join('').replace(/[\p{P}\s]/gu,'')))return false;
    if(!natural())return true;
    // Check the same filler-free boundary that the continuation policy sees.
    const views=parts.map(s=>content(s)||s);
    return views.every(ordinary)&&ordinary(views.join(''));
  }
  function submitReviewed(text,followUp=null){
    if(!ordinary(text)){send('sense-review',{turn:ctx.turn,text});return}
    beginCapture({});
    if(ctx.closed)return;
    send('heard',{turn:ctx.turn,text});
    void answer(text,null,followUp);
  }
  function choosePair(m){
    const p=pair;
    if(!p?.token||m.id!==p.token||m.turn!==p.turn||Object.keys(m).length!==4||
      !['merge','split','discard'].includes(m.action))return;
    const joined=combined(p.parts);
    if(ctx.speech||ctx.turn!==p.turn||performance.now()>=p.until||!safePair(p.parts)){clearPair();return}
    clearPair(false);

    if(m.action==='merge')submitReviewed(joined);
    if(m.action==='split')submitReviewed(...p.parts);
  }
  function detachFollowUp(h){
    if(h?.followUp){
      const text=h.followUp;h.followUp=null;
      send('sense-review',{turn:ctx.turn,text});
    }
  }

  return {dropDraft,commitInput,assemble,clearPair,collectPair,submitReviewed,choosePair,detachFollowUp,
    get pending(){return !!pair},
    contains:id=>pair?.ids.includes(id),
    cross(previous,id){pair={ids:[previous,id],parts:[null,null]}},
    hold(){clearTimeout(draft?.timer)},
    reset(){dropDraft(true);clearPair()}
  };
}
