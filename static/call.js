/* 通话组件（可挂载）：麦克风 → WebSocket → 服务端断句/LLM/TTS → 这里排队播放。
 *
 * 用法：`VoxCall.mount({ autoStart, preview, wsPort, onExit, onHangup, parent, layout })`
 * 返回 handle `{ start, end, destroy, conversationId, phase, root }`。
 * `layout:'embedded'`（默认 overlay）把组件嵌进主页面陪伴区（保留侧栏/顶栏）；
 * `/call` 开发页用 overlay 整页。组件只服务**陪伴**人格。
 *
 * 语义（w0.12）：**挂断 ≠ 退出陪伴**。挂断只 `endCall()` 回到组件 idle（未连接）态，
 * 仍留在陪伴空间，回调 `onHangup(info)`；点「通用」/「返回文字」才 `onExit(reason,info)`
 * 回通用文字页。进入陪伴默认 **不自动拨号**（autoStart:false），idle 态有「拨打」按钮。
 *
 * 分工（与 call_session.py 对应）：
 * - 服务端管"什么时候你说完了一句"（VAD + Segmenter），这里只管连续推帧；
 * - 服务端管"说什么"和"合成哪几句"，这里只管把 PCM 排队播；
 * - **打断两边各做一半**：这里检测到人声立刻本地静音（唯一能做到 <100ms 的
 *   地方），同时发 barge 让服务端别再往下发新音频。
 *
 * 采样率：麦克风按浏览器实际采样率采集，线性插值降到 16k（与服务端
 * AGENTS §3 的硬约束一致，也和 app.js 的做法保持一致）。
 *
 * 所有 DOM 查询都收在 mount 的 root 内，样式收在 `.call-view` 下，
 * 因此可以和主页面同页共存而不互相污染。
 */

