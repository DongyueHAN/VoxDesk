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
        <option value="frozenB">语音判断结束 · 耳机</option>
      </select>
      <button id="captureButton" class="back" type="button" hidden>组内测试</button>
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
      <button id="captureMark" class="call-control" type="button" hidden>刚才抢答了</button>
      <button id="mute" class="call-control" type="button" aria-pressed="false" disabled>静音</button>
      <button id="interrupt" class="call-control" type="button" disabled>打断</button>
      <button id="hangup" class="hangup" type="button" disabled>挂断</button>
    </div>
    <button class="back" id="exitText" type="button">返回文字</button>
  </footer>
  <span role="status" class="capture-toast" id="captureToast"></span>
  <dialog class="voice-dialog capture-dialog" id="captureDialog" aria-labelledby="captureTitle">
    <form method="dialog"><button type="submit" class="back">关闭</button></form>
    <h2 id="captureTitle">组内通话测试</h2>
    <section id="captureSetup">
      <p>开启后，每轮保存本机麦克风音频（静音时只留零值）、转写和时序。不会额外上传录音。正常通话的文字仍按原流程发送给所选模型。</p>
      <label>测试员代号 <input id="captureTester" maxlength="24" autocomplete="off" placeholder="例如 T03"></label>
      <label><input type="checkbox" id="captureConsent"> 我同意本轮录音，并知道导出后由测试组织者接收</label>
      <p id="captureSetupStatus" role="status"></p>
      <button type="button" class="call-control" id="captureArm">开启下一通采集</button>
      <button type="button" class="back" id="captureDisarm">取消开启</button>
    </section>
    <section id="captureActive" hidden>
      <p id="captureActiveInfo"></p>
      <button type="button" class="call-control" id="captureStop">停止采集，继续通话</button>
    </section>
    <section id="captureReview" hidden>
      <p id="captureStatus" role="status"></p>
      <label>复核轮次 <select id="captureRows"></select></label><p id="captureRange"></p>
      <button type="button" class="call-control" id="captureListen">试听这一段</button>
      <button type="button" class="call-control" id="captureListenPair">连听这一段和下一段</button>
      <audio id="captureAudio" controls preload="none"></audio>
      <label>关联书签（可选） <select id="captureBookmark"></select></label>
      <label>选择标签 <select id="captureLabel">
        <option value="">请选择</option><option value="unfinished">我还没说完</option>
        <option value="changed">后来改口或插话</option><option value="playback">旧回复没停／播放异常</option>
        <option value="unsure">不确定</option><option value="normal">正常对照</option>
      </select></label>
      <label id="captureNoteLabel" hidden>如果没被打断，原本想怎么把这句话说完？（可只写后半句）
        <textarea id="captureNote" maxlength="1000" rows="3"></textarea>
      </label>
      <button type="button" class="call-control" id="captureSaveLabel">保存本轮标注</button>
      <button type="button" class="back" id="captureOmit">排除这一段</button>
      <p>不会自动上传。先确认导出的文件可用，再清空这次采集。</p>
      <button type="button" class="call-control" id="captureFolder">导出到本机文件夹</button>
      <button type="button" class="call-control" id="captureZip">下载 ZIP</button>
      <button type="button" class="back" id="captureZipConfirm" hidden>我已确认 ZIP 下载完成</button>
      <button type="button" class="back" id="captureClear">清空本次采集</button>
    </section>
  </dialog>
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

    // Explicitly kept to localhost: this is not a remote recording/collection service.
    const localCapture = ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname)
      && !!window.VoxCallCapture && !!window.crypto?.randomUUID;
    let capture = null, armedTester = null, listenUrl = null, exportBusy = false, annotationDirty = false;
    let pendingZip = false, selectedReviewRow = "";
    const captureClips = new Map();
    const captureDialog = $('captureDialog');
    const captureButton = $('captureButton');
    const captureMark = $('captureMark');
    const captureStatus = $('captureStatus');
    const captureRows = $('captureRows');
    const captureAudio = $('captureAudio');
    const captureNote = $('captureNote');
    captureButton.hidden = !localCapture;

    function refreshCapture() {
      const recording = !!(capture?.build && !capture.closed);
      const pending = !!(capture?.closed && capture.samples);
      captureButton.textContent = recording ? '● 录音中' : pending ? '查看测试记录'
        : capture && !capture.closed ? '准备录音' : armedTester ? '本轮已开启采集' : '组内测试';
      captureButton.classList.toggle('capture-active', recording);
      captureMark.hidden = !recording;
      captureMark.disabled = !recording;
    }

    function finishCapture(reason) {
      if (capture && !capture.closed) capture.finish(reason);
      if (capture && !capture.samples) {
        capture.dispose();
        capture = null;
      }
      refreshCapture();
    }

    function clearListening() {
      captureAudio.pause();
      captureAudio.removeAttribute('src');
      captureAudio.load();
      if (listenUrl) URL.revokeObjectURL(listenUrl);
      listenUrl = null;
    }

    function reviewCapture() {
      const reviewing = !!(capture?.closed && capture.samples && !app.ws);
      const active = !!(capture && (!capture.closed || app.ws));
      $('captureStop').hidden = !!capture?.closed;
      $('captureActiveInfo').textContent = capture?.closed ? '采集已停止，挂断后可复核和导出。'
        : '采集仅在本机。可随时停止采集，通话不受影响。通话中用「刚才抢答了」打书签，挂断后复核。';
      $('captureSetup').hidden = reviewing || active;
      $('captureActive').hidden = !active;
      $('captureReview').hidden = !reviewing;
      if (!reviewing) return;
      const selected = captureRows.value;
      captureRows.replaceChildren();
      const rows = capture.rows();
      for (const row of rows) {
        const info = row.display_asr || row.decision_text || (row.turn_id ? '无识别文字' : '未提交尾段');
        const option = new Option('第 ' + row.index + ' 段 · ' + info.slice(0, 42) + (row.audio ? '' : '（已排除）'), row.id);
        option.disabled = !row.audio;
        captureRows.add(option);
      }
      if (rows.some(r => r.id === selected && r.audio)) captureRows.value = selected;
      $('captureZipConfirm').hidden = !pendingZip;
      captureStatus.textContent = rows.length + ' 段，' + rows.filter(r => r.audio).length + ' 个 WAV，' +
        capture.bookmarks.length + ' 枚书签。' + (capture.exported ? '已发起导出。' : '');
      syncCaptureAnnotation();
    }

    function syncCaptureAnnotation() {
      const mark = $('captureBookmark');
      const tag = $('captureLabel');
      const note = capture.notes.get(captureRows.value);
      const row = capture.rows().find(r => r.id === captureRows.value);
      const next = row && capture.rows()[row.index];
      mark.replaceChildren(new Option('不关联书签', ''));
      for (const b of capture.bookmarks) {
        mark.add(new Option(b.id + ' · 录音 ' + (b.mic_sample / SR).toFixed(1) + ' 秒', b.id));
      }
      mark.value = note?.bookmark_id || '';
      tag.value = note?.tag || '';
      captureNote.value = note?.intended_utterance || '';
      annotationDirty = false;
      selectedReviewRow = captureRows.value;
      $('captureNoteLabel').hidden = tag.value !== 'unfinished';
      $('captureListen').disabled = !row?.audio;
      $('captureListenPair').disabled = !row?.audio || !next?.audio;
      $('captureSaveLabel').disabled = !row?.audio;
      $('captureOmit').disabled = !row?.audio;
      $('captureRange').textContent = row?.audio ? '原始采集 ' + (row.start_sample / SR).toFixed(2) + '–' +
        (row.end_sample / SR).toFixed(2) + ' 秒' : '没有可选音频';
    }

    function listenCapture(pair) {
      const rows = capture.rows();
      const row = rows.find(r => r.id === captureRows.value);
      if (!row?.audio) return;
      const next = rows[row.index];
      if (pair && !next?.audio) return;
      clearListening();
      // Join adjacent, unedited PCM ranges. There is no inserted pause.
      const wav = capture.wav(pair ? {...row, end_sample: next.end_sample} : row);
      listenUrl = URL.createObjectURL(new Blob([wav], {type:'audio/wav'}));
      captureAudio.src = listenUrl;
      captureAudio.play().catch(() => {});
    }

    async function exportCapture(asZip) {
      const rec = capture;
      if (!rec?.closed || !rec.samples || app.ws || exportBusy) return;
      if (annotationDirty) {
        captureStatus.textContent = '先保存当前标注，或重新选择轮次放弃编辑，再导出。';
        return;
      }
      exportBusy = true;
      const folder = 'voxdesk-test-' + rec.id + '-' + crypto.randomUUID().slice(0, 8);
      try {
        // Obtain the handle while still in the click gesture; no permission is cached.
        const parent = asZip ? null : await window.showDirectoryPicker({mode: 'readwrite'});
        const files = rec.files();
        if (parent) {
          const dir = await parent.getDirectoryHandle(folder, {create:true});
          for (const {name, bytes} of files) {
            const file = await dir.getFileHandle(name, {create:true});
            const stream = await file.createWritable();
            try { await stream.write(bytes); await stream.close(); }
            catch (e) { try { await stream.abort(); } catch (_) {} throw e; }
          }
          pendingZip = false;
          $('captureZipConfirm').hidden = true;
          rec.exported = true;
          captureStatus.textContent = '已保存到子文件夹 ' + folder + '，共 ' + files.length + ' 个文件。';
        } else {
          const url = URL.createObjectURL(window.VoxCallCapture.zipFiles(files));
          const a = document.createElement('a');
          a.href = url; a.download = folder + '.zip'; document.body.appendChild(a);
          a.click(); a.remove();
          setTimeout(() => URL.revokeObjectURL(url), 30000);
          pendingZip = true;
          $('captureZipConfirm').hidden = false;
          captureStatus.textContent = '已发起 ZIP 下载。核对完整后，再点「我已确认 ZIP 下载完成」。';
        }
      } catch (err) {
        captureStatus.textContent = err.name === 'AbortError' ? '已取消导出，录音仍保留。'
          : '导出未完成，录音仍保留；若已写出部分文件夹，请勿交接。也可选择下载 ZIP。';
      } finally { exportBusy = false; }
    }

    captureButton.addEventListener('click', () => { reviewCapture(); captureDialog.showModal(); });
    captureDialog.addEventListener('close', clearListening);
    captureNote.addEventListener('input', () => { annotationDirty = true; });
    $('captureBookmark').addEventListener('change', () => { annotationDirty = true; });
    $('captureLabel').addEventListener('change', () => {
      annotationDirty = true;
      $('captureNoteLabel').hidden = $('captureLabel').value !== 'unfinished';
    });
    $('captureArm').addEventListener('click', () => {
      const tester = $('captureTester').value.trim();
      if (!/^[A-Za-z0-9_-]{1,24}$/.test(tester) || !$('captureConsent').checked) {
        $('captureSetupStatus').textContent = '填写不含姓名的代号（字母、数字、下划线或连字符），并主动确认。';
        return;
      }
      armedTester = tester;
      $('captureConsent').checked = false;
      $('captureSetupStatus').textContent = '';
      captureDialog.close(); refreshCapture();
    });
    $('captureDisarm').addEventListener('click', () => {
      armedTester = null; $('captureConsent').checked = false; captureDialog.close(); refreshCapture();
    });
    $('captureStop').addEventListener('click', () => {
      finishCapture('tester_stopped'); reviewCapture();
    });
    captureMark.addEventListener('click', () => {
      if (!capture?.build || capture.closed) return;
      const id = capture.mark();
      $('captureToast').textContent = '已标记 ' + id + '，挂断后确认是哪一轮。';
    });
    captureRows.addEventListener('change', () => {
      if (annotationDirty && !window.confirm('切换轮次会放弃当前未保存的标注。继续吗？')) {
        captureRows.value = selectedReviewRow; return;
      }
      clearListening(); syncCaptureAnnotation();
    });
    $('captureListen').addEventListener('click', () => listenCapture(false));
    $('captureListenPair').addEventListener('click', () => listenCapture(true));
    $('captureSaveLabel').addEventListener('click', () => {
      if (exportBusy) return;
      try {
        capture.label(captureRows.value, $('captureLabel').value, captureNote.value, $('captureBookmark').value);
        annotationDirty = false;
        pendingZip = false; $('captureZipConfirm').hidden = true;
        captureStatus.textContent = '已保存本人的补记，可以继续标其他轮次。';
      } catch (e) { captureStatus.textContent = e.message; }
    });
    $('captureOmit').addEventListener('click', () => {
      if (exportBusy || !window.confirm('从本次待导出的包中删除这一段的音频和文字？已经导出的副本不会改变。')) return;
      pendingZip = false; clearListening(); capture.omit(captureRows.value); reviewCapture();
    });
    $('captureFolder').hidden = typeof window.showDirectoryPicker !== 'function';
    $('captureFolder').addEventListener('click', () => exportCapture(false));
    $('captureZip').addEventListener('click', () => exportCapture(true));
    $('captureZipConfirm').addEventListener('click', () => {
      if (!pendingZip || !capture?.closed || annotationDirty || exportBusy) return;
      capture.exported = true; pendingZip = false; $('captureZipConfirm').hidden = true;
      captureStatus.textContent = '已确认 ZIP 下载完成，可开始新通话。';
    });
    $('captureClear').addEventListener('click', () => {
      if (exportBusy || !window.confirm('清空浏览器里的本次测试录音和标注？已导出的文件不会删除。')) return;
      clearListening(); capture.dispose(); capture = null; captureRows.replaceChildren();
      captureNote.value = ''; captureStatus.textContent = ''; annotationDirty = false; pendingZip = false;
      captureDialog.close(); refreshCapture();
    });

    function trackPcm(pcm) { if (capture?.build && !capture.closed) capture.pcm(pcm, app.muted); }



    /* ------------------------------------------------ 启动/挂断/退出 */

    function canLeave() {
      if (capture?.samples && (!capture.exported || annotationDirty)) {
        if (!capture.closed) {
          setNote('请先挂断，再决定是否导出测试录音。');
        } else if (!captureDialog.open) {
          reviewCapture(); captureDialog.showModal();
        }
        return false;
      }
      return !exportBusy;
    }

    function exit(reason) {
      if (exited || closed || !canLeave()) return;
      exited = true;
      endCall();
      onExit(reason, { conversationId: app.conversationId });
    }

    async function startCall() {
      if (closed || (app.phase !== 'idle' && app.phase !== 'error')) return;
      if (capture?.samples && (!capture.exported || annotationDirty)) {
        if (!captureDialog.open) { reviewCapture(); captureDialog.showModal(); }
        return;
      }
      if (capture && exportBusy) return;
      if (capture) { clearListening(); capture.dispose(); capture = null; pendingZip = false; }
      app.endpointPolicy = el.endpointPolicy.value;
      if (localCapture && armedTester) {
        capture = new window.VoxCallCapture.Capture({
          id: crypto.randomUUID(), tester: armedTester, policy: app.endpointPolicy,
        });
        armedTester = null;
      }
      $('captureToast').textContent = '';
      refreshCapture();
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
        if (online || capture) {
          const ready = await new Promise(resolve => {
            const socket = app.ws;
            const timer = setTimeout(() => resolve(false), 45000);
            app.readyWait = ok => { clearTimeout(timer); app.readyWait = null; resolve(ok); };
            socket.send(JSON.stringify({ t: 'start', mode: app.mode, endpoint_policy: app.endpointPolicy,
              ...(capture ? {capture_feedback: true} : {}) }));
          });
          if (app.ctx !== ctx) return;
          if (!ready) throw new Error(capture ? '组内测试协议未就绪，未开始录音' : '未能启用所选耳机话轮策略');
        } else {
          app.ws.send(JSON.stringify({ t: 'start', mode: app.mode }));
        }

        await openMic(ctx);
        if (app.ctx !== ctx) return;
        app.startedAt = performance.now();
        app.timerId = setInterval(tick, 500);
      } catch (err) {
        if (ctx && app.ctx !== ctx) return;
        endCall(true, 'start_error');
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

    function endCall(notifyServer = true, reason = "hangup") {
      clearTimeout(app.hangupTimer);
      app.hangupTimer = 0;
      releaseAudio();
      finishCapture(reason);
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

    function finishHangup(note, reason = "hangup") {
      const info = { conversationId: app.conversationId };
      endCall(false, reason);
      if (captureDialog.open) reviewCapture();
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
        if (app.ws === socket) finishHangup('通话已结束，可以重拨。', 'hangup_ack_timeout');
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
      const why = app.phase === "disconnecting" ? "hangup" : "disconnect";
      app.ws = null;
      finishHangup(note, why);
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
        endCall(true, 'uplink_overload');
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
      trackPcm(pcm);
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
      trackPcm(pcm);
    }

    /* ------------------------------------------------ 播放 */

    function playAudio(msg) {
      if (app.dropAudio || !app.ctx) {
        if (capture && msg.reply_id) capture.event('audio_not_scheduled', {reply_id: msg.reply_id, sid: msg.sid});
        return;
      }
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
      if (capture?.build && !capture.closed && msg.reply_id) {
        const stamp = app.ctx.getOutputTimestamp?.();
        const estimate = stamp?.performanceTime > 0
          ? stamp.performanceTime + (at - stamp.contextTime) * 1000 - capture.origin : null;
        const ref = {reply_id: msg.reply_id, sid: msg.sid, scheduled_context_s: at,
          scheduled_end_context_s: app.nextTime, output_start_est_client_ms: estimate};
        captureClips.set(src, ref);
        capture.event('audio_scheduled', ref);
      }
      const clip = { start: at, end: app.nextTime, frames: analyseMouth(ch, buf.sampleRate) };
      app.lipClips.push(clip);
      src.onended = () => {
        const ref = captureClips.get(src);
        if (ref) capture?.event('audio_source_ended', ref);
        captureClips.delete(src);
        app.sources = app.sources.filter((source) => source !== src);
        app.lipClips = app.lipClips.filter((item) => item !== clip);
      };
    }

    function stopSources() {
      for (const s of app.sources) {
        const ref = captureClips.get(s);
        if (ref) {
          const scheduled = ref.scheduled_context_s;
          const now = app.ctx?.currentTime ?? null;
          capture?.event('audio_stop_requested', {...ref, stop_context_s: now,
            cancelled_before_scheduled_start: now === null ? null : now < scheduled});
          captureClips.delete(s);
        }
        try { s.stop(); } catch (_) {}
      }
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
      if (capture && msg.t !== 'ready') capture.server(msg);
      if (app.phase === 'disconnecting' && msg.t !== 'ended') return;
      switch (msg.t) {
        case 'ended':
          finishHangup();
          break;
        case 'ready':
          if (app.readyWait) {
            if (msg.endpoint_policy !== app.endpointPolicy || (capture && !capture.ready(msg))) {
              app.readyWait(false);
              return;
            }
            app.readyWait(true);
            refreshCapture();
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
            finishHangup(msg.msg || '在线话轮失败，已挂断', 'endpoint_error');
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
      const url = layerUrl('vox-chibi-live2d/vox_chibi.model3.json');
      fetch(url, { cache: 'no-store' })
        .then(response => response.ok ? response.json() : null)
        .catch(() => null)
        .then(settings => {
          if (closed) return;
          if (settings?.FileReferences) loadLive2D(url, settings, probePortrait);
          else probePortrait();
        });
    }

    function probePortrait() {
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

    function loadLive2D(url, settings, fallback = probeSprite) {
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
        model.internalModel.on('beforeModelUpdate', () => {
          const cm = model.internalModel.coreModel;
          const t = performance.now() / 1000;
          const original = url.includes('vox-chibi-live2d/');
          if (original) {
            const thinking = app.phase === 'thinking';
            cm.setParameterValueById('ParamAngleX', Math.sin(t * .65) * 4);
            cm.setParameterValueById('ParamAngleY', Math.sin(t * .83) * 2 + (thinking ? 3 : 0));
            cm.setParameterValueById('ParamAngleZ', Math.sin(t * .51) * 2 + (app.phase === 'listening' ? -2 : 0));
            cm.setParameterValueById('ParamEyeBallX', Math.sin(t * .27) * .2);
            cm.setParameterValueById('ParamEyeBallY', thinking ? .25 : 0);
          }
          setLive2DMouth(app.mouthOpen);
        });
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
        console.warn('[call] live2d load failed, using fallback', e);
        fallback();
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
      if (capture?.build) capture.event('mute_toggle', {muted: app.muted});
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

    const beforeUnload = (ev) => {
      if (capture?.samples && (!capture.exported || annotationDirty)) {
        ev.preventDefault(); ev.returnValue = '';
        return;
      }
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
      canLeave,
      destroy() {
        if (closed) return;
        closed = true;
        endCall(true, "component_closed");
        clearListening();
        capture?.dispose();
        capture = null;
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
