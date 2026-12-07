"use strict";

class ContinuousDialogue {
  constructor(options) {
    this.options = options;
    this.run = null;
    this.phase = "stopped";
    this.rounds = 0;
    this.policy = "fixed1376";
    this.mode = "standard";
    this.sequence = 0;
    this.events = [];
  }
  get active() { return this.run !== null; }
  get engaged() { return this.active || this.phase === "paused"; }
  setPhase(phase, message) {
    this.phase = phase;
    this.message = message;
    this.options.onState?.(this);
  }
  start(policy, mode = "standard") {
    return this.begin(policy, 0, mode);
  }
  resume() {
    return this.phase === "paused" && this.begin(this.policy, this.rounds, this.mode);
  }
  begin(policy, rounds, mode) {
    if (this.active || !this.options.canStart()) return false;
    this.policy = policy;
    this.rounds = rounds;
    this.mode = mode;
    this.options.stopPlayback();
    const run = { conversationId: this.options.conversationId() || "", seen: new Set(),
      runId: `${Date.now()}-${++this.sequence}`, operation: {} };
    this.run = run;
    this.listen(run);
    return true;
  }
  current(run) { return this.run === run; }
  currentOperation(run, operation) { return this.current(run) && run.operation === operation; }
  trace(kind, data = {}) {
    this.events.push({ kind, client_ms: performance.now(), run_id: this.run?.runId, ...data });
    if (this.events.length > 256) this.events.shift();
  }
  inputReady(turnId) {
    if (!this.run) return;
    this.run.inputTurnId = turnId;
    if (this.run.response) this.run.response.inputTurnId = turnId;
  }
  async listen(run, { response = null, operation = run.operation } = {}) {
    if (!this.currentOperation(run, operation)) return false;
    this.setPhase(response ? "preparing" : "listening", response ? "正在准备播报监听…" : "正在听…");
    if (!this.currentOperation(run, operation)) return false;
    try {
      const started = await this.options.listen(this.policy, {
        captureMode: this.mode === "headphone" ? "headphone" : "single",
        preservePlayback: this.mode === "headphone",
        playbackRef: response ? { conversation_id: run.conversationId, response_id: response.id } : null,
      });
      if (!this.currentOperation(run, operation)) return false;
      if (!started) { this.pause("无法开始下一轮，请点击恢复"); return false; }
      if (started.turnId) this.inputReady(started.turnId);
      this.trace("input_prepared", { turn_id: run.inputTurnId, response_id: response?.id });
      return true;
    } catch (error) {
      if (this.currentOperation(run, operation)) this.pause(error.message || "麦克风无法启动");
      return false;
    }
  }
  async acceptTurn(text, turnId) {
    const run = this.run;
    if (!run || this.phase !== "listening" || run.seen.has(turnId)) return;
    run.seen.add(turnId);
    const operation = {};
    run.operation = operation;
    const pendingMark = run.pendingMark;
    run.pendingMark = null;
    run.response = null;
    run.inputTurnId = null;
    this.rounds++;
    this.trace("submit", { turn_id: turnId });
    this.setPhase("waiting", "等待回答…");
    try {
      if (pendingMark) await pendingMark;
      if (!this.currentOperation(run, operation)) return;
      const result = await this.options.submit(text, turnId, {
        conversationId: run.conversationId,
        headphone: this.mode === "headphone",
        isCurrent: () => this.currentOperation(run, operation),
      });
      if (!this.currentOperation(run, operation)) return;
      if (!result?.ok) throw new Error(result?.error || "本轮请求未成功");
      if (!result.conversationId || (run.conversationId && run.conversationId !== result.conversationId)) {
        throw new Error("会话编号变化，已暂停");
      }
      run.conversationId = result.conversationId;
      if (this.mode === "headphone") {
        if (!result.responseId) throw new Error("回复缺少播放标识");
        if (!result.startPlayback) {
          await this.listen(run, { operation });
          return; // No intended playback: input must not mark an unspoken reply as interrupted.
        }
        const response = { id: result.responseId, operation, ended: false, speech: false };
        run.response = response;
        if (!await this.listen(run, { response, operation })) return;
        if (!this.currentOperation(run, operation)) return;
        if (response.speech) return; // Speech while preparing: keep this input, do not play old text.
        const playback = result.startPlayback?.();
        if (playback) {
          response.playing = true;
          this.trace("playback_started", { response_id: response.id, turn_id: run.inputTurnId });
          this.setPhase("speaking", "耳机播报中，正在监听插话…");
          const completion = await playback;
          if (!this.currentOperation(run, operation)) return;
          response.ended = completion?.reason !== "interrupted";
          this.trace("playback_completed", { response_id: response.id, reason: completion?.reason });
        } else response.ended = true;
        if (this.currentOperation(run, operation)) this.setPhase("listening", "正在听…");
        return; // The prepared input remains open across natural end/interruption.
      }
      if (result.playback) {
        this.setPhase("speaking", "正在播报，播完后续听…");
        await result.playback;
      }
      if (this.currentOperation(run, operation)) await this.listen(run);
    } catch (error) {
      if (this.currentOperation(run, operation)) this.pause(error.message || "本轮失败，请点击恢复");
    }
  }
  speechStarted({ turnId, event, playbackRef, clientReceivedMs }) {
    const run = this.run;
    if (!run || this.mode !== "headphone" || run.inputTurnId !== turnId || run.speechTurnId === turnId || this.phase === "waiting") return;
    run.speechTurnId = turnId;
    const response = run.response;
    this.trace("speech_received", { turn_id: turnId, response_id: response?.id,
      audio_onset_ms: event.audio_onset_ms, confirmed_audio_ms: event.confirmed_audio_ms, client_received_ms: clientReceivedMs });
    if (!response || response.ended) { this.setPhase("listening", "正在接收话语…"); return; }
    if (!response.playing && this.options.playbackEnabled?.() === false) {
      response.ended = response.speech = true;
      this.setPhase("listening", "正在接收话语…");
      return; // Read-aloud was disabled while preparing: no playback was interrupted.
    }
    if (response.inputTurnId !== turnId || playbackRef?.response_id !== response.id || playbackRef?.conversation_id !== run.conversationId) {
      this.pause("插话事件与当前回复不匹配"); return;
    }
    response.speech = true;
    const progress = response.playing ? this.options.interruptPlayback(response.id) :
      { reason: "interrupted", position_s: 0, duration_s: null, pause_issued_ms: null };
    if (!progress || progress.reason === "ended") {
      response.ended = true;
      this.setPhase("listening", "正在接收话语…");
      return;
    }
    const details = { ...progress, reason: response.playing ? "user_speech" : "speech_before_playback",
      run_id: run.runId, turn_id: turnId, conversation_id: run.conversationId, response_id: response.id,
      client_received_ms: clientReceivedMs, audio_onset_ms: event.audio_onset_ms, confirmed_audio_ms: event.confirmed_audio_ms };
    this.trace("playback_interrupted", details);
    this.setPhase("listening", "播报已停止，正在接收完整插话…");
    run.pendingMark = Promise.resolve().then(() => this.options.markInterruption(details)).catch(error => {
      if (this.current(run) && run.response === response) this.pause(error.message || "无法保存插话状态");
      throw error;
    });
    run.pendingMark.catch(() => {});
  }
  pause(message = "已暂停，点击恢复对话") {
    if (!this.run) return;
    this.finish("paused", message);
  }
  stop(message = "连续对话已停止") {
    this.finish("stopped", message);
  }
  finish(phase, message) {
    this.run = null; // Invalidate every pending continuation before cleanup.
    this.options.cancelListening();
    this.options.stopPlayback();
    this.setPhase(phase, message);
  }
}