(function () {
  'use strict';

  const SR = 16000;
  const FRAME = 1024;          // ScriptProcessor 缓冲：48k 下约 21ms
  const CAPTURE_OFF = 0.0;
  const BARGE_HOLD_UI_MS = 900; // "已打断"闪一下，不跟服务端的 listening 抢

  const BOT_NAME = '我';       // 角色名字定了改这里（或等 P1 的角色配置）

  const STATE_UI = {
    idle:        { word: '未连接',   hint: '点一下开始' },
    connecting:  { word: '连接中',   hint: '正在接通' },
    disconnecting: { word: '挂断中', hint: '正在结束通话' },
    listening:   { word: '正在听',   hint: '说完一句，我接话' },
    thinking:    { word: '在想',     hint: '组织一下再说' },
    speaking:    { word: '说话中',   hint: '随时可以打断' },
    interrupted: { word: '已打断',   hint: '我在听' },
    error:       { word: '出错了',   hint: '看下面的提示' },
  };

  const AVATAR_DIR = '/static/avatar/';
  const LIVE2D_DIR = AVATAR_DIR + 'live2d/';   // 真 Live2D runtime（model3.json/moc3/贴图），优先于 sprite
  const VENDOR_DIR = '/static/vendor/';
  const FACES = ['neutral', 'happy', 'confused', 'angry', 'surprised'];

  /* 覆盖层 markup。inner grid 用 .call-app，避免和主页面 .app 撞名。 */
  const TEMPLATE = `
<main class="call-app">
  <header class="topbar">
    <div class="brand">
      <span class="dot" aria-hidden="true"></span>
      <span class="brand-name">VoxDesk</span>
      <span class="brand-state" id="stateText">未连接</span>
    </div>
    <div class="modes" id="modes" role="radiogroup" aria-label="模式">
      <span class="modes-thumb" aria-hidden="true"></span>
      <button class="mode" type="button" role="radio" data-mode="general" aria-checked="false">通用</button>
      <button class="mode" type="button" role="radio" data-mode="companion" aria-checked="true">陪伴</button>
    </div>
    <div class="topright">
      <span class="timer" id="timer">00:00</span>
      <select id="endpointPolicy" class="back" aria-label="通话话轮判断策略">
        <option value="segmenter">原版断句</option>
        <option value="fixed1376">固定 1376ms · 耳机</option>
        <option value="frozenB">冻结 B · 耳机</option>
      </select>
      <button id="toggleCaptions" class="back" type="button" aria-expanded="true" aria-controls="callCaptions">字幕</button>
      <button id="voiceSettings" class="back" type="button">音色</button>
    </div>
  </header>

  <section class="stage">
    <div class="orb-wrap" id="orbWrap">
      <span class="ring ring-a" aria-hidden="true"></span>
      <span class="ring ring-b" aria-hidden="true"></span>
      <span class="halo" aria-hidden="true"></span>
      <div class="figure" id="figure" hidden>
        <img id="avatarBody" alt="" draggable="false">
        <img id="avatarFace" alt="" draggable="false">
        <img id="avatarEyes" alt="" draggable="false" hidden>
        <img id="avatarMouth" alt="" draggable="false" hidden>
        <div class="puppet-head" aria-hidden="true" hidden>
          <img class="puppet-head-art" alt="" draggable="false">
          <span class="puppet-eye puppet-eye-left"></span>
          <span class="puppet-eye puppet-eye-right"></span>
          <span class="puppet-mouth"></span>
        </div>
      </div>
      <button id="orb" class="orb" type="button" aria-label="开始通话">
        <span class="orb-core">
          <svg viewBox="0 0 24 24" width="30" height="30" aria-hidden="true">
            <path d="M6.6 10.8a13 13 0 0 0 6.6 6.6l2.2-2.2a1 1 0 0 1 1-.24 11 11 0 0 0 3.4.55 1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1 11 11 0 0 0 .55 3.4 1 1 0 0 1-.25 1z" fill="currentColor"/>
          </svg>
        </span>
      </button>
      <div class="bars" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></div>
    </div>
    <p class="stage-label">
      <span class="state-word" id="stateWord">未连接</span>
      <span class="state-hint" id="stateHint">点一下开始</span>
    </p>
    <button id="dial" class="dial" type="button">拨打</button>
  </section>

  <section id="callCaptions" class="transcript" aria-live="polite" aria-label="对话字幕">
    <header class="transcript-head">
      <span class="t-title">实时字幕</span>
      <span class="t-hint">只有这一通，不落在这里以外的日志</span>
    </header>
    <p class="empty" id="emptyHint">接通后，这里会显示你说的和我说的话。</p>
    <div class="bubble you" id="bubbleYou">
      <span class="who">你</span>
      <p class="text" id="userText">—</p>
    </div>
    <div class="bubble bot" id="bubbleBot">
      <span class="who" id="botName">我</span>
      <p class="text" id="botText">—</p>
    </div>
    <div class="metrics" id="stats">首音 — · 打断 0 次</div>
  </section>

  <footer class="foot">
    <span class="note" id="note" role="status">准备通话</span>
    <div class="call-controls" aria-label="通话控制">
      <button id="mute" class="call-control" type="button" aria-pressed="false" disabled>静音</button>
      <button id="interrupt" class="call-control" type="button" disabled>打断</button>
      <button id="hangup" class="hangup" type="button" disabled>挂断</button>
    </div>
    <button class="back" id="exitText" type="button">返回文字</button>
  </footer>
  <dialog class="voice-dialog" id="voiceDialog">
    <form method="dialog"><button class="back" aria-label="关闭音色试听">关闭</button></form>
    <h2>音色试听</h2>
    <p>同一句话，听完后比较语气和清晰度。</p>
    <p id="voiceModel" role="status"></p>
    <div id="voiceChoices"></div>
    <audio id="voiceSample" controls preload="none"></audio>
  </dialog>
</main>`;

  function mount(opts) {
    opts = opts || {};
    const onExit = typeof opts.onExit === 'function' ? opts.onExit : function () {};
    const onHangup = typeof opts.onHangup === 'function' ? opts.onHangup : function () {};

    const root = document.createElement('div');
    root.className = 'call-view';
    root.dataset.state = 'idle';
    root.dataset.mode = 'companion';   // 通话组件只服务陪伴人格
    root.dataset.layout = opts.layout === 'embedded' ? 'embedded' : 'overlay';
    root.innerHTML = TEMPLATE;
    (opts.parent || document.body).appendChild(root);

    const $ = (id) => root.querySelector('#' + id);
    const el = {
      stage: root.querySelector('.stage'),
      orbWrap: $('orbWrap'),
      orb: $('orb'),
      figure: $('figure'),
      avatarBody: $('avatarBody'),
      avatarFace: $('avatarFace'),
      avatarEyes: $('avatarEyes'),
      avatarMouth: $('avatarMouth'),
      puppetMouth: root.querySelector('.puppet-mouth'),
      puppetHead: root.querySelector('.puppet-head'),
      dial: $('dial'),
      bars: Array.from(root.querySelectorAll('.bars i')),
      stateText: $('stateText'),
      stateWord: $('stateWord'),
      stateHint: $('stateHint'),
      timer: $('timer'),
      endpointPolicy: $('endpointPolicy'),
      modes: $('modes'),
      modeBtns: Array.from(root.querySelectorAll('.mode')),
      userText: $('userText'),
      botText: $('botText'),
      botName: $('botName'),
      stats: $('stats'),
      emptyHint: $('emptyHint'),
      hangup: $('hangup'),
      mute: $('mute'),
      interrupt: $('interrupt'),
      exitText: $('exitText'),
      note: $('note'),
    };

    const app = {
      ws: null, ctx: null, mic: null, proc: null, playGain: null,
      endpointPolicy: 'segmenter', endpointSeq: 0, endpointClock: null, readyWait: null,
      sources: [], nextTime: 0, segStart: 0,
      phase: 'idle',
      mode: 'companion',
      conversationId: '',
      dropAudio: false,
      muted: false, level: 0, startedAt: 0, timerId: 0,
      bargeCount: 0, firstAudioMs: null, holdUntil: 0, hangupTimer: 0, hasAvatar: false,
      lipClips: [], mouthOpen: 0, mouthWidth: 1, mouthRaf: 0, blinkTimer: 0,
      model: null, hasEyes: false, hasMouth: false,
    };
    let closed = false;
    let exited = false;

    /* ------------------------------------------------ 启动/挂断/退出 */

    function exit(reason) {
      if (exited || closed) return;
      exited = true;
      endCall();
      onExit(reason, { conversationId: app.conversationId });
    }

    async function startCall() {
      if (closed || (app.phase !== 'idle' && app.phase !== 'error')) return;
      app.endpointPolicy = el.endpointPolicy.value;
      el.endpointPolicy.disabled = true;
      app.endpointSeq = 0;
      app.endpointClock = null;
      setPhase('connecting');
      el.hangup.disabled = false;
      app.bargeCount = 0;
      app.firstAudioMs = null;
      app.level = 0;
      app.dropAudio = false;
      app.holdUntil = 0;
      app.conversationId = '';
      refreshStats();
      el.userText.textContent = '—';
      el.botText.textContent = '—';
      el.botName.textContent = BOT_NAME;
      if (el.emptyHint) el.emptyHint.hidden = false;

      let ctx;
      try {
        ctx = new (window.AudioContext || window.webkitAudioContext)();
        app.ctx = ctx;
        await ctx.resume();
        if (app.ctx !== ctx) return;
        app.playGain = app.ctx.createGain();
        app.playGain.gain.value = 1;
        app.playGain.connect(app.ctx.destination);
        startMouthLoop();

        const wsPort = Number(opts.wsPort) || await fetch('/api/call/config')
          .then(response => response.json()).then(config => config.port);
        if (app.ctx !== ctx) return;
        if (!wsPort) throw new Error('通话服务未启用');
        app.ws = new WebSocket(`ws://${location.hostname}:${wsPort}`);
        app.ws.onmessage = onMessage;
        app.ws.onerror = () => setNote(`连不上通话服务（${wsPort}）。先启动 server.py，别用 --no-call。`);
        app.ws.onclose = onClose;
        await new Promise((resolve, reject) => {
          app.ws.onopen = resolve;
          setTimeout(() => reject(new Error('ws timeout')), 4000);
        });
        if (app.ctx !== ctx) return;
        const online = app.endpointPolicy !== 'segmenter';
        if (online) {
          const ready = await new Promise(resolve => {
            const socket = app.ws;
            const timer = setTimeout(() => resolve(false), 45000);
            app.readyWait = ok => { clearTimeout(timer); app.readyWait = null; resolve(ok); };
            socket.send(JSON.stringify({ t: 'start', mode: app.mode, endpoint_policy: app.endpointPolicy }));
          });
          if (app.ctx !== ctx) return;
          if (!ready) throw new Error('未能启用所选耳机话轮策略');
        } else {
          app.ws.send(JSON.stringify({ t: 'start', mode: app.mode }));
        }

        await openMic(ctx);
        if (app.ctx !== ctx) return;
        app.startedAt = performance.now();
        app.timerId = setInterval(tick, 500);
      } catch (err) {
        if (ctx && app.ctx !== ctx) return;
        endCall();
        setNote(`启动失败：${err.message}`);
        setPhase('error');
        el.hangup.disabled = false;   // 让用户能退出错误态
      }
    }

    function releaseAudio() {
      if (app.readyWait) app.readyWait(false);
      el.endpointPolicy.disabled = false;
      clearInterval(app.timerId);
      app.timerId = 0;
      stopSources();
      stopMouthLoop();
      if (app.proc) { try { app.proc.disconnect(); } catch (_) {} if (app.proc.port) { app.proc.port.onmessage = null; app.proc.port.close(); }
        else app.proc.onaudioprocess = null; app.proc = null; }
      if (app.mic) { app.mic.getTracks().forEach((t) => t.stop()); app.mic = null; }
      if (app.ctx) { try { app.ctx.close(); } catch (_) {} app.ctx = null; }
    }

    function endCall(notifyServer = true) {
      clearTimeout(app.hangupTimer);
      app.hangupTimer = 0;
      releaseAudio();
      if (app.ws) {
        try { if (notifyServer && app.ws.readyState === WebSocket.OPEN) app.ws.send(JSON.stringify({ t: 'hangup' })); } catch (_) {}
        try { app.ws.close(); } catch (_) {}
        app.ws = null;
      }
      el.hangup.disabled = true;
      el.timer.textContent = '00:00';
      app.level = 0;
      paintLevel(0);
      setPhase('idle');
      app.muted = false;
      el.mute.setAttribute('aria-pressed', 'false');
      el.mute.textContent = '静音';
      setNote('准备通话');
    }

    function finishHangup(note) {
      const info = { conversationId: app.conversationId };
      endCall(false);
      if (note) setNote(note);
      onHangup(info);
    }

    function hangUp() {
      if (app.phase === 'disconnecting') return;
      const socket = app.ws;
      if (!socket || socket.readyState !== WebSocket.OPEN) {
        finishHangup();
        return;
      }
      releaseAudio();
      setPhase('disconnecting');
      el.hangup.disabled = true;
      setNote('正在结束通话，结束后即可重拨。');
      app.hangupTimer = setTimeout(() => {
        if (app.ws === socket) finishHangup('通话已结束，可以重拨。');
      }, 6000);
      try {
        socket.send(JSON.stringify({ t: 'hangup' }));
      } catch (_) {
        finishHangup();
      }
    }

    function onClose(event) {
      if (event.currentTarget !== app.ws) return;
      const note = app.phase === 'disconnecting' ? undefined
        : app.phase === 'error' ? el.note.textContent : '通话已断开，可以重拨。';
      app.ws = null;
      finishHangup(note);
    }

    /* ------------------------------------------------ 麦克风 */

    async function openMic(ctx) {
      const online = app.endpointPolicy !== 'segmenter';
      if (online) {
        if (!ctx.audioWorklet) throw new Error('耳机策略需要支持 AudioWorklet 的 localhost 或 HTTPS 页面');
        await ctx.audioWorklet.addModule('/turn-worklet.js');
        if (app.ctx !== ctx) return;
      }
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      if (app.ctx !== ctx) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      app.mic = stream;
      const src = ctx.createMediaStreamSource(stream);
      app.proc = online ? new AudioWorkletNode(ctx, 'turn-capture') : ctx.createScriptProcessor(FRAME, 1, 1);
      const sink = app.ctx.createGain();
      sink.gain.value = CAPTURE_OFF;   // 必须接到 destination，否则某些浏览器不回调
      src.connect(app.proc);
      app.proc.connect(sink);
      sink.connect(app.ctx.destination);
      if (online) app.proc.port.onmessage = ev => onOnlineFrame(ctx, ev.data);
      else app.proc.onaudioprocess = onAudio;
    }

    function onOnlineFrame(ctx, data) {
      if (closed || app.ctx !== ctx || !app.ws || app.ws.readyState !== WebSocket.OPEN) return;
      if (app.ws.bufferedAmount > 16 * 1024) {
        endCall();
        setPhase('error');
        setNote('上行音频积压，已结束本次通话，请重试。');
        return;
      }
      const pcm = new Int16Array(data.pcm);
      const seq = ++app.endpointSeq;
      if (app.endpointClock === null) app.endpointClock = data.endContextTime - 0.032;
      // Retain O(1) capture framing and reflect delayed worklet delivery in the send clock.
      const sentMs = Math.max(seq * 32, (ctx.currentTime - app.endpointClock) * 1000);
      if (app.muted) pcm.fill(0);
      let energy = 0;
      for (const value of pcm) energy += (value / 32768) ** 2;
      paintLevel(Math.sqrt(energy / pcm.length));
      app.ws.send(JSON.stringify({ t: 'audio', pcm: b64FromInt16(pcm), seq, sent_ms: sentMs }));
    }

    function onAudio(ev) {
      if (closed) return;
      const input = ev.inputBuffer.getChannelData(0);
      let sum = 0;
      for (let i = 0; i < input.length; i++) sum += input[i] * input[i];
      paintLevel(app.muted ? 0 : Math.sqrt(sum / input.length));

      if (!app.ws || app.ws.readyState !== WebSocket.OPEN) return;
      const samples = resample16k(input, ev.inputBuffer.sampleRate);
      const pcm = app.muted ? new Int16Array(samples.length) : toPcm16(samples);
      app.ws.send(JSON.stringify({ t: 'audio', pcm: b64FromInt16(pcm) }));
    }

    /* ------------------------------------------------ 播放 */

    function playAudio(msg) {
      if (app.dropAudio || !app.ctx) return;
      let bytes;
      try { bytes = atob(msg.pcm); } catch (_) { return; }
      const n = bytes.length >> 1;
      if (!n) return;
      const buf = app.ctx.createBuffer(1, n, msg.sr || 22050);
      const ch = buf.getChannelData(0);
      for (let i = 0; i < n; i++) {
        const lo = bytes.charCodeAt(i * 2);
        const hi = bytes.charCodeAt(i * 2 + 1);
        let v = (hi << 8) | lo;
        if (v >= 0x8000) v -= 0x10000;
        ch[i] = v / 32768;
      }
      const src = app.ctx.createBufferSource();
      src.buffer = buf;
      src.connect(app.playGain);
      const at = Math.max(app.ctx.currentTime + 0.04, app.nextTime);
      src.start(at);
      app.segStart = at;
      app.nextTime = at + buf.duration;
      app.sources.push(src);
      const clip = { start: at, end: app.nextTime, frames: analyseMouth(ch, buf.sampleRate) };
      app.lipClips.push(clip);
      src.onended = () => {
        app.sources = app.sources.filter((source) => source !== src);
        app.lipClips = app.lipClips.filter((item) => item !== clip);
      };
    }

    function stopSources() {
      for (const s of app.sources) { try { s.stop(); } catch (_) {} }
      app.sources = [];
      app.lipClips = [];
      app.nextTime = 0;
      resetMouth();
    }

    function localBarge() {
      if (!['speaking', 'thinking'].includes(app.phase)) return;
      const played = app.ctx && app.sources.length
        ? Math.max(0, Math.round((app.ctx.currentTime - app.segStart) * 1000)) : 0;
      stopSources();
      app.dropAudio = true;
      app.bargeCount += 1;
      refreshStats();
      flashInterrupted();
      if (app.ws && app.ws.readyState === WebSocket.OPEN) {
        app.ws.send(JSON.stringify({ t: 'barge', played_ms: played }));
      }
    }

    /* ------------------------------------------------ 消息 */

    function onMessage(ev) {
      if (closed || ev.currentTarget !== app.ws) return;
      let msg;
      try { msg = JSON.parse(ev.data); } catch (_) { return; }
      if (app.phase === 'disconnecting' && msg.t !== 'ended') return;
      switch (msg.t) {
        case 'ended':
          finishHangup();
          break;
        case 'ready':
          if (app.readyWait) {
            if (msg.endpoint_policy !== app.endpointPolicy) {
              app.readyWait(false);
              return;
            }
            app.readyWait(true);
          }
          app.conversationId = msg.conversation_id || app.conversationId;
          setPhase('listening');
          setNote('接通了。说完一句，我接话。');
          break;
        case 'state':
          if (app.phase === 'error') return;
          if (performance.now() < app.holdUntil) return;  // "已打断"还在闪，别被 listening 顶掉
          if (msg.v === 'thinking' || msg.v === 'listening') app.dropAudio = false;
          setPhase(msg.v);
          break;
        case 'partial':
          el.userText.textContent = msg.text || '—';
          hideEmptyHint();
          break;
        case 'asr':
          el.userText.textContent = msg.text || '（没听清）';
          hideEmptyHint();
          app.dropAudio = false;
          break;
        case 'reply':
          el.botText.textContent = msg.text || '';
          hideEmptyHint();
          break;
        case 'audio':
          if (app.ctx && app.ctx.state === 'suspended') app.ctx.resume();
          playAudio(msg);
          break;
        case 'barge':
          if (msg.reason !== 'client') { app.bargeCount += 1; refreshStats(); }
          stopSources();
          app.dropAudio = true;
          flashInterrupted();
          break;
        case 'mode':
          if (msg.conversation_id !== undefined) app.conversationId = msg.conversation_id || '';
          app.dropAudio = false;
          break;
        case 'metrics':
          if (msg.conversation_id) app.conversationId = msg.conversation_id;
          app.firstAudioMs = msg.first_audio_ms ?? app.firstAudioMs;
          if (msg.emotion) setFace(msg.emotion);
          refreshStats(msg);
          break;
        case 'error':
          if (msg.code === 'endpoint') {
            finishHangup(msg.msg || '在线话轮失败，已挂断');
            break;
          }
          if (['busy', 'start'].includes(msg.code)) setPhase('error');
          setNote(msg.msg || '出错了');
          el.hangup.disabled = false;   // 错误态也要能退出
          break;
        case 'pong':
          break;
        default:
          break;
      }
    }

    /* ------------------------------------------------ 皮套人（sprite 伪 Live2D，缺图回落 orb）
     * 素材约定 static/avatar/：model.json 描述全画布同尺寸透明叠加层
     * （body / faces{5} / eyesClosed / mouthHalf / mouthOpen）。没有 model.json
     * 时回落旧约定 idle.png + <emotion>.png；再没有就 orb。 */

    function layerUrl(name) { return AVATAR_DIR + name; }

    function probeAvatar() {
      const portrait = new Image();
      portrait.onload = () => {
        if (closed) return;
        app.original = true;
        app.hasAvatar = true;
        app.hasEyes = true;
        app.hasMouth = true;
        el.avatarBody.src = portrait.src;
        el.figure.hidden = false;
        el.orb.hidden = true;
        el.puppetHead.querySelector('img').src = portrait.src;
        el.puppetHead.hidden = false;
        el.stage.classList.add('has-avatar', 'avatar-original');
        startBlink();
        startMouthLoop();
      };
      portrait.onerror = probeLive2D;
      portrait.src = layerUrl('original/portrait.png');
    }

    function probeLive2D() {
      if (closed) return;
      // 优先真 Live2D（.moc3）；没有再回落 sprite 差分；再没有 orb。
      fetch(LIVE2D_DIR + 'model3.json', { cache: 'no-store' })
        .then((r) => (r.ok ? r.json() : null))
        .catch(() => null)
        .then((settings) => {
          if (closed) return;
          if (settings && settings.FileReferences) {
            loadLive2D(LIVE2D_DIR + 'model3.json', settings);
            return;
          }
          probeSprite();
        });
    }

    function probeSprite() {
      fetch(layerUrl('model.json'), { cache: 'no-store' })
        .then((r) => (r.ok ? r.json() : null))
        .catch(() => null)
        .then((model) => {
          if (closed) return;
          app.model = model && model.layers ? model : null;
          const body = app.model ? app.model.layers.body : 'idle.png';
          const img = new Image();
          img.onload = () => {
            if (closed) return;
            app.hasAvatar = true;
            el.avatarBody.src = layerUrl(body);
            el.figure.hidden = false;
            el.orb.hidden = true;
            el.dial.hidden = app.phase !== 'idle';   // 预览非 idle 时不显示拨打
            el.stage.classList.add('has-avatar');
            // frame:'circle' = 照片型头像（圆形裁切），透明立绘不裁
            if (model && model.frame === 'circle') el.stage.classList.add('avatar-circle');
            if (app.model) {
              const L = app.model.layers;
              if (L.faces && L.faces.neutral) el.avatarFace.src = layerUrl(L.faces.neutral);
              if (L.eyesClosed) { el.avatarEyes.src = layerUrl(L.eyesClosed); app.hasEyes = true; }
              if (L.mouthOpen) { el.avatarMouth.src = layerUrl(L.mouthOpen); app.hasMouth = true; }
              if (model.name) { el.botName.textContent = model.name; }
            }
            startBlink();
          };
          img.onerror = () => { app.hasAvatar = false; };
          img.src = layerUrl(body);
        });
    }

    function setFace(emotion) {
      if (app.live2d) { setLive2DFace(emotion); return; }
      if (!app.hasAvatar || app.original || !FACES.includes(emotion)) return;
      const file = app.model && app.model.layers.faces && app.model.layers.faces[emotion]
        ? app.model.layers.faces[emotion] : emotion + '.png';
      const img = new Image();
      img.onload = () => {
        if (closed) return;
        el.avatarFace.src = img.src;
        el.avatarFace.hidden = false;
        el.avatarFace.style.opacity = '1';
      };
      img.onerror = () => {};
      img.src = layerUrl(file);
    }

    /* 眨眼：随机 2.4–5.2s 闭眼 ~120ms。没有闭眼层就不眨。 */
    function startBlink() {
      stopBlink();
      if (!app.hasEyes) return;
      const schedule = () => {
        app.blinkTimer = setTimeout(() => {
          if (closed) return;
          if (app.original) el.figure.classList.add('is-blinking');
          else {
            el.avatarEyes.hidden = false;
            el.avatarEyes.style.opacity = '1';
          }
          setTimeout(() => {
            if (closed) return;
            el.figure.classList.remove('is-blinking');
            el.avatarEyes.style.opacity = '0';
            schedule();
          }, 120);
        }, 2400 + Math.random() * 2800);
      };
      schedule();
    }
    function stopBlink() { clearTimeout(app.blinkTimer); app.blinkTimer = 0; }

    const LIP_FRAME_SECONDS = 0.02;

    function analyseMouth(samples, sampleRate) {
      const step = Math.max(1, Math.round(sampleRate * LIP_FRAME_SECONDS));
      const frames = [];
      for (let offset = 0; offset < samples.length; offset += step) {
        const end = Math.min(offset + step, samples.length);
        let energy = 0, upperEnergy = 0;
        let low = samples[offset];
        for (let i = offset; i < end; i++) {
          const x = samples[i];
          low += (x - low) * 0.2;
          energy += x * x;
          upperEnergy += (x - low) ** 2;
        }
        const rms = Math.sqrt(energy / (end - offset));
        const open = Math.min(1, Math.max(0, (rms - 0.01) * 6));
        // Relative high-band energy varies horizontal shape; it is not phoneme recognition.
        const brightness = energy ? Math.min(1, 2 * Math.sqrt(upperEnergy / energy)) : 0;
        frames.push({ open, width: 0.68 + brightness * 0.58 });
      }
      return frames;
    }

    function startMouthLoop() {
      stopMouthLoop();
      if (!app.hasMouth && !app.live2d) return;
      const step = () => {
        if (closed) return;
        app.mouthRaf = requestAnimationFrame(step);
        const clock = app.ctx?.currentTime;
        const clip = clock == null ? null : app.lipClips.find(item => clock >= item.start && clock < item.end);
        const frame = clip?.frames[Math.floor((clock - clip.start) / LIP_FRAME_SECONDS)];
        const preview = opts.preview === 'speaking' && !app.ctx;
        const t = performance.now() / 1000;
        const target = frame?.open ?? (preview ? 0.9 * Math.max(0, Math.sin(t * 10)) : 0);
        app.mouthOpen += (target - app.mouthOpen) * (target > app.mouthOpen ? 0.55 : 0.38);
        app.mouthWidth += ((frame?.width ?? 1) - app.mouthWidth) * 0.36;
        if (app.live2d) {
          setLive2DMouth(app.mouthOpen);
        } else if (app.original) {
          el.puppetMouth.style.opacity = app.mouthOpen > 0.09 ? '1' : '0';
          el.puppetMouth.style.setProperty('--mouth-open', Math.max(.12, app.mouthOpen));
          el.puppetMouth.style.setProperty('--mouth-width', app.mouthWidth);
        } else {
          el.avatarMouth.style.opacity = app.mouthOpen > 0.4 ? '1' : app.mouthOpen > 0.12 ? '0.55' : '0';
        }
      };
      step();
    }

    function resetMouth() {
      app.mouthOpen = 0;
      app.mouthWidth = 1;
      el.avatarMouth.style.opacity = '0';
      el.puppetMouth.style.opacity = '0';
      if (app.live2d) setLive2DMouth(0);
    }
    function stopMouthLoop() {
      cancelAnimationFrame(app.mouthRaf);
      app.mouthRaf = 0;
      resetMouth();
    }

    /* ------------------------------------------------ 真 Live2D（pixi-live2d-display-lipsyncpatch）
     * vendor 三件套按需注入：pixi@7 → Cubism Core（专有，仅本地不入库）→ display。
     * 口型由 TTS 播放能量驱动 ParamMouthOpenY；眨眼交给模型 autoBlink；
     * 表情优先模型自带 expression，没有就不动（不假装有）。 */

    let vendorPromise = null;
    function loadVendor() {
      if (vendorPromise) return vendorPromise;
      // cubism4-only 构建：全量 index 会在加载时注册 Cubism2 插件并因缺 live2d.min.js 抛错
      const files = ['pixi.min.js', 'live2dcubismcore.min.js', 'pixi-live2d-display-cubism4.min.js'];
      vendorPromise = files.reduce((p, f) => p.then(() => new Promise((res, rej) => {
        const s = document.createElement('script');
        s.src = VENDOR_DIR + f;
        s.onload = res;
        s.onerror = () => rej(new Error('vendor load fail: ' + f));
        document.head.appendChild(s);
      })), Promise.resolve());
      return vendorPromise;
    }

    function loadLive2D(url, settings) {
      loadVendor().then(() => {
        if (closed) return null;
        return window.PIXI.live2d.Live2DModel.from(url, { autoHitTest: false, autoFocus: false });
      }).then((model) => {
        if (!model) return;
        if (closed) { model.destroy(); return; }
        const pixi = new window.PIXI.Application({
          backgroundAlpha: 0, antialias: true, autoStart: true,
          resizeTo: el.figure, resolution: Math.min(2, window.devicePixelRatio || 1), autoDensity: true,
        });
        app.live2d = model; app.pixi = pixi;
        pixi.stage.addChild(model);
        el.avatarBody.hidden = true; el.avatarFace.hidden = true;
        el.avatarEyes.hidden = true; el.avatarMouth.hidden = true;
        el.figure.appendChild(pixi.view);
        el.figure.hidden = false; el.orb.hidden = true;
        el.dial.hidden = app.phase !== 'idle';
        el.stage.classList.add('has-avatar', 'live2d');
        model.autoBlink = true;
        model.anchor.set(0.5, 0.5);
        const fit = () => {
          const w = el.figure.clientWidth, h = el.figure.clientHeight;
          if (!w || !h) return;
          // figure 从 hidden→可见 / 加 class 都不是 window resize，PIXI 的 resizeTo 不会触发；
          // 必须在这里手动把渲染缓冲调到 figure 实际尺寸，否则 canvas 保持 0×0（只有开 DevTools 触发 window resize 才显示）。
          pixi.renderer.resize(w, h);
          const ow = model.internalModel.width, oh = model.internalModel.height;
          const s = Math.min(w / ow, h / oh) * 0.98;
          model.scale.set(s); model.x = w / 2; model.y = h - (oh * s) / 2;  // 底对齐，和 sprite 一致
        };
        fit();
        app.live2dRO = new ResizeObserver(fit); app.live2dRO.observe(el.figure);
        const name = (settings && settings.Name) || model.internalModel.settings.name;
        if (name) el.botName.textContent = name;
        if (model.internalModel.settings.motions && model.internalModel.settings.motions.Idle) {
          model.motion('Idle', 0, 1);
        }
        app.hasAvatar = true;
        startMouthLoop();
        startMicroLoop();
      }).catch((e) => {
        console.warn('[call] live2d load failed, fallback sprite', e);
        probeSprite();
      });
    }

    function setLive2DMouth(opening) {
      const cm = app.live2d && app.live2d.internalModel.coreModel;
      if (!cm) return;
      if (cm.getParameterIndex('ParamMouthOpenY') >= 0) {
        cm.setParameterValueById('ParamMouthOpenY', opening);
      }
    }

    const EMOTION_MOTION = { happy: 'Happy', angry: 'Angry', surprised: 'Surprised', confused: 'Confused' };

    function setLive2DFace(emotion) {
      const em = app.live2d && app.live2d.internalModel.motionManager.expressionManager;
      if (!em || !em.definitions) return;
      const hit = em.definitions.find((d) => String(d.Name || d.name || '').toLowerCase() === emotion);
      if (hit) app.live2d.expression(hit.Name || hit.name);
      // 情绪手势：非中性且与上次不同才播，避免每条消息都甩头。priority 2 盖过 Idle(1)。
      const group = EMOTION_MOTION[emotion];
      if (group && emotion !== app.lastEmotion) {
        app.live2d.motion(group, 0, 2);
        app.lastMotionAt = Date.now();
      }
      app.lastEmotion = emotion;
    }

    /* w0.15 去呆板：没情绪消息时也随机微手势（看左/看右/点头/歪头），
     * 只在 idle/listening/thinking 播，且距上次手势 >2.5s，避免和情绪手势打架。 */
    const MICRO_MOTIONS = ['LookLeft', 'LookRight', 'Nod', 'Tilt'];
    function startMicroLoop() {
      stopMicroLoop();
      if (!app.live2d) return;
      const schedule = () => {
        app.microTimer = setTimeout(() => {
          if (closed) return;
          const m = app.live2d;
          const idleish = app.phase === 'idle' || app.phase === 'listening' || app.phase === 'thinking';
          const quiet = Date.now() - (app.lastMotionAt || 0) > 2500;
          if (m && idleish && quiet && m.internalModel.settings.motions) {
            const avail = MICRO_MOTIONS.filter((g) => m.internalModel.settings.motions[g]);
            if (avail.length) {
              m.motion(avail[Math.floor(Math.random() * avail.length)], 0, 2);
              app.lastMotionAt = Date.now();
            }
          }
          schedule();
        }, 4500 + Math.random() * 4500);
      };
      schedule();
    }
    function stopMicroLoop() { clearTimeout(app.microTimer); app.microTimer = 0; }

    /* ------------------------------------------------ UI */

    function setPhase(next) {
      app.phase = next;
      root.dataset.state = next;
      const ui = STATE_UI[next] || { word: next, hint: '' };
      el.stateText.textContent = ui.word;
      el.stateWord.textContent = ui.word;
      el.stateHint.textContent = ui.hint;
      el.orb.disabled = next !== 'idle';
      el.orb.setAttribute('aria-label', next === 'idle' ? '开始通话' : ui.word);
      el.dial.hidden = next !== 'idle';
      $('voiceSettings').disabled = next !== 'idle' && next !== 'error';
      el.mute.disabled = !['listening', 'thinking', 'speaking', 'interrupted'].includes(next);
      el.interrupt.disabled = next !== 'thinking' && next !== 'speaking';
    }

    function flashInterrupted() {
      app.holdUntil = performance.now() + BARGE_HOLD_UI_MS;
      setPhase('interrupted');
      setTimeout(() => {
        if (closed) return;
        if (app.phase === 'interrupted' && performance.now() >= app.holdUntil) setPhase('listening');
      }, BARGE_HOLD_UI_MS + 20);
    }

    function paintLevel(rms) {
      const target = Math.min(1, rms * 6);
      app.level = app.level * 0.6 + target * 0.4;
      el.orbWrap.style.setProperty('--level', app.level.toFixed(3));
      const active = app.phase === 'listening' || app.phase === 'speaking';
      el.bars.forEach((bar, i) => {
        const wave = 0.16 + Math.abs(Math.sin(performance.now() / 170 + i * 1.1)) * app.level * 1.35;
        bar.style.transform = `scaleY(${(active ? Math.min(1, wave) : 0.1).toFixed(3)})`;
      });
      if (!active) app.level *= 0.85;
    }

    function setNote(text) { el.note.textContent = text; }
    function hideEmptyHint() { if (el.emptyHint) el.emptyHint.hidden = true; }

    function refreshStats(metrics) {
      const first = app.firstAudioMs == null ? '—' : `${app.firstAudioMs} ms`;
      let line = `首音 ${first} · 打断 ${app.bargeCount} 次`;
      if (metrics && metrics.sentences) line += ` · 本轮 ${metrics.sentences} 句`;
      el.stats.textContent = line;
    }

    function tick() {
      if (!app.startedAt) return;
      const s = Math.floor((performance.now() - app.startedAt) / 1000);
      const mm = String(Math.floor(s / 60)).padStart(2, '0');
      const ss = String(s % 60).padStart(2, '0');
      el.timer.textContent = `${mm}:${ss}`;
    }

    /* ------------------------------------------------ 音频工具 */

    function resample16k(input, srcRate) {
      if (srcRate === SR) return input;
      const ratio = srcRate / SR;
      const outLen = Math.floor(input.length / ratio);
      const out = new Float32Array(outLen);
      for (let i = 0; i < outLen; i++) {
        const pos = i * ratio;
        const i0 = Math.floor(pos);
        const i1 = Math.min(i0 + 1, input.length - 1);
        const t = pos - i0;
        out[i] = input[i0] * (1 - t) + input[i1] * t;
      }
      return out;
    }

    function toPcm16(float32) {
      const out = new Int16Array(float32.length);
      for (let i = 0; i < float32.length; i++) {
        const v = Math.max(-1, Math.min(1, float32[i]));
        out[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
      }
      return out;
    }

    function b64FromInt16(i16) {
      const bytes = new Uint8Array(i16.buffer, i16.byteOffset, i16.byteLength);
      let binary = '';
      const CHUNK = 0x8000;
      for (let i = 0; i < bytes.length; i += CHUNK) {
        binary += String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK));
      }
      return btoa(binary);
    }

    /* ------------------------------------------------ 事件接线 */

    el.modes.addEventListener('click', (ev) => {
      const btn = ev.target.closest('.mode');
      if (!btn) return;
      if (btn.dataset.mode === 'general') exit('mode');       // 通用 = 退出通话回文字
      else if (app.phase === 'idle') startCall();            // 陪伴 = 接通/重拨
    });
    el.modes.addEventListener('keydown', (ev) => {
      if (ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') return;
      ev.preventDefault();
      const next = app.mode === 'general' ? 'companion' : 'general';
      el.modeBtns.find((b) => b.dataset.mode === next)?.focus();
    });
    el.orb.addEventListener('click', () => { if (app.phase === 'idle') startCall(); });
    el.dial.addEventListener('click', () => { if (app.phase === 'idle') startCall(); });
    // 挂断 = 结束这一通但**留在陪伴**（回 idle）；退出陪伴走「通用」/「返回文字」。
    el.hangup.addEventListener('click', hangUp);
    el.mute.addEventListener('click', () => {
      app.muted = !app.muted;
      el.mute.setAttribute('aria-pressed', String(app.muted));
      el.mute.textContent = app.muted ? '取消静音' : '静音';
    });
    el.interrupt.addEventListener('click', localBarge);
    $('toggleCaptions').addEventListener('click', () => {
      const hidden = root.classList.toggle('captions-collapsed');
      $('callCaptions').hidden = hidden;
      $('toggleCaptions').setAttribute('aria-expanded', String(!hidden));
    });
    const voiceDialog = $('voiceDialog');
    const voiceSample = $('voiceSample');
    const voiceModel = $('voiceModel');
    const previewBase = '/static/voice-previews/';
    $('voiceSettings').addEventListener('click', async () => {
      if (!['idle', 'error'].includes(app.phase) || voiceDialog.open) return;
      const readPreviewManifest = name => fetch(previewBase + name, { cache: 'no-store' })
        .then(response => response.ok ? response.json() : null)
        .catch(() => null);
      const [manifest, localPreviews] = await Promise.all([
        readPreviewManifest('qwen-ready.json'), readPreviewManifest('qwen-local.json'),
      ]);
      if (closed || !['idle', 'error'].includes(app.phase) || voiceDialog.open) return;

      const qwen = manifest?.model === 'Qwen3-TTS 1.7B VoiceDesign';
      const choices = $('voiceChoices');
      choices.replaceChildren();
      const variants = [['轻柔', 'soft'], ['清亮 · 已选', 'clear'], ['活泼', 'bright']];
      if (qwen && manifest.cute === true) variants.push(['萌妹音', 'cute']);
      if (qwen && localPreviews?.audioReference === true) {
        variants.push(['录音参考 A', 'reference-a'], ['录音参考 B', 'reference-b']);
      } else if (qwen && localPreviews?.latiaoV2 === true) {
        variants.push(['辣条风 A', 'latiao-v2a'], ['辣条风 B', 'latiao-v2b']);
      } else if (qwen && localPreviews?.latiao === true) variants.push(['辣条风', 'latiao']);
      const sourceLabel = qwen ? 'Qwen3-TTS · 原创中文声线' : 'macOS 系统音色 · 演示样片';
      for (const [name, file] of variants) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'call-control';
        button.textContent = name;
        button.addEventListener('click', () => {
          voiceModel.textContent = file.startsWith('reference-')
            ? 'Qwen3-TTS Base · 以录音音频为参考' : sourceLabel;
          voiceSample.src = `${previewBase}${qwen ? 'qwen-' : ''}${file}.wav`;
          voiceSample.play().catch(() => {});
        });
        choices.appendChild(button);
      }
      voiceModel.textContent = sourceLabel;
      voiceDialog.showModal();
    });
    voiceDialog.addEventListener('close', () => voiceSample.pause());
    el.exitText.addEventListener('click', () => exit('text'));

    const beforeUnload = () => {
      if (app.ws && app.ws.readyState === WebSocket.OPEN) app.ws.send(JSON.stringify({ t: 'hangup' }));
    };
    window.addEventListener('beforeunload', beforeUnload);

    /* ------------------------------------------------ 初始化 */

    el.botName.textContent = BOT_NAME;
    setPhase('idle');
    refreshStats();
    probeAvatar();

    if (opts.preview && STATE_UI[opts.preview] && opts.preview !== 'idle') {
      // 设计预览：只切视觉，不建连接、不碰麦克风。
      setPhase(opts.preview);
      el.hangup.disabled = false;
      if (opts.preview === 'speaking') {
        el.userText.textContent = '这个项目的目标是什么？';
        el.botText.textContent = '这是预览状态：真的接通后，我说话时你可以随时打断我。';
        hideEmptyHint();
      }
    } else if (opts.autoStart) {
      startCall();
    }

    return {
      start: startCall,
      end: hangUp,
      destroy() {
        if (closed) return;
        closed = true;
        endCall();
        stopBlink();
        stopMouthLoop();
        stopMicroLoop();
        if (app.live2dRO) { app.live2dRO.disconnect(); app.live2dRO = null; }
        if (app.live2d) { app.live2d.destroy({ children: true }); app.live2d = null; }
        if (app.pixi) { app.pixi.destroy(true, { children: true }); app.pixi = null; }
        window.removeEventListener('beforeunload', beforeUnload);
        root.remove();
      },
      conversationId: () => app.conversationId,
      phase: () => app.phase,
      root,
    };
  }

  window.VoxCall = { mount };
})();
