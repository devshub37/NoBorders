'use strict';

import {
  $,
  API_BASE,
  IS_ANDROID_UA,
  IS_MOBILE_UA,
  IS_RELAY,
  apiFetch,
  applyHostLabels,
  clientIdentityPayload,
  closeModal,
  dedupePeers,
  defaultDeviceLabel,
  disconnectWebSocket,
  escapeHtml,
  formatPinDisplay,
  getDefaultAccessPolicy,
  getOrCreateWebCryptoIdentity,
  getPeerAccessPolicy,
  hasWebCrypto,
  hooks,
  hostLabel,
  loadQrSvgIntoImg,
  openModalFrom,
  policySummaryText,
  pulseConfirmButton,
  revokeQrImgBlob,
  signPairingPop,
  state,
  storageKey,
  toast,
} from './api.js';
import { openPeerAccessModal } from './access-modal.js';
import { copyTextToDevice } from './clipboard.js';
import { loadPane, renderEmptyPhoneState, renderUnpairedState, updateFinderStatusUi } from './explorer.js';

export async function completePairRequest(payload, onAuthenticated) {
  const bodyPayload = Object.assign({}, payload);
  if (hasWebCrypto()) {
    try {
      const ident = await getOrCreateWebCryptoIdentity();
      if (ident && ident.publicSpkiB64) {
        bodyPayload.ecdh_public_b64 = ident.publicSpkiB64;
        const popTs = Math.floor(Date.now() / 1000);
        const pinOrToken = (bodyPayload.pair_token || '').trim() || (bodyPayload.pin || '').trim();
        const popSig = await signPairingPop(pinOrToken, ident.publicSpkiB64, popTs);
        if (popSig) {
          bodyPayload.pop_ts = popTs;
          bodyPayload.pop_sig_b64 = popSig;
        }
      }
    } catch (_) {}
  }

  const res = await fetch(API_BASE + '/api/pair/complete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(bodyPayload),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.message || 'Pairing failed');
  state.token = data.auth_token;
  state.role = 'peer';
  state.macId = data.mac_id || state.macId;
  state.macPubB64 = data.mac_pub_b64 || null;
  state.peerId = (data.peer && data.peer.peer_id) || '';
  localStorage.setItem(
    storageKey('session'),
    JSON.stringify({
      token: state.token,
      role: 'peer',
      deviceName: payload.device_name,
      macId: state.macId,
      macPubB64: state.macPubB64,
      peerId: state.peerId,
    })
  );
  toast('Connected to ' + (data.mac_name || hostLabel()));
  if (onAuthenticated) onAuthenticated();
}

export async function initAuth(onAuthenticated) {
  const health = await (await fetch(API_BASE + '/api/health')).json();
  state.macId = health.device_id;
  state.macName = health.device_name || 'Device Hub';
  state.hostPlatform = health.platform || 'macos';
  state.apkAvailable = Boolean(health.apk_available);
  $('macNameLabel').textContent = `${state.macName} · ${IS_RELAY ? 'Private Relay' : 'Same Wi-Fi'}`;
  applyHostLabels();

  const params = new URLSearchParams(location.search);
  state.wantsGetApp = params.get('get_app') === '1';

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
      await completePairRequest(
        {
          pair_token: qrPairToken,
          ...clientIdentityPayload(),
        },
        onAuthenticated
      );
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
      if (saved.macId) state.macId = saved.macId;
      if (saved.macPubB64) state.macPubB64 = saved.macPubB64;
      if (saved.peerId) state.peerId = saved.peerId;
      await apiFetch('/api/mac/fs/roots');
      if (legacyTok) {
        localStorage.setItem(storageKey('session'), JSON.stringify(saved));
        localStorage.removeItem(storageKey('token'));
      }
      if (onAuthenticated) onAuthenticated();
      return;
    } catch (err) {
      const status = err && typeof err.status === 'number' ? err.status : 0;
      if (status === 401 || status === 403) {
        localStorage.removeItem(storageKey('session'));
        localStorage.removeItem(storageKey('token'));
        state.token = null;
        state.role = null;
      } else {
        toast('Host temporarily unreachable — reconnecting…');
        if (onAuthenticated) onAuthenticated();
        return;
      }
    }
  }

  if (!IS_RELAY && (location.hostname === '127.0.0.1' || location.hostname === 'localhost')) {
    try {
      const b = await fetch(API_BASE + '/api/local/bootstrap');
      if (b.ok) {
        const data = await b.json();
        state.token = data.token;
        state.role = 'mac_admin';
        if (onAuthenticated) onAuthenticated();
        return;
      }
    } catch (_) {}
  }

  enterUnpairedState();
  showPairModal(false);
  if (state.wantsGetApp) {
    toast(
      state.apkAvailable && IS_ANDROID_UA
        ? 'Download Android APK above or enter the 6-digit PIN to use Mobile Web'
        : 'Enter the 6-digit PIN shown on your hub to open Mobile Web'
    );
  }
}

