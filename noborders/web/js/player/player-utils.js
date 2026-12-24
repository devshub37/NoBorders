'use strict';

export const EQ_FREQS = [32, 64, 125, 250, 500, 1000, 2000, 4000, 8000, 16000];

export const EQ_PRESETS = {
  Flat: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
  'Bass Boost': [7, 6, 5, 3, 1, 0, 0, 1, 2, 2],
  Vocal: [-2, -2, 0, 2, 4, 4, 3, 1, 0, -1],
  Treble: [-1, -1, 0, 0, 1, 2, 4, 5, 6, 6],
  Cinema: [5, 4, 2, 0, -1, 0, 2, 3, 4, 3],
  Rock: [4, 3, 2, -1, -2, -1, 1, 3, 4, 4],
  Classical: [3, 2, 1, 0, 0, 0, 1, 2, 3, 3],
  Night: [-3, -1, 1, 2, 3, 3, 2, 0, -2, -4],
};

export const ASPECT_MODES = [
  { key: 'fit', label: 'Fit', cls: '' },
  { key: 'fill', label: 'Fill', cls: 'nbp-fit-fill' },
  { key: 'stretch', label: 'Stretch', cls: 'nbp-fit-stretch' },
  { key: '16:9', label: '16:9', cls: 'nbp-fit-16-9' },
  { key: '4:3', label: '4:3', cls: 'nbp-fit-4-3' },
  { key: '21:9', label: '21:9', cls: 'nbp-fit-21-9' },
];

export const AUDIO_EXT_RE = /\.(mp3|m4a|aac|wav|flac|ogg|opus|amr|wma)$/i;
export const VIDEO_EXT_RE = /\.(mp4|mov|m4v|webm|mkv|avi|3gp|ogv)$/i;
export const SUB_EXT_RE = /\.(srt|vtt)$/i;

export const SPEAKER_SVG =
  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>';
export const SPEAKER_BOOST_SVG =
  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#C69A72" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>';
export const MUTE_SVG =
  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><line x1="23" y1="9" x2="17" y2="15"/><line x1="17" y1="9" x2="23" y2="15"/></svg>';

export function escapeHtml(str) {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export function millisToString(ms) {
  const neg = ms < 0;
  let val = Math.floor(Math.abs(ms || 0) / 1000);
  const sec = val % 60;
  val = Math.floor(val / 60);
  const min = val % 60;
  const hr = Math.floor(val / 60);
  const pad = (n) => String(n).padStart(2, '0');
  const pre = neg ? '-' : '';
  return hr > 0 ? `${pre}${hr}:${pad(min)}:${pad(sec)}` : `${pre}${pad(min)}:${pad(sec)}`;
}

export function formatLengthDisplay(timeMs, lenMs, showRemaining) {
  if (!lenMs || lenMs <= 0 || !Number.isFinite(lenMs)) return '--:--';
  if (showRemaining) return '-' + millisToString(Math.max(0, lenMs - timeMs));
  return millisToString(lenMs);
}

export function speedProgressToRate(progress) {
  const p = Math.max(0, Math.min(200, Number(progress)));
  const coef = p < 100 ? 4 : 8;
  return Math.max(0.25, Math.min(8, Math.pow(coef, p / 100 - 1)));
}

export function rateToSpeedProgress(rate) {
  const clamped = Math.max(0.25, Math.min(8, Number(rate) || 1));
  const coef = clamped < 1 ? 4 : 8;
  return Math.max(0, Math.min(200, Math.round(100 * (1 + Math.log(clamped) / Math.log(coef)))));
}

export function formatRate(rate) {
  return Number(rate).toFixed(2).replace(/\.?0+$/, '') + 'x';
}

export function formatFreq(hz) {
  return hz >= 1000 ? `${hz / 1000}k` : `${hz}`;
}

export function parseJumpToTimeMs(h, m, s) {
  const hn = parseInt(String(h || '0').trim(), 10);
  const mn = parseInt(String(m || '0').trim(), 10);
  const sn = parseInt(String(s || '0').trim(), 10);
  if (!Number.isFinite(hn) || !Number.isFinite(mn) || !Number.isFinite(sn) || hn < 0 || mn < 0 || sn < 0) {
    return null;
  }
  return (hn * 3600 + mn * 60 + sn) * 1000;
}

export function shouldResume(savedMs, durMs) {
  if (!savedMs || savedMs < 5000) return false;
  if (durMs > 0 && savedMs >= durMs - 5000) return false;
  return true;
}

export function parseTimestampMs(raw) {
  const clean = String(raw || '').trim().replace(',', '.');
  const parts = clean.split(':');
  if (parts.length !== 2 && parts.length !== 3) return null;
  const secSplit = parts[parts.length - 1].split('.');
  const sec = parseInt(secSplit[0], 10);
  if (!Number.isFinite(sec)) return null;
  const msStr = (secSplit[1] || '0').padEnd(3, '0').slice(0, 3);
  const ms = parseInt(msStr, 10) || 0;
  if (parts.length === 3) {
    const hr = parseInt(parts[0], 10);
    const min = parseInt(parts[1], 10);
    if (!Number.isFinite(hr) || !Number.isFinite(min)) return null;
    return (hr * 3600 + min * 60 + sec) * 1000 + ms;
  }
  const min = parseInt(parts[0], 10);
  if (!Number.isFinite(min)) return null;
  return (min * 60 + sec) * 1000 + ms;
}

export function parseSubtitles(raw) {
  const normalized = String(raw || '').replace(/^\uFEFF/, '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  const blocks = normalized.split('\n\n');
  const cues = [];
  for (const block of blocks) {
    const lines = block.split('\n').map((l) => l.trim());
    const tIdx = lines.findIndex((l) => l.includes('-->'));
    if (tIdx < 0) continue;
    const parts = lines[tIdx].split('-->');
    if (parts.length < 2) continue;
    const startMs = parseTimestampMs(parts[0]);
    const endMs = parseTimestampMs(parts[1].trim().split(/\s+/)[0]);
    if (startMs === null || endMs === null || endMs <= startMs) continue;
    const text = lines.slice(tIdx + 1).filter(Boolean).join('\n').replace(/<[^>]+>/g, '').trim();
    if (text) cues.push({ startMs, endMs, text });
  }
  return cues.sort((a, b) => a.startMs - b.startMs);
}

export function isAudioName(name, mime = '') {
  return String(mime).startsWith('audio/') || AUDIO_EXT_RE.test(String(name || ''));
}

export function isMediaName(name, mime = '') {
  return isAudioName(name, mime) || String(mime).startsWith('video/') || VIDEO_EXT_RE.test(String(name || ''));
}
