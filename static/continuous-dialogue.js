"use strict";

class ContinuousDialogue {
  constructor(options) {
    this.options = options;
    this.run = null;
    this.phase = "stopped";
    this.rounds = 0;
    this.policy = "fixed1376";
  }
  get active() { return this.run !== null; }
  get engaged() { return this.active || this.phase === "paused"; }
  setPhase(phase, message) {
    this.phase = phase;
    this.message = message;
    this.options.onState?.(this);
  }
  start(policy) {
    return this.begin(policy, 0);
  }
  resume() {
    return this.phase === "paused" && this.begin(this.policy, this.rounds);
  }
  begin(policy, rounds) {
    if (this.active || !this.options.canStart()) return false;
    this.policy = policy;
    this.rounds = rounds;
    const run = { conversationId: this.options.conversationId() || "", seen: new Set() };
    this.run = run;
    this.listen(run);
    return true;
  }
  current(run) { return this.run === run; }
  async listen(run) {
    if (!this.current(run)) return;
    this.setPhase("listening", "正在听…");
    if (!this.current(run)) return;
    try {
      const started = await this.options.listen(this.policy);
      if (this.current(run) && this.phase === "listening" && !started) this.pause("无法开始下一轮，请点击恢复");
    } catch (error) {
      if (this.current(run)) this.pause(error.message || "麦克风无法启动");
    }
  }
  async acceptTurn(text, turnId) {
    const run = this.run;
    if (!run || this.phase !== "listening" || run.seen.has(turnId)) return;
    run.seen.add(turnId);
    this.rounds++;
    this.setPhase("waiting", "等待回答…");
    try {
      const result = await this.options.submit(text, turnId, {
        conversationId: run.conversationId,
        isCurrent: () => this.current(run),
      });
      if (!this.current(run)) return;
      if (!result?.ok) throw new Error(result?.error || "本轮请求未成功");
      if (!result.conversationId || (run.conversationId && run.conversationId !== result.conversationId)) {
        throw new Error("会话编号变化，已暂停");
      }
      run.conversationId = result.conversationId;
      if (result.playback) {
        this.setPhase("speaking", "正在播报，播完后续听…");
        await result.playback;
      }
      if (this.current(run)) await this.listen(run);
    } catch (error) {
      if (this.current(run)) this.pause(error.message || "本轮失败，请点击恢复");
    }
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
  play(url) {
    this.stop();
    const audio = this.audioFactory(); // One instance per reply; old events cannot end a new reply.
    const item = { audio };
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
      const settle = (error) => {
        if (this.current !== item) return;
        this.current = null;
        clearTimeout(timer);
        for (const [name, handler] of Object.entries(handlers)) audio.removeEventListener(name, handler);
        audio.pause();
        audio.removeAttribute("src");
        audio.load();
        this.onActivity(false);
        if (error) reject(error); else resolve();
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
  skip() { this.current?.settle(); } // Explicit TTS-off action completes the audio requirement.
}

globalThis.ContinuousDialogue = ContinuousDialogue;
globalThis.RoundPlayback = RoundPlayback;
if (typeof module !== "undefined") module.exports = { ContinuousDialogue, RoundPlayback };
