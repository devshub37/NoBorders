'use strict';

const relayMatch = location.pathname.match(/^(\/r\/[^/]+)/);
export const API_BASE = relayMatch ? relayMatch[1] : '';
export const IS_RELAY = Boolean(relayMatch);
function isAndroidPlatform() {
  const ua = navigator.userAgent || '';
  if (/Android/i.test(ua)) return true;
  if (navigator.userAgentData && /^android$/i.test(navigator.userAgentData.platform || '')) return true;
  // Android Chrome "Desktop site" mode often spoofs Linux armv81/aarch64 with touch support
  const plat = navigator.platform || '';
  if (/^Linux\s+(armv8|armv7|aarch64)/i.test(plat) && Number(navigator.maxTouchPoints || 0) > 0) return true;
  return false;
}

export const IS_ANDROID_UA = isAndroidPlatform();
export const IS_MOBILE_UA = IS_ANDROID_UA || /iPhone|iPad|iPod/i.test(navigator.userAgent);

export const state = {
  token: null,
  role: null,
  macId: null,
  macPubB64: null,
  peerId: '',
  macName: 'Device Hub',
  hostPlatform: 'macos',
  allowPermanentDelete: false,
  wantsGetApp: false,
  apkAvailable: false,
  peers: [],
  selectedPeerId: '',
  lastSelectedPeerId: '',
  panes: {
    mac: { path: '', entries: [], selected: new Set(), includeHidden: false },
    phone: { path: '', entries: [], selected: new Set(), includeHidden: false },
  },
  clipboard: { auto_sync: true, latest: null, history: [] },
  ws: null,
  peerWs: null,
  editorTarget: null,
  mobileTab: 'share',
  peerView: 'home',
  clipboardOpen: false,
  peerReadonly: true,
  defaultAccessPolicy: { readonly: true, allowed_roots: null, allowed_paths: null, denied_paths: [] },
  browserAccessPolicy: { readonly: true, allowed_roots: null, allowed_paths: null, denied_paths: [] },
  networkInfo: null,
  qrBaseUrl: '',
  qrScannerStream: null,
  sharedFiles: new Map(),
  sharedDirs: new Set(),
  writableDirHandles: new Map(),
  inboxFiles: new Map(),
  writeBuffers: new Map(),
  uiFreq: {},
};

export const hooks = {
  onAuthRequired: null,
  showPairModal: null,
  refreshPeers: null,
  loadNetworkInfo: null,
  updateSettingsSummaries: null,
  onRecentUpdated: null,
  applyWorkspaceRole: null,
  enterUnpairedState: null,
  completeLaunch: null,
  setPeerView: null,
  updateConnectedHero: null,
};

export const $ = (id) => document.getElementById(id);

export const prefersReducedMotion = () =>
  window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

export function getCookie(name) {
  const m = document.cookie.match(
    new RegExp('(?:^|;\\s*)' + name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '=([^;]*)')
  );
  return m ? decodeURIComponent(m[1]) : '';
}

export function setCookie(name, value, days = 730) {
  const exp = new Date(Date.now() + days * 864e5).toUTCString();
  document.cookie = `${encodeURIComponent(name)}=${encodeURIComponent(value)}; expires=${exp}; path=/; SameSite=Lax`;
}

export function storageKey(suffix) {
  return 'noborders_' + (API_BASE || 'direct') + '_' + suffix;
}

export function getOrCreateClientDeviceId() {
  let id = '';
  try {
    id = localStorage.getItem('nb_client_device_id') || '';
  } catch (_) {}
  if (!id) id = getCookie('nb_device_id');
  if (!id || !/^[a-zA-Z0-9_-]{8,64}$/.test(id)) {
    const bytes = new Uint8Array(8);
    if (window.crypto && crypto.getRandomValues) crypto.getRandomValues(bytes);
    else for (let i = 0; i < 8; i++) bytes[i] = Math.floor(Math.random() * 256);
    id = 'web_' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  }
  try {
    localStorage.setItem('nb_client_device_id', id);
  } catch (_) {}
  try {
    setCookie('nb_device_id', id);
  } catch (_) {}
  return id;
}

export function computeBrowserFingerprint() {
  const raw = [
    navigator.platform || '',
    navigator.language || '',
    String(screen.width || 0) + 'x' + String(screen.height || 0),
    String(Intl.DateTimeFormat().resolvedOptions().timeZone || ''),
    String(navigator.hardwareConcurrency || 0),
    String(navigator.maxTouchPoints || 0),
  ].join('|');
  let h = 2166136261;
  for (let i = 0; i < raw.length; i++) {
    h ^= raw.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return 'fp_' + (h >>> 0).toString(16).padStart(8, '0');
}

export function getSavedClientDeviceName() {
  try {
    return (localStorage.getItem('nb_client_device_name') || '').trim();
  } catch (_) {
    return '';
  }
}

export function saveClientDeviceName(name) {
  try {
    localStorage.setItem('nb_client_device_name', String(name || '').trim());
  } catch (_) {}
}

export function getBrowserDeviceModel() {
  const ua = navigator.userAgent || '';
  if (/iPhone/i.test(ua)) return 'iPhone Web';
  if (/iPad/i.test(ua)) return 'iPad Web';
  const m = ua.match(/Android\s+[^;)]*;\s*([^;)]+)/i);
  if (m && m[1]) {
    const model = m[1].trim().slice(0, 48);
    if (model && model !== 'K') return model;
    return 'Android Web';
  }
  if (isAndroidPlatform()) return 'Android Web';
  return (navigator.platform || 'Desktop') + ' Browser';
}

