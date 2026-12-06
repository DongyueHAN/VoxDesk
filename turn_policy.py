"""Causal B/single/fixed policy; no labels, horizons or future audio."""
class State:
    def __init__(self,cfg):
        self.cfg=cfg;self.start=None;self.since=None;self.epoch=0;self.text='';self.tv=0;self.t=0;self.valid=False
        self.first=None;self.scores={};self.issued=set();self.voice=False
    def observe(self,t,voice,text):
        self.t=t;self.voice=voice
        if text!=self.text:self.tv+=1;self.text=text
        if voice:
            if self.since is not None:self.epoch+=1
            self.since=None;self.scores={};self.issued=set()
            if self.start is None:self.start=max(0,t-132)
        elif self.start is not None and self.since is None:self.since=t
        if self.since is not None:self.valid |= self.since+100-self.start>=250
    @property
    def silence(self):return 0 if self.since is None else self.t-self.since
    @property
    def eligible(self):return self.valid and not self.voice and bool(self.text.strip()) and self.since is not None
    def commit(self,wall,reason):
        if self.first is not None or not self.eligible:return
        self.first=dict(audio_cutoff_ms=self.t,decision_elapsed_ms=wall,text=self.text,text_version=self.tv,
            speech_epoch=self.epoch,silence_ms=self.silence,reason=reason,scores={str(k):v for k,v in self.scores.items()})
    def fixed(self,wall):
        if not self.eligible:return
        if self.cfg['kind']=='fixed' and self.silence>=self.cfg['wait_ms']:self.commit(wall,'fixed_silence')
        elif self.cfg['kind']!='fixed' and self.silence>=2400:self.commit(wall,'fallback_2400')
    def candidate(self):
        if self.first is not None or not self.eligible or self.cfg['kind']=='fixed':return None
        offsets=[192,384,608] if self.cfg['kind']=='trend' else [608]
        if self.silence in offsets and self.silence not in self.issued:
            self.issued.add(self.silence);return self.silence
        return None
    def accept(self,result,wall):
        if self.first is not None:return 'after_submit_discard'
        if result['epoch']!=self.epoch or self.voice or self.since is None:return 'stale_epoch_discard'
        if not self.eligible:return 'current_ineligible_discard'
        self.scores[result['offset']]=dict(score=result['score'],ready_elapsed_ms=result['ready_elapsed_ms'],consumed_elapsed_ms=wall,
            audio_cutoff_ms=result['audio_cutoff_ms'],job_id=result['job_id'])
        if self.cfg['kind']=='single':
            passed=608 in self.scores and self.scores[608]['score']>=.5
        else:
            passed=all(k in self.scores and self.scores[k]['score']>=.5 for k in (192,384,608))
            passed=passed and self.scores[608]['score']-self.scores[192]['score']>=0
        if passed:self.commit(wall,'three_score_persistence_nonnegative_delta' if self.cfg['kind']=='trend' else 'single_608_score')
        return 'model_submit' if passed else 'score_stored_no_submit'