export function updateConnectedHero() {
  const nameEl = $('connectedHostName');
  if (nameEl) nameEl.textContent = state.macName || 'Device Hub';
  const subEl = $('connectedTransportSub');
  if (subEl) subEl.textContent = `${IS_RELAY ? 'Private Relay' : 'Same Wi-Fi'} · Connected`;
  const roEl = $('connectedReadonlyBadge');
  if (roEl) roEl.classList.toggle('hidden', !state.peerReadonly);
  const viewLbl = $('btnViewHostStorageLabel');
  if (viewLbl) {
    viewLbl.textContent = `View ${hostLabel()} Storage`;
  }
}
hooks.updateConnectedHero = updateConnectedHero;

export function enterUnpairedState() {
  state.token = null;
  state.role = null;
  state.peerId = '';
  state.peerView = 'home';
  state.selectedPeerId = '';
  state.panes.mac.path = '';
  state.panes.mac.entries = [];
  state.panes.mac.selected.clear();
  state.panes.phone.path = '';
  state.panes.phone.entries = [];
  state.panes.phone.selected.clear();
  const ws = $('workspace');
  if (ws) ws.classList.remove('with-player', 'with-clipboard');
  if ($('settingsUnlinkRow')) $('settingsUnlinkRow').classList.add('hidden');
  if (hooks.applyWorkspaceRole) hooks.applyWorkspaceRole();
  renderUnpairedState();
}