export function defaultDeviceLabel() {
  if (/iPhone/i.test(navigator.userAgent)) return 'iPhone';
  if (/iPad/i.test(navigator.userAgent)) return 'iPad';
  if (isAndroidPlatform()) return 'Android Phone';
  return navigator.platform || 'Web Browser';
}

export function detectedPlatform() {
  if (/iPhone|iPad|iPod/i.test(navigator.userAgent)) return 'ios';
  if (isAndroidPlatform()) return 'android';
  return 'web';
}

export function clientIdentityPayload(overrideName) {
  const saved = getSavedClientDeviceName();
  const chosen = (overrideName && String(overrideName).trim()) || saved || defaultDeviceLabel();
  if (overrideName && String(overrideName).trim()) saveClientDeviceName(chosen);
  return {
    device_id: getOrCreateClientDeviceId(),
    device_name: chosen,
    platform: detectedPlatform(),
    device_model: getBrowserDeviceModel(),
    client_type: 'web',
    device_fingerprint: computeBrowserFingerprint(),
  };
}

export function hostLabel() {
  if (state.hostPlatform === 'windows') return 'Windows';
  if (state.hostPlatform === 'macos') return 'Mac';
  if (state.hostPlatform === 'linux') return 'Linux';
  return state.macName || 'Host';
}

export function applyHostLabels() {
  const label = hostLabel();
  const displayName = state.macName || label;
  const paneTitle = $('hostPaneTitle');
  if (paneTitle) paneTitle.textContent = label;
  const copyBtn = $('phoneToMacCopy');
  if (copyBtn) copyBtn.textContent = `← Copy to ${label}`;
  const moveBtn = $('phoneToMacMove');
  if (moveBtn) moveBtn.textContent = `← Move to ${label}`;
  const shareTitle = $('shareToHostTitle');
  if (shareTitle) shareTitle.textContent = `Share to ${label}`;
  const howTo = $('shareHowToLine');
  if (howTo) howTo.textContent = `Tap Share Files — view on ${label} under Phone → Shared.`;
  const connectedName = $('connectedHostName');
  if (connectedName) connectedName.textContent = displayName;
  const viewBtnLbl = $('btnViewHostStorageLabel');
  if (viewBtnLbl) viewBtnLbl.textContent = `View ${label} Storage`;
  const fromPrefix = $('fromHostPrefix');
  if (fromPrefix) fromPrefix.textContent = `From ${label}`;
  const autoSync = $('autoSyncHostLabel');
  if (autoSync) autoSync.textContent = `Auto-sync ${label}`;
}

export function normalizePath(v) {
  return String(v || '')
    .replace(/\\/g, '/')
    .split('/')
    .filter((p) => p && p !== '.' && p !== '..')
    .join('/');
}

export function normalizeAccessPolicy(raw, defaultReadonly = true) {
  const src = raw && typeof raw === 'object' ? raw : {};
  return {
    readonly: typeof src.readonly === 'boolean' ? src.readonly : defaultReadonly,
    allowed_roots: Array.isArray(src.allowed_roots) ? [...src.allowed_roots] : null,
    allowed_paths: Array.isArray(src.allowed_paths) ? [...src.allowed_paths] : null,
    denied_paths: Array.isArray(src.denied_paths) ? [...src.denied_paths] : [],
  };
}

export function getPeerAccessPolicy(peer) {
  const p = peer && typeof peer === 'object' ? peer : {};
  if (p.access_policy && typeof p.access_policy === 'object') {
    const fallbackRo = typeof p.readonly === 'boolean' ? p.readonly : true;
    return normalizeAccessPolicy(p.access_policy, fallbackRo);
  }
  return normalizeAccessPolicy(
    {
      readonly: p.readonly,
      allowed_roots: p.allowed_roots,
      allowed_paths: p.allowed_paths,
      denied_paths: p.denied_paths,
    },
    true
  );
}

export function getDefaultAccessPolicy(payload) {
  const p = payload && typeof payload === 'object' ? payload : {};
  if (p.default_access_policy && typeof p.default_access_policy === 'object') {
    return normalizeAccessPolicy(p.default_access_policy, true);
  }
  if (p.access_policy && typeof p.access_policy === 'object') {
    return normalizeAccessPolicy(p.access_policy, true);
  }
  return normalizeAccessPolicy(p, true);
}

export function loadBrowserAccessPolicy() {
  try {
    const raw = JSON.parse(localStorage.getItem('nb_browser_access_policy') || 'null');
    if (raw && typeof raw === 'object') {
      state.browserAccessPolicy = normalizeAccessPolicy(raw, true);
    }
  } catch (_) {}
}

export function saveBrowserAccessPolicy(pol) {
  state.browserAccessPolicy = normalizeAccessPolicy(pol, true);
  try {
    localStorage.setItem('nb_browser_access_policy', JSON.stringify(state.browserAccessPolicy));
  } catch (_) {}
}

export function recordRecentOption(label) {
  const clean = String(label || '').trim();
  if (!clean) return;
  let list = [];
  try {
    list = JSON.parse(localStorage.getItem('nb_recent_options') || '[]');
  } catch (_) {}
  if (!Array.isArray(list)) list = [];
  list = [clean, ...list.filter((x) => x !== clean)].slice(0, 8);
  try {
    localStorage.setItem('nb_recent_options', JSON.stringify(list));
  } catch (_) {}
  if (hooks.onRecentUpdated) hooks.onRecentUpdated();
}

