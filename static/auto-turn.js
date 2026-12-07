"use strict";

class AutoTurnCapture {
  constructor(options) {
    this.options = options;
    this.current = null;
  }
  get active() { return this.current !== null; }
  async json(path, body, extra = {}) {
    const response = await fetch(`/api/turn/${path}`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body), ...extra,
      signal: extra.signal || AbortSignal.timeout(35000),
    });
    const result = await response.json();
    if (!response.ok || result.error) throw new Error(result.error || `HTTP ${response.status}`);
    return result;
  }
  update(message) {
    document.getElementById("autoTurnStatus").textContent = message;
    document.getElementById("autoTurnStart").disabled = this.active;
    document.getElementById("autoTurnCancel").hidden = !this.active;
    document.getElementById("autoTurnPolicy").disabled = this.active;
    if (this.options.onActivity) this.options.onActivity(this.active);
  }
  release(s) {
    clearInterval(s.poll);
    clearTimeout(s.limit);
    clearTimeout(s.readyTimer);
    s.resolvePrepared?.(false);
    if (s.worklet) s.worklet.port.onmessage = null;
    for (const node of [s.worklet, s.source, s.mute]) {
      try { if (node) node.disconnect(); } catch { /* already disconnected */ }
    }
    if (s.stream) s.stream.getTracks().forEach(t => t.stop());
    if (s.ctx) s.ctx.close().catch(() => {});
    s.queue = [];
  }
  cancel(message = "已取消，可重新开始") {
    const s = this.current;
    if (!s) return;
    this.current = null; // Invalidate callbacks before any asynchronous cleanup.
    this.release(s);
    if (s.id) this.json("cancel", { turn_id: s.id }, { keepalive: true }).catch(() => {});
    this.update(message);
    this.options.onCancel?.(message);
  }
  async start(policy, { captureMode = "single", playbackRef = null, preservePlayback = false } = {}) {
    if (this.active || !this.options.canStart()) return false;
    const s = { queue: [], sequence: 1, received: 0, sending: false, polling: false, captureMode };
    if (captureMode === "headphone") s.prepared = new Promise(resolve => { s.resolvePrepared = resolve; });
    this.current = s;
    if (!preservePlayback) this.options.stopAudio();
    this.update("准备模型和麦克风…");
    try {
      s.ctx = new AudioContext();
      await s.ctx.resume();
      if (!s.ctx.audioWorklet) throw new Error("浏览器不支持 AudioWorklet");
      await s.ctx.audioWorklet.addModule("/turn-worklet.js");
      if (this.current !== s) return false;
      const data = await this.json("start", { policy, capture_mode: captureMode, playback_ref: playbackRef });
      s.id = data.turn_id;
      if (this.current !== s) { await this.json("cancel", { turn_id: s.id }); return false; }
      s.stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      if (this.current !== s) { this.release(s); return false; }
      s.source = s.ctx.createMediaStreamSource(s.stream);
      s.worklet = new AudioWorkletNode(s.ctx, "turn-capture");
      s.mute = s.ctx.createGain();
      s.mute.gain.value = 0;
      s.worklet.port.onmessage = (event) => {
        if (this.current !== s) return;
        if (s.audioStartTime === undefined) s.audioStartTime = event.data.endContextTime - .032;
        s.received++;
        s.queue.push(new Int16Array(event.data.pcm));
        if (s.queue.length > 8) { this.cancel("音频积压，已终止；请重新开始"); return; }
        this.pump(s);
      };
      s.source.connect(s.worklet).connect(s.mute).connect(s.ctx.destination);
      s.stream.getAudioTracks()[0].addEventListener("ended", () => {
        if (this.current === s) this.cancel("麦克风已断开");
      });
      s.limit = setTimeout(() => { if (this.current === s) this.cancel("监听或话语已达时长上限，请重新开始"); }, captureMode === "headphone" ? 211000 : 30000);
      s.poll = setInterval(async () => {
        if (this.current !== s || s.polling) return;
        s.polling = true;
        try { this.observe(s, await this.json("status", { turn_id: s.id })); }
        catch (err) { if (this.current === s) this.cancel(`连接失败：${err.message}`); }
        finally { s.polling = false; }
      }, 64);
      this.update("正在听…说完后会自动发送，本轮可取消");
      this.options.onReady?.(s.id, captureMode);
      if (s.prepared) {
        s.readyTimer = setTimeout(() => s.resolvePrepared(false), 3000);
        const prepared = await s.prepared;
        clearTimeout(s.readyTimer);
        if (this.current !== s) return false;
        if (!prepared) throw new Error("收音准备超时，请重试");
      }
      return { turnId: s.id, captureMode };
    } catch (err) {
      if (this.current === s) this.cancel(`无法开始：${err.message}`);
      return false;
    }
  }
  async pump(s) {
    if (s.sending || this.current !== s) return;
    s.sending = true;
    try {
      while (s.queue.length && this.current === s) {
        const frames = s.queue.splice(0, 8);
        const pcm = new Int16Array(frames.length * 512);
        frames.forEach((frame, i) => pcm.set(frame, i*512));
        // AudioContext time follows the render clock; main-thread startup time
        // can differ by a device buffer. Clamp only the current render quantum.
        const sentMs = Math.max((s.sequence+frames.length-1)*32, (s.ctx.currentTime-s.audioStartTime)*1000);
        if (sentMs-s.sequence*32 > 256) throw new Error("音频超过 256ms 未处理");
        const response = await fetch("/api/turn/audio", {
          method: "POST", signal: AbortSignal.timeout(3000),
          headers: { "Content-Type": "application/octet-stream", "X-Turn-Id": s.id,
            "X-Sequence": String(s.sequence), "X-Sent-Ms": String(sentMs) },
          body: pcm.buffer,
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        s.sequence += frames.length;
        this.observe(s, data);
      }
    } catch (err) {
      if (this.current === s) this.cancel(`采集终止：${err.message}`);
    } finally { s.sending = false; }
  }
  observe(s, data) {
    if (this.current !== s) return;
    if (data.audio_ms >= 32) s.resolvePrepared?.(true);
    if (data.speech_started && !s.speechNotified && ["listening", "submitted"].includes(data.phase)) {
      s.speechNotified = true;
      clearTimeout(s.limit);
      const remaining = Math.max(1, 30000-(data.audio_ms-data.speech_started.audio_onset_ms));
      s.limit = setTimeout(() => { if (this.current === s) this.cancel("本次话语已达时长上限"); }, remaining);
      this.options.onSpeech?.({ turnId: s.id, event: data.speech_started,
        playbackRef: data.playback_ref, clientReceivedMs: performance.now() });
    }
    if (data.phase === "submitted") {
      this.current = null;
      this.release(s); // Stop actual tracks before chat/TTS.
      this.update(`已自动提交（${data.first.audio_cutoff_ms}ms）：${data.first.text}`);
      this.options.submit(data.first.text, s.id);
    } else if (data.phase !== "listening") {
      const reason = String(data.error || "");
      this.cancel(reason.startsWith("overload") ? "音频处理跟不上，本轮已终止；请重新开始"
        : reason.startsWith("capture_") ? "采集已超时或达到上限，请重新开始"
        : "本轮已终止，请重新开始");
    } else {
      this.update(data.partial ? `正在听：${data.partial}` : "正在听…");
    }
  }
}
globalThis.AutoTurnCapture = AutoTurnCapture;
