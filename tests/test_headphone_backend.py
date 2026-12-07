"""Causal onset, long listening, full-frame continuity and response history."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import time
import unittest
import threading
import json
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
from auto_turn import Turn, HEADPHONE_IDLE_MS, UTTERANCE_MS
from events import EventStore
from providers import Reply
from store import ConversationStore, ChatNotFound, ChatLimit
from voice_app import VoiceApp

class Session:
    def __init__(self): self.frames=[]; self.closed=False
    def accept_frame(self, raw): self.frames.append(raw); return '完整插话'
    def close(self): self.closed=True
class VAD:
    def prob(self, audio): return float(audio[0] > 0)
class Clock:
    now=10.0
    def __call__(self): return self.now

class HeadphoneInputTests(unittest.TestCase):
    def setUp(self): self.pool=ThreadPoolExecutor(max_workers=1); self.turns=[]
    def tearDown(self):
        for t in self.turns: t.cancel(); t.thread.join(2)
        self.pool.shutdown()
    def make(self):
        clock=Clock(); session=Session()
        turn=Turn('fixed1376',session,VAD(),self.pool,capture_mode='headphone',
                  playback_ref={'conversation_id':'c','response_id':'r'},clock=clock)
        self.turns.append(turn);return turn,session,clock
    def feed(self, t, clock, values):
        sent=[]
        for v in values:
            seq=t.received+1;clock.now=10+seq*.032
            raw=np.full(512,v,dtype='<i2').tobytes();sent.append(raw)
            t.feed(raw,seq,seq*32)
            deadline=time.perf_counter()+1
            while t.processed<seq and t.phase=='listening' and time.perf_counter()<deadline:time.sleep(.0002)
            if t.phase!='listening':break
        return sent
    def test_over_30s_listening_same_stream_first_samples_and_unique_submit(self):
        t,s,c=self.make(); expected=self.feed(t,c,[0]*1100)
        self.assertEqual(t.phase,'listening');self.assertIsNone(t.policy.first)
        expected+=self.feed(t,c,[1000,2000,3000,4000]*4)
        onset=t.snapshot()['speech_started']
        self.assertEqual(onset['audio_onset_ms'],35200)
        self.assertEqual(onset['confirmed_audio_ms'],35296)
        self.assertEqual(onset['playback_ref']['response_id'],'r')
        expected+=self.feed(t,c,[0]*44)
        self.assertEqual(t.phase,'submitted');t.thread.join(1)
        self.assertEqual(s.frames,expected);self.assertTrue(s.closed)
        self.assertEqual(sum(e['type']=='speech_started' for e in t.events),1)
        first=t.claim();self.assertEqual(first['text'],'完整插话')
        self.assertEqual(first['silence_ms'],1376)
        with self.assertRaises(ValueError):t.claim()
    def test_short_spikes_do_not_stop_or_submit_and_text_is_not_onset(self):
        t,s,c=self.make();self.feed(t,c,([1000,1000,0]+[0]*80)*2)
        self.assertIsNone(t.speech_started);self.assertIsNone(t.policy.first)
        self.assertEqual(t.jobs,0)
        self.feed(t,c,[1000]*3)
        self.assertIsNotNone(t.speech_started);self.assertIsNone(t.policy.first)
    def test_budgets_are_independent_and_speech_cap_is_not_extended_by_pause(self):
        t,s,c=self.make()
        self.assertIsNone(t.budget_error(35000));self.assertEqual(t.budget_error(HEADPHONE_IDLE_MS),'capture_idle_limit')
        self.feed(t,c,[0]*1000+[1000]*3)
        onset=t.speech_started['audio_onset_ms']
        self.assertIsNone(t.budget_error(onset+UTTERANCE_MS-1))
        self.assertEqual(t.budget_error(onset+UTTERANCE_MS),'capture_utterance_limit')
    def test_event_trace_is_bounded_without_losing_explicit_onset(self):
        t,s,c=self.make();self.feed(t,c,[1000]*3)
        for i in range(800):t.event('test',n=i)
        snap=t.snapshot();self.assertEqual(len(snap['events']),512)
        self.assertGreater(snap['events_dropped'],0);self.assertIsNotNone(snap['speech_started'])
    def test_short_pause_and_resumed_speech_keep_stream_and_original_onset_budget(self):
        t,s,c=self.make();expected=self.feed(t,c,[1000]*8+[0]*25)
        onset=t.speech_started.copy();self.assertIsNone(t.policy.first)
        expected+=self.feed(t,c,[2000]*4+[0]*44);t.thread.join(1)
        self.assertEqual(t.phase,'submitted');self.assertEqual(s.frames,expected)
        self.assertEqual(t.speech_started,onset);self.assertEqual(t.policy.first['speech_epoch'],1)
        self.assertEqual(sum(e['type']=='speech_started' for e in t.events),1)

class HistoryFixture(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();base=Path(self.temp.name)
        self.store=ConversationStore(base/'chats',base/'archive')
        self.event_store=EventStore(base/'events.db')  # A1：事件旁路用临时库
        class LLM:
            def __init__(self):self.messages=[]
            def complete(self,messages,**kwargs):self.messages=messages;return Reply(text='完整的旧回答',model='fake')
        self.llm=LLM();self.app=VoiceApp(llm_provider=self.llm,event_store=self.event_store);self.app.store=self.store
    def tearDown(self):self.event_store.close();self.temp.cleanup()

class HistoryTests(HistoryFixture):
    def test_optional_id_exact_target_atomic_idempotent_and_context_annotation(self):
        first=self.app.chat(text='问题',speak=False,web=False,track_playback=True)
        chat=first['conversation_id'];rid=first['response_id']
        details=dict(position_s=.5,duration_s=8,reason='user_speech',run_id='run',client_received_ms=100,pause_issued_ms=101)
        mark=self.store.mark_playback_interrupted(chat,rid,'turn',details)
        self.assertEqual(self.store.mark_playback_interrupted(chat,rid,'turn',details),mark)
        self.assertEqual(self.store.get_response(chat,rid)['text'],'完整的旧回答')
        with self.assertRaises(ChatLimit):self.store.mark_playback_interrupted(chat,rid,'other',details)
        with self.assertRaises(ChatNotFound):self.store.mark_playback_interrupted(chat,'bad','turn',details)
        second=self.app.chat(conversation_id=chat,text='完整新请求',speak=False,web=False)
        assistant=next(m for m in self.llm.messages if m['role']=='assistant')
        self.assertIn('完整的旧回答',assistant['content']);self.assertIn('实际听到的位置未知',assistant['content'])
        self.assertNotIn('response_id',second)  # Legacy wire shape stays unchanged.
        self.assertEqual(len(self.store.get(chat)['messages']),4)
    def test_invalid_progress_does_not_mutate_history(self):
        first=self.app.chat(text='问题',speak=False,web=False,track_playback=True)
        for value in (float('nan'),None,{},[]):
            with self.assertRaises(ValueError):
                self.store.mark_playback_interrupted(first['conversation_id'],first['response_id'],'t',dict(position_s=value,reason='user_speech'))
        self.assertNotIn('playback',self.store.get_response(first['conversation_id'],first['response_id']))

class HttpTests(HistoryFixture):
    def setUp(self):
        super().setUp()
        import server
        self.first=self.app.chat(text='question',speak=False,web=False,track_playback=True)
        self.ref={'conversation_id':self.first['conversation_id'],'response_id':self.first['response_id']}
        self.turn=SimpleNamespace(id='test-turn',capture_mode='headphone',speech_started=None,playback_ref=self.ref)
        def get(turn_id):
            if turn_id!='test-turn':
                from auto_turn import TurnError
                raise TurnError('missing',404)
            return self.turn
        self.app.turns=SimpleNamespace(get=get)
        self.patch=patch.object(server,'app',return_value=self.app);self.patch.start()
        class QuietHandler(server.Handler):
            def log_message(self,*args):pass
        self.http=ThreadingHTTPServer(('127.0.0.1',0),QuietHandler)
        self.thread=threading.Thread(target=self.http.serve_forever,daemon=True);self.thread.start()
    def tearDown(self):
        self.http.shutdown();self.http.server_close();self.thread.join();self.patch.stop();super().tearDown()
    def post(self,path,body):
        request=urllib.request.Request(f'http://127.0.0.1:{self.http.server_port}{path}',data=json.dumps(body).encode(),headers={'Content-Type':'application/json'})
        try:
            with urllib.request.urlopen(request) as r:return r.status,json.load(r)
        except urllib.error.HTTPError as e:return e.code,json.load(e)
    def test_http_requires_exact_confirmed_turn_and_mark_is_idempotent(self):
        body=dict(**self.ref,turn_id='test-turn',reason='user_speech',position_s=.5)
        self.assertEqual(self.post('/api/playback/interrupted',body)[0],409)
        self.turn.speech_started={'audio_onset_ms':32}
        self.assertEqual(self.post('/api/playback/interrupted',dict(body,response_id='wrong'))[0],409)
        for field in ('position_s','duration_s','pause_issued_ms'):
            self.assertEqual(self.post('/api/playback/interrupted',dict(body,**{field:{}}))[0],400)
        code,result=self.post('/api/playback/interrupted',body);self.assertEqual(code,200)
        self.assertEqual(self.post('/api/playback/interrupted',body),(code,result))
        self.assertEqual(self.post('/api/playback/interrupted',dict(body,turn_id='missing'))[0],404)
    def test_http_rejects_invalid_playback_reference_before_opening_input(self):
        self.assertEqual(self.post('/api/turn/start',{'capture_mode':'single','playback_ref':self.ref})[0],400)
        self.assertEqual(self.post('/api/turn/start',{'capture_mode':'headphone','playback_ref':dict(self.ref,response_id='missing')})[0],404)

if __name__=='__main__':unittest.main()