export function getRecentOptions() {
  try {
    const list = JSON.parse(localStorage.getItem('nb_recent_options') || '[]');
    return Array.isArray(list) ? list : [];
  } catch (_) {
    return [];
  }
}

export function isPathAllowedByPolicy(vpath, policy) {
  const clean = normalizePath(vpath);
  if (!clean) return true;
  const pol = policy || {};
  const dp = Array.isArray(pol.denied_paths) ? pol.denied_paths : [];
  for (const d of dp) {
    const dc = normalizePath(d);
    if (dc && (clean === dc || clean.startsWith(dc + '/'))) return false;
  }
  const ar = Array.isArray(pol.allowed_roots) ? pol.allowed_roots : null;
  const ap = Array.isArray(pol.allowed_paths) ? pol.allowed_paths : null;
  if (ar === null && ap === null) return true;
  if (ar !== null && ar.includes(clean.split('/')[0])) return true;
  if (ap !== null) {
    for (const a of ap) {
      const ac = normalizePath(a);
      if (ac && (clean === ac || clean.startsWith(ac + '/'))) return true;
    }
  }
  return false;
}

export function isRootVisibleByPolicy(rootId, policy) {
  const pol = policy || {};
  const ar = Array.isArray(pol.allowed_roots) ? pol.allowed_roots : null;
  const ap = Array.isArray(pol.allowed_paths) ? pol.allowed_paths : null;
  if (ar === null && ap === null) return isPathAllowedByPolicy(rootId, pol);
  if (ar && ar.includes(rootId) && isPathAllowedByPolicy(rootId, pol)) return true;
  if (
    ap &&
    ap.some((p) => {
      const c = normalizePath(p);
      return c === rootId || c.startsWith(rootId + '/');
    })
  ) {
    return true;
  }
  return false;
}

export function isBrowserPathAllowed(vpath) {
  return isPathAllowedByPolicy(vpath, state.browserAccessPolicy);
}

export function policySummaryText(policy, readonly = true) {
  const pol = policy || {};
  const effectiveRo = typeof readonly === 'boolean'
    ? readonly
    : (typeof pol.readonly === 'boolean' ? pol.readonly : true);
  const ar = Array.isArray(pol.allowed_roots) ? pol.allowed_roots : null;
  const ap = Array.isArray(pol.allowed_paths) ? pol.allowed_paths : null;
  const dp = Array.isArray(pol.denied_paths) ? pol.denied_paths : [];
  const parts = [];
  if (effectiveRo) parts.push('View Only');
  if (ar && ar.length === 0 && (!ap || ap.length === 0)) parts.push('Blocked');
  else if (ar !== null || ap !== null || dp.length > 0) parts.push('Custom');
  else parts.push(effectiveRo ? 'All Folders' : 'Full Access');
  return parts.join(' · ');
}

export function dedupePeers(rawPeers) {
  const map = new Map();
  const order = [];
  for (const p of rawPeers || []) {
    const hw = String(p.hardware_id || '').trim().toLowerCase();
    const key = hw ? `hw:${hw}` : `id:${String(p.peer_id || '')}`;
    if (!map.has(key)) {
      map.set(key, p);
      order.push(key);
    } else {
      const prev = map.get(key);
      const prevScore = (prev.connected ? 1e12 : 0) + Number(prev.last_seen || 0);
      const curScore = (p.connected ? 1e12 : 0) + Number(p.last_seen || 0);
      if (curScore >= prevScore) map.set(key, p);
    }
  }
  return order.map((k) => map.get(k));
}

/* 07 Frequency of use: attenuate repetitive transitions after repeated interaction */
export function markFreqInstant(key, threshold = 3) {
  state.uiFreq[key] = (state.uiFreq[key] || 0) + 1;
  const isFast = state.uiFreq[key] > threshold;
  document.body.classList.toggle('nb-fast-nav', isFast);
  return isFast;
}

/* 01 Pulse to confirm + 03 Crossfade icons w blur */
export function pulseConfirmButton(btn, label = 'Copied') {
  if (!btn) return;
  if (!btn.dataset.origHtml) btn.dataset.origHtml = btn.innerHTML;
  if (btn._confirmTimer) clearTimeout(btn._confirmTimer);
  btn.classList.remove('is-confirmed');
  void btn.offsetWidth;
  btn.classList.add('is-confirmed');
  btn.innerHTML =
    `<span class="nb-icon-swap">` +
    `<svg class="nb-check-svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6L9 17l-5-5"/></svg>` +
    `<span>${escapeHtml(label)}</span>` +
    `</span>`;
  btn._confirmTimer = setTimeout(() => {
    btn.classList.remove('is-confirmed');
    if (btn.dataset.origHtml !== undefined) {
      btn.innerHTML = `<span class="nb-icon-swap">${btn.dataset.origHtml}</span>`;
    }
    btn._confirmTimer = null;
  }, 1500);
}

/* 06 Stage the focus + 02 Expand the same element from its trigger */
export function syncModalFocus() {
  const anyOpen = ['pairOverlay', 'settingsModal', 'guideModal', 'accessModal', 'editorModal', 'previewModal'].some((id) => {
    const el = $(id);
    return el && !el.classList.contains('hidden');
  });
  document.body.classList.toggle('nb-modal-open', anyOpen);
  if (anyOpen && hooks.completeLaunch) {
    hooks.completeLaunch();
  }
}

