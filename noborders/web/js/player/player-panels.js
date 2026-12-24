'use strict';

import {
  ASPECT_MODES,
  EQ_FREQS,
  EQ_PRESETS,
  escapeHtml,
  formatFreq,
  formatRate,
  isAudioName,
  millisToString,
  rateToSpeedProgress,
} from './player-utils.js';

export function buildPanelHtml(name, { state, video, item }) {
  if (name === 'options') {
    const curAsp = ASPECT_MODES[state.aspectIdx].label;
    const sleepLabel = state.sleepStopAtEnd
      ? 'End of track'
      : state.sleepEndAt > Date.now()
        ? millisToString(state.sleepEndAt - Date.now())
        : 'Off';
    return `
      <div class="nbp-panel-head"><h4>Player Options</h4><button class="nbp-btn" data-pclose type="button">Close</button></div>
      <div class="nbp-option-list">
        <button class="nbp-option-row" data-popen="speed"><span>Playback Speed</span><span>${formatRate(state.rate)}</span></button>
        <button class="nbp-option-row" data-popen="aspect"><span>Aspect Ratio / Resize</span><span>${curAsp}</span></button>
        <button class="nbp-option-row" data-popen="eq"><span>Equalizer &amp; 200% Boost</span><span>${state.eqEnabled ? state.eqPreset : 'Off'}</span></button>
        <button class="nbp-option-row" data-popen="subs"><span>Subtitles &amp; Delay</span><span>${escapeHtml(state.subName || 'None')}</span></button>
        <button class="nbp-option-row" data-popen="jump"><span>Jump to Time</span><span>${millisToString((video.currentTime || 0) * 1000)}</span></button>
        <button class="nbp-option-row" data-popen="sleep"><span>Sleep Timer</span><span>${sleepLabel}</span></button>
        <button class="nbp-option-row" data-pact="ab"><span>A–B Repeat</span><span>${state.ab.active ? 'Active' : 'Off'}</span></button>
        <button class="nbp-option-row" data-pact="loop"><span>Repeat Current</span><span>${state.repeatOne ? 'On' : 'Off'}</span></button>
        <button class="nbp-option-row" data-popen="stats"><span>Media Info &amp; Stats</span><span>${video.videoWidth ? `${video.videoWidth}×${video.videoHeight}` : 'View'}</span></button>
      </div>`;
  }
  if (name === 'speed') {
    const presets = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4];
    return `
      <div class="nbp-panel-head"><h4>Playback Speed</h4><button class="nbp-btn" data-pclose type="button">Close</button></div>
      <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px;">
        <strong style="font-size:24px;font-family:var(--nbp-mono);color:var(--nbp-brown-light);" data-role="spdVal">${formatRate(state.rate)}</strong>
        <button class="nbp-btn" data-rate="1" type="button">Reset 1x</button>
      </div>
      <input type="range" min="0" max="200" value="${rateToSpeedProgress(state.rate)}" data-role="spdSlider" style="width:100%;accent-color:var(--nbp-brown-light);margin-bottom:12px;" />
      <div class="nbp-grid">${presets.map((r) => `<button class="nbp-btn ${Math.abs(state.rate - r) < 0.02 ? 'nbp-btn-brown' : ''}" data-rate="${r}" type="button">${formatRate(r)}</button>`).join('')}</div>`;
  }
  if (name === 'aspect') {
    return `
      <div class="nbp-panel-head"><h4>Aspect Ratio</h4><button class="nbp-btn" data-pclose type="button">Close</button></div>
      <div class="nbp-grid nbp-grid-2">${ASPECT_MODES.map((m, idx) => `<button class="nbp-btn ${idx === state.aspectIdx ? 'nbp-btn-brown' : ''}" data-asp="${idx}" type="button">${m.label}</button>`).join('')}</div>`;
  }
  if (name === 'eq') {
    return `
      <div class="nbp-panel-head"><h4>10-Band Equalizer &amp; Boost</h4><button class="nbp-btn" data-pclose type="button">Close</button></div>
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:10px;">
        <label style="display:flex;align-items:center;gap:6px;font-size:13px;cursor:pointer;"><input type="checkbox" data-role="eqToggle" ${state.eqEnabled ? 'checked' : ''} /> Enable Equalizer</label>
        <select class="nbp-input" data-role="eqPreset" style="width:auto;padding-right:26px;">${Object.keys(EQ_PRESETS).map((p) => `<option value="${escapeHtml(p)}" ${state.eqPreset === p ? 'selected' : ''}>${escapeHtml(p)}</option>`).join('')}</select>
      </div>
      <div style="display:flex;align-items:center;gap:8px;font-size:12px;margin-bottom:4px;">
        <span>Preamp</span>
        <input type="range" min="-12" max="12" step="0.5" value="${state.eqPreAmp}" data-role="eqPre" style="flex:1;accent-color:var(--nbp-brown-light);" />
        <span data-role="eqPreVal" style="font-family:var(--nbp-mono);min-width:44px;text-align:right;">${state.eqPreAmp > 0 ? '+' : ''}${state.eqPreAmp}dB</span>
      </div>
      <div class="nbp-eq-grid">${EQ_FREQS.map((f, i) => `
        <div class="nbp-eq-col">
          <input type="range" min="-12" max="12" step="0.5" value="${state.eqGains[i] || 0}" data-eqband="${i}" />
          <span>${formatFreq(f)}</span>
        </div>`).join('')}
      </div>
      <div style="font-size:11.5px;color:var(--nbp-muted);">Tip: Use the volume slider up to 200% for audio boost on quiet videos.</div>`;
  }
  if (name === 'subs') {
    const ms = Math.round(state.subDelayUs / 1000);
    return `
      <div class="nbp-panel-head"><h4>Subtitles</h4><button class="nbp-btn" data-pclose type="button">Close</button></div>
      <div class="nbp-option-list">
        <button class="nbp-btn nbp-btn-brown" data-pact="pickSub" type="button">Load .srt / .vtt File…</button>
        <div style="display:flex;align-items:center;justify-content:space-between;padding:8px 0;font-size:12.5px;">
          <span>Loaded: <strong>${escapeHtml(state.subName || 'None')}</strong> (${state.subCues.length} cues)</span>
          ${state.subCues.length ? '<button class="nbp-btn" data-pact="clearSub" type="button">Clear</button>' : ''}
        </div>
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
          <span style="font-size:12.5px;color:var(--nbp-muted);">Subtitle Delay</span>
          <div style="display:flex;align-items:center;gap:6px;">
            <button class="nbp-btn" data-subdelay="-50000" type="button">−50ms</button>
            <span data-role="subDelayVal" style="font-family:var(--nbp-mono);min-width:56px;text-align:center;">${ms >= 0 ? '+' : ''}${ms}ms</span>
            <button class="nbp-btn" data-subdelay="50000" type="button">+50ms</button>
          </div>
        </div>
      </div>`;
  }
  if (name === 'jump') {
    const total = Math.floor(video.currentTime || 0);
    return `
      <div class="nbp-panel-head"><h4>Jump to Time</h4><button class="nbp-btn" data-pclose type="button">Close</button></div>
      <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;margin-bottom:12px;">
        <label style="font-size:11px;color:var(--nbp-muted);">Hours<input class="nbp-input" data-role="jh" type="number" min="0" value="${Math.floor(total / 3600)}" /></label>
        <label style="font-size:11px;color:var(--nbp-muted);">Minutes<input class="nbp-input" data-role="jm" type="number" min="0" value="${Math.floor((total % 3600) / 60)}" /></label>
        <label style="font-size:11px;color:var(--nbp-muted);">Seconds<input class="nbp-input" data-role="js" type="number" min="0" value="${total % 60}" /></label>
      </div>
      <div style="display:flex;justify-content:flex-end;"><button class="nbp-btn nbp-btn-brown" data-pact="doJump" type="button">Jump</button></div>`;
  }
  if (name === 'sleep') {
    return `
      <div class="nbp-panel-head"><h4>Sleep Timer</h4><button class="nbp-btn" data-pclose type="button">Close</button></div>
      <div class="nbp-grid" style="margin-bottom:10px;">
        ${[15, 30, 45, 60].map((m) => `<button class="nbp-btn" data-sleep="${m}" type="button">${m}m</button>`).join('')}
      </div>
      <div style="display:flex;gap:8px;margin-bottom:10px;">
        <input class="nbp-input" data-role="sleepCustom" type="number" min="1" value="20" placeholder="Minutes" />
        <button class="nbp-btn nbp-btn-brown" data-pact="setCustomSleep" type="button">Set</button>
      </div>
      <div style="display:flex;justify-content:space-between;">
        <button class="nbp-btn" data-pact="sleepEnd" type="button">Stop at End</button>
        <button class="nbp-btn" data-sleep="0" type="button">Turn Off</button>
      </div>`;
  }
  if (name === 'stats') {
    const it = item || {};
    const qInfo = typeof video.getVideoPlaybackQuality === 'function' ? video.getVideoPlaybackQuality() : null;
    const bufSec =
      video.buffered && video.buffered.length
        ? Math.max(0, video.buffered.end(video.buffered.length - 1) - (video.currentTime || 0))
        : 0;
    return `
      <div class="nbp-panel-head"><h4>Media Info &amp; Stats</h4><button class="nbp-btn" data-pclose type="button">Close</button></div>
      <div class="nbp-stat-row"><span>Title</span><span>${escapeHtml(it.name || '—')}</span></div>
      <div class="nbp-stat-row"><span>Resolution</span><span>${video.videoWidth ? `${video.videoWidth} × ${video.videoHeight}` : 'Audio / N/A'}</span></div>
      <div class="nbp-stat-row"><span>Duration</span><span>${millisToString((video.duration || 0) * 1000)}</span></div>
      <div class="nbp-stat-row"><span>Playback Rate</span><span>${formatRate(video.playbackRate || 1)}</span></div>
      <div class="nbp-stat-row"><span>Aspect Mode</span><span>${ASPECT_MODES[state.aspectIdx].label}</span></div>
      <div class="nbp-stat-row"><span>Buffer Ahead</span><span>${bufSec.toFixed(1)}s</span></div>
      <div class="nbp-stat-row"><span>Dropped Frames</span><span>${qInfo ? qInfo.droppedVideoFrames : '—'}</span></div>
      <div class="nbp-stat-row"><span>Volume / Boost</span><span>${Math.round((state.muted ? 0 : state.volume) * 100)}%</span></div>
      <div class="nbp-stat-row"><span>MIME / Type</span><span>${escapeHtml(it.mime || '—')}</span></div>
      <div class="nbp-stat-row"><span>Source</span><span>${escapeHtml(it.source || 'Stream')}</span></div>`;
  }
  return '';
}

export function buildDrawerHtml({ state, hasBrowseLibrary }) {
  return `
    <div class="nbp-panel-head" style="margin-bottom:4px;">
      <h4>Playlist (${state.queue.length})</h4>
      <button class="nbp-btn nbp-btn-icon" data-act="toggleDrawer" type="button">✕</button>
    </div>
    <div style="display:flex;gap:6px;">
      <button class="nbp-btn nbp-btn-brown" style="flex:1;" data-act="openFile" type="button">+ Local Files</button>
      ${hasBrowseLibrary ? '<button class="nbp-btn" style="flex:1;" data-act="openLib" type="button">Devices…</button>' : ''}
    </div>
    <div class="nbp-drawer-list">
      ${
        state.queue
          .map(
            (it, i) => `
        <button class="nbp-entry-btn ${i === state.index ? 'is-active' : ''}" data-qidx="${i}" type="button">
          <span>${isAudioName(it.name, it.mime) ? '♪' : '▸'} ${escapeHtml(it.name)}</span>
        </button>`
          )
          .join('') || '<div style="font-size:12px;color:var(--nbp-muted);padding:12px 0;">Playlist is empty.</div>'
      }
    </div>`;
}
