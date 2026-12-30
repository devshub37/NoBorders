'use strict';

import {
  $,
  api,
  downloadFileWithAuth,
  escapeHtml,
  fileHlsUrl,
  fileUrl,
  formatBytes,
  guessMimeByName,
  hooks,
  hostLabel,
  markFreqInstant,
  state,
  toast,
} from './api.js';
import NoBordersPlayer from '../player.js';

let drawerOpen = false;
let currentQueue = []; // { side, entry }[]
let currentIndex = -1;
let mountedInDrawer = false;

function buildPlayerItems(side, entries) {
  const activePeer = state.peers.find((p) => p.peer_id === state.selectedPeerId);
  const sourceLabel = side === 'mac' ? hostLabel() : (activePeer && activePeer.name) || 'Phone';
  const isSafari = /^((?!chrome|android).)*safari/i.test(navigator.userAgent);
  const mediaSide = side === 'mac' ? 'mac' : 'peer';
  const peerId = mediaSide === 'peer' ? state.selectedPeerId : '';
  return entries.map((it) => {
    const isMkv = /\.mkv$/i.test(it.name || '');
    return {
      name: it.name,
      mime: it.mime || guessMimeByName(it.name),
      source: sourceLabel,
      resumeKey: `${side}:${it.path}`,
      resolveUrls: async () => {
        const mtok = await api.mintMediaToken(mediaSide, peerId, it.path);
        const directUrl = fileUrl(side, it.path, false, mtok);
        const hlsUrl = isMkv ? fileHlsUrl(side, it.path, mtok) : '';
        return {
          url: isMkv && isSafari ? hlsUrl : directUrl,
          fallbackUrl: isMkv ? hlsUrl : '',
          downloadUrl: fileUrl(side, it.path, true, mtok),
        };
      },
      onDownload: () => downloadFileWithAuth(side, it.path, it.name).catch((err) => toast('Download failed: ' + err.message, 'error')),
    };
  });
}

function activeFolderSide() {
  return state.role === 'peer' ? 'mac' : 'phone';
}

function renderDrawerQueue() {
  const list = $('mediaDrawerQueue');
  const title = $('mediaDrawerQueueTitle');
  if (!list || !title) return;
  title.textContent = `Folder Queue (${currentQueue.length})`;
  list.innerHTML = '';

  if (!currentQueue.length) {
    list.innerHTML =
      '<div class="muted small" style="padding:14px 12px;">No video or audio files in this folder. Open a folder with videos or music and click <strong>Sync folder</strong>.</div>';
    return;
  }

  currentQueue.forEach((item, idx) => {
    const { side, entry } = item;
    const isAudio = NoBordersPlayer.isAudioName(entry.name, entry.mime || '');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'media-queue-item' + (idx === currentIndex ? ' active' : '');
    btn.innerHTML =
      `<span class="mq-ico" aria-hidden="true">${isAudio ? '♪' : '▸'}</span>` +
      `<span class="mq-meta"><span class="mq-name">${escapeHtml(entry.name)}</span><span class="mq-sub">${escapeHtml(formatBytes(entry.size))}</span></span>`;
    btn.onclick = () => playQueueItem(side, entry, currentQueue.map((q) => q.entry));
    list.appendChild(btn);
  });
}

export function syncMediaDrawerFromFolder(side = activeFolderSide()) {
  const entries = (state.panes[side] && state.panes[side].entries) || [];
  const playable = entries.filter((it) => !it.is_dir && NoBordersPlayer.isMediaName(it.name, it.mime || ''));
  currentQueue = playable.map((entry) => ({ side, entry }));
  if (currentIndex >= currentQueue.length) currentIndex = -1;
  renderDrawerQueue();
  const popLink = $('btnPopOutPlayer');
  if (popLink) {
    const peerParam = side === 'phone' && state.selectedPeerId ? `&peer=${encodeURIComponent(state.selectedPeerId)}` : '';
    const pathParam = state.panes[side]?.path ? `&path=${encodeURIComponent(state.panes[side].path)}` : '';
    popLink.href = `static/player.html?browse=1${peerParam}${pathParam}`;
  }
}