export function openModalFrom(overlayId, triggerEl, freqKey) {
  const overlay = $(overlayId);
  if (!overlay) return;
  overlay.classList.remove('hidden');
  syncModalFocus();
  const isFast = freqKey ? markFreqInstant(freqKey, 4) : false;
  const modal = overlay.querySelector('.modal');
  if (!modal || !triggerEl || prefersReducedMotion() || isFast) return;
  const tr = triggerEl.getBoundingClientRect();
  const mr = modal.getBoundingClientRect();
  if (!tr.width || !mr.width) return;
  const sx = Math.max(0.24, Math.min(0.95, tr.width / mr.width));
  const sy = Math.max(0.18, Math.min(0.95, tr.height / mr.height));
  const mcx = mr.left + mr.width / 2;
  const halfW = (mr.width * sx) / 2;
  const minTcx = halfW + 8;
  const maxTcx = Math.max(minTcx, window.innerWidth - 8 - halfW);
  const rawTcx = tr.left + tr.width / 2;
  const clampedTcx = Math.max(minTcx, Math.min(maxTcx, rawTcx));
  const dx = clampedTcx - mcx;
  const dy = tr.top + tr.height / 2 - (mr.top + mr.height / 2);
  modal.style.transition = 'none';
  modal.style.opacity = '0.78';
  modal.style.transform = `translate3d(${dx}px, ${dy}px, 0) scale(${sx}, ${sy})`;
  void modal.getBoundingClientRect();
  modal.style.transition = '';
  modal.style.opacity = '';
  modal.style.transform = 'translate3d(0, 0, 0) scale(1)';
}

export function closeModal(overlayId) {
  const overlay = $(overlayId);
  if (!overlay) return;
  const modal = overlay.querySelector('.modal');
  if (modal) {
    modal.style.transform = '';
    modal.style.opacity = '';
  }
  overlay.classList.add('hidden');
  syncModalFocus();
}

/* 04 Rubber band past bounds, then spring back */
export function attachRubberBand(scroller) {
  if (!scroller || scroller._nbRubber) return;
  scroller._nbRubber = true;
  const target = scroller.firstElementChild || scroller;
  target.classList.add('nb-rubber-target');
  let pullY = 0;
  let resetTimer = null;
  let touchStartY = 0;

  const applyPull = (nextPull) => {
    pullY = Math.max(-18, Math.min(18, nextPull));
    target.classList.add('is-pulling');
    target.style.transform = `translate3d(0, ${pullY.toFixed(1)}px, 0)`;
  };
  const releasePull = () => {
    if (resetTimer) clearTimeout(resetTimer);
    resetTimer = setTimeout(() => {
      pullY = 0;
      target.classList.remove('is-pulling');
      target.style.transform = '';
    }, 95);
  };

  scroller.addEventListener(
    'wheel',
    (e) => {
      if (prefersReducedMotion()) return;
      const atTop = scroller.scrollTop <= 0 && e.deltaY < 0;
      const atBottom = scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 1 && e.deltaY > 0;
      if (!atTop && !atBottom) {
        if (pullY !== 0) releasePull();
        return;
      }
      const step = Math.sign(-e.deltaY) * Math.min(8, Math.abs(e.deltaY) * 0.14);
      applyPull(pullY * 0.72 + step);
      releasePull();
    },
    { passive: true }
  );

  scroller.addEventListener(
    'touchstart',
    (e) => {
      if (e.touches && e.touches.length) touchStartY = e.touches[0].clientY;
    },
    { passive: true }
  );
  scroller.addEventListener(
    'touchmove',
    (e) => {
      if (prefersReducedMotion() || !e.touches || !e.touches.length) return;
      const dy = e.touches[0].clientY - touchStartY;
      const atTop = scroller.scrollTop <= 0 && dy > 0;
      const atBottom = scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 1 && dy < 0;
      if (atTop || atBottom) applyPull(Math.sign(dy) * Math.min(18, Math.pow(Math.abs(dy), 0.62)));
    },
    { passive: true }
  );
  scroller.addEventListener('touchend', releasePull, { passive: true });
}

export function escapeHtml(str) {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export function formatBytes(bytes) {
  if (!bytes) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let val = Number(bytes);
  let idx = 0;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx++;
  }
  return (idx === 0 ? val : val.toFixed(1)) + ' ' + units[idx];
}

export function formatTime(ts) {
  if (!ts) return '';
  return new Date(ts * 1000).toLocaleString();
}

export function formatPinDisplay(pin) {
  const raw = String(pin || '------').trim();
  return raw.length === 6 ? `${raw.slice(0, 3)} ${raw.slice(3)}` : raw;
}

export function formatFileType(name, mime) {
  const m = String(mime || '').toLowerCase();
  const ext = String(name || '').split('.').pop().toLowerCase();
  if (m.startsWith('image/')) return 'Image';
  if (m.startsWith('video/')) return 'Video';
  if (m.startsWith('audio/')) return 'Audio';
  if (m === 'application/pdf' || ext === 'pdf') return 'PDF';
  if (m === 'application/zip' || /\.(zip|tar|gz|7z|rar)$/.test(name || '')) return 'Archive';
  if (m.startsWith('text/') || m === 'application/json' || /\.(txt|md|py|js|ts|json|yaml|yml|html|css|csv|log|swift|kt)$/.test(name || '')) {
    return ext && ext !== name.toLowerCase() ? ext.toUpperCase() : 'Text';
  }
  if (/\.(doc|docx)$/.test(name || '')) return 'Document';
  if (/\.(xls|xlsx)$/.test(name || '')) return 'Spreadsheet';
  if (/\.(ppt|pptx)$/.test(name || '')) return 'Slides';
  if (ext && ext.length <= 5 && name.includes('.')) return ext.toUpperCase();
  return 'File';
}

