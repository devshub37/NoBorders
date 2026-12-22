(() => {
  'use strict';

  const relayMatch = location.pathname.match(/^(\/r\/[^/]+)/);
  const API_BASE = relayMatch ? relayMatch[1] : '';
  const IS_RELAY = Boolean(relayMatch);
  const IS_MOBILE_UA = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);
  const IS_ANDROID_UA = /Android/i.test(navigator.userAgent);

  const state = {
    token: null,
    role: null,
    macId: null,
    macName: 'Device Hub',
    hostPlatform: 'macos',
    wantsGetApp: false,
    apkAvailable: false,
    peers: [],
    selectedPeerId: '',
    panes: {
      mac: { path: '', entries: [], selected: new Set(), includeHidden: false },
      phone: { path: '', entries: [], selected: new Set(), includeHidden: false },
    },
    clipboard: { auto_sync: true, latest: null, history: [] },
    ws: null,
    peerWs: null,
    editorTarget: null,
    mobileTab: 'mac',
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

  function getCookie(name) {
    const m = document.cookie.match(new RegExp('(?:^|;\\s*)' + name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '=([^;]*)'));
    return m ? decodeURIComponent(m[1]) : '';
  }

  function setCookie(name, value, days = 730) {
    const exp = new Date(Date.now() + days * 864e5).toUTCString();
    document.cookie = `${encodeURIComponent(name)}=${encodeURIComponent(value)}; expires=${exp}; path=/; SameSite=Lax`;
  }

  function getOrCreateClientDeviceId() {
    let id = '';
    try { id = localStorage.getItem('nb_client_device_id') || ''; } catch (_) {}
    if (!id) id = getCookie('nb_device_id');
    if (!id || !/^[a-zA-Z0-9_-]{8,64}$/.test(id)) {
      const bytes = new Uint8Array(8);
      if (window.crypto && crypto.getRandomValues) crypto.getRandomValues(bytes);
      else for (let i = 0; i < 8; i++) bytes[i] = Math.floor(Math.random() * 256);
      id = 'web_' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
    }
    try { localStorage.setItem('nb_client_device_id', id); } catch (_) {}
    try { setCookie('nb_device_id', id); } catch (_) {}
    return id;
  }

  function computeBrowserFingerprint() {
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

  function getSavedClientDeviceName() {
    try { return (localStorage.getItem('nb_client_device_name') || '').trim(); } catch (_) { return ''; }
  }

  function saveClientDeviceName(name) {
    try { localStorage.setItem('nb_client_device_name', String(name || '').trim()); } catch (_) {}
  }

  function getBrowserDeviceModel() {
    const ua = navigator.userAgent || '';
    if (/iPhone/i.test(ua)) return 'iPhone Web';
    if (/iPad/i.test(ua)) return 'iPad Web';
    const m = ua.match(/Android\s+[^;)]*;\s*([^;)]+)/i);
    if (m && m[1]) return m[1].trim().slice(0, 48);
    if (/Android/i.test(ua)) return 'Android Web';
    return (navigator.platform || 'Desktop') + ' Browser';
  }

  function clientIdentityPayload(overrideName) {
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

  function loadBrowserAccessPolicy() {
    try {
      const raw = JSON.parse(localStorage.getItem('nb_browser_access_policy') || 'null');
      if (raw && typeof raw === 'object') {
        state.browserAccessPolicy = {
          readonly: typeof raw.readonly === 'boolean' ? raw.readonly : true,
          allowed_roots: Array.isArray(raw.allowed_roots) ? raw.allowed_roots : null,
          allowed_paths: Array.isArray(raw.allowed_paths) ? raw.allowed_paths : null,
          denied_paths: Array.isArray(raw.denied_paths) ? raw.denied_paths : [],
        };
      }
    } catch (_) {}
  }

  function saveBrowserAccessPolicy(pol) {
    state.browserAccessPolicy = {
      readonly: typeof pol.readonly === 'boolean' ? pol.readonly : true,
      allowed_roots: Array.isArray(pol.allowed_roots) ? [...pol.allowed_roots] : null,
      allowed_paths: Array.isArray(pol.allowed_paths) ? [...pol.allowed_paths] : null,
      denied_paths: Array.isArray(pol.denied_paths) ? [...pol.denied_paths] : [],
    };
    try { localStorage.setItem('nb_browser_access_policy', JSON.stringify(state.browserAccessPolicy)); } catch (_) {}
  }

  function recordRecentOption(label) {
    const clean = String(label || '').trim();
    if (!clean) return;
    let list = [];
    try { list = JSON.parse(localStorage.getItem('nb_recent_options') || '[]'); } catch (_) {}
    if (!Array.isArray(list)) list = [];
    list = [clean, ...list.filter((x) => x !== clean)].slice(0, 8);
    try { localStorage.setItem('nb_recent_options', JSON.stringify(list)); } catch (_) {}
    if (typeof renderRecentChips === 'function') renderRecentChips();
  }

  function getRecentOptions() {
    try {
      const list = JSON.parse(localStorage.getItem('nb_recent_options') || '[]');
      return Array.isArray(list) ? list : [];
    } catch (_) { return []; }
  }

  function isPathAllowedByPolicy(vpath, policy) {
    const clean = normalizePath(vpath);
    if (!clean) return true;
    const pol = policy || {};
    const dp = Array.isArray(pol.denied_paths) ? pol.denied_paths : [];
    for (const d of dp) {
      const dc = normalizePath(d);
      if (dc && (clean === dc || clean.startsWith(dc + '/'))) return false;
    }
    const ap = Array.isArray(pol.allowed_paths) ? pol.allowed_paths : null;
    if (ap) {
      for (const a of ap) {
        const ac = normalizePath(a);
        if (ac && (clean === ac || clean.startsWith(ac + '/'))) return true;
      }
    }
    const ar = Array.isArray(pol.allowed_roots) ? pol.allowed_roots : null;
    if (ar) return ar.includes(clean.split('/')[0]);
    return true;
  }

  function isRootVisibleByPolicy(rootId, policy) {
    const pol = policy || {};
    const ar = Array.isArray(pol.allowed_roots) ? pol.allowed_roots : null;
    const ap = Array.isArray(pol.allowed_paths) ? pol.allowed_paths : null;
    if (ar === null && ap === null) return isPathAllowedByPolicy(rootId, pol);
    if (ar && ar.includes(rootId) && isPathAllowedByPolicy(rootId, pol)) return true;
    if (ap && ap.some((p) => { const c = normalizePath(p); return c === rootId || c.startsWith(rootId + '/'); })) return true;
    return false;
  }

  function isBrowserPathAllowed(vpath) {
    return isPathAllowedByPolicy(vpath, state.browserAccessPolicy);
  }

  function policySummaryText(policy, readonly = true) {
    const pol = policy || {};
    const ar = Array.isArray(pol.allowed_roots) ? pol.allowed_roots : null;
    const ap = Array.isArray(pol.allowed_paths) ? pol.allowed_paths : null;
    const dp = Array.isArray(pol.denied_paths) ? pol.denied_paths : [];
    const parts = [];
    if (readonly) parts.push('View Only');
    if (ar && ar.length === 0 && (!ap || ap.length === 0)) parts.push('Blocked');
    else if (ar !== null || ap !== null || dp.length > 0) parts.push('Custom');
    else parts.push(readonly ? 'All Folders' : 'Full Access');
    return parts.join(' · ');
  }

  function dedupePeers(rawPeers) {
    const map = new Map();
    const order = [];
    for (const p of (rawPeers || [])) {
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

  loadBrowserAccessPolicy();

  const $ = (id) => document.getElementById(id);
  const prefersReducedMotion = () => window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  /* 07 Frequency of use: attenuate repetitive transitions after repeated interaction */
  function markFreqInstant(key, threshold = 3) {
    state.uiFreq[key] = (state.uiFreq[key] || 0) + 1;
    const isFast = state.uiFreq[key] > threshold;
    document.body.classList.toggle('nb-fast-nav', isFast);
    return isFast;
  }

  /* 01 Pulse to confirm + 03 Crossfade icons w blur */
  function pulseConfirmButton(btn, label = 'Copied') {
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
  function syncModalFocus() {
    const anyOpen = ['pairOverlay', 'settingsModal', 'accessModal', 'editorModal', 'previewModal'].some((id) => {
      const el = $(id);
      return el && !el.classList.contains('hidden');
    });
    document.body.classList.toggle('nb-modal-open', anyOpen);
  }

  function openModalFrom(overlayId, triggerEl, freqKey) {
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
    const dx = (tr.left + tr.width / 2) - (mr.left + mr.width / 2);
    const dy = (tr.top + tr.height / 2) - (mr.top + mr.height / 2);
    const sx = Math.max(0.24, Math.min(0.95, tr.width / mr.width));
    const sy = Math.max(0.18, Math.min(0.95, tr.height / mr.height));
    modal.style.transition = 'none';
    modal.style.opacity = '0.78';
    modal.style.transform = `translate3d(${dx}px, ${dy}px, 0) scale(${sx}, ${sy})`;
    void modal.getBoundingClientRect();
    modal.style.transition = '';
    modal.style.opacity = '';
    modal.style.transform = 'translate3d(0, 0, 0) scale(1)';
  }

  function closeModal(overlayId) {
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
  function attachRubberBand(scroller) {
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

    scroller.addEventListener('wheel', (e) => {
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
    }, { passive: true });

    scroller.addEventListener('touchstart', (e) => {
      if (e.touches && e.touches.length) touchStartY = e.touches[0].clientY;
    }, { passive: true });
    scroller.addEventListener('touchmove', (e) => {
      if (prefersReducedMotion() || !e.touches || !e.touches.length) return;
      const dy = e.touches[0].clientY - touchStartY;
      const atTop = scroller.scrollTop <= 0 && dy > 0;
      const atBottom = scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 1 && dy < 0;
      if (atTop || atBottom) applyPull(Math.sign(dy) * Math.min(18, Math.pow(Math.abs(dy), 0.62)));
    }, { passive: true });
    scroller.addEventListener('touchend', releasePull, { passive: true });
  }

  function storageKey(suffix) {
    return 'noborders_' + (API_BASE || 'direct') + '_' + suffix;
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatBytes(bytes) {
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

  function formatTime(ts) {
    if (!ts) return '';
    return new Date(ts * 1000).toLocaleString();
  }

  function toast(msg) {
    const el = document.createElement('div');
    el.className = 'toast';
    el.textContent = msg;
    $('toastStack').appendChild(el);
    setTimeout(() => el.remove(), 3400);
  }

  function bytesToBase64(bytes) {
    let bin = '';
    const step = 8192;
    for (let i = 0; i < bytes.length; i += step) {
      const slice = bytes.subarray(i, Math.min(i + step, bytes.length));
      bin += String.fromCharCode.apply(null, slice);
    }
    return btoa(bin);
  }

  function base64ToBytes(b64) {
    const bin = atob(b64);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  function guessMimeByName(name) {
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

  function isEditableMime(name, mime, size) {
    if (size > 5 * 1024 * 1024) return false;
    return mime.startsWith('text/') || mime === 'application/json' || /\.(txt|md|py|js|ts|json|yaml|yml|html|css|csv|log|swift|kt)$/i.test(name);
  }

  function isImageExt(name) {
    return /\.(jpg|jpeg|png|webp|gif|bmp)$/i.test(name);
  }

  async function apiFetch(path, opts = {}) {
    const headers = Object.assign({}, opts.headers || {});
    if (state.token) headers['Authorization'] = 'Bearer ' + state.token;
    const resp = await fetch(API_BASE + path, Object.assign({}, opts, { headers }));
    if (resp.status === 401) {
      showPairModal(false);
      throw new Error('Authentication required');
    }
    if (!resp.ok) {
      let errMsg = resp.statusText;
      try {
        const j = await resp.json();
        errMsg = j.message || j.error || errMsg;
      } catch (_) {}
      throw new Error(errMsg);
    }
    const ct = resp.headers.get('content-type') || '';
    if (ct.includes('application/json')) return resp.json();
    return resp;
  }

  function fileUrl(side, vpath, download = false) {
    const tok = encodeURIComponent(state.token || '');
    const p = encodeURIComponent(vpath);
    const dl = download ? '1' : '0';
    if (side === 'mac') {
      return `${API_BASE}/api/mac/fs/download?path=${p}&download=${dl}&token=${tok}`;
    }
    return `${API_BASE}/api/peers/${encodeURIComponent(state.selectedPeerId)}/fs/download?path=${p}&download=${dl}&token=${tok}`;
  }

  function fileHlsUrl(side, vpath) {
    const tok = encodeURIComponent(state.token || '');
    const p = encodeURIComponent(vpath);
    if (side === 'mac') {
      return `${API_BASE}/api/mac/fs/hls/playlist.m3u8?path=${p}&token=${tok}`;
    }
    return `${API_BASE}/api/peers/${encodeURIComponent(state.selectedPeerId)}/fs/hls/playlist.m3u8?path=${p}&token=${tok}`;
  }

  function thumbUrl(side, vpath) {
    const tok = encodeURIComponent(state.token || '');
    const p = encodeURIComponent(vpath);
    if (side === 'mac') {
      return `${API_BASE}/api/mac/fs/thumbnail?path=${p}&token=${tok}`;
    }
    return `${API_BASE}/api/peers/${encodeURIComponent(state.selectedPeerId)}/fs/thumbnail?path=${p}&token=${tok}`;
  }

  async function completePairRequest(payload) {
    const res = await fetch(API_BASE + '/api/pair/complete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.message || 'Pairing failed');
    state.token = data.auth_token;
    state.role = 'peer';
    localStorage.setItem(storageKey('session'), JSON.stringify({
      token: state.token,
      role: 'peer',
      deviceName: payload.device_name,
    }));
    toast('Connected to ' + (data.mac_name || 'Mac'));
    onAuthenticated();
  }

  function defaultDeviceLabel() {
    if (/iPhone/i.test(navigator.userAgent)) return 'iPhone';
    if (/iPad/i.test(navigator.userAgent)) return 'iPad';
    if (/Android/i.test(navigator.userAgent)) return 'Android Phone';
    return navigator.platform || 'Web Browser';
  }

  function detectedPlatform() {
    if (/iPhone|iPad|iPod/i.test(navigator.userAgent)) return 'ios';
    if (/Android/i.test(navigator.userAgent)) return 'android';
    return 'web';
  }

  function hostLabel() {
    if (state.hostPlatform === 'windows') return 'Windows';
    if (state.hostPlatform === 'macos') return 'Mac';
    if (state.hostPlatform === 'linux') return 'Linux';
    return state.macName || 'Host';
  }

  function applyHostLabels() {
    const label = hostLabel();
    const paneTitle = $('hostPaneTitle');
    if (paneTitle) paneTitle.textContent = label;
    const copyBtn = $('phoneToMacCopy');
    if (copyBtn) copyBtn.textContent = `← Copy to ${label}`;
    const moveBtn = $('phoneToMacMove');
    if (moveBtn) moveBtn.textContent = `← Move to ${label}`;
    const shareTitle = $('shareToHostTitle');
    if (shareTitle) shareTitle.textContent = `Share to ${label}`;
    const fromPrefix = $('fromHostPrefix');
    if (fromPrefix) fromPrefix.textContent = `From ${label}`;
    const autoSync = $('autoSyncHostLabel');
    if (autoSync) autoSync.textContent = `Auto-sync ${label}`;
  }

  async function initAuth() {
    const health = await (await fetch(API_BASE + '/api/health')).json();
    state.macId = health.device_id;
    state.macName = health.device_name || 'Device Hub';
    state.hostPlatform = health.platform || 'macos';
    state.apkAvailable = Boolean(health.apk_available);
    $('macNameLabel').textContent = state.macName + ' · ' + state.macId;
    applyHostLabels();

    const params = new URLSearchParams(location.search);
    state.wantsGetApp = params.get('get_app') === '1';

    const pill = $('transportPill');
    if (IS_RELAY) {
      pill.textContent = 'Private Relay';
      pill.className = 'pill relay';
    } else {
      pill.textContent = 'Same Wi-Fi / Hotspot';
      pill.className = 'pill';
    }

    if (state.apkAvailable && (IS_ANDROID_UA || state.wantsGetApp)) {
      $('mobileApkCard').classList.remove('hidden');
      $('btnDownloadApkMobile').href = API_BASE + '/download/NoBorders.apk';
      if ($('unpairedApkBanner')) {
        $('unpairedApkBanner').classList.remove('hidden');
        $('btnDownloadApkUnpaired').href = API_BASE + '/download/NoBorders.apk';
      }
    }
    if (state.apkAvailable) {
      $('modalApkRow').classList.remove('hidden');
      $('btnDownloadApkModal').href = API_BASE + '/download/NoBorders.apk';
    }

    if (state.wantsGetApp) {
      history.replaceState(null, '', location.pathname);
    }

    const qrPairToken = params.get('pair_token');
    if (qrPairToken) {
      try {
        await completePairRequest({
          pair_token: qrPairToken,
          ...clientIdentityPayload(),
        });
        history.replaceState(null, '', location.pathname);
        return;
      } catch (_) {
        history.replaceState(null, '', location.pathname);
        toast('QR pairing code expired — enter PIN or scan a fresh QR');
      }
    }

    const savedRaw = localStorage.getItem(storageKey('session'));
    const legacyTok = !savedRaw ? localStorage.getItem(storageKey('token')) : null;
    if (savedRaw || legacyTok) {
      try {
        const saved = savedRaw ? JSON.parse(savedRaw) : { token: legacyTok, role: IS_MOBILE_UA ? 'peer' : 'mac_admin' };
        state.token = saved.token;
        state.role = saved.role || 'peer';
        await apiFetch('/api/mac/fs/roots');
        if (legacyTok) {
          localStorage.setItem(storageKey('session'), JSON.stringify(saved));
          localStorage.removeItem(storageKey('token'));
        }
        onAuthenticated();
        return;
      } catch (_) {
        localStorage.removeItem(storageKey('session'));
        localStorage.removeItem(storageKey('token'));
        state.token = null;
        state.role = null;
      }
    }

    if (!IS_RELAY && (location.hostname === '127.0.0.1' || location.hostname === 'localhost')) {
      try {
        const b = await fetch(API_BASE + '/api/local/bootstrap');
        if (b.ok) {
          const data = await b.json();
          state.token = data.token;
          state.role = 'mac_admin';
          onAuthenticated();
          return;
        }
      } catch (_) {}
    }

    showPairModal(false);
    if (state.wantsGetApp) {
      toast(
        state.apkAvailable && IS_ANDROID_UA
          ? 'Download Android APK above or enter the 6-digit PIN to use Mobile Web'
          : 'Enter the 6-digit PIN shown on your hub to open Mobile Web'
      );
    }
  }

  function onAuthenticated() {
    hidePairModal();
    $('btnSignOut').classList.remove('hidden');
    connectWebSocket();
    loadPane('mac', '');
    refreshPeers();
    refreshClipboard();
    loadNetworkInfo();

    if (state.role === 'peer') {
      connectPhonePeerBridge();
    }
    if (!IS_MOBILE_UA) {
      renderLocalShareLists();
    }
    if (state.wantsGetApp) {
      state.wantsGetApp = false;
      const shareTab = document.querySelector('.m-tab[data-tab="share"]');
      if (IS_MOBILE_UA && shareTab) shareTab.click();
    }
  }

  function applyPeerAccessUi() {
    const restricted = state.role === 'peer' && state.peerReadonly;
    const hideOrShow = (el, hide) => { if (el) el.classList.toggle('hidden', hide); };
    hideOrShow($('macBtnMkdir'), restricted);
    hideOrShow($('macBtnNewFile'), restricted);
    const upInput = $('macUploadFiles');
    if (upInput && upInput.parentElement) hideOrShow(upInput.parentElement, restricted);
    const upFolder = $('macUploadFolder');
    if (upFolder && upFolder.parentElement) hideOrShow(upFolder.parentElement, restricted);
    hideOrShow($('macToPhoneMove'), restricted);
    hideOrShow($('macBtnDelete'), restricted);
    hideOrShow($('phoneToMacCopy'), restricted);
    hideOrShow($('phoneToMacMove'), restricted);
  }

  function connectPhonePeerBridge() {
    if (!state.token || state.role !== 'peer') return;
    if (state.peerWs && state.peerWs.readyState <= 1) return;

    const wsProto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${wsProto}//${location.host}${API_BASE}/ws/peer`;
    const ws = new WebSocket(wsUrl);
    state.peerWs = ws;
    let authed = false;

    const setBadge = (text, ok) => {
      $('bridgePill').textContent = text;
      $('bridgePill').classList.toggle('hidden', !ok);
      $('mobileBridgeBadge').textContent = text;
      $('mobileBridgeBadge').className = ok ? 'pill' : 'pill warn';
    };

    ws.onopen = () => {
      const ident = clientIdentityPayload();
      ws.send(JSON.stringify({
        type: 'peer_auth',
        token: state.token,
        e2ee: false,
        device_info: {
          platform: ident.platform,
          device_name: ident.device_name,
          device_model: ident.device_model,
          client_type: 'web',
          device_fingerprint: ident.device_fingerprint,
          browser_bridge: true,
        },
      }));
    };

    ws.onmessage = async (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (!authed) {
          if (msg.type === 'peer_auth_ok') {
            authed = true;
            state.peerReadonly = Boolean(msg.readonly);
            applyPeerAccessUi();
            setBadge(state.peerReadonly ? 'View Only' : 'Phone Linked', true);
          } else {
            ws.close();
          }
          return;
        }
        if (msg.type === 'notify' && msg.method === 'peer.access_changed') {
          state.peerReadonly = Boolean(msg.params && msg.params.readonly);
          applyPeerAccessUi();
          setBadge(state.peerReadonly ? 'View Only' : 'Phone Linked', true);
          toast(state.peerReadonly ? 'View-only mode turned on' : 'Full file access turned on');
          renderEntries('mac');
          return;
        }
        if (msg.type === 'notify' && msg.method === 'peer.unlinked') {
          toast('Device unlinked');
          state.token = null;
          state.role = null;
          localStorage.removeItem(storageKey('session'));
          ws.close();
          showPairModal(false);
          return;
        }
        if (msg.type === 'req') {
          try {
            const res = await handleBrowserStorageRpc(msg.method, msg.params || {});
            ws.send(JSON.stringify({ type: 'res', id: msg.id, result: res }));
          } catch (err) {
            ws.send(JSON.stringify({
              type: 'res',
              id: msg.id,
              error: { code: 'storage_error', status: err.status || 400, message: err.message || 'Error' },
            }));
          }
        } else if (msg.type === 'notify' && msg.method === 'clipboard.changed') {
          const entry = msg.params && msg.params.entry;
          if (entry && entry.text) toast('Clipboard from ' + (entry.source_name || 'Mac'));
        }
      } catch (_) {}
    };

    ws.onclose = () => {
      setBadge('Reconnecting…', false);
      state.peerWs = null;
      setTimeout(() => {
        if (state.token && state.role === 'peer') connectPhonePeerBridge();
      }, 3000);
    };
  }

  function normalizePath(v) {
    return String(v || '').replace(/\\/g, '/').split('/').filter((p) => p && p !== '.' && p !== '..').join('/');
  }

  function browserRoots() {
    const roots = [
      {
        name: 'Shared from Phone',
        path: 'shared',
        root_id: 'shared',
        is_dir: true,
        is_root: true,
        size: 0,
        mtime: Date.now() / 1000,
        ctime: Date.now() / 1000,
        mime: 'inode/directory',
        ext: '',
        has_thumb: false,
        editable: false,
        readonly: true,
      },
      {
        name: 'Inbox (From Mac)',
        path: 'inbox',
        root_id: 'inbox',
        is_dir: true,
        is_root: true,
        size: 0,
        mtime: Date.now() / 1000,
        ctime: Date.now() / 1000,
        mime: 'inode/directory',
        ext: '',
        has_thumb: false,
        editable: false,
        readonly: false,
      },
    ];
    for (const [rid, info] of state.writableDirHandles.entries()) {
      roots.push({
        name: info.name,
        path: rid,
        root_id: rid,
        is_dir: true,
        is_root: true,
        size: 0,
        mtime: Date.now() / 1000,
        ctime: Date.now() / 1000,
        mime: 'inode/directory',
        ext: '',
        has_thumb: false,
        editable: false,
        readonly: false,
      });
    }
    return roots;
  }

  async function resolveWritableHandle(vpath, createParents = false) {
    const parts = normalizePath(vpath).split('/');
    const rootId = parts[0];
    const info = state.writableDirHandles.get(rootId);
    if (!info) return null;
    let dir = info.handle;
    for (let i = 1; i < parts.length - 1; i++) {
      dir = await dir.getDirectoryHandle(parts[i], { create: createParents });
    }
    return { dir, leaf: parts[parts.length - 1], rootId, parts };
  }

  function findBrowserFile(vpath) {
    const norm = normalizePath(vpath);
    return state.sharedFiles.get(norm) || state.inboxFiles.get(norm) || null;
  }

  function triggerBrowserDownload(name, blob) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 15000);
  }

  function assertBrowserAllowed(vpath, isWrite = false) {
    if (isWrite && state.browserAccessPolicy && state.browserAccessPolicy.readonly !== false) {
      const err = new Error('View-only mode enabled by browser owner');
      err.status = 403;
      throw err;
    }
    const norm = normalizePath(vpath || '');
    if (!norm) return;
    if (!isBrowserPathAllowed(norm)) {
      const err = new Error('Access blocked by device owner: ' + norm);
      err.status = 403;
      throw err;
    }
  }

  function visibleBrowserRoots() {
    return browserRoots().filter((r) => isRootVisibleByPolicy(r.root_id || r.path, state.browserAccessPolicy));
  }

  async function handleBrowserStorageRpc(method, params) {
    if (method === 'device.info') {
      return {
        device_name: getSavedClientDeviceName() || defaultDeviceLabel(),
        platform: detectedPlatform(),
        roots: visibleBrowserRoots(),
      };
    }
    if (method === 'fs.roots') {
      return { roots: visibleBrowserRoots() };
    }
    if (method === 'fs.list') {
      const norm = normalizePath(params.path || '');
      if (!norm) return { path: '', name: 'Phone Storage', entries: visibleBrowserRoots() };
      assertBrowserAllowed(norm);

      const rootId = norm.split('/')[0];
      if (state.writableDirHandles.has(rootId)) {
        const info = state.writableDirHandles.get(rootId);
        let dir = info.handle;
        for (const seg of norm.split('/').slice(1)) {
          dir = await dir.getDirectoryHandle(seg);
        }
        const entries = [];
        for await (const [name, handle] of dir.entries()) {
          const vp = `${norm}/${name}`;
          if (!isBrowserPathAllowed(vp)) continue;
          if (handle.kind === 'directory') {
            entries.push({ name, path: vp, is_dir: true, size: 0, mtime: Date.now() / 1000, mime: 'inode/directory', ext: '', has_thumb: false, editable: false });
          } else {
            const f = await handle.getFile();
            const mime = f.type || guessMimeByName(name);
            entries.push({ name, path: vp, is_dir: false, size: f.size, mtime: f.lastModified / 1000, mime, ext: '', has_thumb: isImageExt(name), editable: isEditableMime(name, mime, f.size) });
          }
        }
        entries.sort((a, b) => (a.is_dir === b.is_dir ? a.name.localeCompare(b.name) : a.is_dir ? -1 : 1));
        return { path: norm, name: norm.split('/').pop(), entries };
      }

      const map = rootId === 'inbox' ? state.inboxFiles : state.sharedFiles;
      const prefix = norm + '/';
      const seenDirs = new Set();
      const entries = [];

      if (rootId === 'shared') {
        for (const d of state.sharedDirs) {
          if (d.startsWith(prefix)) {
            const rest = d.slice(prefix.length);
            const first = rest.split('/')[0];
            const vp = `${norm}/${first}`;
            if (first && !seenDirs.has(first) && isBrowserPathAllowed(vp)) {
              seenDirs.add(first);
              entries.push({ name: first, path: vp, is_dir: true, size: 0, mtime: Date.now() / 1000, mime: 'inode/directory', ext: '', has_thumb: false, editable: false });
            }
          }
        }
      }
      for (const [vp, item] of map.entries()) {
        if (!vp.startsWith(prefix)) continue;
        const rest = vp.slice(prefix.length);
        if (!rest) continue;
        if (rest.includes('/')) {
          const folder = rest.split('/')[0];
          const dvp = `${norm}/${folder}`;
          if (!seenDirs.has(folder) && isBrowserPathAllowed(dvp)) {
            seenDirs.add(folder);
            entries.push({ name: folder, path: dvp, is_dir: true, size: 0, mtime: item.mtime, mime: 'inode/directory', ext: '', has_thumb: false, editable: false });
          }
        } else if (isBrowserPathAllowed(vp)) {
          entries.push({
            name: item.name,
            path: vp,
            is_dir: false,
            size: item.size,
            mtime: item.mtime,
            ctime: item.mtime,
            mime: item.mime,
            ext: '',
            has_thumb: isImageExt(item.name),
            editable: isEditableMime(item.name, item.mime, item.size),
          });
        }
      }
      entries.sort((a, b) => (a.is_dir === b.is_dir ? a.name.localeCompare(b.name) : a.is_dir ? -1 : 1));
      return { path: norm, name: norm.split('/').pop(), entries };
    }

    if (method === 'fs.stat') {
      const norm = normalizePath(params.path || '');
      if (!norm) return { name: 'Phone Storage', path: '', is_dir: true };
      assertBrowserAllowed(norm);
      const r = browserRoots().find((x) => x.path === norm);
      if (r) return r;
      const rootId = norm.split('/')[0];
      if (state.writableDirHandles.has(rootId)) {
        const res = await resolveWritableHandle(norm, false);
        try {
          await res.dir.getDirectoryHandle(res.leaf);
          return { name: res.leaf, path: norm, is_dir: true, size: 0, mtime: Date.now() / 1000, mime: 'inode/directory', has_thumb: false, editable: false };
        } catch (_) {
          const fh = await res.dir.getFileHandle(res.leaf);
          const f = await fh.getFile();
          const mime = f.type || guessMimeByName(f.name);
          return { name: f.name, path: norm, is_dir: false, size: f.size, mtime: f.lastModified / 1000, mime, has_thumb: isImageExt(f.name), editable: isEditableMime(f.name, mime, f.size) };
        }
      }
      const item = findBrowserFile(norm);
      if (item) {
        return { name: item.name, path: norm, is_dir: false, size: item.size, mtime: item.mtime, mime: item.mime, has_thumb: isImageExt(item.name), editable: isEditableMime(item.name, item.mime, item.size) };
      }
      const prefix = norm + '/';
      if (state.sharedDirs.has(norm) || Array.from(state.sharedFiles.keys()).some((k) => k.startsWith(prefix)) || Array.from(state.inboxFiles.keys()).some((k) => k.startsWith(prefix))) {
        return { name: norm.split('/').pop(), path: norm, is_dir: true, size: 0, mtime: Date.now() / 1000, mime: 'inode/directory', has_thumb: false, editable: false };
      }
      const err = new Error('Not found: ' + norm);
      err.status = 404;
      throw err;
    }

    if (method === 'fs.read_chunk') {
      const norm = normalizePath(params.path || '');
      assertBrowserAllowed(norm);
      const offset = Number(params.offset || 0);
      const length = Number(params.length || 262144);
      let blob;
      const rootId = norm.split('/')[0];
      if (state.writableDirHandles.has(rootId)) {
        const res = await resolveWritableHandle(norm, false);
        blob = await (await res.dir.getFileHandle(res.leaf)).getFile();
      } else {
        const item = findBrowserFile(norm);
        if (!item) { const e = new Error('File not found'); e.status = 404; throw e; }
        blob = item.file || item.blob;
      }
      const slice = blob.slice(offset, offset + length);
      const bytes = new Uint8Array(await slice.arrayBuffer());
      return {
        path: norm,
        offset,
        length: bytes.length,
        total_size: blob.size,
        eof: offset + bytes.length >= blob.size,
        data_b64: bytesToBase64(bytes),
      };
    }

    if (method === 'fs.read_text') {
      const norm = normalizePath(params.path || '');
      assertBrowserAllowed(norm);
      let blob;
      const rootId = norm.split('/')[0];
      if (state.writableDirHandles.has(rootId)) {
        const res = await resolveWritableHandle(norm, false);
        blob = await (await res.dir.getFileHandle(res.leaf)).getFile();
      } else {
        const item = findBrowserFile(norm);
        if (!item) { const e = new Error('File not found'); e.status = 404; throw e; }
        blob = item.file || item.blob;
      }
      return { path: norm, text: await blob.text() };
    }

    if (method === 'fs.thumbnail') {
      const norm = normalizePath(params.path || '');
      assertBrowserAllowed(norm);
      let blob;
      const rootId = norm.split('/')[0];
      if (state.writableDirHandles.has(rootId)) {
        const res = await resolveWritableHandle(norm, false);
        blob = await (await res.dir.getFileHandle(res.leaf)).getFile();
      } else {
        const item = findBrowserFile(norm);
        if (!item) { const e = new Error('Image not found'); e.status = 404; throw e; }
        blob = item.file || item.blob;
      }
      const bmp = await createImageBitmap(blob);
      const max = Number(params.max_size || 320);
      const scale = Math.min(max / bmp.width, max / bmp.height, 1);
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(bmp.width * scale));
      canvas.height = Math.max(1, Math.round(bmp.height * scale));
      canvas.getContext('2d').drawImage(bmp, 0, 0, canvas.width, canvas.height);
      const jpgBlob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.8));
      const bytes = new Uint8Array(await jpgBlob.arrayBuffer());
      return { data_b64: bytesToBase64(bytes), mime: 'image/jpeg' };
    }

    if (method === 'fs.write_chunk') {
      const norm = normalizePath(params.path || '');
      assertBrowserAllowed(norm, true);
      const rootId = norm.split('/')[0];
      const bytes = base64ToBytes(params.data_b64 || '');
      if (state.writableDirHandles.has(rootId)) {
        const res = await resolveWritableHandle(norm, true);
        const fh = await res.dir.getFileHandle(res.leaf, { create: true });
        const writable = await fh.createWritable({ keepExistingData: !params.truncate });
        await writable.seek(Number(params.offset || 0));
        await writable.write(bytes);
        await writable.close();
        const f = await fh.getFile();
        return { name: f.name, path: norm, is_dir: false, size: f.size, mtime: f.lastModified / 1000, mime: guessMimeByName(f.name) };
      }

      if (params.truncate || !state.writeBuffers.has(norm)) {
        state.writeBuffers.set(norm, []);
      }
      state.writeBuffers.get(norm).push(bytes);

      const totalExpected = params.total_size;
      const isComplete = params.eof === true || (typeof totalExpected === 'number' && (Number(params.offset || 0) + bytes.length >= totalExpected)) || params.eof === undefined;
      if (isComplete) {
        const chunks = state.writeBuffers.get(norm) || [bytes];
        state.writeBuffers.delete(norm);
        const name = norm.split('/').pop() || 'file';
        const mime = guessMimeByName(name);
        const blob = new Blob(chunks, { type: mime });
        const inboxPath = norm.startsWith('inbox/') ? norm : `inbox/${norm.replace(/^shared\//, '')}`;
        const url = URL.createObjectURL(blob);
        state.inboxFiles.set(inboxPath, { blob, name, path: inboxPath, size: blob.size, mtime: Date.now() / 1000, mime, url });
        renderLocalShareLists();
        triggerBrowserDownload(name, blob);
        toast(`Received from ${hostLabel()}: ` + name);
        return { name, path: inboxPath, is_dir: false, size: blob.size, mtime: Date.now() / 1000, mime };
      }
      return { name: norm.split('/').pop(), path: norm, is_dir: false, size: 0, mtime: Date.now() / 1000, mime: 'application/octet-stream' };
    }

    if (method === 'fs.write_text') {
      const norm = normalizePath(params.path || '');
      assertBrowserAllowed(norm, true);
      const text = params.text || '';
      const bytes = new TextEncoder().encode(text);
      const rootId = norm.split('/')[0];
      if (state.writableDirHandles.has(rootId)) {
        const res = await resolveWritableHandle(norm, true);
        const fh = await res.dir.getFileHandle(res.leaf, { create: true });
        const w = await fh.createWritable();
        await w.write(bytes);
        await w.close();
        return { name: res.leaf, path: norm, is_dir: false, size: bytes.length, mtime: Date.now() / 1000, mime: 'text/plain', editable: true };
      }
      const name = norm.split('/').pop() || 'note.txt';
      const blob = new Blob([bytes], { type: 'text/plain' });
      const inboxPath = norm.startsWith('inbox/') ? norm : `inbox/${norm.replace(/^shared\//, '')}`;
      const url = URL.createObjectURL(blob);
      state.inboxFiles.set(inboxPath, { blob, name, path: inboxPath, size: blob.size, mtime: Date.now() / 1000, mime: 'text/plain', url });
      renderLocalShareLists();
      triggerBrowserDownload(name, blob);
      return { name, path: inboxPath, is_dir: false, size: blob.size, mtime: Date.now() / 1000, mime: 'text/plain', editable: true };
    }

    if (method === 'fs.mkdir') {
      const norm = normalizePath(params.path || '');
      assertBrowserAllowed(norm, true);
      const rootId = norm.split('/')[0];
      if (state.writableDirHandles.has(rootId)) {
        const info = state.writableDirHandles.get(rootId);
        let dir = info.handle;
        for (const seg of norm.split('/').slice(1)) {
          dir = await dir.getDirectoryHandle(seg, { create: true });
        }
      } else {
        state.sharedDirs.add(norm);
      }
      return { name: norm.split('/').pop(), path: norm, is_dir: true, size: 0, mtime: Date.now() / 1000, mime: 'inode/directory' };
    }

    if (method === 'fs.delete') {
      const norm = normalizePath(params.path || '');
      assertBrowserAllowed(norm, true);
      state.sharedFiles.delete(norm);
      state.inboxFiles.delete(norm);
      renderLocalShareLists();
      return { deleted: norm };
    }

    if (method === 'fs.search') {
      const q = String(params.query || '').toLowerCase().trim();
      const out = [];
      if (q) {
        for (const item of [...state.sharedFiles.values(), ...state.inboxFiles.values()]) {
          if (item.name.toLowerCase().includes(q) && isBrowserPathAllowed(item.path)) {
            out.push({ name: item.name, path: item.path, is_dir: false, size: item.size, mtime: item.mtime, mime: item.mime, has_thumb: isImageExt(item.name) });
          }
        }
      }
      return { entries: out };
    }

    const e = new Error('Unsupported in browser mode: ' + method);
    e.status = 400;
    throw e;
  }

  function addPickedPhoneFiles(fileList) {
    if (!fileList || !fileList.length) return;
    let count = 0;
    for (const f of fileList) {
      const rel = normalizePath(f.webkitRelativePath || f.name);
      if (!rel) continue;
      const vp = `shared/${rel}`;
      const mime = f.type || guessMimeByName(f.name);
      state.sharedFiles.set(vp, {
        file: f,
        name: f.name,
        path: vp,
        size: f.size,
        mtime: f.lastModified / 1000,
        mime,
      });
      count++;
    }
    renderLocalShareLists();
    toast(`Shared ${count} item(s) to ${hostLabel()} — refresh host Phone pane!`);
    if (state.role === 'peer') connectPhonePeerBridge();
  }

  function renderLocalShareLists() {
    const sharedList = $('localSharedList');
    const inboxList = $('localInboxList');
    if (!sharedList || !inboxList) return;

    const sharedItems = Array.from(state.sharedFiles.values());
    const writableCount = state.writableDirHandles.size;
    $('sharedCountLabel').textContent = String(sharedItems.length + writableCount);
    sharedList.innerHTML = '';

    for (const [rid, info] of state.writableDirHandles.entries()) {
      const row = document.createElement('div');
      row.className = 'share-item';
      row.innerHTML = `<span class="share-item-name">📁 ${escapeHtml(info.name)} (Read/Write)</span><span class="muted small">${escapeHtml(rid)}</span>`;
      sharedList.appendChild(row);
    }
    if (!sharedItems.length && !writableCount) {
      sharedList.innerHTML = '<div class="muted small">Nothing shared yet</div>';
    } else {
      for (const item of sharedItems.slice(0, 60)) {
        const row = document.createElement('div');
        row.className = 'share-item';
        row.innerHTML = `<span class="share-item-name">${escapeHtml(item.path.replace(/^shared\//, ''))}</span><span class="muted small">${escapeHtml(formatBytes(item.size))}</span>`;
        sharedList.appendChild(row);
      }
    }

    const inboxItems = Array.from(state.inboxFiles.values());
    $('inboxCountLabel').textContent = String(inboxItems.length);
    inboxList.innerHTML = '';
    if (!inboxItems.length) {
      inboxList.innerHTML = '<div class="muted small">No files received yet</div>';
    } else {
      for (const item of inboxItems) {
        const row = document.createElement('div');
        row.className = 'share-item';
        row.innerHTML = `<span class="share-item-name">${escapeHtml(item.name)} (${escapeHtml(formatBytes(item.size))})</span>
          <a class="icon-btn" href="${escapeHtml(item.url)}" download="${escapeHtml(item.name)}">Save</a>`;
        inboxList.appendChild(row);
      }
    }
  }

  function showPairModal(isPairedView, triggerEl = null) {
    openModalFrom('pairOverlay', triggerEl, 'modal_pair');
    if (isPairedView && state.token) {
      $('pairModalTitle').textContent = 'QR Connect & Network';
      $('unpairedBox').classList.add('hidden');
      $('pairedInfoBox').classList.remove('hidden');
      loadNetworkInfo();
    } else {
      $('pairModalTitle').textContent = 'Connect to Device';
      $('unpairedBox').classList.remove('hidden');
      $('pairedInfoBox').classList.add('hidden');
      if ('BarcodeDetector' in window && navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
        $('btnStartScan').classList.remove('hidden');
      }
    }
  }

  function hidePairModal() {
    stopQrScanner();
    closeModal('pairOverlay');
  }

  function updateQrImageSrc() {
    if (!state.token) return;
    const baseParam = state.qrBaseUrl ? `&base=${encodeURIComponent(state.qrBaseUrl)}` : '';
    const src = `${API_BASE}/api/pair/qr.svg?token=${encodeURIComponent(state.token)}${baseParam}&t=${Date.now()}`;
    $('pairQrImg').src = src;
    const onboardImg = document.getElementById('onboardQrImg');
    if (onboardImg) onboardImg.src = src;
  }

  async function loadNetworkInfo() {
    if (!state.token) return;
    try {
      const info = await apiFetch('/api/network/status');
      state.networkInfo = info;
      if (info.default_access_policy) state.defaultAccessPolicy = info.default_access_policy;
      state.apkAvailable = Boolean(info.apk_available);
      $('activePinValue').textContent = info.pairing.pin;
      if (state.apkAvailable) {
        $('modalApkRow').classList.remove('hidden');
      }

      const sel = $('qrEndpointSelect');
      const prev = state.qrBaseUrl || sel.value;
      sel.innerHTML = '';
      const opts = [];
      for (const u of info.lan_urls || []) {
        if (u.startsWith('http://')) opts.push({ label: 'Wi-Fi / Hotspot: ' + u.replace('http://', ''), value: u });
      }
      if (info.pairing.relay_web_url) {
        opts.push({ label: 'Different Wi-Fi (Relay)', value: info.pairing.relay_web_url });
      }
      for (const o of opts) {
        const el = document.createElement('option');
        el.value = o.value;
        el.textContent = o.label;
        sel.appendChild(el);
      }
      if (opts.length) {
        state.qrBaseUrl = opts.some((o) => o.value === prev) ? prev : opts[0].value;
        sel.value = state.qrBaseUrl;
      }
      updateQrImageSrc();

      const primaryHttp = (info.lan_urls || []).find((u) => u.startsWith('http://')) || location.origin;
      const termuxCmd = `curl -sL "${primaryHttp}/setup/termux.sh?pin=${info.pairing.pin}" | bash`;
      $('termuxCmdText').textContent = termuxCmd;
      $('mobileTermuxCmd').textContent = termuxCmd;
      $('btnCopyTermuxCmd').onclick = () => copyTextToDevice(termuxCmd, $('btnCopyTermuxCmd'));
      $('btnCopyMobileTermux').onclick = () => copyTextToDevice(termuxCmd, $('btnCopyMobileTermux'));

      const ep = $('endpointList');
      ep.innerHTML = '';
      for (const u of info.lan_urls || []) {
        const div = document.createElement('div');
        div.className = 'endpoint-item';
        div.innerHTML = `<code>${escapeHtml(u)}</code><button class="icon-btn" type="button">Copy</button>`;
        const btn = div.querySelector('button');
        btn.onclick = () => copyTextToDevice(u, btn);
        ep.appendChild(div);
      }
      if (info.pairing.relay_web_url) {
        const div = document.createElement('div');
        div.className = 'endpoint-item';
        div.innerHTML = `<code>${escapeHtml(info.pairing.relay_web_url)}</code><button class="icon-btn" type="button">Relay</button>`;
        const btn = div.querySelector('button');
        btn.onclick = () => copyTextToDevice(info.pairing.relay_web_url, btn);
        ep.appendChild(div);
      }

      const isAdmin = state.role === 'mac_admin';
      if ($('btnRefreshPin')) $('btnRefreshPin').classList.toggle('hidden', !isAdmin);

      const pd = $('pairedDevicesList');
      pd.innerHTML = '';
      if (!state.peers.length) {
        pd.innerHTML = '<div class="muted small">No phones paired yet.</div>';
      } else {
        for (const p of state.peers) {
          const row = document.createElement('div');
          row.className = 'paired-item';
          const statusTxt = p.connected ? (p.transport === 'relay' ? 'Online · Relay' : 'Online · Same Wi-Fi') : 'Offline';
          const accessLabel = policySummaryText(p.access_policy, p.readonly);
          const actionsHtml = isAdmin
            ? `<div class="peer-actions">
              <button class="icon-btn" data-act="access" type="button">Access ▾</button>
              <button class="icon-btn" data-act="revoke" type="button">Unlink</button>
            </div>`
            : '';
          row.innerHTML = `<span><strong>${escapeHtml(p.name)}</strong> · ${escapeHtml(p.platform)} · ${escapeHtml(statusTxt)} · ${escapeHtml(accessLabel)}</span>${actionsHtml}`;
          if (isAdmin) {
            row.querySelector('[data-act="access"]').onclick = (ev) => {
              openPeerAccessModal(p, ev.currentTarget);
            };
            row.querySelector('[data-act="revoke"]').onclick = async () => {
              await apiFetch('/api/peers/' + encodeURIComponent(p.peer_id), { method: 'DELETE' });
              toast('Unlinked ' + p.name);
              await refreshPeers();
              loadNetworkInfo();
            };
          }
          pd.appendChild(row);
        }
      }

      if (!state.selectedPeerId) renderEmptyPhoneState();
    } catch (_) {}
  }

  async function startQrScanner() {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } });
      state.qrScannerStream = stream;
      const vid = $('qrVideo');
      vid.srcObject = stream;
      $('qrScannerBox').classList.remove('hidden');
      const detector = new window.BarcodeDetector({ formats: ['qr_code'] });

      const tick = async () => {
        if (!state.qrScannerStream) return;
        try {
          const codes = await detector.detect(vid);
          if (codes && codes.length) {
            const raw = codes[0].rawValue || '';
            stopQrScanner();
            try {
              const u = new URL(raw);
              const pt = u.searchParams.get('pair_token');
              if (pt) {
                await completePairRequest({
                  pair_token: pt,
                  ...clientIdentityPayload($('inputDeviceName').value.trim()),
                });
                return;
              }
            } catch (_) {}
          }
        } catch (_) {}
        if (state.qrScannerStream) requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    } catch (err) {
      toast('Camera access unavailable: ' + err.message);
    }
  }

  function stopQrScanner() {
    if (state.qrScannerStream) {
      state.qrScannerStream.getTracks().forEach((t) => t.stop());
      state.qrScannerStream = null;
    }
    $('qrScannerBox').classList.add('hidden');
  }

  function connectWebSocket() {
    if (state.ws) { try { state.ws.close(); } catch (_) {} }
    const wsProto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const url = `${wsProto}//${location.host}${API_BASE}/ws/client?token=${encodeURIComponent(state.token)}`;
    const ws = new WebSocket(url);
    state.ws = ws;

    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.event === 'init') {
          if (msg.data.default_access_policy) state.defaultAccessPolicy = msg.data.default_access_policy;
          if (msg.data.peers) updatePeersList(msg.data.peers);
          if (msg.data.clipboard) renderClipboard(msg.data.clipboard);
        } else if (msg.event === 'settings.changed' && msg.data && msg.data.default_access_policy) {
          state.defaultAccessPolicy = msg.data.default_access_policy;
        } else if (msg.event === 'peers.changed') {
          updatePeersList(msg.data.peers || []);
        } else if (msg.event === 'clipboard.changed' && msg.data.history) {
          state.clipboard.history = msg.data.history;
          state.clipboard.latest = msg.data.entry;
          renderClipboard(state.clipboard);
          $('clipBadge').classList.remove('hidden');
        } else if (msg.event === 'transfer.progress' && msg.data.done) {
          toast('Transferred: ' + msg.data.src.split('/').pop());
        }
      } catch (_) {}
    };

    ws.onclose = () => {
      setTimeout(() => { if (state.token) connectWebSocket(); }, 3000);
    };
  }

  async function refreshPeers() {
    const data = await apiFetch('/api/peers');
    updatePeersList(data.peers || []);
  }

  function fileManagerName() {
    const plat = state.networkInfo?.platform || '';
    return plat === 'windows' ? 'Explorer' : 'Finder';
  }

  function updateFinderStatusUi() {
    const pill = $('finderStatusPill');
    const btn = $('btnMountFinder');
    if (!pill || !btn) return;
    const fm = fileManagerName();
    const peer = state.peers.find((p) => p.peer_id === state.selectedPeerId);
    const mounted = Boolean(peer && peer.connected && peer.finder_mounted);
    pill.textContent = `In ${fm}`;
    pill.classList.toggle('hidden', !mounted);
    btn.textContent = mounted ? `Reveal in ${fm}` : `Open in ${fm}`;
  }

  function updatePeersList(peers) {
    state.peers = dedupePeers(peers);
    const online = state.peers.filter((p) => p.connected);
    $('peerCountPill').textContent = `${online.length} online`;

    const sel = $('peerSelect');
    const prev = state.selectedPeerId;
    sel.innerHTML = '';

    if (!online.length) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = 'No phone linked';
      sel.appendChild(opt);
      state.selectedPeerId = '';
      updateFinderStatusUi();
      renderEmptyPhoneState();
      return;
    }

    for (const p of online) {
      const opt = document.createElement('option');
      opt.value = p.peer_id;
      opt.textContent = `${p.name} · ${p.transport.toUpperCase()}`;
      sel.appendChild(opt);
    }

    if (online.some((p) => p.peer_id === prev)) {
      state.selectedPeerId = prev;
    } else {
      state.selectedPeerId = online[0].peer_id;
      state.panes.phone.path = '';
    }
    sel.value = state.selectedPeerId;
    updateFinderStatusUi();
    loadPane('phone', state.panes.phone.path);
  }

  function renderEmptyPhoneState() {
    $('crumbPhone').innerHTML = '';
    const list = $('listPhone');
    const pin = state.networkInfo ? state.networkInfo.pairing.pin : '------';
    const baseParam = state.qrBaseUrl ? `&base=${encodeURIComponent(state.qrBaseUrl)}` : '';
    const qrSrc = state.token ? `${API_BASE}/api/pair/qr.svg?token=${encodeURIComponent(state.token)}${baseParam}` : '';
    const apkHtml = state.apkAvailable
      ? `<a class="btn btn-black" href="${escapeHtml(API_BASE)}/download/NoBorders.apk" download="NoBorders.apk">Android APK</a>`
      : '';

    list.innerHTML = `
      <div class="onboard-card">
        <div>
          <strong>Link Phone</strong>
          <div class="muted small">Scan this QR code or enter the PIN</div>
        </div>
        <div class="onboard-steps">
          <span>1. Open NoBorders</span>
          <span>2. Scan QR or PIN</span>
          <span>3. Browse files</span>
        </div>
        ${qrSrc ? `<img id="onboardQrImg" src="${escapeHtml(qrSrc)}" alt="QR code" />` : ''}
        <div class="onboard-pin-box">
          <div class="onboard-pin-label">6-DIGIT PIN</div>
          <div class="onboard-pin">${escapeHtml(pin)}</div>
        </div>
        <div class="onboard-actions">
          ${apkHtml}
          <button class="btn" id="btnOnboardMore" type="button">Addresses &amp; Devices</button>
        </div>
      </div>`;
    const moreBtn = document.getElementById('btnOnboardMore');
    if (moreBtn) moreBtn.onclick = () => showPairModal(true);
  }

  async function loadPane(side, vpath) {
    if (side === 'phone' && !state.selectedPeerId) {
      renderEmptyPhoneState();
      return;
    }
    const pState = state.panes[side];
    pState.path = vpath || '';
    pState.selected.clear();
    updateSelectionBadge(side);
    $(side === 'mac' ? 'searchMac' : 'searchPhone').value = '';

    const hidden = pState.includeHidden ? '1' : '0';
    const base =
      side === 'mac'
        ? `/api/mac/fs/list?path=${encodeURIComponent(pState.path)}&hidden=${hidden}`
        : `/api/peers/${encodeURIComponent(state.selectedPeerId)}/fs/list?path=${encodeURIComponent(pState.path)}&hidden=${hidden}`;

    try {
      const data = await apiFetch(base);
      pState.entries = data.entries || [];
      renderBreadcrumbs(side);
      renderEntries(side);
    } catch (err) {
      toast('Error loading ' + side + ': ' + err.message);
    }
  }

  async function searchPane(side, query) {
    const q = query.trim();
    if (!q) return loadPane(side, state.panes[side].path);
    if (side === 'phone' && !state.selectedPeerId) return;
    const pState = state.panes[side];
    const base =
      side === 'mac'
        ? `/api/mac/fs/search?q=${encodeURIComponent(q)}&root=${encodeURIComponent(pState.path)}`
        : `/api/peers/${encodeURIComponent(state.selectedPeerId)}/fs/search?q=${encodeURIComponent(q)}&root=${encodeURIComponent(pState.path)}`;
    const data = await apiFetch(base);
    pState.entries = data.entries || [];
    pState.selected.clear();
    updateSelectionBadge(side);
    renderEntries(side);
  }

  function renderBreadcrumbs(side) {
    const container = $(side === 'mac' ? 'crumbMac' : 'crumbPhone');
    const pState = state.panes[side];
    container.innerHTML = '';

    const rootBtn = document.createElement('button');
    rootBtn.className = 'crumb' + (pState.path === '' ? ' current' : '');
    rootBtn.textContent = side === 'mac' ? (state.macName || 'Device Drives') : 'Phone Storage';
    rootBtn.onclick = () => loadPane(side, '');
    container.appendChild(rootBtn);

    if (!pState.path) return;
    const parts = pState.path.split('/').filter(Boolean);
    let acc = '';
    parts.forEach((part, idx) => {
      const sep = document.createElement('span');
      sep.className = 'crumb-sep';
      sep.textContent = '/';
      container.appendChild(sep);

      acc = acc ? acc + '/' + part : part;
      const target = acc;
      const btn = document.createElement('button');
      btn.className = 'crumb' + (idx === parts.length - 1 ? ' current' : '');
      btn.textContent = part;
      btn.onclick = () => loadPane(side, target);
      container.appendChild(btn);
    });
  }

  function fileSvgIcon(entry) {
    if (entry.is_root) {
      return '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14a9 3 0 0 0 18 0V5"/><path d="M3 12a9 3 0 0 0 18 0"/></svg>';
    }
    if (entry.is_dir) {
      return '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.93a2 2 0 0 1-1.66-.9l-.82-1.2A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13c0 1.1.9 2 2 2Z"/></svg>';
    }
    const m = entry.mime || '';
    if (m.startsWith('video/')) {
      return '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="6" width="14" height="12" rx="2"/><path d="m22 8-6 4 6 4V8Z"/></svg>';
    }
    if (m.startsWith('audio/')) {
      return '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>';
    }
    if (entry.editable) {
      return '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2Z"/><path d="M10 13H8v2h2v-2Zm4 0h-2v2h2v-2Z"/></svg>';
    }
    return '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2Z"/><polyline points="14 2 14 8 20 8"/></svg>';
  }

  function updateSelectionBadge(side) {
    const count = state.panes[side].selected.size;
    const pill = $(side === 'mac' ? 'selCountMac' : 'selCountPhone');
    pill.textContent = `${count} selected`;
    pill.classList.toggle('hidden', count === 0);
    const bar = $(side === 'mac' ? 'selActionsMac' : 'selActionsPhone');
    if (bar) bar.classList.toggle('hidden', count === 0);
  }

  function renderEntries(side) {
    const listEl = $(side === 'mac' ? 'listMac' : 'listPhone');
    const pState = state.panes[side];
    listEl.innerHTML = '';

    if (side === 'phone' && state.selectedPeerId) {
      const peer = state.peers.find((p) => p.peer_id === state.selectedPeerId);
      if (peer && peer.device_info && peer.device_info.browser_bridge && pState.path === '') {
        const banner = document.createElement('div');
        banner.className = 'browser-banner';
        banner.innerHTML = `<span>Browser link active · Share files from phone tab</span>` +
          (state.apkAvailable ? `<a class="icon-btn" href="${escapeHtml(API_BASE)}/download/NoBorders.apk" download="NoBorders.apk">Get APK</a>` : '');
        listEl.appendChild(banner);
      }
    }

    if (!pState.entries.length) {
      const empty = document.createElement('div');
      empty.className = 'empty-state';
      empty.textContent = side === 'phone' && pState.path === 'shared'
        ? 'No items shared from phone yet'
        : 'Empty folder · Drop files here to upload';
      listEl.appendChild(empty);
      return;
    }

    for (const entry of pState.entries) {
      const row = document.createElement('div');
      row.className = 'file-row' + (pState.selected.has(entry.path) ? ' selected' : '');

      const chk = document.createElement('input');
      chk.type = 'checkbox';
      chk.checked = pState.selected.has(entry.path);
      chk.onclick = (e) => {
        e.stopPropagation();
        if (chk.checked) pState.selected.add(entry.path);
        else pState.selected.delete(entry.path);
        row.classList.toggle('selected', chk.checked);
        updateSelectionBadge(side);
      };

      const thumb = document.createElement('div');
      thumb.className = 'file-thumb' + (entry.is_dir ? ' is-dir' : '');
      if (entry.has_thumb) {
        const img = document.createElement('img');
        img.loading = 'lazy';
        img.alt = entry.name;
        img.src = thumbUrl(side, entry.path);
        img.onerror = () => {
          thumb.innerHTML = fileSvgIcon(entry);
        };
        thumb.appendChild(img);
      } else {
        thumb.innerHTML = fileSvgIcon(entry);
      }

      const meta = document.createElement('div');
      meta.className = 'file-meta';
      const nameDiv = document.createElement('div');
      nameDiv.className = 'file-name';
      nameDiv.textContent = entry.name;
      const subDiv = document.createElement('div');
      subDiv.className = 'file-sub';
      subDiv.textContent = entry.is_dir
        ? entry.disk_usage
          ? `${formatBytes(entry.disk_usage.free)} free of ${formatBytes(entry.disk_usage.total)}`
          : 'Folder · ' + formatTime(entry.mtime)
        : `${entry.mime} · ${formatTime(entry.mtime)}`;
      meta.appendChild(nameDiv);
      meta.appendChild(subDiv);

      const sizeEl = document.createElement('div');
      sizeEl.className = 'file-size';
      sizeEl.textContent = entry.is_dir ? '—' : formatBytes(entry.size);

      const actions = document.createElement('div');
      actions.className = 'file-actions';
      const canMutateSide = !(side === 'mac' && state.role === 'peer' && state.peerReadonly);
      if (!entry.is_dir) {
        if (entry.editable && canMutateSide) {
          const bEdit = document.createElement('button');
          bEdit.className = 'icon-btn';
          bEdit.textContent = 'Edit';
          bEdit.onclick = (e) => { e.stopPropagation(); openEditor(side, entry, bEdit); };
          actions.appendChild(bEdit);
        }
        const bDl = document.createElement('a');
        bDl.className = 'icon-btn';
        bDl.textContent = 'Save';
        bDl.href = fileUrl(side, entry.path, true);
        bDl.setAttribute('download', entry.name);
        bDl.onclick = (e) => e.stopPropagation();
        actions.appendChild(bDl);
      }
      if (!entry.is_root && canMutateSide) {
        const bRen = document.createElement('button');
        bRen.className = 'icon-btn';
        bRen.textContent = 'Rename';
        bRen.onclick = (e) => { e.stopPropagation(); renameEntry(side, entry); };
        actions.appendChild(bRen);
      }

      row.appendChild(chk);
      row.appendChild(thumb);
      row.appendChild(meta);
      row.appendChild(sizeEl);
      row.appendChild(actions);

      row.onclick = () => {
        markFreqInstant('row_nav', 4);
        if (entry.is_dir) loadPane(side, entry.path);
        else if (entry.editable) openEditor(side, entry, row);
        else openPreview(side, entry, row);
      };
      listEl.appendChild(row);
    }
  }

  function paneApiPrefix(side) {
    return side === 'mac' ? '/api/mac/fs' : `/api/peers/${encodeURIComponent(state.selectedPeerId)}/fs`;
  }

  function goUp(side) {
    const cur = state.panes[side].path;
    if (!cur) return;
    const parts = cur.split('/').filter(Boolean);
    parts.pop();
    loadPane(side, parts.join('/'));
  }

  async function createFolder(side) {
    const cur = state.panes[side].path;
    if (!cur) return toast('Open a drive/folder first');
    const name = prompt('New folder name:');
    if (!name) return;
    await apiFetch(paneApiPrefix(side) + '/mkdir', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: cur + '/' + name }),
    });
    loadPane(side, cur);
  }

  async function createTextFile(side) {
    const cur = state.panes[side].path;
    if (!cur) return toast('Open a drive/folder first');
    const name = prompt('New note/file name (e.g. notes.txt):');
    if (!name) return;
    const vpath = cur + '/' + name;
    await apiFetch(paneApiPrefix(side) + '/text', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: vpath, text: '' }),
    });
    await loadPane(side, cur);
    openEditor(side, { path: vpath, name });
  }

  async function renameEntry(side, entry) {
    const next = prompt('Rename to:', entry.name);
    if (!next || next === entry.name) return;
    await apiFetch(paneApiPrefix(side) + '/rename', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: entry.path, new_name: next }),
    });
    loadPane(side, state.panes[side].path);
  }

  async function deleteSelected(side) {
    const paths = Array.from(state.panes[side].selected);
    if (!paths.length) return toast('Select items to delete first');
    if (!confirm(`Delete ${paths.length} selected item(s)?`)) return;
    for (const p of paths) {
      await apiFetch(paneApiPrefix(side) + '/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: p, to_trash: true }),
      });
    }
    toast(`Deleted ${paths.length} item(s)`);
    loadPane(side, state.panes[side].path);
  }

  async function uploadFilesToPane(side, fileList) {
    const dir = state.panes[side].path;
    if (!dir) return toast('Open a target folder first before uploading');
    if (!fileList || !fileList.length) return;
    const fd = new FormData();
    for (const f of fileList) {
      const rel = f.webkitRelativePath || f.name;
      fd.append('relpath', rel);
      fd.append('file', f, f.name);
    }
    toast(`Uploading ${fileList.length} file(s)…`);
    await apiFetch(paneApiPrefix(side) + '/upload?dir=' + encodeURIComponent(dir), {
      method: 'POST',
      body: fd,
    });
    toast(`Uploaded ${fileList.length} file(s)`);
    loadPane(side, dir);
  }

  async function transferBetweenPanes(fromSide, toSide, moveMode) {
    if (!state.selectedPeerId) return toast('Connect a phone first');
    const srcPaths = Array.from(state.panes[fromSide].selected);
    let dstDir = state.panes[toSide].path;
    if (!srcPaths.length) return toast('Select file(s) or folder(s) first');
    if (!dstDir) {
      if (toSide === 'phone') dstDir = 'inbox';
      else return toast('Open a destination folder on the target side');
    }

    const srcDevice = fromSide === 'mac' ? 'mac' : state.selectedPeerId;
    const dstDevice = toSide === 'mac' ? 'mac' : state.selectedPeerId;
    toast(`${moveMode ? 'Moving' : 'Copying'} ${srcPaths.length} item(s)…`);

    await apiFetch('/api/transfer', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        src_device: srcDevice,
        src_paths: srcPaths,
        dst_device: dstDevice,
        dst_dir: dstDir,
        move: moveMode,
      }),
    });
    toast('Transfer complete!');
    loadPane(fromSide, state.panes[fromSide].path);
    loadPane(toSide, state.panes[toSide].path);
  }

  async function downloadZipMac() {
    const paths = Array.from(state.panes.mac.selected);
    if (!paths.length) return toast('Select Mac items to download as ZIP');
    const resp = await apiFetch('/api/mac/fs/zip', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ paths }),
    });
    const blob = await resp.blob();
    triggerBrowserDownload('noborders-bundle.zip', blob);
  }

  async function openEditor(side, entry, triggerEl = null) {
    const res = await apiFetch(paneApiPrefix(side) + '/text?path=' + encodeURIComponent(entry.path));
    state.editorTarget = { side, path: entry.path };
    $('editorTitle').textContent = entry.name;
    $('editorPath').textContent = (side === 'mac' ? 'Mac: ' : 'Phone: ') + entry.path;
    $('editorTextarea').value = res.text || '';
    openModalFrom('editorModal', triggerEl, 'modal_editor');
  }

  async function saveEditor() {
    if (!state.editorTarget) return;
    const { side, path } = state.editorTarget;
    await apiFetch(paneApiPrefix(side) + '/text', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path, text: $('editorTextarea').value }),
    });
    pulseConfirmButton($('btnSaveEditor'), 'Saved');
    toast('Saved ' + path.split('/').pop());
    loadPane(side, state.panes[side].path);
  }

  function openPreview(side, entry, triggerEl = null) {
    const url = fileUrl(side, entry.path, false);
    const dlUrl = fileUrl(side, entry.path, true);
    $('previewTitle').textContent = entry.name;
    $('previewDownloadLink').href = dlUrl;
    $('previewDownloadLink').setAttribute('download', entry.name);

    const stage = $('previewStage');
    const modalEl = $('previewModal').querySelector('.modal');
    if (window.NoBordersPlayer) window.NoBordersPlayer.destroy();
    stage.innerHTML = '';
    stage.classList.remove('nbp-stage-active');
    if (modalEl) modalEl.classList.remove('nbp-modal-wide');

    const m = entry.mime || '';
    const isMedia = window.NoBordersPlayer && window.NoBordersPlayer.isMediaName(entry.name, m);
    if (isMedia) {
      stage.classList.add('nbp-stage-active');
      if (modalEl) modalEl.classList.add('nbp-modal-wide');
      const entries = (state.panes[side] && state.panes[side].entries) || [];
      const playable = entries.filter((it) => !it.is_dir && window.NoBordersPlayer.isMediaName(it.name, it.mime || ''));
      const activePeer = state.peers.find((p) => p.peer_id === state.selectedPeerId);
      const sourceLabel = side === 'mac' ? hostLabel() : ((activePeer && activePeer.name) || 'Phone');
      const isSafari = /^((?!chrome|android).)*safari/i.test(navigator.userAgent);
      const items = (playable.length ? playable : [entry]).map((it) => {
        const isMkv = /\.mkv$/i.test(it.name || '');
        const directUrl = fileUrl(side, it.path, false);
        const hlsUrl = isMkv ? fileHlsUrl(side, it.path) : '';
        return {
          name: it.name,
          mime: it.mime || guessMimeByName(it.name),
          source: sourceLabel,
          url: (isMkv && isSafari) ? hlsUrl : directUrl,
          fallbackUrl: isMkv ? hlsUrl : '',
          downloadUrl: fileUrl(side, it.path, true),
          resumeKey: `${side}:${it.path}`,
        };
      });
      const startIndex = Math.max(0, items.findIndex((it) => it.resumeKey === `${side}:${entry.path}`));
      window.NoBordersPlayer.mount(stage, { items, startIndex });
      openModalFrom('previewModal', triggerEl, 'modal_preview');
      return;
    }

    if (m.startsWith('image/')) {
      const img = document.createElement('img');
      img.src = url;
      img.alt = entry.name;
      stage.appendChild(img);
    } else if (m === 'application/pdf') {
      const frame = document.createElement('iframe');
      frame.src = url;
      stage.appendChild(frame);
    } else {
      stage.innerHTML = `<div class="empty-state">Preview not available for <code>${escapeHtml(m)}</code>.<br/><br/>Use Download to save locally.</div>`;
    }
    openModalFrom('previewModal', triggerEl, 'modal_preview');
  }

  function closePreviewModal() {
    if (window.NoBordersPlayer) window.NoBordersPlayer.destroy();
    const stage = $('previewStage');
    const modalEl = $('previewModal').querySelector('.modal');
    stage.innerHTML = '';
    stage.classList.remove('nbp-stage-active');
    if (modalEl) modalEl.classList.remove('nbp-modal-wide');
    closeModal('previewModal');
  }

  async function refreshClipboard() {
    const data = await apiFetch('/api/clipboard');
    renderClipboard(data);
  }

  function renderClipboard(data) {
    if (typeof data.auto_sync === 'boolean') $('chkAutoClip').checked = data.auto_sync;
    const list = $('clipHistory');
    list.innerHTML = '';
    const items = data.history || [];
    if (!items.length) {
      list.innerHTML = `<div class="empty-state">Clipboard is empty. Copy anything on ${escapeHtml(hostLabel())} or type above to sync across devices.</div>`;
      return;
    }
    for (const item of items) {
      const card = document.createElement('div');
      card.className = 'clip-card';
      const head = document.createElement('div');
      head.className = 'clip-card-head';
      head.innerHTML = `<span>${escapeHtml(item.source_name || 'Device')}</span><span>${escapeHtml(formatTime(item.ts))}</span>`;
      card.appendChild(head);

      if (item.kind === 'image' && item.image_b64) {
        const dataUrl = `data:image/png;base64,${item.image_b64}`;
        const img = document.createElement('img');
        img.className = 'clip-card-img';
        img.src = dataUrl;
        img.alt = item.text || 'Clipboard image';
        card.appendChild(img);

        const acts = document.createElement('div');
        acts.className = 'clip-actions';
        const copyBtn = document.createElement('button');
        copyBtn.className = 'icon-btn';
        copyBtn.type = 'button';
        copyBtn.textContent = 'Copy Image';
        copyBtn.onclick = () => copyImageToDevice(item.image_b64, copyBtn);
        const saveLink = document.createElement('a');
        saveLink.className = 'icon-btn';
        saveLink.textContent = 'Save';
        saveLink.href = dataUrl;
        saveLink.download = `clipboard-${item.id || 'image'}.png`;
        acts.appendChild(copyBtn);
        acts.appendChild(saveLink);
        card.appendChild(acts);
      } else {
        const pre = document.createElement('pre');
        pre.className = 'clip-card-text';
        pre.textContent = item.text;
        card.appendChild(pre);
        const acts = document.createElement('div');
        acts.className = 'clip-actions';
        const copyBtn = document.createElement('button');
        copyBtn.className = 'icon-btn';
        copyBtn.type = 'button';
        copyBtn.textContent = 'Copy';
        copyBtn.onclick = () => copyTextToDevice(item.text, copyBtn);
        acts.appendChild(copyBtn);
        card.appendChild(acts);
      }
      list.appendChild(card);
    }
  }

  async function copyImageToDevice(b64, triggerBtn = null) {
    try {
      const bytes = base64ToBytes(b64);
      const blob = new Blob([bytes], { type: 'image/png' });
      if (navigator.clipboard && navigator.clipboard.write && window.ClipboardItem) {
        await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]);
        pulseConfirmButton(triggerBtn, 'Copied');
        toast('Image copied to clipboard');
        return;
      }
    } catch (_) {}
    toast('Use Save to download the image');
  }

  async function sendImageBlobClipboard(blob) {
    const reader = new FileReader();
    reader.onload = async () => {
      const dataUrl = String(reader.result || '');
      const comma = dataUrl.indexOf(',');
      if (comma < 0) return;
      const b64 = dataUrl.slice(comma + 1);
      await apiFetch('/api/clipboard', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind: 'image', image_b64: b64, text: '[Image]' }),
      });
      toast('Image synced to all devices');
    };
    reader.readAsDataURL(blob);
  }

  async function copyTextToDevice(text, triggerBtn = null) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        pulseConfirmButton(triggerBtn, 'Copied');
        toast('Copied to clipboard');
        return;
      }
    } catch (_) {}
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    ta.remove();
    pulseConfirmButton(triggerBtn, 'Copied');
    toast('Copied to clipboard');
  }

  function bindEvents() {
    document.querySelectorAll('.m-tab').forEach((btn) => {
      btn.onclick = () => {
        const tab = btn.dataset.tab;
        if (tab === 'connect') {
          showPairModal(Boolean(state.token), btn);
          return;
        }
        markFreqInstant('mobile_tab', 2);
        state.mobileTab = tab;
        document.querySelectorAll('.m-tab').forEach((b) => b.classList.toggle('active', b === btn));
        $('paneMac').classList.toggle('active-mobile', tab === 'mac');
        $('paneShare').classList.toggle('active-mobile', tab === 'share');
        $('clipboardPanel').classList.toggle('active-mobile', tab === 'clipboard');
        if (tab === 'clipboard') $('clipBadge').classList.add('hidden');
      };
    });

    $('btnOpenClipboard').onclick = () => {
      markFreqInstant('toggle_clipboard', 2);
      state.clipboardOpen = !state.clipboardOpen;
      $('workspace').classList.toggle('with-clipboard', state.clipboardOpen);
      $('clipBadge').classList.add('hidden');
    };
    $('btnCloseClip').onclick = () => {
      markFreqInstant('toggle_clipboard', 2);
      state.clipboardOpen = false;
      $('workspace').classList.remove('with-clipboard');
    };

    $('btnOpenPair').onclick = () => showPairModal(Boolean(state.token), $('btnOpenPair'));
    $('btnClosePairModal').onclick = hidePairModal;
    $('btnSignOut').onclick = () => {
      localStorage.removeItem(storageKey('session'));
      state.token = null;
      state.role = null;
      if (state.ws) state.ws.close();
      if (state.peerWs) state.peerWs.close();
      showPairModal(false, $('btnSignOut'));
    };

    $('qrEndpointSelect').onchange = (e) => {
      state.qrBaseUrl = e.target.value;
      updateQrImageSrc();
    };
    $('btnRefreshPin').onclick = async () => {
      await apiFetch('/api/pair/create', { method: 'POST' });
      pulseConfirmButton($('btnRefreshPin'), 'Refreshed');
      loadNetworkInfo();
    };

    $('btnStartScan').onclick = startQrScanner;
    $('btnStopScan').onclick = stopQrScanner;

    $('pairForm').onsubmit = async (e) => {
      e.preventDefault();
      $('pairError').textContent = '';
      const pin = $('inputPairPin').value.trim();
      const deviceName = $('inputDeviceName').value.trim() || defaultDeviceLabel();
      try {
        await completePairRequest({
          pin,
          ...clientIdentityPayload(deviceName),
        });
      } catch (err) {
        $('pairError').textContent = err.message;
      }
    };

    $('btnSharePhoneFolder').onclick = async () => {
      if (window.showDirectoryPicker) {
        try {
          const handle = await window.showDirectoryPicker({ mode: 'readwrite' });
          const id = 'dir_' + (state.writableDirHandles.size + 1);
          state.writableDirHandles.set(id, { name: handle.name, handle });
          renderLocalShareLists();
          toast(`Shared writable folder "${handle.name}" to Mac!`);
          return;
        } catch (err) {
          if (err && err.name === 'AbortError') return;
        }
      }
      if (IS_ANDROID_UA) {
        toast('Android Chrome limits folder picking — use Share Files / Photos or install NoBorders.apk for full folder access.');
        return;
      }
      $('inputSharePhoneDir').click();
    };
    $('inputSharePhoneDir').onchange = (e) => { addPickedPhoneFiles(e.target.files); e.target.value = ''; };
    $('inputSharePhoneFiles').onchange = (e) => { addPickedPhoneFiles(e.target.files); e.target.value = ''; };
    $('btnClearShared').onclick = () => {
      state.sharedFiles.clear();
      state.sharedDirs.clear();
      state.writableDirHandles.clear();
      renderLocalShareLists();
      toast('Cleared shared phone items');
    };

    $('btnMountFinder').onclick = async () => {
      if (!state.selectedPeerId) return toast('Link a phone first');
      const fm = fileManagerName();
      try {
        const res = await apiFetch('/api/finder/mount', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ device_id: state.selectedPeerId, open: true }),
        });
        if (res.mounted_path) pulseConfirmButton($('btnMountFinder'), 'Opened');
        toast(res.mounted_path ? `Opened in ${fm}` : res.instructions);
        refreshPeers();
      } catch (err) {
        toast(`${fm} error: ` + err.message);
      }
    };

    $('peerSelect').onchange = (e) => {
      state.selectedPeerId = e.target.value;
      state.panes.phone.path = '';
      updateFinderStatusUi();
      loadPane('phone', '');
    };

    $('macBtnUp').onclick = () => goUp('mac');
    $('macBtnRefresh').onclick = () => loadPane('mac', state.panes.mac.path);
    $('macBtnMkdir').onclick = () => createFolder('mac');
    $('macBtnNewFile').onclick = () => createTextFile('mac');
    $('macBtnDelete').onclick = () => deleteSelected('mac');
    $('macBtnZip').onclick = downloadZipMac;
    $('macToPhoneCopy').onclick = () => transferBetweenPanes('mac', 'phone', false);
    $('macToPhoneMove').onclick = () => transferBetweenPanes('mac', 'phone', true);
    $('macUploadFiles').onchange = async (e) => { await uploadFilesToPane('mac', e.target.files); e.target.value = ''; };
    $('macUploadFolder').onchange = async (e) => { await uploadFilesToPane('mac', e.target.files); e.target.value = ''; };
    $('hiddenMac').onchange = (e) => { state.panes.mac.includeHidden = e.target.checked; loadPane('mac', state.panes.mac.path); };
    $('searchMac').onkeydown = (e) => { if (e.key === 'Enter') searchPane('mac', e.target.value); };

    $('phoneBtnUp').onclick = () => goUp('phone');
    $('phoneBtnRefresh').onclick = () => loadPane('phone', state.panes.phone.path);
    $('phoneBtnMkdir').onclick = () => createFolder('phone');
    $('phoneBtnNewFile').onclick = () => createTextFile('phone');
    $('phoneBtnDelete').onclick = () => deleteSelected('phone');
    $('phoneToMacCopy').onclick = () => transferBetweenPanes('phone', 'mac', false);
    $('phoneToMacMove').onclick = () => transferBetweenPanes('phone', 'mac', true);
    $('phoneUploadFiles').onchange = async (e) => { await uploadFilesToPane('phone', e.target.files); e.target.value = ''; };
    $('phoneUploadFolder').onchange = async (e) => { await uploadFilesToPane('phone', e.target.files); e.target.value = ''; };
    $('hiddenPhone').onchange = (e) => { state.panes.phone.includeHidden = e.target.checked; loadPane('phone', state.panes.phone.path); };
    $('searchPhone').onkeydown = (e) => { if (e.key === 'Enter') searchPane('phone', e.target.value); };

    ['mac', 'phone'].forEach((side) => {
      const dz = $(side === 'mac' ? 'dropMac' : 'dropPhone');
      dz.ondragover = (e) => { e.preventDefault(); dz.classList.add('drag-over'); };
      dz.ondragleave = () => dz.classList.remove('drag-over');
      dz.ondrop = (e) => {
        e.preventDefault();
        dz.classList.remove('drag-over');
        if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
          uploadFilesToPane(side, e.dataTransfer.files);
        }
      };
    });

    $('btnSaveEditor').onclick = saveEditor;
    $('btnCloseEditor').onclick = () => closeModal('editorModal');
    $('btnClosePreview').onclick = closePreviewModal;
    document.addEventListener('keydown', (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's' && !$('editorModal').classList.contains('hidden')) {
        e.preventDefault();
        saveEditor();
      } else if (e.key === 'Escape') {
        if (!$('accessModal').classList.contains('hidden')) {
          closeModal('accessModal');
        } else if (!$('settingsModal').classList.contains('hidden')) {
          closeModal('settingsModal');
        } else if (!$('previewModal').classList.contains('hidden')) {
          closePreviewModal();
        } else if (!$('editorModal').classList.contains('hidden')) {
          closeModal('editorModal');
        } else if (!$('pairOverlay').classList.contains('hidden')) {
          hidePairModal();
        }
      }
    });

    $('btnSendClip').onclick = async () => {
      const text = $('clipInput').value;
      if (!text) return;
      await apiFetch('/api/clipboard', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text }),
      });
      $('clipInput').value = '';
      pulseConfirmButton($('btnSendClip'), 'Sent');
      toast('Clipboard synced to all devices');
    };
    $('btnReadBrowserClip').onclick = async () => {
      try {
        if (navigator.clipboard && navigator.clipboard.read) {
          const items = await navigator.clipboard.read();
          for (const it of items) {
            const imgType = it.types.find((t) => t.startsWith('image/'));
            if (imgType) {
              const blob = await it.getType(imgType);
              await sendImageBlobClipboard(blob);
              return;
            }
          }
        }
        const text = await navigator.clipboard.readText();
        if (text) $('clipInput').value = text;
      } catch (_) {
        toast('Browser blocked clipboard read — paste into the box directly');
      }
    };
    $('clipInput').addEventListener('paste', async (e) => {
      const items = e.clipboardData && e.clipboardData.items;
      if (!items) return;
      for (const it of items) {
        if (it.type && it.type.startsWith('image/')) {
          const blob = it.getAsFile();
          if (blob) {
            e.preventDefault();
            await sendImageBlobClipboard(blob);
            return;
          }
        }
      }
    });
    $('chkAutoClip').onchange = async (e) => {
      await apiFetch('/api/clipboard/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ auto_sync: e.target.checked }),
      });
    };
    if ($('btnOpenSettings')) $('btnOpenSettings').onclick = () => openSettingsModal($('btnOpenSettings'));
    if ($('btnCloseSettings')) $('btnCloseSettings').onclick = () => closeModal('settingsModal');
    if ($('btnCloseAccessModal')) $('btnCloseAccessModal').onclick = () => closeModal('accessModal');
    if ($('btnCancelAccess')) $('btnCancelAccess').onclick = () => closeModal('accessModal');
    if ($('btnPeerAccess')) {
      $('btnPeerAccess').onclick = (ev) => {
        const peer = state.peers.find((p) => p.peer_id === state.selectedPeerId);
        if (!peer) return toast('Link a phone first');
        openPeerAccessModal(peer, ev.currentTarget);
      };
    }
    if ($('btnBrowserAccess')) {
      $('btnBrowserAccess').onclick = (ev) => openBrowserAccessModal(ev.currentTarget);
    }

    // 04 Rubber band scrollable containers past bounds
    ['dropMac', 'dropPhone', 'clipHistory'].forEach((id) => attachRubberBand($(id)));
    const shareScroll = document.querySelector('#paneShare .share-scroll');
    if (shareScroll) attachRubberBand(shareScroll);
  }

  let activeAccessCtx = null;

  function openAccessModal(opts) {
    const draft = {
      allowed_roots: Array.isArray(opts.policy?.allowed_roots) ? [...opts.policy.allowed_roots] : null,
      allowed_paths: Array.isArray(opts.policy?.allowed_paths) ? [...opts.policy.allowed_paths] : null,
      denied_paths: Array.isArray(opts.policy?.denied_paths) ? [...opts.policy.denied_paths] : [],
    };
    const ctx = {
      draft,
      readonly: Boolean(opts.readonly),
      expanded: new Set(),
      cache: new Map(),
      loadChildren: opts.loadChildren,
      onSave: opts.onSave,
    };
    activeAccessCtx = ctx;

    $('accessModalTitle').textContent = opts.title || 'Access Control';
    $('accessModalSub').textContent = opts.subtitle || 'Expand folders with ▸ to allow or block individual files';
    $('accessReadonlyGroup').classList.toggle('hidden', !opts.showReadonly);
    $('accessApplyExistingWrap').classList.toggle('hidden', !opts.showApplyExisting);
    $('chkAccessApplyExisting').checked = false;

    const syncRoBtns = () => {
      $('btnAccessFull').classList.toggle('btn-brown', !ctx.readonly);
      $('btnAccessViewOnly').classList.toggle('btn-brown', ctx.readonly);
    };
    syncRoBtns();
    $('btnAccessFull').onclick = () => { ctx.readonly = false; syncRoBtns(); };
    $('btnAccessViewOnly').onclick = () => { ctx.readonly = true; syncRoBtns(); };
    $('btnAccessAllowAll').onclick = () => {
      ctx.draft = { allowed_roots: null, allowed_paths: null, denied_paths: [] };
      renderAccessTree();
    };
    $('btnAccessBlockAll').onclick = () => {
      ctx.draft = { allowed_roots: [], allowed_paths: [], denied_paths: [] };
      renderAccessTree();
    };
    $('btnSaveAccess').onclick = async () => {
      const applyExisting = Boolean($('chkAccessApplyExisting').checked);
      closeModal('accessModal');
      if (ctx.onSave) await ctx.onSave(ctx.draft, ctx.readonly, applyExisting);
    };

    const toggleNode = async (path, isRoot) => {
      const clean = normalizePath(path);
      const allowed = isPathAllowedByPolicy(clean, ctx.draft);
      if (isRoot) {
        const roots = await ensureChildren('');
        const allIds = roots.map((r) => normalizePath(r.root_id || r.path));
        if (ctx.draft.allowed_roots === null) ctx.draft.allowed_roots = [...allIds];
        if (allowed) {
          ctx.draft.allowed_roots = ctx.draft.allowed_roots.filter((r) => r !== clean);
          ctx.draft.denied_paths = ctx.draft.denied_paths.filter((d) => d !== clean && !d.startsWith(clean + '/'));
          if (ctx.draft.allowed_paths) ctx.draft.allowed_paths = ctx.draft.allowed_paths.filter((a) => a !== clean && !a.startsWith(clean + '/'));
        } else {
          if (!ctx.draft.allowed_roots.includes(clean)) ctx.draft.allowed_roots.push(clean);
          ctx.draft.denied_paths = ctx.draft.denied_paths.filter((d) => d !== clean && !d.startsWith(clean + '/'));
        }
      } else if (allowed) {
        if (!ctx.draft.denied_paths.includes(clean)) ctx.draft.denied_paths.push(clean);
        ctx.draft.denied_paths = ctx.draft.denied_paths.filter((d) => d === clean || !d.startsWith(clean + '/'));
        if (ctx.draft.allowed_paths) ctx.draft.allowed_paths = ctx.draft.allowed_paths.filter((a) => a !== clean && !a.startsWith(clean + '/'));
      } else {
        ctx.draft.denied_paths = ctx.draft.denied_paths.filter((d) => d !== clean && !d.startsWith(clean + '/'));
        const rid = clean.split('/')[0];
        if (ctx.draft.allowed_roots !== null && !ctx.draft.allowed_roots.includes(rid)) {
          const ap = ctx.draft.allowed_paths || [];
          if (!ap.includes(clean)) ap.push(clean);
          ctx.draft.allowed_paths = ap;
        }
      }
      renderAccessTree();
    };

    const ensureChildren = async (path) => {
      if (ctx.cache.has(path)) return ctx.cache.get(path);
      const list = await ctx.loadChildren(path);
      ctx.cache.set(path, list || []);
      return list || [];
    };

    const renderAccessTree = async () => {
      const box = $('accessTreeContainer');
      if (!box || activeAccessCtx !== ctx) return;
      box.innerHTML = '';
      const roots = await ensureChildren('');
      if (!roots.length) {
        box.innerHTML = '<div class="muted small" style="padding:10px;">No shareable folders available yet.</div>';
        return;
      }
      const appendNode = (entry, depth, isRoot) => {
        const vp = normalizePath(isRoot ? (entry.root_id || entry.path) : entry.path);
        const isDir = Boolean(entry.is_dir || isRoot);
        const allowed = isPathAllowedByPolicy(vp, ctx.draft);
        const hasDeniedChild = isDir && allowed && ctx.draft.denied_paths.some((d) => normalizePath(d).startsWith(vp + '/'));
        const mark = hasDeniedChild ? '◐' : (allowed ? '☑' : '☐');
        const row = document.createElement('div');
        row.className = 'access-node' + (allowed ? '' : ' blocked');
        row.style.paddingLeft = (6 + depth * 18) + 'px';

        const exp = document.createElement('button');
        exp.type = 'button';
        exp.className = 'access-exp-btn';
        if (isDir) {
          exp.textContent = ctx.expanded.has(vp) ? '▾' : '▸';
          exp.onclick = async () => {
            if (ctx.expanded.has(vp)) ctx.expanded.delete(vp);
            else {
              ctx.expanded.add(vp);
              await ensureChildren(vp);
            }
            renderAccessTree();
          };
        } else {
          exp.style.visibility = 'hidden';
        }
        const chk = document.createElement('button');
        chk.type = 'button';
        chk.className = 'access-chk-btn';
        chk.textContent = mark;
        chk.onclick = () => toggleNode(vp, isRoot);

        const nm = document.createElement('span');
        nm.className = 'access-name' + (isRoot ? ' root' : '');
        nm.textContent = entry.name || vp;
        nm.onclick = () => toggleNode(vp, isRoot);
        nm.style.cursor = 'pointer';

        row.append(exp, chk, nm);
        box.appendChild(row);
        if (isDir && ctx.expanded.has(vp) && ctx.cache.has(vp)) {
          for (const child of ctx.cache.get(vp)) appendNode(child, depth + 1, false);
        }
      };
      for (const r of roots) appendNode(r, 0, true);
    };

    openModalFrom('accessModal', opts.triggerEl, 'modal_access');
    renderAccessTree();
  }

  async function loadMacAccessChildren(path) {
    if (!path) {
      const res = await apiFetch('/api/mac/fs/roots');
      return res.roots || [];
    }
    const res = await apiFetch('/api/mac/fs/list?path=' + encodeURIComponent(path));
    return res.entries || [];
  }

  async function loadBrowserAccessChildren(path) {
    if (!path) return browserRoots();
    const norm = normalizePath(path);
    const rootId = norm.split('/')[0];
    if (state.writableDirHandles.has(rootId)) {
      try {
        const info = state.writableDirHandles.get(rootId);
        let dir = info.handle;
        for (const seg of norm.split('/').slice(1)) dir = await dir.getDirectoryHandle(seg);
        const out = [];
        for await (const [name, handle] of dir.entries()) {
          out.push({ name, path: `${norm}/${name}`, is_dir: handle.kind === 'directory' });
        }
        out.sort((a, b) => (a.is_dir === b.is_dir ? a.name.localeCompare(b.name) : a.is_dir ? -1 : 1));
        return out;
      } catch (_) { return []; }
    }
    const map = rootId === 'inbox' ? state.inboxFiles : state.sharedFiles;
    const prefix = norm + '/';
    const seen = new Set();
    const out = [];
    for (const [vp, item] of map.entries()) {
      if (!vp.startsWith(prefix)) continue;
      const rest = vp.slice(prefix.length);
      if (rest.includes('/')) {
        const folder = rest.split('/')[0];
        if (!seen.has(folder)) { seen.add(folder); out.push({ name: folder, path: `${norm}/${folder}`, is_dir: true }); }
      } else {
        out.push({ name: item.name, path: vp, is_dir: false });
      }
    }
    return out;
  }

  function openPeerAccessModal(peer, triggerEl) {
    openAccessModal({
      title: `Access for ${peer.name}`,
      subtitle: 'Control which folders & files this device can view or edit',
      policy: peer.access_policy || {},
      readonly: Boolean(peer.readonly),
      showReadonly: true,
      showApplyExisting: false,
      triggerEl,
      loadChildren: loadMacAccessChildren,
      onSave: async (pol, readonly) => {
        await apiFetch('/api/peers/' + encodeURIComponent(peer.peer_id) + '/access', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ readonly, ...pol }),
        });
        recordRecentOption('Device Access Control');
        toast(`${peer.name}: ${policySummaryText(pol, readonly)}`);
        await refreshPeers();
        loadNetworkInfo();
      },
    });
  }

  function openDefaultAccessModal(triggerEl) {
    openAccessModal({
      title: 'Default Access for New Devices',
      subtitle: 'Applies to newly paired devices (optionally apply to existing)',
      policy: state.defaultAccessPolicy || {},
      readonly: state.defaultAccessPolicy?.readonly !== false,
      showReadonly: true,
      showApplyExisting: true,
      triggerEl,
      loadChildren: loadMacAccessChildren,
      onSave: async (pol, defaultRo, applyExisting) => {
        const res = await apiFetch('/api/access/default', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ ...pol, readonly: Boolean(defaultRo), apply_to_existing: applyExisting }),
        });
        state.defaultAccessPolicy = res.default_access_policy || { ...pol, readonly: Boolean(defaultRo) };
        recordRecentOption('Default Device Access');
        toast('Default device access updated');
        updateSettingsSummaries();
        await refreshPeers();
      },
    });
  }

  function openBrowserAccessModal(triggerEl) {
    openAccessModal({
      title: `Host Access to My Shared Items`,
      subtitle: `Choose which shared folders & files ${hostLabel()} can read or edit`,
      policy: state.browserAccessPolicy,
      readonly: state.browserAccessPolicy.readonly !== false,
      showReadonly: true,
      showApplyExisting: false,
      triggerEl,
      loadChildren: loadBrowserAccessChildren,
      onSave: async (pol, ro) => {
        saveBrowserAccessPolicy({ ...pol, readonly: Boolean(ro) });
        recordRecentOption('Shared File Access');
        toast(`Host access: ${policySummaryText(pol, Boolean(ro))}`);
        updateSettingsSummaries();
      },
    });
  }

  async function refreshBrowserPermissionsStatus() {
    const list = $('settingsPermList');
    if (!list) return;
    const rows = [];
    if ('Notification' in window) {
      const st = Notification.permission;
      rows.push({ name: 'Notifications', status: st === 'granted' ? 'ok' : (st === 'denied' ? 'bad' : 'warn'), label: st === 'granted' ? 'Allowed' : (st === 'denied' ? 'Blocked' : 'Ask') });
    }
    if (navigator.permissions && navigator.permissions.query) {
      try {
        const c = await navigator.permissions.query({ name: 'clipboard-read' });
        rows.push({ name: 'Clipboard Read', status: c.state === 'granted' ? 'ok' : (c.state === 'denied' ? 'bad' : 'warn'), label: c.state });
      } catch (_) {}
      try {
        const cam = await navigator.permissions.query({ name: 'camera' });
        rows.push({ name: 'Camera (QR Scan)', status: cam.state === 'granted' ? 'ok' : (cam.state === 'denied' ? 'bad' : 'warn'), label: cam.state });
      } catch (_) {}
    }
    rows.push({
      name: 'Shared Folders',
      status: state.writableDirHandles.size > 0 || state.sharedFiles.size > 0 ? 'ok' : 'warn',
      label: state.writableDirHandles.size > 0 ? `${state.writableDirHandles.size} writable` : (state.sharedFiles.size > 0 ? `${state.sharedFiles.size} file(s)` : 'None yet'),
    });
    list.innerHTML = rows.map((r) => `<div class="settings-perm-item"><span>${escapeHtml(r.name)}</span><span class="perm-badge ${r.status}">${escapeHtml(r.label)}</span></div>`).join('');
  }

  function updateSettingsSummaries() {
    const isAdmin = state.role === 'mac_admin';
    $('settingsAdminAccessRow').classList.toggle('hidden', !isAdmin);
    $('settingsDevicesCard').classList.toggle('hidden', !isAdmin);
    $('settingsPeerAccessRow').classList.toggle('hidden', isAdmin || !state.token);
    if ($('settingsDefaultAccessSummary')) $('settingsDefaultAccessSummary').textContent = policySummaryText(state.defaultAccessPolicy, state.defaultAccessPolicy?.readonly !== false);
    if ($('settingsPeerAccessSummary')) $('settingsPeerAccessSummary').textContent = policySummaryText(state.browserAccessPolicy, state.browserAccessPolicy?.readonly !== false);
    if ($('settingsDevicesSummary')) {
      const offline = state.peers.filter((p) => !p.connected).length;
      $('settingsDevicesSummary').textContent = `${state.peers.length} remembered · ${offline} offline`;
    }
    if ($('settingsRelaySummary')) {
      $('settingsRelaySummary').textContent = IS_RELAY ? 'Connected via Private Relay' : (state.networkInfo?.pairing?.relay_web_url ? 'Wi-Fi + Relay Ready' : 'Same Wi-Fi / Hotspot');
    }
  }

  function renderRecentChips() {
    const sec = $('settingsRecentSection');
    const box = $('settingsRecentChips');
    if (!sec || !box) return;
    const recent = getRecentOptions();
    sec.classList.toggle('hidden', !recent.length);
    box.innerHTML = '';
    for (const lbl of recent.slice(0, 6)) {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'settings-chip';
      b.textContent = lbl;
      b.onclick = () => {
        if (lbl === 'Default Device Access' && state.role === 'mac_admin') openDefaultAccessModal(b);
        else if (lbl === 'Shared File Access') openBrowserAccessModal(b);
        else if (lbl === 'Clear Offline Devices' && $('btnClearOfflinePeers')) $('btnClearOfflinePeers').click();
        else if (lbl === 'Grant All Permissions' && $('btnGrantAllPerms')) $('btnGrantAllPerms').click();
        else if (lbl === 'Connect / QR') { closeModal('settingsModal'); showPairModal(Boolean(state.token), b); }
        else toast(lbl);
      };
      box.appendChild(b);
    }
  }

  function openSettingsModal(triggerEl) {
    $('settingsDeviceName').value = getSavedClientDeviceName() || defaultDeviceLabel();
    $('settingsAutoClip').checked = Boolean($('chkAutoClip').checked);
    try { $('settingsShowHidden').checked = localStorage.getItem('nb_show_hidden') === '1'; } catch (_) {}
    renderRecentChips();
    updateSettingsSummaries();
    refreshBrowserPermissionsStatus();

    $('btnSaveDeviceName').onclick = () => {
      const val = $('settingsDeviceName').value.trim();
      if (!val) return;
      saveClientDeviceName(val);
      recordRecentOption('Device Display Name');
      toast('Saved device name: ' + val);
      renderRecentChips();
    };
    $('settingsShowHidden').onchange = (e) => {
      try { localStorage.setItem('nb_show_hidden', e.target.checked ? '1' : '0'); } catch (_) {}
      state.panes.mac.includeHidden = e.target.checked;
      state.panes.phone.includeHidden = e.target.checked;
      $('hiddenMac').checked = e.target.checked;
      $('hiddenPhone').checked = e.target.checked;
      recordRecentOption('Show Hidden Files');
      loadPane('mac', state.panes.mac.path);
    };
    $('settingsAutoClip').onchange = (e) => {
      $('chkAutoClip').checked = e.target.checked;
      $('chkAutoClip').dispatchEvent(new Event('change'));
      recordRecentOption('Auto-sync Clipboard');
    };
    $('btnSettingsDefaultAccess').onclick = (ev) => openDefaultAccessModal(ev.currentTarget);
    $('btnSettingsPeerAccess').onclick = (ev) => openBrowserAccessModal(ev.currentTarget);
    $('btnSettingsOpenPair').onclick = () => {
      recordRecentOption('Connect / QR');
      closeModal('settingsModal');
      showPairModal(Boolean(state.token), $('btnOpenPair'));
    };
    $('btnClearOfflinePeers').onclick = async () => {
      try {
        const res = await apiFetch('/api/peers/offline', { method: 'DELETE' });
        recordRecentOption('Clear Offline Devices');
        await refreshPeers();
        updateSettingsSummaries();
        renderRecentChips();
        toast(res.removed ? `Cleared ${res.removed} offline device(s)` : 'No offline devices to clear');
      } catch (err) {
        toast('Error: ' + err.message);
      }
    };
    $('btnGrantAllPerms').onclick = async () => {
      recordRecentOption('Grant All Permissions');
      if ('Notification' in window && Notification.permission === 'default') {
        try { await Notification.requestPermission(); } catch (_) {}
      }
      if (navigator.clipboard && navigator.clipboard.readText) {
        try { await navigator.clipboard.readText(); } catch (_) {}
      }
      if (window.showDirectoryPicker && state.role === 'peer' && state.writableDirHandles.size === 0) {
        try {
          const handle = await window.showDirectoryPicker({ mode: 'readwrite' });
          state.writableDirHandles.set('dir_' + (state.writableDirHandles.size + 1), { name: handle.name, handle });
          renderLocalShareLists();
        } catch (_) {}
      }
      await refreshBrowserPermissionsStatus();
      renderRecentChips();
      toast('Permissions checked');
    };

    openModalFrom('settingsModal', triggerEl, 'modal_settings');
  }

  bindEvents();
  initAuth();
})();
