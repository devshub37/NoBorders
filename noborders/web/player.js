'use strict';

import {
  ASPECT_MODES,
  AUDIO_EXT_RE,
  EQ_PRESETS,
  SPEAKER_SVG,
  SUB_EXT_RE,
  escapeHtml,
  formatLengthDisplay,
  formatRate,
  isAudioName,
  isMediaName,
  millisToString,
  parseJumpToTimeMs,
  parseSubtitles,
  rateToSpeedProgress,
  shouldResume,
  speedProgressToRate,
} from './js/player/player-utils.js';
import { createAudioEqController } from './js/player/player-audio-eq.js';
import { buildDrawerHtml, buildPanelHtml } from './js/player/player-panels.js';

let activeInstance = null;

export function mount(container, opts = {}) {
  destroy();
  const standalone = Boolean(opts.standalone);
  const state = {
    queue: Array.isArray(opts.items) ? opts.items.slice() : [],
    index: Number.isInteger(opts.startIndex) ? opts.startIndex : 0,
    aspectIdx: 0,
    showRemaining: localStorage.getItem('nbp_show_remaining') === '1',
    repeatOne: false,
    locked: false,
    rate: 1.0,
    volume: 1.0,
    muted: false,
    ab: { active: false, startMs: -1, stopMs: -1 },
    subCues: [],
    subName: '',
    subDelayUs: 0,
    eqEnabled: false,
    eqPreset: 'Flat',
    eqPreAmp: 0,
    eqGains: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    sleepEndAt: 0,
    sleepStopAtEnd: false,
    activePanel: '',
    drawerOpen: false,
    objectUrls: [],
    lastSavedSec: -1,
    lastTapSide: '',
    lastTapAt: 0,
    scrubbing: false,
  };

  const root = document.createElement('div');
  root.className =
    'nbp-root nbp-hud-on' + (standalone ? ' nbp-standalone' : '') + (state.queue.length ? '' : ' nbp-empty');
  root.innerHTML = `
      <div class="nbp-video-wrap" data-role="stage">
        <video class="nbp-video" data-role="video" playsinline preload="metadata" crossorigin="anonymous"></video>
      </div>

      <div class="nbp-audio-stage nbp-hidden" data-role="audioStage">
        <div class="nbp-audio-disc">
          <svg width="48" height="48" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>
        </div>
        <h3 class="nbp-audio-title" data-role="audioTitle">Audio</h3>
        <div class="nbp-audio-meta" data-role="audioMeta"></div>
        <canvas class="nbp-viz" data-role="viz" width="360" height="54"></canvas>
      </div>

      <div class="nbp-empty-stage nbp-hidden" data-role="emptyStage">
        <div class="nbp-audio-disc" style="width:88px;height:88px;">
          <svg width="34" height="34" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"/></svg>
        </div>
        <h2>NoBorders Media Player</h2>
        <p>Drop any video, audio, or subtitle (.srt / .vtt) file here — or pick files from this device or a connected phone.</p>
        <div class="nbp-empty-actions">
          <button class="nbp-btn nbp-btn-brown" data-act="openFile" type="button">Open File…</button>
          ${opts.onBrowseLibrary ? '<button class="nbp-btn" data-act="toggleDrawer" type="button">Browse Phone / Computer</button>' : ''}
        </div>
      </div>

      <div class="nbp-buffering nbp-hidden" data-role="spinner"></div>
      <div class="nbp-subtitle-overlay nbp-hidden" data-role="subOverlay"></div>
      <div class="nbp-banner nbp-hidden" data-role="banner"></div>

      <div class="nbp-error-box nbp-hidden" data-role="errorBox">
        <h3>Cannot Play Media</h3>
        <p data-role="errorText"></p>
        <div class="nbp-empty-actions">
          <button class="nbp-btn nbp-btn-brown" data-act="openFile" type="button">Open Another File</button>
          <a class="nbp-btn" data-role="errorDownload" download>Download File</a>
        </div>
      </div>

      <div class="nbp-hud" data-role="hud">
        <div class="nbp-hud-top">
          <button class="nbp-btn nbp-btn-icon" data-act="openFile" type="button" title="Open file (video, audio, .srt/.vtt)">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>
          </button>
          <div class="nbp-title-block">
            <div class="nbp-title-text" data-role="titleText">NoBorders Media Player</div>
            <div class="nbp-subtitle-text" data-role="metaLine"></div>
          </div>
          <button class="nbp-btn nbp-btn-brown nbp-hidden" data-act="unlock" type="button">Unlock</button>
          <div class="nbp-controls-right" data-role="topActions">
            <button class="nbp-btn" data-act="toggleDrawer" type="button" title="Queue &amp; Library">Queue</button>
            <button class="nbp-btn nbp-btn-icon" data-act="openStats" type="button" title="Media info (I)">i</button>
            <button class="nbp-btn nbp-btn-icon" data-act="openOptions" type="button" title="More options">⋯</button>
            ${opts.onClose ? '<button class="nbp-btn nbp-btn-icon" data-act="close" type="button" title="Close">✕</button>' : ''}
          </div>
        </div>

        <div class="nbp-hud-bottom" data-role="hudBottom">
          <div class="nbp-scrub-row">
            <span class="nbp-time" data-role="timeNow">00:00</span>
            <div class="nbp-scrub-track" data-role="scrubTrack">
              <div class="nbp-scrub-rail">
                <div class="nbp-scrub-buf" data-role="scrubBuf" style="width:0%"></div>
                <div class="nbp-scrub-ab nbp-hidden" data-role="scrubAb"></div>
                <div class="nbp-scrub-fill" data-role="scrubFill" style="width:0%"></div>
                <div class="nbp-scrub-pin nbp-scrub-pin-a nbp-hidden" data-role="pinA"></div>
                <div class="nbp-scrub-pin nbp-scrub-pin-b nbp-hidden" data-role="pinB"></div>
                <div class="nbp-scrub-thumb" data-role="scrubThumb" style="left:0%"></div>
              </div>
              <div class="nbp-scrub-tip nbp-hidden" data-role="scrubTip">00:00</div>
            </div>
            <button class="nbp-time nbp-time-right" data-role="timeTotal" data-act="toggleRemaining" type="button" title="Toggle remaining / total">--:--</button>
          </div>

          <div class="nbp-controls-row">
            <div class="nbp-controls-right">
              <button class="nbp-btn nbp-btn-icon" data-act="lock" type="button" title="Lock controls">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>
              </button>
            </div>
            <div class="nbp-controls-center">
              <button class="nbp-btn nbp-btn-icon" data-act="prev" type="button" title="Previous">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><rect x="5" y="5" width="3" height="14"/><polygon points="19 5 9 12 19 19 19 5"/></svg>
              </button>
              <button class="nbp-btn" data-act="rew" type="button" title="Back 10s (← / J)">−10s</button>
              <button class="nbp-btn nbp-btn-play" data-act="play" data-role="playBtn" type="button" title="Play / Pause (Space / K)">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"/></svg>
              </button>
              <button class="nbp-btn" data-act="fwd" type="button" title="Forward 10s (→ / L)">+10s</button>
              <button class="nbp-btn nbp-btn-icon" data-act="next" type="button" title="Next">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 5 15 12 5 19 5 5"/><rect x="16" y="5" width="3" height="14"/></svg>
              </button>
            </div>
            <div class="nbp-controls-right">
              <button class="nbp-btn" data-act="openSpeed" data-role="speedBtn" type="button" title="Playback speed ([ / ])">1x</button>
              <button class="nbp-btn" data-act="cycleAspect" data-role="aspectBtn" type="button" title="Aspect ratio (A)">Fit</button>
              <button class="nbp-btn" data-act="openSubs" data-role="subsBtn" type="button" title="Subtitles">CC</button>
              <button class="nbp-btn nbp-btn-icon" data-act="openEq" type="button" title="Equalizer &amp; Boost">EQ</button>
              <button class="nbp-btn nbp-btn-icon" data-act="mute" data-role="muteBtn" type="button" title="Mute (M)">${SPEAKER_SVG}</button>
              <input class="nbp-vol-slider" data-role="volSlider" type="range" min="0" max="2" step="0.02" value="1" title="Volume (up to 200% boost)" />
              <button class="nbp-btn nbp-btn-icon" data-act="pip" type="button" title="Picture-in-Picture (P)">PiP</button>
              <button class="nbp-btn nbp-btn-icon" data-act="fullscreen" type="button" title="Fullscreen (F)">⛶</button>
            </div>
          </div>
        </div>
      </div>

      <div class="nbp-panel-backdrop nbp-hidden" data-role="panelBackdrop">
        <div class="nbp-panel" data-role="panelBox"></div>
      </div>

      <aside class="nbp-drawer nbp-hidden" data-role="drawer"></aside>
      <div class="nbp-drop-mask nbp-hidden" data-role="dropMask">Drop video, audio, or subtitle (.srt / .vtt)</div>
      <input type="file" data-role="fileInput" multiple accept="video/*,audio/*,.mkv,.avi,.flac,.ogg,.opus,.srt,.vtt" hidden />
      <input type="file" data-role="subInput" accept=".srt,.vtt" hidden />
    `;

  container.innerHTML = '';
  container.appendChild(root);

  const q = (role) => root.querySelector(`[data-role="${role}"]`);
  const video = q('video');
  const audioStage = q('audioStage');
  const emptyStage = q('emptyStage');
  const spinner = q('spinner');
  const subOverlay = q('subOverlay');
  const banner = q('banner');
  const errorBox = q('errorBox');
  const errorDownload = q('errorDownload');
  const panelBackdrop = q('panelBackdrop');
  const panelBox = q('panelBox');
  const drawer = q('drawer');
  const fileInput = q('fileInput');
  const subInput = q('subInput');
  const volSlider = q('volSlider');
  const vizCanvas = q('viz');

  let bannerTimer = null;
  let hudTimer = null;
  let sleepTimer = null;
  let loadSeq = 0;
  let destroyed = false;
  let pendingResumeSec = 0;
  const reducedMotion = Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);

  const audioEq = createAudioEqController({
    video,
    volSlider,
    muteBtn: q('muteBtn'),
    audioStage,
    vizCanvas,
    state,
    reducedMotion,
  });

  function showBanner(msg) {
    banner.textContent = msg;
    banner.classList.remove('nbp-hidden');
    if (bannerTimer) clearTimeout(bannerTimer);
    bannerTimer = setTimeout(() => banner.classList.add('nbp-hidden'), 1700);
  }

  function revealHud() {
    root.classList.add('nbp-hud-on');
    if (hudTimer) clearTimeout(hudTimer);
    if (!video.paused && !state.scrubbing && !state.activePanel && !state.drawerOpen && state.queue.length) {
      hudTimer = setTimeout(() => {
        if (!video.paused && !state.scrubbing && !state.activePanel && !state.drawerOpen) {
          root.classList.remove('nbp-hud-on');
        }
      }, 3000);
    }
  }

  function currentItem() {
    return state.queue[state.index] || null;
  }

  function resumeStorageKey(item) {
    const key = item.resumeKey || item.name || item.url || 'media';
    return 'nbp_resume_' + key;
  }

  function saveResume(force = false) {
    const item = currentItem();
    if (!item || !Number.isFinite(video.duration)) return;
    const ms = Math.floor(video.currentTime * 1000);
    const sec = Math.floor(ms / 1000);
    if (!force && (sec === state.lastSavedSec || sec % 5 !== 0)) return;
    state.lastSavedSec = sec;
    if (shouldResume(ms, Math.floor(video.duration * 1000))) {
      try {
        localStorage.setItem(resumeStorageKey(item), String(ms));
      } catch (_) {}
    }
  }

  function clearResume() {
    const item = currentItem();
    if (!item) return;
    try {
      localStorage.removeItem(resumeStorageKey(item));
    } catch (_) {}
  }

  function updateMetaLine() {
    const item = currentItem();
    if (!item) {
      q('metaLine').textContent = '';
      return;
    }
    const parts = [item.source || (isAudioName(item.name, item.mime) ? 'Audio' : 'Video')];
    if (state.queue.length > 1) parts.push(`${state.index + 1}/${state.queue.length}`);
    if (state.sleepStopAtEnd) parts.push('Sleep: End');
    else if (state.sleepEndAt > Date.now()) {
      parts.push('Sleep: ' + millisToString(state.sleepEndAt - Date.now()));
    }
    if (state.ab.active) {
      const a = millisToString(Math.max(0, state.ab.startMs));
      const b = state.ab.stopMs >= 0 ? millisToString(state.ab.stopMs) : '…';
      parts.push(`A–B ${a}–${b}`);
    }
    q('metaLine').textContent = parts.join(' · ');
  }

  function updateTransportUi() {
    const paused = video.paused;
    q('playBtn').innerHTML = paused
      ? '<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"/></svg>'
      : '<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/></svg>';
    root.querySelector('[data-act="prev"]').disabled = state.index <= 0;
    root.querySelector('[data-act="next"]').disabled = state.index + 1 >= state.queue.length;
    q('speedBtn').textContent = formatRate(state.rate);
    q('speedBtn').classList.toggle('nbp-btn-brown', Math.abs(state.rate - 1) > 0.01);
    const asp = ASPECT_MODES[state.aspectIdx];
    q('aspectBtn').textContent = asp.label;
    q('aspectBtn').classList.toggle('nbp-btn-brown', asp.key !== 'fit');
    q('subsBtn').classList.toggle('nbp-btn-brown', state.subCues.length > 0);
    const unlockBtn = root.querySelector('[data-act="unlock"]');
    unlockBtn.classList.toggle('nbp-hidden', !state.locked);
    q('topActions').classList.toggle('nbp-hidden', state.locked);
    q('hudBottom').classList.toggle('nbp-hidden', state.locked);
    updateMetaLine();
  }

  function updateScrubber() {
    const durMs = Number.isFinite(video.duration) && video.duration > 0 ? video.duration * 1000 : 0;
    const posMs = (video.currentTime || 0) * 1000;
    q('timeNow').textContent = millisToString(posMs);
    q('timeTotal').textContent = formatLengthDisplay(posMs, durMs, state.showRemaining);
    const pct = durMs > 0 ? Math.max(0, Math.min(100, (posMs / durMs) * 100)) : 0;
    q('scrubFill').style.width = `${pct}%`;
    q('scrubThumb').style.left = `${pct}%`;
    if (durMs > 0 && video.buffered && video.buffered.length) {
      const endSec = video.buffered.end(video.buffered.length - 1);
      q('scrubBuf').style.width = `${Math.max(0, Math.min(100, ((endSec * 1000) / durMs) * 100))}%`;
    } else {
      q('scrubBuf').style.width = '0%';
    }
    const pinA = q('pinA');
    const pinB = q('pinB');
    const abBar = q('scrubAb');
    if (state.ab.active && durMs > 0 && state.ab.startMs >= 0) {
      const aPct = Math.max(0, Math.min(100, (state.ab.startMs / durMs) * 100));
      pinA.style.left = `${aPct}%`;
      pinA.classList.remove('nbp-hidden');
      if (state.ab.stopMs > state.ab.startMs) {
        const bPct = Math.max(0, Math.min(100, (state.ab.stopMs / durMs) * 100));
        pinB.style.left = `${bPct}%`;
        pinB.classList.remove('nbp-hidden');
        abBar.style.left = `${aPct}%`;
        abBar.style.width = `${Math.max(0.5, bPct - aPct)}%`;
        abBar.classList.remove('nbp-hidden');
      } else {
        pinB.classList.add('nbp-hidden');
        abBar.classList.add('nbp-hidden');
      }
    } else {
      pinA.classList.add('nbp-hidden');
      pinB.classList.add('nbp-hidden');
      abBar.classList.add('nbp-hidden');
    }
  }

  function updateSubOverlay() {
    if (!state.subCues.length) {
      subOverlay.classList.add('nbp-hidden');
      return;
    }
    const shiftedMs = video.currentTime * 1000 - state.subDelayUs / 1000;
    const cue = state.subCues.find((c) => shiftedMs >= c.startMs && shiftedMs <= c.endMs);
    if (cue) {
      subOverlay.textContent = cue.text;
      subOverlay.classList.remove('nbp-hidden');
    } else {
      subOverlay.classList.add('nbp-hidden');
    }
  }

  function applyAspect() {
    ASPECT_MODES.forEach((m) => {
      if (m.cls) video.classList.remove(m.cls);
    });
    const cur = ASPECT_MODES[state.aspectIdx];
    if (cur.cls) video.classList.add(cur.cls);
    updateTransportUi();
  }

  function startPlaybackForResolvedItem(item) {
    errorDownload.href = item.downloadUrl || item.url || '#';
    errorDownload.setAttribute('download', item.name || 'media');
    errorDownload.onclick = item.onDownload
      ? (ev) => {
          ev.preventDefault();
          item.onDownload(item);
        }
      : null;

    audioEq.ensureWebAudio();
    video.src = item._usedFallback && item.fallbackUrl ? item.fallbackUrl : item.url;
    video.playbackRate = state.rate;
    video.load();
    video
      .play()
      .then(() => {
        audioEq.resumeContext();
        audioEq.startVizIfAudio();
      })
      .catch(() => {});
  }

  async function loadCurrent() {
    const mySeq = ++loadSeq;
    const item = currentItem();
    errorBox.classList.add('nbp-hidden');
    state.ab = { active: false, startMs: -1, stopMs: -1 };
    state.subCues = [];
    state.subName = '';
    state.subDelayUs = 0;
    state.lastSavedSec = -1;
    pendingResumeSec = 0;
    subOverlay.classList.add('nbp-hidden');

    if (!item) {
      root.classList.add('nbp-empty');
      emptyStage.classList.remove('nbp-hidden');
      audioStage.classList.add('nbp-hidden');
      spinner.classList.add('nbp-hidden');
      q('titleText').textContent = 'NoBorders Media Player';
      video.removeAttribute('src');
      updateTransportUi();
      return;
    }

    item._usedFallback = false;
    item._refreshedAfterError = false;

    root.classList.remove('nbp-empty');
    emptyStage.classList.add('nbp-hidden');
    spinner.classList.remove('nbp-hidden');
    const isAud = isAudioName(item.name, item.mime);
    audioStage.classList.toggle('nbp-hidden', !isAud);
    video.classList.toggle('nbp-hidden', isAud);
    q('titleText').textContent = item.name || 'Media';
    q('audioTitle').textContent = item.name || 'Audio';
    const ext = (item.name || '').includes('.') ? item.name.split('.').pop().toUpperCase() : 'MEDIA';
    q('audioMeta').innerHTML = `<span class="nbp-pill">${escapeHtml(ext)}</span><span class="nbp-pill">${escapeHtml(item.source || 'Stream')}</span>`;
    updateTransportUi();
    if (state.drawerOpen) renderDrawer();

    if (typeof item.resolveUrls === 'function') {
      try {
        const resolved = await item.resolveUrls(item, { forceRefresh: false });
        if (destroyed || mySeq !== loadSeq) return;
        if (resolved && typeof resolved === 'object') {
          item.url = resolved.url || item.url || '';
          item.fallbackUrl = resolved.fallbackUrl !== undefined ? resolved.fallbackUrl : item.fallbackUrl || '';
          item.downloadUrl = resolved.downloadUrl !== undefined ? resolved.downloadUrl : item.downloadUrl || item.url;
        }
      } catch (err) {
        if (destroyed || mySeq !== loadSeq) return;
        spinner.classList.add('nbp-hidden');
        q('errorText').textContent = (err && err.message) || 'Could not authorize media stream.';
        errorBox.classList.remove('nbp-hidden');
        revealHud();
        return;
      }
    }

    if (!item.url) {
      spinner.classList.add('nbp-hidden');
      q('errorText').textContent = 'Missing media stream URL.';
      errorBox.classList.remove('nbp-hidden');
      revealHud();
      return;
    }

    startPlaybackForResolvedItem(item);
  }

  function setRate(rate, announce = true) {
    const target = Math.max(0.25, Math.min(8, Number(rate) || 1));
    state.rate = target;
    try {
      video.playbackRate = target;
    } catch (_) {
      showBanner('Browser limited max speed');
    }
    if (announce) showBanner(`Speed ${formatRate(video.playbackRate)}`);
    updateTransportUi();
  }

  function seekRelative(deltaSec) {
    const dur = Number.isFinite(video.duration) ? video.duration : Infinity;
    video.currentTime = Math.max(0, Math.min(dur, (video.currentTime || 0) + deltaSec));
    showBanner(deltaSec >= 0 ? `+${deltaSec}s` : `${deltaSec}s`);
    revealHud();
    updateScrubber();
    updateSubOverlay();
  }

  function togglePlay() {
    if (!currentItem()) {
      fileInput.click();
      return;
    }
    audioEq.resumeContext();
    if (video.paused) {
      video.play().catch(() => {});
      audioEq.startVizIfAudio();
    } else {
      video.pause();
      saveResume(true);
    }
    revealHud();
    updateTransportUi();
  }

  function toggleAbStep() {
    const t = Math.floor((video.currentTime || 0) * 1000);
    if (!state.ab.active) {
      state.ab = { active: true, startMs: t, stopMs: -1 };
      showBanner(`A–B start at ${millisToString(t)}`);
    } else if (state.ab.stopMs < 0) {
      state.ab =
        t > state.ab.startMs
          ? { active: true, startMs: state.ab.startMs, stopMs: t }
          : { active: true, startMs: t, stopMs: state.ab.startMs };
      showBanner(`Looping ${millisToString(state.ab.startMs)} – ${millisToString(state.ab.stopMs)}`);
    } else {
      state.ab = { active: false, startMs: -1, stopMs: -1 };
      showBanner('A–B repeat cleared');
    }
    updateScrubber();
    updateMetaLine();
  }

  function closePanel() {
    state.activePanel = '';
    panelBackdrop.classList.add('nbp-hidden');
    panelBox.innerHTML = '';
    revealHud();
  }

  function openPanel(name) {
    state.activePanel = name;
    panelBackdrop.classList.remove('nbp-hidden');
    root.classList.add('nbp-hud-on');
    panelBox.innerHTML = buildPanelHtml(name, { state, video, item: currentItem() });
  }

  function setSleepMinutes(mins) {
    if (sleepTimer) {
      clearInterval(sleepTimer);
      sleepTimer = null;
    }
    state.sleepStopAtEnd = false;
    if (mins <= 0) {
      state.sleepEndAt = 0;
      showBanner('Sleep timer off');
    } else {
      state.sleepEndAt = Date.now() + mins * 60000;
      showBanner(`Sleep timer: ${mins}m`);
      sleepTimer = setInterval(() => {
        if (Date.now() >= state.sleepEndAt) {
          clearInterval(sleepTimer);
          sleepTimer = null;
          state.sleepEndAt = 0;
          video.pause();
          showBanner('Sleep timer paused playback');
          revealHud();
        }
        updateMetaLine();
      }, 1000);
    }
    updateMetaLine();
  }

  function renderDrawer() {
    drawer.innerHTML = buildDrawerHtml({ state, hasBrowseLibrary: Boolean(opts.onBrowseLibrary) });
  }

  function handleFiles(fileList) {
    const files = Array.from(fileList || []);
    const media = [];
    let subFile = null;
    for (const f of files) {
      if (SUB_EXT_RE.test(f.name)) subFile = f;
      else if (isMediaName(f.name, f.type)) {
        const url = URL.createObjectURL(f);
        state.objectUrls.push(url);
        media.push({
          name: f.name,
          url,
          mime: f.type || (AUDIO_EXT_RE.test(f.name) ? 'audio/mpeg' : 'video/mp4'),
          source: 'Local file',
          resumeKey: `${f.name}_${f.size}`,
        });
      }
    }
    if (media.length) {
      state.queue = media;
      state.index = 0;
      loadCurrent();
    }
    if (subFile) loadSubtitleFile(subFile);
  }

  function loadSubtitleFile(file) {
    const reader = new FileReader();
    reader.onload = () => {
      const cues = parseSubtitles(String(reader.result || ''));
      if (!cues.length) {
        showBanner(`No cues found in ${file.name}`);
        return;
      }
      state.subCues = cues;
      state.subName = file.name;
      updateSubOverlay();
      updateTransportUi();
      showBanner(`Loaded ${cues.length} subtitle cues`);
      if (state.activePanel === 'subs') openPanel('subs');
    };
    reader.readAsText(file);
  }

  root.addEventListener('click', (e) => {
    const actEl = e.target.closest('[data-act]');
    if (actEl) {
      const act = actEl.getAttribute('data-act');
      if (act === 'play') togglePlay();
      else if (act === 'rew') seekRelative(-10);
      else if (act === 'fwd') seekRelative(10);
      else if (act === 'prev' && state.index > 0) {
        saveResume(true);
        state.index--;
        loadCurrent();
      } else if (act === 'next' && state.index + 1 < state.queue.length) {
        saveResume(true);
        state.index++;
        loadCurrent();
      } else if (act === 'mute') {
        state.muted = !state.muted;
        audioEq.applyAudioNodes();
        showBanner(state.muted ? 'Muted' : 'Unmuted');
      } else if (act === 'lock') {
        state.locked = true;
        closePanel();
        updateTransportUi();
        revealHud();
      } else if (act === 'unlock') {
        state.locked = false;
        updateTransportUi();
        revealHud();
      } else if (act === 'toggleRemaining') {
        state.showRemaining = !state.showRemaining;
        localStorage.setItem('nbp_show_remaining', state.showRemaining ? '1' : '0');
        updateScrubber();
      } else if (act === 'cycleAspect') {
        state.aspectIdx = (state.aspectIdx + 1) % ASPECT_MODES.length;
        applyAspect();
        showBanner('Aspect: ' + ASPECT_MODES[state.aspectIdx].label);
      } else if (act === 'openSpeed') openPanel(state.activePanel === 'speed' ? '' : 'speed');
      else if (act === 'openSubs') openPanel('subs');
      else if (act === 'openEq') {
        audioEq.ensureWebAudio();
        openPanel('eq');
      } else if (act === 'openStats') openPanel('stats');
      else if (act === 'openOptions') openPanel('options');
      else if (act === 'openFile') fileInput.click();
      else if (act === 'toggleDrawer') {
        state.drawerOpen = !state.drawerOpen;
        drawer.classList.toggle('nbp-hidden', !state.drawerOpen);
        if (state.drawerOpen) renderDrawer();
        revealHud();
      } else if (act === 'openLib' && opts.onBrowseLibrary) {
        opts.onBrowseLibrary(drawer, (items, idx) => {
          state.queue = items;
          state.index = idx;
          state.drawerOpen = false;
          drawer.classList.add('nbp-hidden');
          loadCurrent();
        });
      } else if (act === 'pip') {
        if (document.pictureInPictureElement) document.exitPictureInPicture().catch(() => {});
        else if (video.requestPictureInPicture) video.requestPictureInPicture().catch(() => showBanner('PiP unavailable'));
      } else if (act === 'fullscreen') {
        if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
        else if (root.requestFullscreen) root.requestFullscreen().catch(() => {});
      } else if (act === 'close' && opts.onClose) opts.onClose();
      return;
    }

    if (e.target.closest('[data-pclose]') || e.target === panelBackdrop) {
      closePanel();
      return;
    }
    const pOpen = e.target.closest('[data-popen]');
    if (pOpen) {
      openPanel(pOpen.getAttribute('data-popen'));
      return;
    }
    const qIdx = e.target.closest('[data-qidx]');
    if (qIdx) {
      saveResume(true);
      state.index = parseInt(qIdx.getAttribute('data-qidx'), 10);
      loadCurrent();
      return;
    }
    const rateBtn = e.target.closest('[data-rate]');
    if (rateBtn) {
      setRate(parseFloat(rateBtn.getAttribute('data-rate')));
      openPanel('speed');
      return;
    }
    const aspBtn = e.target.closest('[data-asp]');
    if (aspBtn) {
      state.aspectIdx = parseInt(aspBtn.getAttribute('data-asp'), 10);
      applyAspect();
      closePanel();
      return;
    }
    const subD = e.target.closest('[data-subdelay]');
    if (subD) {
      state.subDelayUs += parseInt(subD.getAttribute('data-subdelay'), 10);
      const ms = Math.round(state.subDelayUs / 1000);
      const el = panelBox.querySelector('[data-role="subDelayVal"]');
      if (el) el.textContent = `${ms >= 0 ? '+' : ''}${ms}ms`;
      updateSubOverlay();
      return;
    }
    const slBtn = e.target.closest('[data-sleep]');
    if (slBtn) {
      setSleepMinutes(parseInt(slBtn.getAttribute('data-sleep'), 10));
      closePanel();
      return;
    }
    const pAct = e.target.closest('[data-pact]');
    if (pAct) {
      const a = pAct.getAttribute('data-pact');
      if (a === 'ab') {
        toggleAbStep();
        closePanel();
      } else if (a === 'loop') {
        state.repeatOne = !state.repeatOne;
        showBanner(state.repeatOne ? 'Repeat one on' : 'Repeat one off');
        closePanel();
      } else if (a === 'pickSub') subInput.click();
      else if (a === 'clearSub') {
        state.subCues = [];
        state.subName = '';
        updateSubOverlay();
        updateTransportUi();
        openPanel('subs');
      } else if (a === 'doJump') {
        const ms = parseJumpToTimeMs(
          panelBox.querySelector('[data-role="jh"]').value,
          panelBox.querySelector('[data-role="jm"]').value,
          panelBox.querySelector('[data-role="js"]').value
        );
        if (ms !== null) {
          video.currentTime = ms / 1000;
          updateScrubber();
          closePanel();
        }
      } else if (a === 'setCustomSleep') {
        const m = parseInt(panelBox.querySelector('[data-role="sleepCustom"]').value, 10);
        if (m > 0) {
          setSleepMinutes(m);
          closePanel();
        }
      } else if (a === 'sleepEnd') {
        if (sleepTimer) {
          clearInterval(sleepTimer);
          sleepTimer = null;
        }
        state.sleepEndAt = 0;
        state.sleepStopAtEnd = true;
        showBanner('Will stop at end of media');
        updateMetaLine();
        closePanel();
      }
    }
  });

  root.addEventListener('input', (e) => {
    if (e.target === volSlider) {
      audioEq.ensureWebAudio();
      state.volume = parseFloat(volSlider.value);
      state.muted = state.volume === 0;
      audioEq.applyAudioNodes();
      if (state.volume > 1.01) showBanner(`Boost ${Math.round(state.volume * 100)}%`);
    } else if (e.target.matches('[data-role="spdSlider"]')) {
      const r = speedProgressToRate(parseInt(e.target.value, 10));
      setRate(r, false);
      const val = panelBox.querySelector('[data-role="spdVal"]');
      if (val) val.textContent = formatRate(r);
    } else if (e.target.matches('[data-role="eqPre"]')) {
      state.eqPreAmp = parseFloat(e.target.value);
      const el = panelBox.querySelector('[data-role="eqPreVal"]');
      if (el) el.textContent = `${state.eqPreAmp > 0 ? '+' : ''}${state.eqPreAmp}dB`;
      audioEq.applyAudioNodes();
    } else if (e.target.matches('[data-eqband]')) {
      const idx = parseInt(e.target.getAttribute('data-eqband'), 10);
      state.eqGains[idx] = parseFloat(e.target.value);
      state.eqEnabled = true;
      audioEq.applyAudioNodes();
    }
  });

  root.addEventListener('change', (e) => {
    if (e.target.matches('[data-role="eqToggle"]')) {
      audioEq.ensureWebAudio();
      state.eqEnabled = e.target.checked;
      audioEq.applyAudioNodes();
    } else if (e.target.matches('[data-role="eqPreset"]')) {
      const p = e.target.value;
      state.eqPreset = p;
      state.eqGains = (EQ_PRESETS[p] || EQ_PRESETS.Flat).slice();
      state.eqEnabled = p !== 'Flat';
      audioEq.ensureWebAudio();
      audioEq.applyAudioNodes();
      openPanel('eq');
    }
  });

  q('stage').addEventListener('click', (e) => {
    if (state.locked) {
      revealHud();
      return;
    }
    const rect = root.getBoundingClientRect();
    const relX = (e.clientX - rect.left) / Math.max(1, rect.width);
    const side = relX < 0.35 ? 'left' : relX > 0.65 ? 'right' : 'center';
    const now = Date.now();
    if (side !== 'center' && side === state.lastTapSide && now - state.lastTapAt < 320) {
      seekRelative(side === 'left' ? -10 : 10);
      state.lastTapAt = 0;
      return;
    }
    state.lastTapSide = side;
    state.lastTapAt = now;
    if (root.classList.contains('nbp-hud-on') && !video.paused) root.classList.remove('nbp-hud-on');
    else revealHud();
  });

  root.addEventListener('mousemove', revealHud, { passive: true });

  const scrubTrack = q('scrubTrack');
  const scrubTip = q('scrubTip');
  const setScrubFromEvent = (ev, commit) => {
    const dur = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0;
    if (!dur) return;
    const rect = scrubTrack.getBoundingClientRect();
    const frac = Math.max(0, Math.min(1, (ev.clientX - rect.left) / Math.max(1, rect.width)));
    scrubTip.textContent = millisToString(frac * dur * 1000);
    scrubTip.style.left = `${frac * 100}%`;
    scrubTip.classList.remove('nbp-hidden');
    if (commit) {
      video.currentTime = frac * dur;
      updateScrubber();
      updateSubOverlay();
    }
  };
  scrubTrack.addEventListener('pointermove', (ev) => setScrubFromEvent(ev, state.scrubbing));
  scrubTrack.addEventListener('pointerleave', () => scrubTip.classList.add('nbp-hidden'));
  scrubTrack.addEventListener('pointerdown', (ev) => {
    state.scrubbing = true;
    scrubTrack.setPointerCapture(ev.pointerId);
    setScrubFromEvent(ev, true);
  });
  scrubTrack.addEventListener('pointerup', (ev) => {
    if (!state.scrubbing) return;
    setScrubFromEvent(ev, true);
    state.scrubbing = false;
    revealHud();
  });

  video.addEventListener('loadedmetadata', () => {
    spinner.classList.add('nbp-hidden');
    const item = currentItem();
    if (pendingResumeSec > 1) {
      video.currentTime = pendingResumeSec;
      pendingResumeSec = 0;
    } else if (item) {
      try {
        const savedMs = parseInt(localStorage.getItem(resumeStorageKey(item)) || '0', 10);
        if (shouldResume(savedMs, Math.floor((video.duration || 0) * 1000))) {
          video.currentTime = savedMs / 1000;
          showBanner(`Resumed at ${millisToString(savedMs)}`);
        }
      } catch (_) {}
    }
    updateScrubber();
    updateTransportUi();
  });
  video.addEventListener('canplay', () => spinner.classList.add('nbp-hidden'));
  video.addEventListener('waiting', () => spinner.classList.remove('nbp-hidden'));
  video.addEventListener('play', () => {
    updateTransportUi();
    revealHud();
    audioEq.startVizIfAudio();
  });
  video.addEventListener('pause', () => {
    updateTransportUi();
    revealHud();
  });
  video.addEventListener('timeupdate', () => {
    if (!state.scrubbing) updateScrubber();
    const posMs = (video.currentTime || 0) * 1000;
    if (state.ab.active && state.ab.startMs >= 0 && state.ab.stopMs > state.ab.startMs && posMs >= state.ab.stopMs) {
      video.currentTime = state.ab.startMs / 1000;
    }
    updateSubOverlay();
    saveResume(false);
  });
  video.addEventListener('ended', () => {
    clearResume();
    if (state.sleepStopAtEnd) {
      state.sleepStopAtEnd = false;
      showBanner('Sleep timer paused playback');
      updateMetaLine();
      revealHud();
      return;
    }
    if (state.repeatOne) {
      video.currentTime = 0;
      video.play().catch(() => {});
      return;
    }
    if (state.index + 1 < state.queue.length) {
      state.index++;
      loadCurrent();
      return;
    }
    revealHud();
  });
  video.addEventListener('error', async () => {
    const item = currentItem();
    const mySeq = loadSeq;
    if (item && typeof item.resolveUrls === 'function' && !item._refreshedAfterError) {
      item._refreshedAfterError = true;
      pendingResumeSec = video.currentTime || 0;
      try {
        const refreshed = await item.resolveUrls(item, { forceRefresh: true });
        if (destroyed || mySeq !== loadSeq) return;
        if (refreshed && typeof refreshed === 'object') {
          item.url = refreshed.url || item.url || '';
          item.fallbackUrl = refreshed.fallbackUrl !== undefined ? refreshed.fallbackUrl : item.fallbackUrl || '';
          item.downloadUrl = refreshed.downloadUrl !== undefined ? refreshed.downloadUrl : item.downloadUrl || item.url;
          startPlaybackForResolvedItem(item);
          return;
        }
      } catch (_) {}
    }
    if (item && item.fallbackUrl && !item._usedFallback && video.currentSrc !== item.fallbackUrl) {
      item._usedFallback = true;
      pendingResumeSec = video.currentTime || 0;
      startPlaybackForResolvedItem(item);
      return;
    }
    spinner.classList.add('nbp-hidden');
    const code = video.error ? video.error.code : 0;
    q('errorText').textContent =
      code === 4
        ? 'This browser cannot decode this media format directly (try MP4/WebM/MP3/M4A/WAV/FLAC or download it to play locally).'
        : 'Could not load this media stream. Check your connection or download the file.';
    errorBox.classList.remove('nbp-hidden');
    revealHud();
  });

  fileInput.onchange = (e) => {
    handleFiles(e.target.files);
    e.target.value = '';
  };
  subInput.onchange = (e) => {
    if (e.target.files && e.target.files[0]) loadSubtitleFile(e.target.files[0]);
    e.target.value = '';
  };

  const dropMask = q('dropMask');
  root.addEventListener('dragover', (e) => {
    e.preventDefault();
    dropMask.classList.remove('nbp-hidden');
  });
  root.addEventListener('dragleave', (e) => {
    if (e.target === root) dropMask.classList.add('nbp-hidden');
  });
  root.addEventListener('drop', (e) => {
    e.preventDefault();
    dropMask.classList.add('nbp-hidden');
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) handleFiles(e.dataTransfer.files);
  });

  const onKeyDown = (e) => {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    const tgt = e.target;
    if (
      tgt &&
      (tgt.isContentEditable ||
        /^(INPUT|TEXTAREA|SELECT|BUTTON|A)$/.test(tgt.tagName) ||
        (tgt.closest && tgt.closest('[role="menuitem"], [role="tab"], [contenteditable]')))
    ) {
      if (e.key !== 'Escape') return;
    }
    if (e.key === 'Escape') {
      if (state.activePanel) {
        e.stopPropagation();
        closePanel();
        return;
      }
      if (state.drawerOpen) {
        e.stopPropagation();
        state.drawerOpen = false;
        drawer.classList.add('nbp-hidden');
        return;
      }
      return;
    }
    if (state.locked) return;
    const k = e.key.toLowerCase();
    if (e.code === 'Space' || k === 'k') {
      e.preventDefault();
      togglePlay();
    } else if (e.key === 'ArrowLeft' || k === 'j') {
      e.preventDefault();
      seekRelative(e.shiftKey ? -30 : -10);
    } else if (e.key === 'ArrowRight' || k === 'l') {
      e.preventDefault();
      seekRelative(e.shiftKey ? 30 : 10);
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      audioEq.ensureWebAudio();
      state.volume = Math.min(2, state.volume + 0.05);
      state.muted = false;
      audioEq.applyAudioNodes();
      showBanner(`Volume ${Math.round(state.volume * 100)}%`);
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      audioEq.ensureWebAudio();
      state.volume = Math.max(0, state.volume - 0.05);
      audioEq.applyAudioNodes();
      showBanner(`Volume ${Math.round(state.volume * 100)}%`);
    } else if (k === 'm') {
      state.muted = !state.muted;
      audioEq.applyAudioNodes();
      showBanner(state.muted ? 'Muted' : 'Unmuted');
    } else if (k === 'f') {
      if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
      else if (root.requestFullscreen) root.requestFullscreen().catch(() => {});
    } else if (k === 'p') {
      if (video.requestPictureInPicture) video.requestPictureInPicture().catch(() => {});
    } else if (k === 'a') {
      state.aspectIdx = (state.aspectIdx + 1) % ASPECT_MODES.length;
      applyAspect();
      showBanner('Aspect: ' + ASPECT_MODES[state.aspectIdx].label);
    } else if (k === 'i') {
      openPanel(state.activePanel === 'stats' ? '' : 'stats');
    } else if (e.key === '[') {
      setRate(state.rate - 0.25);
    } else if (e.key === ']') {
      setRate(state.rate + 0.25);
    }
  };
  document.addEventListener('keydown', onKeyDown, true);

  loadCurrent();

  activeInstance = {
    destroy() {
      destroyed = true;
      loadSeq++;
      saveResume(true);
      if (bannerTimer) clearTimeout(bannerTimer);
      if (hudTimer) clearTimeout(hudTimer);
      if (sleepTimer) clearInterval(sleepTimer);
      document.removeEventListener('keydown', onKeyDown, true);
      video.pause();
      video.removeAttribute('src');
      video.load();
      audioEq.destroy();
      state.objectUrls.forEach((u) => URL.revokeObjectURL(u));
      root.remove();
      activeInstance = null;
    },
    loadQueue(items, startIndex = 0) {
      state.queue = items.slice();
      state.index = startIndex;
      loadCurrent();
    },
    openPanel,
    state,
    core: {
      millisToString,
      formatLengthDisplay,
      speedProgressToRate,
      rateToSpeedProgress,
      parseSubtitles,
      parseJumpToTimeMs,
      shouldResume,
      isMediaName,
      isAudioName,
    },
  };
  return activeInstance;
}

export function destroy() {
  if (activeInstance) activeInstance.destroy();
}

export const NoBordersPlayer = {
  mount,
  destroy,
  isMediaName,
  isAudioName,
  core: {
    millisToString,
    formatLengthDisplay,
    speedProgressToRate,
    rateToSpeedProgress,
    parseSubtitles,
    parseJumpToTimeMs,
    shouldResume,
    isMediaName,
    isAudioName,
  },
};

if (typeof window !== 'undefined') {
  window.NoBordersPlayer = NoBordersPlayer;
}

export default NoBordersPlayer;