export function formatShortDate(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  const now = new Date();
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate();
  if (sameDay) return d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  const sameYear = d.getFullYear() === now.getFullYear();
  return d.toLocaleDateString([], sameYear ? { month: 'short', day: 'numeric' } : { month: 'short', day: 'numeric', year: 'numeric' });
}

export function toast(msg, kind = 'info') {
  const stack = $('toastStack');
  if (kind === 'error') {
    const alertEl = $('srAlertRegion');
    if (alertEl) {
      alertEl.textContent = '';
      setTimeout(() => { alertEl.textContent = String(msg); }, 10);
    }
  }
  if (!stack) return;
  const el = document.createElement('div');
  el.className = 'toast' + (kind === 'error' ? ' toast-error' : '');
  el.textContent = msg;
  stack.appendChild(el);
  setTimeout(() => el.remove(), kind === 'error' ? 5000 : 3400);
}

export function announceStatus(msg) {
  const el = $('searchStatusRegion');
  if (!el) return;
  el.textContent = '';
  setTimeout(() => { el.textContent = String(msg); }, 10);
}

/* R2.05 Lightweight typo/subsequence scoring for "Did you mean…" suggestions */
export function suggestCloseNames(query, items, limit = 3) {
  const q = String(query || '').toLowerCase().trim();
  if (q.length < 2 || !Array.isArray(items) || !items.length) return [];
  const lev = (a, b) => {
    const dp = Array.from({ length: a.length + 1 }, (_, i) => i);
    for (let j = 1; j <= b.length; j++) {
      let prev = dp[0];
      dp[0] = j;
      for (let i = 1; i <= a.length; i++) {
        const tmp = dp[i];
        dp[i] = a[i - 1] === b[j - 1] ? prev : Math.min(prev, dp[i - 1], dp[i]) + 1;
        prev = tmp;
      }
    }
    return dp[a.length];
  };
  const scored = [];
  const seen = new Set();
  for (const it of items) {
    const name = String(it.name || '');
    const stem = name.replace(/\.[^.]+$/, '').toLowerCase();
    if (!name || seen.has(name)) continue;
    seen.add(name);
    const d = Math.min(lev(q, stem), lev(q, name.toLowerCase()));
    const isSub = name.toLowerCase().includes(q.slice(0, Math.max(2, q.length - 1)));
    const maxDist = Math.max(2, Math.floor(q.length * 0.45));
    if (d <= maxDist || isSub) scored.push({ name, score: isSub ? d - 0.5 : d });
  }
  scored.sort((a, b) => a.score - b.score || a.name.localeCompare(b.name));
  return scored.slice(0, limit).map((s) => s.name);
}

export function bytesToBase64(bytes) {
  let bin = '';
  const step = 8192;
  for (let i = 0; i < bytes.length; i += step) {
    const slice = bytes.subarray(i, Math.min(i + step, bytes.length));
    bin += String.fromCharCode.apply(null, slice);
  }
  return btoa(bin);
}

export function base64ToBytes(b64) {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

export function guessMimeByName(name) {
  const lower = name.toLowerCase();
  if (/\.(jpg|jpeg)$/.test(lower)) return 'image/jpeg';
  if (lower.endsWith('.png')) return 'image/png';
  if (lower.endsWith('.webp')) return 'image/webp';
  if (lower.endsWith('.gif')) return 'image/gif';
  if (lower.endsWith('.mp4')) return 'video/mp4';
  if (lower.endsWith('.mov')) return 'video/quicktime';
  if (lower.endsWith('.mp3')) return 'audio/mpeg';
  if (lower.endsWith('.m4a')) return 'audio/mp4';
  if (lower.endsWith('.pdf')) return 'application/pdf';
  if (lower.endsWith('.json')) return 'application/json';
  if (/\.(txt|md|py|js|ts|html|css|yaml|yml|csv|log|swift|kt)$/.test(lower)) return 'text/plain';
  return 'application/octet-stream';
}

export function isEditableMime(name, mime, size) {
  if (size > 5 * 1024 * 1024) return false;
  return (
    mime.startsWith('text/') ||
    mime === 'application/json' ||
    /\.(txt|md|py|js|ts|json|yaml|yml|html|css|csv|log|swift|kt)$/i.test(name)
  );
}

export function isImageExt(name) {
  return /\.(jpg|jpeg|png|webp|gif|bmp)$/i.test(name);
}

export function triggerBrowserDownload(name, blob) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 15000);
}

export async function apiFetch(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  if (state.token) headers['Authorization'] = 'Bearer ' + state.token;
  const resp = await fetch(API_BASE + path, Object.assign({}, opts, { headers }));
  if (resp.status === 401) {
    if (hooks.onAuthRequired) hooks.onAuthRequired();
    const err = new Error('Authentication required');
    err.status = 401;
    throw err;
  }
  if (!resp.ok) {
    let errMsg = resp.statusText;
    try {
      const j = await resp.json();
      errMsg = j.message || j.error || errMsg;
    } catch (_) {}
    const err = new Error(errMsg);
    err.status = resp.status;
    throw err;
  }
  const ct = resp.headers.get('content-type') || '';
  if (ct.includes('application/json')) return resp.json();
  return resp;
}

