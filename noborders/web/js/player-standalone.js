'use strict';

import NoBordersPlayer from '../player.js';

const params = new URLSearchParams(location.search);
const initialPeer = params.get('peer') || '';
const initialPath = params.get('path') || '';
let hubToken = '';

function escapeHtml(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function getApiBase() {
  const relayMatch = location.pathname.match(/^(\/r\/[^/]+)/);
  return relayMatch ? relayMatch[1] : '';
}

async function ensureHubToken() {
  if (hubToken) return hubToken;
  try {
    const apiBase = getApiBase();
    const stored = localStorage.getItem('noborders_' + (apiBase || 'direct') + '_session');
    if (stored) {
      const parsed = JSON.parse(stored);
      if (parsed && parsed.token) {
        hubToken = parsed.token;
        return hubToken;
      }
    }
    const isLoopback = location.hostname === '127.0.0.1' || location.hostname === 'localhost';
    if (!apiBase && isLoopback) {
      const r = await fetch('/api/local/bootstrap');
      if (r.ok) {
        const j = await r.json();
        hubToken = j.token || '';
      }
    }
  } catch (_) {}
  return hubToken;
}

function initPlayerLaunchAnimation() {
  const rootEl = document.documentElement;
  const overlay = document.getElementById('nbpLaunchOverlay');
  let completed = false;
  let timerId = null;
  let teardownListeners = null;

  const completeLaunch = () => {
    if (completed) return;
    completed = true;
    if (timerId) {
      clearTimeout(timerId);
      timerId = null;
    }
    if (teardownListeners) {
      teardownListeners();
      teardownListeners = null;
    }
    rootEl.setAttribute('data-launch-state', 'complete');
    if (overlay) {
      overlay.classList.add('is-complete');
      overlay.setAttribute('aria-hidden', 'true');
    }
  };

  const reduced = Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  if (reduced) {
    completeLaunch();
    return;
  }

  const onAnimEnd = (e) => {
    if (e.target === overlay) completeLaunch();
  };
  teardownListeners = () => {
    if (overlay) overlay.removeEventListener('animationend', onAnimEnd);
    ['pointerdown', 'click', 'keydown'].forEach((evt) => {
      document.removeEventListener(evt, completeLaunch);
    });
  };

  if (overlay) {
    overlay.addEventListener('animationend', onAnimEnd);
  }
  timerId = setTimeout(completeLaunch, 2000);
  ['pointerdown', 'click', 'keydown'].forEach((evt) => {
    document.addEventListener(evt, completeLaunch, { once: true, passive: true });
  });
}

async function mintMediaToken(apiBase, token, side, peerId, vpath) {
  const body = { side, path: vpath, ttl_seconds: 300 };
  if (side === 'peer') body.peer_id = peerId;
  const res = await fetch(apiBase + '/api/media/token', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: 'Bearer ' + token,
    },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error('Failed to authorize media stream');
  const data = await res.json();
  return data.media_token;
}

async function downloadWithBearer(url, token, filename) {
  const res = await fetch(url, { headers: { Authorization: 'Bearer ' + token } });
  if (!res.ok) throw new Error('Download failed');
  const blob = await res.blob();
  const objUrl = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = objUrl;
  a.download = filename || 'media';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(objUrl), 15000);
}