function syncMediaDrawerViewportLayout() {
  const panel = $('mediaPlayerPanel');
  if (!panel) return;
  const isMobileViewport = window.matchMedia && window.matchMedia('(max-width: 900px)').matches;
  if (drawerOpen && isMobileViewport) {
    ['paneMac', 'panePhone', 'paneShare', 'clipboardPanel'].forEach((id) => {
      const el = $(id);
      if (el) el.classList.remove('active-mobile');
    });
    panel.classList.add('active-mobile');
  } else {
    panel.classList.remove('active-mobile');
    if (state.token) {
      const defaultPeerTab = state.peerView === 'storage' ? 'mac' : 'share';
      const tab = state.mobileTab || (state.role === 'peer' ? defaultPeerTab : 'phone');
      const tabPaneMap = {
        mac: 'paneMac',
        phone: 'panePhone',
        share: 'paneShare',
        clipboard: 'clipboardPanel',
      };
      const targetId = tabPaneMap[tab] || (state.role === 'peer' ? 'paneShare' : 'panePhone');
      Object.entries(tabPaneMap).forEach(([k, id]) => {
        const el = $(id);
        if (el) el.classList.toggle('active-mobile', id === targetId);
      });
    }
  }
}

export function setMediaDrawerOpen(open) {
  drawerOpen = Boolean(open);
  const ws = $('workspace');
  if (drawerOpen) {
    state.clipboardOpen = false;
    ws.classList.remove('with-clipboard');
    ws.classList.add('with-player');
    syncMediaDrawerFromFolder();
  } else {
    ws.classList.remove('with-player');
    if (mountedInDrawer) {
      NoBordersPlayer.destroy();
      mountedInDrawer = false;
      const stage = $('mediaDrawerStage');
      if (stage) {
        stage.innerHTML =
          '<div class="state-card media-drawer-empty"><strong>Nothing playing</strong><p>Click any video or audio file to stream it here, or pick one from the queue below.</p></div>';
      }
      currentIndex = -1;
      renderDrawerQueue();
    }
  }
  syncMediaDrawerViewportLayout();
}

export function isMediaDrawerOpen() {
  return drawerOpen;
}

export function playQueueItem(side, entry, folderEntries = null) {
  const entries = folderEntries || (state.panes[side] && state.panes[side].entries) || [entry];
  const playable = entries.filter((it) => !it.is_dir && NoBordersPlayer.isMediaName(it.name, it.mime || ''));
  const queueEntries = playable.length ? playable : [entry];
  currentQueue = queueEntries.map((e) => ({ side, entry: e }));
  currentIndex = Math.max(0, queueEntries.findIndex((e) => e.path === entry.path));

  setMediaDrawerOpen(true);
  const sub = $('mediaDrawerSub');
  if (sub) sub.textContent = entry.name;
  const stage = $('mediaDrawerStage');
  if (!stage) return;
  stage.innerHTML = '';
  const items = buildPlayerItems(side, queueEntries);
  NoBordersPlayer.mount(stage, { items, startIndex: currentIndex });
  mountedInDrawer = true;
  renderDrawerQueue();
}

export function bindMediaDrawerEvents() {
  const openBtn = $('btnOpenMediaPlayer');
  if (openBtn) {
    openBtn.onclick = () => {
      if (!state.token) {
        if (hooks.showPairModal) hooks.showPairModal(false, openBtn);
        return;
      }
      markFreqInstant('toggle_player', 2);
      setMediaDrawerOpen(!drawerOpen);
    };
  }
  const closeBtn = $('btnCloseMediaDrawer');
  if (closeBtn) {
    closeBtn.onclick = () => {
      markFreqInstant('toggle_player', 2);
      setMediaDrawerOpen(false);
    };
  }
  const syncBtn = $('btnRefreshMediaQueue');
  if (syncBtn) {
    syncBtn.onclick = () => {
      syncMediaDrawerFromFolder();
      toast('Synced media queue from current folder');
    };
  }
  const clipBtn = $('btnOpenClipboard');
  if (clipBtn) {
    clipBtn.addEventListener('click', () => {
      if (drawerOpen && $('workspace').classList.contains('with-clipboard')) {
        setMediaDrawerOpen(false);
      }
    });
  }
  if (window.matchMedia) {
    const mq = window.matchMedia('(max-width: 900px)');
    const onMqChange = () => {
      if (drawerOpen || $('mediaPlayerPanel')?.classList.contains('active-mobile')) {
        syncMediaDrawerViewportLayout();
      }
    };
    if (mq.addEventListener) mq.addEventListener('change', onMqChange);
    else if (mq.addListener) mq.addListener(onMqChange);
  }
}