class RoundPlayback {
  constructor({ audioFactory = () => new Audio(), onActivity = () => {}, timeoutMs = 120000 } = {}) {
    this.audioFactory = audioFactory;
    this.onActivity = onActivity;
    this.timeoutMs = timeoutMs;
    this.current = null;
  }
  get active() { return this.current !== null; }
  play(url, { responseId = null } = {}) {
    this.stop();
    const audio = this.audioFactory(); // One instance per reply; old events cannot end a new reply.
    const item = { audio, responseId };
    this.current = item;
    const completion = new Promise((resolve, reject) => {
      const handlers = {
        ended: () => settle(),
        error: () => settle(new Error("播放失败，请检查声音输出后恢复")),
        // Native media may dispatch pause immediately before its natural ended.
        pause: () => { if (!audio.ended) settle(new Error("播报被暂停，请点击恢复对话")); },
        abort: () => settle(new Error("播报已中断，请点击恢复对话")),
      };
      let timer;
      const settle = (error, completion = { reason: "ended" }) => {
        if (this.current !== item) return;
        this.current = null;
        clearTimeout(timer);
        for (const [name, handler] of Object.entries(handlers)) audio.removeEventListener(name, handler);
        if (completion.reason === "interrupted") completion.pause_issued_ms = performance.now();
        audio.pause();
        audio.removeAttribute("src");
        audio.load();
        this.onActivity(false);
        if (error) reject(error); else resolve(completion);
      };
      item.settle = settle;
      for (const [name, handler] of Object.entries(handlers)) audio.addEventListener(name, handler);
      timer = setTimeout(() => settle(new Error("播报等待超时，请点击恢复对话")), this.timeoutMs);
      audio.src = url;
      this.onActivity(true);
      try { Promise.resolve(audio.play()).catch(() => settle(new Error("浏览器未能播放，请检查权限后恢复"))); }
      catch { settle(new Error("无法启动播放，请点击恢复对话")); }
    });
    completion.catch(() => {}); // A reply may fail before its submit Promise returns.
    return completion;
  }
  stop() { this.current?.settle(new Error("播报已停止")); }
  skip() { this.current?.settle(null, { reason: "skipped" }); }
  interrupt(responseId) {
    const item = this.current;
    if (!item || item.responseId !== responseId) return null;
    if (item.audio.ended) { item.settle(); return { reason: "ended" }; }
    const completion = { reason: "interrupted", position_s: item.audio.currentTime || 0,
      duration_s: Number.isFinite(item.audio.duration) ? item.audio.duration : null };
    item.settle(null, completion);
    return completion;
  }
}

globalThis.ContinuousDialogue = ContinuousDialogue;
globalThis.RoundPlayback = RoundPlayback;
if (typeof module !== "undefined") module.exports = { ContinuousDialogue, RoundPlayback };