async function browseLibrary(drawerEl, onPickQueue) {
  const token = await ensureHubToken();
  if (!token) {
    drawerEl.innerHTML = `<div class="nbp-panel-head"><h4>Devices</h4><button class="nbp-btn" data-act="toggleDrawer">Close</button></div><div style="font-size:12.5px;color:var(--nbp-muted);">Start the NoBorders hub on localhost or sign in through the workspace to browse shared folders and phones.</div>`;
    return;
  }
  const apiBase = getApiBase();
  let peers = [];
  let peersError = '';
  try {
    const pr = await fetch(apiBase + '/api/peers', { headers: { Authorization: 'Bearer ' + token } });
    if (pr.ok) {
      peers = ((await pr.json()).peers || []).filter((p) => p.connected);
    } else if (pr.status === 401 || pr.status === 403) {
      peersError = 'Session expired or unauthorized — please sign in again.';
    } else {
      peersError = `Could not load devices (HTTP ${pr.status}).`;
    }
  } catch (err) {
    peersError = 'Network error loading devices: ' + (err?.message || 'hub unreachable');
  }

  const requestedPeerOnline = initialPeer && peers.some((p) => p.peer_id === initialPeer);
  let activeSource = initialPeer
    ? (requestedPeerOnline ? 'peer:' + initialPeer : '')
    : 'mac';
  let curPath = '';

  async function loadDir(path) {
    curPath = path;
    const isPeer = activeSource.startsWith('peer:');
    const pid = isPeer ? activeSource.slice(5) : '';
    const side = isPeer ? 'peer' : 'mac';
    const base = apiBase + (isPeer ? `/api/peers/${encodeURIComponent(pid)}/fs` : '/api/mac/fs');
    let entries = [];
    let dirError = '';
    if (!activeSource) {
      dirError = 'Requested device is currently offline. Select Computer or an online phone above.';
    } else {
      try {
        const res = await fetch(`${base}/list?path=${encodeURIComponent(path)}`, {
          headers: { Authorization: 'Bearer ' + token },
        });
        if (res.ok) {
          entries = (await res.json()).entries || [];
        } else if (res.status === 401 || res.status === 403) {
          dirError = 'Authorization error — reopen the workspace to refresh your session.';
        } else {
          dirError = `Could not load folder (HTTP ${res.status}).`;
        }
      } catch (err) {
        dirError = 'Network error loading folder: ' + (err?.message || 'hub unreachable');
      }
    }

    const visible = entries.filter((e) => e.is_dir || NoBordersPlayer.isMediaName(e.name, e.mime));
    const mediaOnly = visible.filter((e) => !e.is_dir);
    const sourceLabel = isPeer ? (peers.find((p) => p.peer_id === pid) || {}).name || 'Phone' : 'Computer';
    const errText = dirError || (peersError && !visible.length ? peersError : '');

    drawerEl.innerHTML = `
      <div class="nbp-panel-head" style="margin-bottom:4px;">
        <h4>Devices</h4>
        <button class="nbp-btn nbp-btn-icon" data-act="toggleDrawer" type="button">✕</button>
      </div>
      <div style="display:flex;gap:5px;flex-wrap:wrap;">
        <button class="nbp-btn ${activeSource === 'mac' ? 'nbp-btn-brown' : ''}" data-src="mac" type="button">Computer</button>
        ${peers.map((p) => `<button class="nbp-btn ${activeSource === 'peer:' + p.peer_id ? 'nbp-btn-brown' : ''}" data-src="peer:${escapeHtml(p.peer_id)}" type="button">${escapeHtml(p.name)}</button>`).join('')}
      </div>
      ${curPath && activeSource ? '<button class="nbp-btn" data-up="1" type="button">↑ Up One Level</button>' : ''}
      ${errText ? `<div style="font-size:12px;color:#fca5a5;padding:10px 0;">${escapeHtml(errText)}</div>` : ''}
      <div class="nbp-drawer-list">
        ${visible.map((e) => `<button class="nbp-entry-btn" data-entry="${escapeHtml(e.path)}" data-dir="${e.is_dir ? '1' : '0'}" type="button"><span>${e.is_dir ? '📁' : NoBordersPlayer.isAudioName(e.name, e.mime) ? '♪' : '▸'} ${escapeHtml(e.name)}</span></button>`).join('') || (errText ? '' : '<div style="font-size:12px;color:var(--nbp-muted);padding:12px 0;">No folders or playable media here.</div>')}
      </div>`;

    drawerEl.querySelectorAll('[data-src]').forEach((btn) => {
      btn.onclick = () => {
        activeSource = btn.getAttribute('data-src');
        loadDir('');
      };
    });
    const upBtn = drawerEl.querySelector('[data-up]');
    if (upBtn) {
      upBtn.onclick = () => {
        const parts = curPath.split('/').filter(Boolean);
        parts.pop();
        loadDir(parts.join('/'));
      };
    }
    drawerEl.querySelectorAll('[data-entry]').forEach((btn) => {
      btn.onclick = () => {
        const ep = btn.getAttribute('data-entry');
        if (btn.getAttribute('data-dir') === '1') {
          loadDir(ep);
          return;
        }
        const isSafari = /^((?!chrome|android).)*safari/i.test(navigator.userAgent);
        const items = mediaOnly.map((m) => {
          const isMkv = /\.mkv$/i.test(m.name || '');
          return {
            name: m.name,
            mime: m.mime || '',
            source: sourceLabel,
            resumeKey: `${activeSource}:${m.path}`,
            resolveUrls: async () => {
              const mtok = await mintMediaToken(apiBase, token, side, pid, m.path);
              const q = `path=${encodeURIComponent(m.path)}&media_token=${encodeURIComponent(mtok)}`;
              const hlsUrl = isMkv ? `${base}/hls/playlist.m3u8?${q}` : '';
              const directUrl = `${base}/download?${q}&download=0`;
              return {
                url: isMkv && isSafari ? hlsUrl : directUrl,
                fallbackUrl: isMkv ? hlsUrl : '',
                downloadUrl: `${base}/download?${q}&download=1`,
              };
            },
            onDownload: () => downloadWithBearer(`${base}/download?path=${encodeURIComponent(m.path)}&download=1`, token, m.name),
          };
        });
        const startIdx = Math.max(0, mediaOnly.findIndex((m) => m.path === ep));
        onPickQueue(items, startIdx);
      };
    });
  }

  await loadDir(initialPath);
}

initPlayerLaunchAnimation();

const inst = NoBordersPlayer.mount(document.getElementById('playerMount'), {
  standalone: true,
  items: [],
  onBrowseLibrary: browseLibrary,
});

if (params.get('browse') === '1' || initialPeer) {
  const dr = document.querySelector('[data-role="drawer"]');
  if (dr) {
    inst.state.drawerOpen = true;
    dr.classList.remove('nbp-hidden');
    browseLibrary(dr, (items, idx) => {
      inst.loadQueue(items, idx);
      inst.state.drawerOpen = false;
      dr.classList.add('nbp-hidden');
    });
  }
}