export async function loadQrSvgIntoImg(imgEl, { baseUrl = '', force = false, onLoaded = null, onError = null } = {}) {
  if (!imgEl || !state.token || state.role !== 'mac_admin') return;
  const baseParam = baseUrl ? `?base=${encodeURIComponent(baseUrl)}` : '';
  const apiPath = `/api/pair/qr.svg${baseParam}`;
  if (!force && imgEl.dataset.qrUrl === apiPath && imgEl._qrBlobUrl) {
    if (onLoaded) onLoaded();
    return;
  }
  const seq = (Number(imgEl.dataset.qrSeq || '0') || 0) + 1;
  imgEl.dataset.qrSeq = String(seq);
  try {
    const resp = await apiFetch(apiPath);
    const blob = await resp.blob();
    const blobUrl = URL.createObjectURL(blob);
    if (!imgEl.isConnected || Number(imgEl.dataset.qrSeq || '0') !== seq || state.role !== 'mac_admin' || !state.token) {
      URL.revokeObjectURL(blobUrl);
      return;
    }
    const prevUrl = imgEl._qrBlobUrl;
    imgEl._qrBlobUrl = blobUrl;
    imgEl.dataset.qrUrl = apiPath;
    imgEl.src = blobUrl;
    if (prevUrl && prevUrl !== blobUrl) {
      try { URL.revokeObjectURL(prevUrl); } catch (_) {}
    }
    if (onLoaded) onLoaded();
  } catch (err) {
    if (onError) onError(err);
  }
}

export function revokeQrImgBlob(imgEl) {
  if (!imgEl) return;
  if (imgEl._qrBlobUrl) {
    try { URL.revokeObjectURL(imgEl._qrBlobUrl); } catch (_) {}
    imgEl._qrBlobUrl = '';
  }
  imgEl.removeAttribute('src');
  delete imgEl.dataset.qrUrl;
}

export async function mintMediaToken(side, peerId, vpath, ttlSeconds = 300) {
  const body = { side, path: vpath, ttl_seconds: ttlSeconds };
  if (side === 'peer') body.peer_id = peerId;
  const data = await apiFetch('/api/media/token', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  return data.media_token;
}

export const api = {
  mintMediaToken,
};

export async function fetchAuthBlobUrl(apiPath) {
  const relPath = apiPath.startsWith(API_BASE) && API_BASE ? apiPath.slice(API_BASE.length) : apiPath;
  const resp = await apiFetch(relPath);
  const blob = await resp.blob();
  return URL.createObjectURL(blob);
}

export async function downloadFileWithAuth(side, vpath, filename) {
  const relPath = fileUrl(side, vpath, true);
  const subPath = relPath.startsWith(API_BASE) && API_BASE ? relPath.slice(API_BASE.length) : relPath;
  const resp = await apiFetch(subPath);
  const blob = await resp.blob();
  triggerBrowserDownload(filename || vpath.split('/').pop() || 'download', blob);
}

export function fileUrl(side, vpath, download = false, mediaToken = '') {
  const p = encodeURIComponent(vpath);
  const dl = download ? '1' : '0';
  const mt = mediaToken ? `&media_token=${encodeURIComponent(mediaToken)}` : '';
  if (side === 'mac') {
    return `${API_BASE}/api/mac/fs/download?path=${p}&download=${dl}${mt}`;
  }
  return `${API_BASE}/api/peers/${encodeURIComponent(state.selectedPeerId)}/fs/download?path=${p}&download=${dl}${mt}`;
}

export function fileHlsUrl(side, vpath, mediaToken = '') {
  const p = encodeURIComponent(vpath);
  const mt = mediaToken ? `&media_token=${encodeURIComponent(mediaToken)}` : '';
  if (side === 'mac') {
    return `${API_BASE}/api/mac/fs/hls/playlist.m3u8?path=${p}${mt}`;
  }
  return `${API_BASE}/api/peers/${encodeURIComponent(state.selectedPeerId)}/fs/hls/playlist.m3u8?path=${p}${mt}`;
}

export function thumbUrl(side, vpath, mediaToken = '', maxSize = 0) {
  const p = encodeURIComponent(vpath);
  const mt = mediaToken ? `&media_token=${encodeURIComponent(mediaToken)}` : '';
  const ms = maxSize > 0 ? `&max_size=${encodeURIComponent(String(maxSize))}` : '';
  if (side === 'mac') {
    return `${API_BASE}/api/mac/fs/thumbnail?path=${p}${mt}${ms}`;
  }
  return `${API_BASE}/api/peers/${encodeURIComponent(state.selectedPeerId)}/fs/thumbnail?path=${p}${mt}${ms}`;
}

const NB_ECDH_JWK_STORAGE_KEY = 'nb_ecdh_jwk_v1';
let _webCryptoIdentityPromise = null;

export function hasWebCrypto() {
  return Boolean(typeof window !== 'undefined' && window.crypto && window.crypto.subtle);
}

export async function getOrCreateWebCryptoIdentity() {
  if (!hasWebCrypto()) return null;
  if (_webCryptoIdentityPromise) return _webCryptoIdentityPromise;
  _webCryptoIdentityPromise = (async () => {
    const subtle = window.crypto.subtle;
    let jwk = null;
    try {
      const raw = localStorage.getItem(NB_ECDH_JWK_STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && parsed.kty === 'EC' && parsed.crv === 'P-256' && parsed.x && parsed.y && parsed.d) {
          jwk = { kty: 'EC', crv: 'P-256', x: parsed.x, y: parsed.y, d: parsed.d, ext: true };
        }
      }
    } catch (_) {}

    if (!jwk) {
      const kp = await subtle.generateKey({ name: 'ECDH', namedCurve: 'P-256' }, true, ['deriveBits']);
      const exported = await subtle.exportKey('jwk', kp.privateKey);
      jwk = {
        kty: exported.kty,
        crv: exported.crv,
        x: exported.x,
        y: exported.y,
        d: exported.d,
        ext: true,
      };
      try {
        localStorage.setItem(NB_ECDH_JWK_STORAGE_KEY, JSON.stringify(jwk));
      } catch (_) {}
    }

    const ecdhPrivateKey = await subtle.importKey(
      'jwk',
      jwk,
      { name: 'ECDH', namedCurve: 'P-256' },
      true,
      ['deriveBits']
    );
    const ecdsaPrivateKey = await subtle.importKey(
      'jwk',
      jwk,
      { name: 'ECDSA', namedCurve: 'P-256' },
      false,
      ['sign']
    );
    const pubJwk = { kty: 'EC', crv: 'P-256', x: jwk.x, y: jwk.y, ext: true };
    const ecdhPublicKey = await subtle.importKey(
      'jwk',
      pubJwk,
      { name: 'ECDH', namedCurve: 'P-256' },
      true,
      []
    );
    const spkiBuf = await subtle.exportKey('spki', ecdhPublicKey);
    const publicSpkiB64 = bytesToBase64(new Uint8Array(spkiBuf));
    return { ecdhPrivateKey, ecdsaPrivateKey, publicSpkiB64 };
  })().catch((err) => {
    _webCryptoIdentityPromise = null;
    throw err;
  });
  return _webCryptoIdentityPromise;
}

