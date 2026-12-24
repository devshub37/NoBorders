'use strict';

import { EQ_FREQS, MUTE_SVG, SPEAKER_BOOST_SVG, SPEAKER_SVG } from './player-utils.js';

export function createAudioEqController({
  video,
  volSlider,
  muteBtn,
  audioStage,
  vizCanvas,
  state,
  reducedMotion,
}) {
  let vizRaf = null;
  let audioCtx = null;
  let gainNode = null;
  let eqNodes = [];
  let analyser = null;
  let audioWired = false;

  function applyAudioNodes() {
    const effectiveVol = state.muted ? 0 : state.volume;
    if (audioWired && gainNode) {
      video.volume = 1;
      const pre = state.eqEnabled ? Math.pow(10, state.eqPreAmp / 20) : 1;
      gainNode.gain.value = effectiveVol * pre;
      eqNodes.forEach((node, i) => {
        node.gain.value = state.eqEnabled ? state.eqGains[i] || 0 : 0;
      });
    } else {
      video.volume = Math.max(0, Math.min(1, effectiveVol));
    }
    muteBtn.innerHTML =
      state.muted || effectiveVol === 0 ? MUTE_SVG : effectiveVol > 1.01 ? SPEAKER_BOOST_SVG : SPEAKER_SVG;
    volSlider.value = String(state.muted ? 0 : state.volume);
  }

  function ensureWebAudio() {
    if (audioWired) return true;
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return false;
    try {
      audioCtx = new Ctx();
      const src = audioCtx.createMediaElementSource(video);
      gainNode = audioCtx.createGain();
      eqNodes = EQ_FREQS.map((freq) => {
        const f = audioCtx.createBiquadFilter();
        f.type = 'peaking';
        f.frequency.value = freq;
        f.Q.value = 1.4;
        f.gain.value = 0;
        return f;
      });
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 64;
      let last = src;
      for (const node of eqNodes) {
        last.connect(node);
        last = node;
      }
      last.connect(gainNode);
      gainNode.connect(analyser);
      analyser.connect(audioCtx.destination);
      audioWired = true;
      applyAudioNodes();
      return true;
    } catch (_) {
      return false;
    }
  }

  function drawVisualizer() {
    if (reducedMotion || !analyser || audioStage.classList.contains('nbp-hidden')) {
      vizRaf = null;
      return;
    }
    const ctx = vizCanvas.getContext('2d');
    const data = new Uint8Array(analyser.frequencyBinCount);
    analyser.getByteFrequencyData(data);
    const w = vizCanvas.width;
    const h = vizCanvas.height;
    ctx.clearRect(0, 0, w, h);
    const count = 24;
    const gap = 4;
    const bw = (w - gap * (count - 1)) / count;
    for (let i = 0; i < count; i++) {
      const v = (data[i] || 0) / 255;
      const bh = Math.max(4, v * (h - 6));
      ctx.fillStyle = v > 0.6 ? '#C69A72' : '#7D4E2D';
      ctx.fillRect(i * (bw + gap), h - bh, bw, bh);
    }
    vizRaf = requestAnimationFrame(drawVisualizer);
  }

  function startVizIfAudio() {
    if (vizRaf || reducedMotion || audioStage.classList.contains('nbp-hidden')) return;
    if (audioWired && analyser) vizRaf = requestAnimationFrame(drawVisualizer);
  }

  function resumeContext() {
    if (audioCtx && audioCtx.state === 'suspended') {
      audioCtx.resume().catch(() => {});
    }
  }

  function destroy() {
    if (vizRaf) {
      cancelAnimationFrame(vizRaf);
      vizRaf = null;
    }
    if (audioCtx && audioCtx.close) {
      audioCtx.close().catch(() => {});
      audioCtx = null;
    }
  }

  return {
    ensureWebAudio,
    applyAudioNodes,
    startVizIfAudio,
    resumeContext,
    destroy,
  };
}