export function showPairModal(isPairedView, triggerEl = null) {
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

export function hidePairModal() {
  stopQrScanner();
  closeModal('pairOverlay');
}

export function updateQrImageSrc(force = false) {
  if (!state.token || state.role !== 'mac_admin') return;
  const pairImg = $('pairQrImg');
  if (pairImg) {
    loadQrSvgIntoImg(pairImg, { baseUrl: state.qrBaseUrl, force });
  }

  const onboardImg = document.getElementById('onboardQrImg');
  const onboardLoading = document.getElementById('onboardQrLoading');
  if (onboardImg) {
    loadQrSvgIntoImg(onboardImg, {
      baseUrl: state.qrBaseUrl,
      force,
      onLoaded: () => {
        onboardImg.classList.remove('hidden');
        if (onboardLoading) onboardLoading.classList.add('hidden');
      },
    });
  }
}

function updateTermuxGuidance(elId, warnId, primaryUrl, pin) {
  const codeEl = $(elId);
  if (!codeEl) return;
  const isHttps = String(primaryUrl || '').startsWith('https://');
  const curlFlags = isHttps ? '-fsSLk' : '-fsSL';
  const cmd = `curl ${curlFlags} "${primaryUrl}/setup/termux.sh?pin=${pin}" -o termux.sh && less termux.sh && bash termux.sh`;
  codeEl.textContent = cmd;
  let warnEl = $(warnId);
  if (!warnEl && codeEl.closest('.termux-box')) {
    warnEl = document.createElement('p');
    warnEl.id = warnId;
    warnEl.className = 'muted small';
    warnEl.style.margin = '6px 0 0';
    codeEl.closest('.termux-box').appendChild(warnEl);
  }
  if (warnEl) {
    warnEl.textContent = isHttps
      ? 'Uses local self-signed HTTPS; inspect termux.sh before running on trusted Wi-Fi.'
      : 'Warning: plain HTTP on local Wi-Fi has no transport encryption. Run only on your trusted home network and inspect termux.sh first.';
  }
}

export async function loadNetworkInfo() {
  if (!state.token) return;
  try {
    const info = await apiFetch('/api/network/status');
    state.networkInfo = info;
    if (info.default_access_policy || info.access_policy) {
      state.defaultAccessPolicy = getDefaultAccessPolicy(info);
    }
    if (typeof info.allow_permanent_delete === 'boolean') {
      state.allowPermanentDelete = info.allow_permanent_delete;
      if (hooks.updateSettingsSummaries) hooks.updateSettingsSummaries();
    }
    if (info.pairing && info.pairing.mac_pub_b64 && !state.macPubB64) {
      state.macPubB64 = info.pairing.mac_pub_b64;
    }
    state.apkAvailable = Boolean(info.apk_available);
    if (state.apkAvailable) {
      $('modalApkRow').classList.remove('hidden');
    }

    const isAdmin = state.role === 'mac_admin';
    if ($('btnRefreshPin')) $('btnRefreshPin').classList.toggle('hidden', !isAdmin);

    const sel = $('qrEndpointSelect');
    const prev = state.qrBaseUrl || sel.value;
    sel.innerHTML = '';
    const opts = [];
    for (const u of info.lan_urls || []) {
      if (u.startsWith('https://')) opts.push({ label: 'Wi-Fi / Hotspot (HTTPS): ' + u.replace('https://', ''), value: u });
    }
    for (const u of info.lan_urls || []) {
      if (u.startsWith('http://')) opts.push({ label: 'Wi-Fi / Hotspot: ' + u.replace('http://', ''), value: u });
    }
    if (info.pairing && info.pairing.relay_web_url) {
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

    if (info.pairing) {
      const formattedPin = formatPinDisplay(info.pairing.pin);
      $('activePinValue').textContent = formattedPin;
      const onboardPin = document.getElementById('onboardPinValue');
      if (onboardPin) onboardPin.textContent = formattedPin;

      const primaryHttp =
        (info.lan_urls || []).find((u) => u.startsWith('http://')) ||
        (info.lan_urls || []).find((u) => u.startsWith('https://')) ||
        location.origin;
      updateTermuxGuidance('termuxCmdText', 'termuxWarnText', primaryHttp, info.pairing.pin);
      updateTermuxGuidance('mobileTermuxCmd', 'mobileTermuxWarnText', primaryHttp, info.pairing.pin);
      const termuxCmd = $('termuxCmdText') ? $('termuxCmdText').textContent : '';
      $('btnCopyTermuxCmd').onclick = () => copyTextToDevice(termuxCmd, $('btnCopyTermuxCmd'));
      $('btnCopyMobileTermux').onclick = () => copyTextToDevice(termuxCmd, $('btnCopyMobileTermux'));
    } else {
      $('activePinValue').textContent = '------';
    }

    if (isAdmin && info.pairing) {
      updateQrImageSrc();
    } else {
      revokeQrImgBlob($('pairQrImg'));
    }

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
    if (info.pairing && info.pairing.relay_web_url) {
      const div = document.createElement('div');
      div.className = 'endpoint-item';
      div.innerHTML = `<code>${escapeHtml(info.pairing.relay_web_url)}</code><button class="icon-btn" type="button">Relay</button>`;
      const btn = div.querySelector('button');
      btn.onclick = () => copyTextToDevice(info.pairing.relay_web_url, btn);
      ep.appendChild(div);
    }

    const pd = $('pairedDevicesList');
    pd.innerHTML = '';
    if (!state.peers.length) {
      pd.innerHTML = '<div class="muted small">No phones paired yet.</div>';
    } else {
      for (const p of state.peers) {
        const card = document.createElement('div');
        card.className = 'paired-card';
        const isOnline = Boolean(p.connected);
        const statusTxt = isOnline ? (p.transport === 'relay' ? 'Relay' : 'Same Wi-Fi') : 'Offline';
        const pol = getPeerAccessPolicy(p);
        const accessLabel = policySummaryText(pol, pol.readonly);
        const roPill = pol.readonly ? '<span class="mini-pill ro">View Only</span>' : '';
        const actionsHtml = isAdmin
          ? `<div class="paired-card-actions">
              <button class="btn btn-sm btn-danger" data-act="revoke" type="button">Unlink</button>
              <button class="btn btn-sm" data-act="access" type="button">Access ▾</button>
            </div>`
          : '';
        card.innerHTML =
          `<div class="paired-card-top">
            <div class="paired-avatar ${isOnline ? 'online' : ''}" aria-hidden="true">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="6" y="2" width="12" height="20" rx="2.5"/><path d="M11 18h2"/></svg>
            </div>
            <div class="paired-info">
              <div class="paired-name-row">
                <span class="paired-name">${escapeHtml(p.name)}</span>
                <span class="paired-badges">
                  <span class="mini-pill ${isOnline ? 'ok' : ''}">${escapeHtml(statusTxt)}</span>
                  ${roPill}
                </span>
              </div>
              <div class="paired-sub">${escapeHtml(p.platform)} · ${escapeHtml(accessLabel)}</div>
            </div>
          </div>${actionsHtml}`;
        if (isAdmin) {
          card.querySelector('[data-act="access"]').onclick = (ev) => {
            openPeerAccessModal(p, ev.currentTarget);
          };
          card.querySelector('[data-act="revoke"]').onclick = async () => {
            if (!confirm(`Unlink “${p.name}”? It will need a fresh PIN or QR code to reconnect.`)) return;
            try {
              await apiFetch('/api/peers/' + encodeURIComponent(p.peer_id), { method: 'DELETE' });
              toast('Unlinked ' + p.name);
              await refreshPeers();
              loadNetworkInfo();
            } catch (err) {
              toast(`Couldn’t unlink ${p.name}: ${err.message}`, 'error');
            }
          };
        }
        pd.appendChild(card);
      }
    }

    if (state.role !== 'peer' && !state.selectedPeerId) renderEmptyPhoneState();
  } catch (_) {}
}

export async function startQrScanner(onAuthenticated) {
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
              await completePairRequest(
                {
                  pair_token: pt,
                  ...clientIdentityPayload($('inputDeviceName').value.trim()),
                },
                onAuthenticated
              );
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

export function stopQrScanner() {
  if (state.qrScannerStream) {
    state.qrScannerStream.getTracks().forEach((t) => t.stop());
    state.qrScannerStream = null;
  }
  $('qrScannerBox').classList.add('hidden');
}

export async function refreshPeers() {
  const data = await apiFetch('/api/peers');
  updatePeersList(data.peers || []);
}

export function updatePeersList(peers) {
  state.peers = dedupePeers(peers);
  const online = state.peers.filter((p) => p.connected);
  const countPill = $('peerCountPill');
  if (countPill) {
    countPill.textContent = online.length ? `${online.length} online` : '0 online';
    countPill.classList.toggle('online', online.length > 0);
  }

  const sel = $('peerSelect');
  const prev = state.selectedPeerId;
  sel.innerHTML = '';

  if (state.role === 'peer') return;
  if (!online.length) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = 'No phone linked';
    sel.appendChild(opt);
    if (prev) state.lastSelectedPeerId = prev;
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

  const preferredId = prev || state.lastSelectedPeerId;
  if (preferredId && online.some((p) => p.peer_id === preferredId)) {
    state.selectedPeerId = preferredId;
    state.lastSelectedPeerId = preferredId;
  } else {
    state.selectedPeerId = online[0].peer_id;
    state.lastSelectedPeerId = online[0].peer_id;
    state.panes.phone.path = '';
  }
  sel.value = state.selectedPeerId;
  updateFinderStatusUi();
  loadPane('phone', state.panes.phone.path);
}

export function bindPairingEvents(onAuthenticated) {
  $('btnOpenPair').onclick = () => showPairModal(Boolean(state.token), $('btnOpenPair'));
  if ($('peerCountPill')) {
    $('peerCountPill').onclick = () => showPairModal(Boolean(state.token), $('peerCountPill'));
  }
  $('btnClosePairModal').onclick = hidePairModal;
  if ($('btnCopyActivePin')) {
    $('btnCopyActivePin').onclick = () => {
      const livePin = state.networkInfo?.pairing?.pin || '';
      if (livePin) copyTextToDevice(livePin, $('btnCopyActivePin'));
    };
  }
  const performSignOut = () => {
    try {
      localStorage.removeItem(storageKey('session'));
      localStorage.removeItem(storageKey('token'));
    } catch (_) {}
    disconnectWebSocket();
    if (state.peerWs) {
      const pws = state.peerWs;
      state.peerWs = null;
      try { pws.close(1000, 'Signed out'); } catch (_) {}
    }
    revokeQrImgBlob($('pairQrImg'));
    revokeQrImgBlob(document.getElementById('onboardQrImg'));
    for (const item of state.inboxFiles.values()) {
      if (item && item.url) {
        try { URL.revokeObjectURL(item.url); } catch (_) {}
      }
    }
    state.sharedFiles.clear();
    state.sharedDirs.clear();
    state.writableDirHandles.clear();
    state.inboxFiles.clear();
    state.writeBuffers.clear();
    state.networkInfo = null;
    state.macPubB64 = null;
    state.peers = [];
    closeModal('settingsModal');
    enterUnpairedState();
    showPairModal(false, $('btnOpenPair'));
  };
  $('btnSignOut').onclick = performSignOut;
  if ($('btnConnectedUnlink')) $('btnConnectedUnlink').onclick = performSignOut;

  $('qrEndpointSelect').onchange = (e) => {
    state.qrBaseUrl = e.target.value;
    updateQrImageSrc(true);
  };
  $('btnRefreshPin').onclick = async () => {
    try {
      await apiFetch('/api/pair/create', { method: 'POST' });
      pulseConfirmButton($('btnRefreshPin'), 'Refreshed');
      await loadNetworkInfo();
    } catch (err) {
      toast('Couldn’t refresh PIN: ' + err.message, 'error');
    }
  };

  $('btnStartScan').onclick = () => startQrScanner(onAuthenticated);
  $('btnStopScan').onclick = stopQrScanner;

  const pinInput = $('inputPairPin');
  const pinErr = $('pairPinError');
  const submitBtn = $('btnPairSubmit');
  let pinTouched = false;

  const validatePin = () => {
    const val = (pinInput?.value || '').trim();
    const ok = /^\d{6}$/.test(val);
    if (pinInput) pinInput.setAttribute('aria-invalid', ok ? 'false' : 'true');
    if (pinErr) {
      if (ok) {
        pinErr.textContent = '';
        pinErr.classList.add('hidden');
      } else {
        pinErr.textContent = 'Enter the 6-digit PIN shown on your computer, like 482910.';
        pinErr.classList.remove('hidden');
      }
    }
    return ok;
  };

  if (pinInput) {
    pinInput.addEventListener('blur', () => {
      if (pinInput.value.trim()) {
        pinTouched = true;
        validatePin();
      }
    });
    pinInput.addEventListener('input', () => {
      if (pinTouched) validatePin();
    });
  }

  $('pairForm').onsubmit = async (e) => {
    e.preventDefault();
    $('pairError').textContent = '';
    pinTouched = true;
    if (!validatePin()) {
      pinInput?.focus();
      return;
    }
    const pin = pinInput.value.trim();
    const deviceName = $('inputDeviceName').value.trim() || defaultDeviceLabel();
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.textContent = 'Connecting…';
    }
    try {
      await completePairRequest(
        {
          pin,
          ...clientIdentityPayload(deviceName),
        },
        onAuthenticated
      );
    } catch (err) {
      $('pairError').textContent = `${err.message}. Double-check the 6-digit PIN on your computer and try again.`;
    } finally {
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = 'Connect';
      }
    }
  };
}
