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
  escapeHtml,
  getDefaultAccessPolicy,
  getOrCreateWebCryptoIdentity,
  getPeerAccessPolicy,
  hasWebCrypto,
  hooks,
  openModalFrom,
  policySummaryText,
  pulseConfirmButton,
  signPairingPop,
  state,
  storageKey,
  toast,
} from './api.js';
import { openPeerAccessModal } from './access-modal.js';
import { copyTextToDevice } from './clipboard.js';
import { loadPane, renderEmptyPhoneState, updateFinderStatusUi } from './explorer.js';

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
  toast('Connected to ' + (data.mac_name || 'Mac'));
  if (onAuthenticated) onAuthenticated();
}

export async function initAuth(onAuthenticated) {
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
        if (onAuthenticated) onAuthenticated();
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

export function updateQrImageSrc() {
  if (!state.token) return;
  const baseParam = state.qrBaseUrl ? `&base=${encodeURIComponent(state.qrBaseUrl)}` : '';
  const src = `${API_BASE}/api/pair/qr.svg?token=${encodeURIComponent(state.token)}${baseParam}&t=${Date.now()}`;
  $('pairQrImg').src = src;
  const onboardImg = document.getElementById('onboardQrImg');
  if (onboardImg) onboardImg.src = src;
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
    $('activePinValue').textContent = info.pairing.pin;
    if (state.apkAvailable) {
      $('modalApkRow').classList.remove('hidden');
    }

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
        const pol = getPeerAccessPolicy(p);
        const accessLabel = policySummaryText(pol, pol.readonly);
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

export function bindPairingEvents(onAuthenticated) {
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

  $('btnStartScan').onclick = () => startQrScanner(onAuthenticated);
  $('btnStopScan').onclick = stopQrScanner;

  $('pairForm').onsubmit = async (e) => {
    e.preventDefault();
    $('pairError').textContent = '';
    const pin = $('inputPairPin').value.trim();
    const deviceName = $('inputDeviceName').value.trim() || defaultDeviceLabel();
    try {
      await completePairRequest(
        {
          pin,
          ...clientIdentityPayload(deviceName),
        },
        onAuthenticated
      );
    } catch (err) {
      $('pairError').textContent = err.message;
    }
  };
}
