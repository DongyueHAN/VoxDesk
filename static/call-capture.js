/* Browser-only team test capture; no network or persistent browser storage. */
(function () {
  'use strict';
  const SR = 16000;
  const MAX_SAMPLES = SR * 610;
  const BUILD = /^[0-9a-f]{64}$/;
  const LABELS = Object.freeze({
    unfinished: '我还没说完',
    changed: '我后来改口或插话',
    playback: '旧回复没停／播放异常',
    unsure: '不确定',
    normal: '正常对照',
  });
  const cleanId = s => typeof s === 'string' && /^[A-Za-z0-9:_-]{1,80}$/.test(s) ? s : null;

  class Capture {
    constructor({id, tester, policy, clock = () => performance.now()}) {
      if (!cleanId(id) || !/^[A-Za-z0-9_-]{1,24}$/.test(tester)) throw Error('请填写测试员代号');
      this.id = id; this.tester = tester; this.policy = policy; this.clock = clock;
      this.origin = clock(); this.started = new Date().toISOString();
      this.chunks = []; this.samples = 0; this.events = []; this.bookmarks = [];
      this.deleted = new Set(); this.notes = new Map();
      this.build = null; this.closed = false; this.exported = false;
      this.event('capture_armed');
    }
    event(type, fields = {}) {
      if (this.closed) return;
      this.events.push({type, client_mono_ms: Math.round((this.clock() - this.origin) * 1000) / 1000,
        mic_sample: this.samples, ...fields});
    }
    ready(msg) {
      if (BUILD.test(msg.capture_build || '') && msg.endpoint_policy === this.policy) {
        this.build = msg.capture_build;
        this.event('server_ready');
        return true;
      }
      return false;
    }
    pcm(pcm, muted) {
      if (!this.build || this.closed || this.samples >= MAX_SAMPLES || !pcm.length) return;
      const count = Math.min(pcm.length, MAX_SAMPLES - this.samples);
      const data = muted ? new Int16Array(count) : Int16Array.from(pcm.subarray(0, count));
      this.chunks.push({start: this.samples, data});
      this.samples += count;
      if (this.samples === MAX_SAMPLES) this.event('capture_limit');
    }
    server(msg) {
      if (msg.t === 'capture_event') {
        const kinds = ['endpoint_commit', 'monitor_vad', 'reply_start', 'turn_outcome', 'barge'];
        if (!kinds.includes(msg.kind)) return;
        const f = {};
        for (const k of ['server_mono_ms','decision_server_mono_ms','turn_decision_elapsed_ms','cutoff_sample','segment_start_sample','segment_end_sample']) {
          if (Number.isFinite(msg[k])) f[k] = msg[k];
        }
        for (const k of ['turn_id','reply_id','reason','status']) {
          if (msg[k] === null || cleanId(msg[k])) f[k] = msg[k];
        }
        if (typeof msg.active === 'boolean') f.active = msg.active;
        if (msg.text_at_decision === null || typeof msg.text_at_decision === 'string') {
          f.text_at_decision = typeof msg.text_at_decision === 'string' ? msg.text_at_decision.slice(0, 2500) : null;
        }
        this.event(msg.kind, f);
      } else if (msg.t === 'asr' && cleanId(msg.turn_id)) {
        this.event('asr_display', {turn_id: msg.turn_id,
          text: String(msg.text || '').slice(0, 2500)});
      } else if (msg.t === 'error') {
        this.event('call_error', {code: cleanId(msg.code), turn_id: cleanId(msg.turn_id)});
      }
    }
    mark() {
      const mark = {id: 'mark-' + (this.bookmarks.length + 1), mic_sample: this.samples,
        client_mono_ms: Math.round((this.clock() - this.origin) * 1000) / 1000};
      this.bookmarks.push(mark);
      this.event('bookmark', {bookmark_id: mark.id});
      return mark.id;
    }
    finish(reason) {
      if (this.closed) return;
      this.event('capture_end', {reason});
      this.closed = true;
      this.endReason = reason;
    }
    rows() {
      const rows = [];
      const commits = this.events.filter(e => e.type === 'endpoint_commit');
      let last = 0;
      for (const e of commits) {
        if (!cleanId(e.turn_id) || !Number.isInteger(e.cutoff_sample) ||
            e.cutoff_sample <= last || e.cutoff_sample > this.samples ||
            rows.some(r => r.turn_id === e.turn_id)) continue;
        rows.push({id: e.turn_id, turn_id: e.turn_id, start_sample: last, end_sample: e.cutoff_sample,
          status: 'endpoint_commit', decision_text: e.text_at_decision ?? null});
        last = e.cutoff_sample;
      }
      if (last < this.samples) rows.push({id: 'uncommitted-tail', turn_id: null,
        start_sample: last, end_sample: this.samples, status: 'uncommitted_tail', decision_text: null});
      const asr = new Map(), status = new Map();
      for (const e of this.events) {
        if (e.type === 'asr_display') asr.set(e.turn_id, e.text);
        if (e.type === 'turn_outcome') status.set(e.turn_id, e.status);
      }
      return rows.map((r, i) => ({...r, index: i + 1, display_asr: asr.get(r.turn_id) ?? null,
        reply_status: status.get(r.turn_id) ?? null,
        audio: this.deleted.has(r.id) ? null : 'turn-' + String(i + 1).padStart(3, '0') + '.wav'}));
    }
    label(id, tag, text, bookmarkId) {
      const row = this.rows().find(r => r.id === id);
      if (!row || !row.audio || !Object.hasOwn(LABELS, tag)) throw Error('请选一轮和一个标签');
      if (bookmarkId && !this.bookmarks.some(b => b.id === bookmarkId)) throw Error('书签不属于这通测试');
      if (bookmarkId && [...this.notes.entries()].some(([other, n]) => other !== id && n.bookmark_id === bookmarkId)) {
        throw Error('这枚书签已分配，请先改掉原轮次的标注');
      }
      this.notes.set(id, {tag, intended_utterance: tag === 'unfinished' ? String(text || '').trim().slice(0, 1000) || null : null,
        bookmark_id: bookmarkId || null, provenance: 'tester_self_report'});
      this.exported = false;
    }
    omit(id) {
      const row = this.rows().find(r => r.id === id);
      if (!row || this.deleted.has(id)) return;
      for (const c of this.chunks) {
        const a = Math.max(row.start_sample, c.start) - c.start;
        const b = Math.min(row.end_sample, c.start + c.data.length) - c.start;
        if (b > a) c.data.fill(0, a, b);
      }
      if (row.turn_id) {
        for (const e of this.events) {
          if (e.turn_id === row.turn_id || e.reply_id === row.turn_id) {
            delete e.text; delete e.text_at_decision;
          }
        }
      }
      this.deleted.add(id);
      this.notes.delete(id);
      this.exported = false;
    }
    wav(row) {
      if (this.deleted.has(row.id)) throw Error('这段已删除');
      const count = row.end_sample - row.start_sample;
      const out = new Uint8Array(44 + count * 2);
      const v = new DataView(out.buffer);
      out.set([82,73,70,70]);
      v.setUint32(4, out.length - 8, true); out.set([87,65,86,69,102,109,116,32], 8);
      v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
      v.setUint32(24, SR, true); v.setUint32(28, SR * 2, true);
      v.setUint16(32, 2, true); v.setUint16(34, 16, true); out.set([100,97,116,97], 36);
      v.setUint32(40, count * 2, true);
      for (const c of this.chunks) {
        const a = Math.max(row.start_sample, c.start);
        const b = Math.min(row.end_sample, c.start + c.data.length);
        for (let i = a; i < b; i++) v.setInt16(44 + (i - row.start_sample) * 2, c.data[i - c.start], true);
      }
      return out;
    }
    files() {
      if (!this.closed || !this.build || !this.samples) throw Error('没有可导出的测试录音');
      const internal = this.rows();
      const deletedIds = new Set(internal.filter(r => !r.audio && r.turn_id).map(r => r.turn_id));
      const omitted = internal.filter(r => !r.audio);
      const rows = internal.map(r => {
        const {id, decision_text, display_asr, ...out} = r;
        return {...out, ...(r.audio ? {decision_text, display_asr, feedback: this.notes.get(id) || null}
          : {status: 'omitted_by_tester', reply_status: null})};
      });
      const keptLinks = new Set(rows.map(r => r.feedback?.bookmark_id).filter(Boolean));
      const keptBookmarks = this.bookmarks.filter(b => keptLinks.has(b.id) ||
        !omitted.some(r => b.mic_sample >= r.start_sample && b.mic_sample < r.end_sample));
      const keptBookmarkIds = new Set(keptBookmarks.map(b => b.id));
      const allowed = this.events.filter(e => e.type === 'bookmark' ? keptBookmarkIds.has(e.bookmark_id) :
        !deletedIds.has(e.turn_id) && !deletedIds.has(e.reply_id) &&
        !omitted.some(r => {
          const sample = e.cutoff_sample ?? e.mic_sample;
          return sample >= r.start_sample && sample < r.end_sample;
        }));
      const manifest = {
        schema: 'voxdesk-call-capture-v1', call_id: this.id, tester_code: this.tester,
        started_utc: this.started, build_sha256: this.build, endpoint_policy: this.policy,
        sample_rate_hz: SR, channels: 1, recording: 'mic_pcm16_as_sent_with_mute',
        source_sample_count: this.samples, end_reason: this.endReason,
        reached_capture_limit: this.samples === MAX_SAMPLES,
        clocks: {mic_sample: 'zero_based_pcm_sample; WAV ranges are half-open',
          client_mono_ms: 'browser monotonic time relative to test start',
          server_mono_ms: 'capture observer event time relative to server call start',
          decision_server_mono_ms: 'online policy action in server call clock, when known',
          turn_decision_elapsed_ms: 'online policy action in turn-relative aligned clock',
          output_start_est_client_ms: 'optional Web Audio output timestamp estimate in client clock',
          scheduled_context_s: 'browser AudioContext scheduled time, not measured audible onset'},
        bookmarks: keptBookmarks,
        turns: rows,
      };
      const encode = new TextEncoder();
      const out = internal.filter(r => r.audio).map(r => ({name: r.audio, bytes: this.wav(r)}));
      out.push({name: 'events.jsonl', bytes: encode.encode(allowed.map(e => JSON.stringify(e)).join('\n') + '\n')});
      // Manifest is written last. Absent manifest means export did not complete.
      out.push({name: 'manifest.json', bytes: encode.encode(JSON.stringify(manifest, null, 2) + '\n')});
      return out;
    }
    dispose() {
      this.chunks.length = this.events.length = this.bookmarks.length = 0;
      this.samples = 0;
      this.notes.clear(); this.deleted.clear();
    }
  }

  function crc32(bytes) {
    let n = -1;
    for (const b of bytes) {
      n ^= b;
      for (let i = 0; i < 8; i++) n = (n >>> 1) ^ (0xedb88320 & -(n & 1));
    }
    return (n ^ -1) >>> 0;
  }
  function zipFiles(files) {
    const parts = [], central = [];
    let offset = 0, centralSize = 0;
    for (const {name, bytes} of files) {
      const filename = new TextEncoder().encode(name), crc = crc32(bytes);
      const local = new Uint8Array(30 + filename.length);
      const l = new DataView(local.buffer);
      l.setUint32(0, 0x04034b50, true); l.setUint16(4, 20, true);
      l.setUint16(12, 33, true); l.setUint32(14, crc, true);
      l.setUint32(18, bytes.length, true); l.setUint32(22, bytes.length, true);
      l.setUint16(26, filename.length, true); local.set(filename, 30);
      const dir = new Uint8Array(46 + filename.length), d = new DataView(dir.buffer);
      d.setUint32(0, 0x02014b50, true); d.setUint16(4, 20, true); d.setUint16(6, 20, true);
      d.setUint16(14, 33, true); d.setUint32(16, crc, true);
      d.setUint32(20, bytes.length, true); d.setUint32(24, bytes.length, true);
      d.setUint16(28, filename.length, true); d.setUint32(42, offset, true); dir.set(filename, 46);
      parts.push(local, bytes); central.push(dir);
      offset += local.length + bytes.length; centralSize += dir.length;
    }
    const end = new Uint8Array(22), e = new DataView(end.buffer);
    e.setUint32(0, 0x06054b50, true); e.setUint16(8, files.length, true);
    e.setUint16(10, files.length, true); e.setUint32(12, centralSize, true); e.setUint32(16, offset, true);
    return new Blob([...parts, ...central, end], {type: 'application/zip'});
  }
  const api = {Capture, LABELS, zipFiles};
  if (typeof module !== 'undefined') module.exports = api;
  if (typeof window !== 'undefined') window.VoxCallCapture = api;
})();
