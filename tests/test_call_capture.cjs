const test = require('node:test');
const assert = require('node:assert/strict');
const {Capture, zipFiles} = require('../static/call-capture.js');
const build = 'a'.repeat(64);
function setup() {
  let now = 0;
  const r = new Capture({id: 'call-1', tester: 'T03', policy: 'frozenB', clock: () => now++});
  assert.equal(r.ready({capture_build: build, endpoint_policy: 'frozenB'}), true);
  const audio = (x, muted = false) => r.pcm(Int16Array.from(x), muted);
  const decision = (turn_id, cutoff_sample, text_at_decision) =>
    r.server({t:'capture_event', kind:'endpoint_commit', turn_id, cutoff_sample, text_at_decision, server_mono_ms:5});
  const load = files => Object.fromEntries(files.map(f => [f.name, f.bytes]));
  const read = bytes => JSON.parse(new TextDecoder().decode(bytes));
  const pcm = bytes => [...new Int16Array(bytes.buffer, 44)];
  return {r, audio, decision, load, read, pcm};
}

test('delayed bookmark maps to a prior round; contiguous PCM and separately labelled unspoken intent', () => {
  const {r,audio,decision,load,read,pcm} = setup();
  audio([10, 11, 12, 13]);
  decision('A', 3, '周五的');
  audio([14, 15, 16, 17]);
  decision('B', 7, '下午三点');
  audio([91, 92], true);
  const id = r.mark();
  r.finish('hangup');
  r.label('A','unfinished','加上下午三点以后的条件',id);
  assert.throws(() => r.label('B','changed','',id), /已分配/);
  const files = load(r.files()), manifest = read(files['manifest.json']);
  assert.equal(manifest.bookmarks[0].mic_sample,10);
  assert.equal(manifest.turns[0].turn_id,'A');
  assert.deepEqual(manifest.turns.map(t=>[t.start_sample,t.end_sample]), [[0,3],[3,7],[7,10]]);
  assert.equal(manifest.turns[0].decision_text,'周五的');
  assert.equal(manifest.turns[0].feedback.intended_utterance,'加上下午三点以后的条件');
  assert.equal(manifest.turns[1].feedback,null);
  assert.equal(manifest.turns[2].status,'uncommitted_tail');
  assert.deepEqual(pcm(files['turn-001.wav']), [10,11,12]);
  assert.deepEqual(pcm(files['turn-002.wav']), [13,14,15,16]);
  assert.deepEqual(pcm(files['turn-003.wav']), [17,0,0]);
});

test('invalid boundary is never invented; exclude destroys WAV and related text in export', () => {
  const {r,audio,decision,load,read,pcm} = setup();
  audio([1,2,3,4]); decision('A',2,'删除我'); decision('bad',200,'未覆盖');
  r.server({t:'asr',turn_id:'A',text:'删除我ASR'});
  r.event('audio_scheduled',{reply_id:'A',sid:1});
  r.finish('disconnect');
  r.label('A','unfinished','删除我补写');
  r.omit('A');
  assert.throws(() => r.wav(r.rows()[0]), /已删除/);
  const files = load(r.files()), manifest = read(files['manifest.json']);
  assert.equal(manifest.turns[0].audio,null);
  assert.equal(manifest.turns[0].status,'omitted_by_tester');
  assert.equal(manifest.end_reason,'disconnect');
  assert.equal(files['turn-001.wav'],undefined);
  assert.deepEqual(pcm(files['turn-002.wav']),[3,4]);
  assert.doesNotMatch(new TextDecoder().decode(files['events.jsonl']),/删除我/);
  assert.doesNotMatch(JSON.stringify(manifest),/删除我/);
  r.dispose();
  assert.equal(r.samples, 0);
});

test('capture cannot collect before opt-in readiness or after stopping', () => {
  const r = new Capture({id:'call-2', tester:'T04', policy:'segmenter', clock:()=>0});
  r.pcm(Int16Array.of(9),false);
  assert.equal(r.ready({capture_build:build, endpoint_policy:'frozenB'}),false);
  assert.equal(r.samples,0);
  assert.equal(r.ready({capture_build:build, endpoint_policy:'segmenter'}),true);
  r.pcm(Int16Array.of(8),false);
  r.finish('tester_stopped');
  r.pcm(Int16Array.of(7),false);
  assert.equal(r.samples,1);
  assert.throws(() => r.label('A','unfinished','', 'mark-1'),/请选/);
  const out = r.files();
  assert.equal(out.at(-1).name,'manifest.json');
});

test('ZIP has ZIP local and end records',async () => {
  const bytes = new Uint8Array(await zipFiles([{name:'manifest.json',bytes:Uint8Array.of(123,125)}]).arrayBuffer());
  const v = new DataView(bytes.buffer);
  assert.equal(v.getUint32(0,true),0x04034b50);
  assert.equal(v.getUint32(bytes.length-22,true),0x06054b50);
  assert.equal(v.getUint16(bytes.length-12,true),1);
});

test('late bookmark keeps its non-audio metadata when its click interval is excluded', () => {
  const {r,audio,decision,load,read} = setup();
  audio([1,2,3]); decision('A',3,'周五');
  audio([4,5]); const bookmark = r.mark();
  audio([6,7]); decision('B',7,'续说');
  r.finish('hangup');
  r.label('A','unfinished','三点以后',bookmark);
  r.omit('B');
  const files = load(r.files()), manifest = read(files['manifest.json']);
  assert.equal(manifest.turns[0].feedback.bookmark_id,bookmark);
  assert.equal(manifest.bookmarks[0].id,bookmark);
  assert.equal(manifest.turns[1].audio,null);
  assert.match(new TextDecoder().decode(files['events.jsonl']), /"bookmark_id":"mark-1"/);
});