export async function signPairingPop(pinOrPairToken, peerPubB64, popTs) {
  const ident = await getOrCreateWebCryptoIdentity();
  if (!ident) return null;
  const msg = `noborders-pair-pop-v1:${String(pinOrPairToken || '').trim()}:${peerPubB64 || ''}:${popTs}`;
  const sigBuf = await window.crypto.subtle.sign(
    { name: 'ECDSA', hash: 'SHA-256' },
    ident.ecdsaPrivateKey,
    new TextEncoder().encode(msg)
  );
  return bytesToBase64(new Uint8Array(sigBuf));
}

export async function importPeerSpkiKey(pubB64) {
  const der = base64ToBytes(pubB64);
  return window.crypto.subtle.importKey(
    'spki',
    der.buffer.slice(der.byteOffset, der.byteOffset + der.byteLength),
    { name: 'ECDH', namedCurve: 'P-256' },
    false,
    []
  );
}

export async function deriveStaticSharedKeyBytes(ecdhPrivateKey, macPubB64) {
  const subtle = window.crypto.subtle;
  const macPubKey = await importPeerSpkiKey(macPubB64);
  const sharedBits = await subtle.deriveBits({ name: 'ECDH', public: macPubKey }, ecdhPrivateKey, 256);
  const hkdfKey = await subtle.importKey('raw', sharedBits, 'HKDF', false, ['deriveBits']);
  const derived = await subtle.deriveBits(
    {
      name: 'HKDF',
      hash: 'SHA-256',
      salt: new TextEncoder().encode('noborders-salt-v1'),
      info: new TextEncoder().encode('noborders-e2ee-v1'),
    },
    hkdfKey,
    256
  );
  return new Uint8Array(derived);
}

export async function deriveE2eeV2SessionKey(staticSharedBytes, ephPrivateKey, hubEphPubB64, macId, peerId) {
  const subtle = window.crypto.subtle;
  const hubEphPubKey = await importPeerSpkiKey(hubEphPubB64);
  const ephBits = await subtle.deriveBits({ name: 'ECDH', public: hubEphPubKey }, ephPrivateKey, 256);
  const ephBytes = new Uint8Array(ephBits);
  const ikm = new Uint8Array(staticSharedBytes.length + ephBytes.length);
  ikm.set(staticSharedBytes, 0);
  ikm.set(ephBytes, staticSharedBytes.length);
  const hkdfKey = await subtle.importKey('raw', ikm, 'HKDF', false, ['deriveKey']);
  const info = `noborders-e2ee-v2:${macId}:${peerId}`;
  return subtle.deriveKey(
    {
      name: 'HKDF',
      hash: 'SHA-256',
      salt: new TextEncoder().encode('noborders-session-v2'),
      info: new TextEncoder().encode(info),
    },
    hkdfKey,
    { name: 'AES-GCM', length: 256 },
    false,
    ['encrypt', 'decrypt']
  );
}

export async function encryptE2eeV2Envelope(sessionKey, payload, seq, dir = 'p2h') {
  const iv = new Uint8Array(12);
  window.crypto.getRandomValues(iv);
  const aad = new TextEncoder().encode(`noborders-rpc-v2:${dir}:${seq}`);
  const plaintext = new TextEncoder().encode(JSON.stringify(payload));
  const ctBuf = await window.crypto.subtle.encrypt(
    { name: 'AES-GCM', iv, additionalData: aad },
    sessionKey,
    plaintext
  );
  return {
    e2ee: 2,
    seq,
    nonce: bytesToBase64(iv),
    ct: bytesToBase64(new Uint8Array(ctBuf)),
  };
}

export async function decryptE2eeV2Envelope(sessionKey, envelope, lastSeq, dir = 'h2p') {
  if (!envelope || typeof envelope !== 'object' || envelope.e2ee !== 2) {
    throw new Error('Expected E2EE v2 envelope');
  }
  const seq = envelope.seq;
  if (!Number.isInteger(seq) || seq <= lastSeq) {
    throw new Error(`Invalid or replayed E2EE v2 seq=${seq}`);
  }
  const iv = base64ToBytes(envelope.nonce || '');
  const ct = base64ToBytes(envelope.ct || '');
  const aad = new TextEncoder().encode(`noborders-rpc-v2:${dir}:${seq}`);
  const plainBuf = await window.crypto.subtle.decrypt(
    { name: 'AES-GCM', iv, additionalData: aad },
    sessionKey,
    ct
  );
  const decoded = JSON.parse(new TextDecoder().decode(plainBuf));
  if (!decoded || typeof decoded !== 'object' || Array.isArray(decoded)) {
    throw new Error('Invalid decrypted RPC payload');
  }
  return { seq, payload: decoded };
}

let wsReconnectTimer = null;
let wsReconnectAttempt = 0;

export function disconnectWebSocket() {
  if (wsReconnectTimer) {
    clearTimeout(wsReconnectTimer);
    wsReconnectTimer = null;
  }
  wsReconnectAttempt = 0;
  const prev = state.ws;
  state.ws = null;
  if (prev) {
    try {
      prev.close();
    } catch (_) {}
  }
}

export function connectWebSocket(handlers = {}) {
  if (wsReconnectTimer) {
    clearTimeout(wsReconnectTimer);
    wsReconnectTimer = null;
  }
  if (state.ws) {
    const oldWs = state.ws;
    state.ws = null;
    try {
      oldWs.close();
    } catch (_) {}
  }
  if (!state.token) return;
  const wsProto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const url = `${wsProto}//${location.host}${API_BASE}/ws/client?token=${encodeURIComponent(state.token)}`;
  const ws = new WebSocket(url);
  state.ws = ws;

  ws.onopen = () => {
    if (state.ws === ws) wsReconnectAttempt = 0;
  };

  ws.onmessage = (ev) => {
    if (state.ws !== ws) return;
    try {
      const msg = JSON.parse(ev.data);
      if (msg.event === 'init') {
        if (msg.data && (msg.data.default_access_policy || msg.data.access_policy)) {
          state.defaultAccessPolicy = getDefaultAccessPolicy(msg.data);
        }
        if (msg.data && typeof msg.data.allow_permanent_delete === 'boolean') {
          state.allowPermanentDelete = msg.data.allow_permanent_delete;
          if (handlers.onSettingsChanged) handlers.onSettingsChanged(msg.data);
        }
        if (msg.data && msg.data.peers && handlers.onPeersChanged) {
          handlers.onPeersChanged(msg.data.peers);
        }
        if (msg.data && msg.data.clipboard && handlers.onClipboardChanged) {
          handlers.onClipboardChanged(msg.data.clipboard);
        }
      } else if (msg.event === 'settings.changed' && msg.data) {
        if (msg.data.default_access_policy || msg.data.access_policy) {
          state.defaultAccessPolicy = getDefaultAccessPolicy(msg.data);
        }
        if (typeof msg.data.allow_permanent_delete === 'boolean') {
          state.allowPermanentDelete = msg.data.allow_permanent_delete;
        }
        if (handlers.onSettingsChanged) handlers.onSettingsChanged(msg.data);
      } else if (msg.event === 'peers.changed') {
        if (handlers.onPeersChanged) handlers.onPeersChanged((msg.data && msg.data.peers) || []);
      } else if (msg.event === 'peer.files_changed' && msg.data && msg.data.peer_id) {
        if (handlers.onPeerFilesChanged) handlers.onPeerFilesChanged(msg.data.peer_id);
      } else if (msg.event === 'clipboard.changed' && msg.data && msg.data.history) {
        state.clipboard.history = msg.data.history;
        state.clipboard.latest = msg.data.entry;
        if (handlers.onClipboardChanged) handlers.onClipboardChanged(state.clipboard);
        const badge = $('clipBadge');
        if (badge) badge.classList.remove('hidden');
      } else if (msg.event === 'transfer.progress' && msg.data && msg.data.done) {
        toast('Transferred: ' + String(msg.data.src || '').split('/').pop());
      } else if (msg.event === 'web_ota.updated' && msg.data) {
        if (handlers.onWebOtaUpdated) handlers.onWebOtaUpdated(msg.data);
      }
    } catch (_) {}
  };

  ws.onclose = (ev) => {
    if (state.ws !== ws) return;
    state.ws = null;
    if (ev && (ev.code === 4001 || ev.code === 4003)) {
      wsReconnectAttempt = 0;
      try {
        localStorage.removeItem(storageKey('session'));
        localStorage.removeItem(storageKey('token'));
      } catch (_) {}
      if (hooks.onAuthRequired) hooks.onAuthRequired();
      return;
    }
    if (!state.token) return;
    const delayMs = Math.min(30000, 1000 * (2 ** Math.min(wsReconnectAttempt, 5))) + Math.floor(Math.random() * 500);
    wsReconnectAttempt += 1;
    wsReconnectTimer = setTimeout(() => {
      wsReconnectTimer = null;
      if (state.token && !state.ws) connectWebSocket(handlers);
    }, delayMs);
  };
}

loadBrowserAccessPolicy();
