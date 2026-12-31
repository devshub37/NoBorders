'use strict';

import {
  $,
  API_BASE,
  IS_ANDROID_UA,
  announceStatus,
  api,
  apiFetch,
  closeModal,
  downloadFileWithAuth,
  escapeHtml,
  fetchAuthBlobUrl,
  fileHlsUrl,
  fileUrl,
  formatBytes,
  formatFileType,
  formatPinDisplay,
  formatShortDate,
  formatTime,
  guessMimeByName,
  hooks,
  hostLabel,
  markFreqInstant,
  openModalFrom,
  prefersReducedMotion,
  pulseConfirmButton,
  state,
  suggestCloseNames,
  thumbUrl,
  toast,
  triggerBrowserDownload,
} from './api.js';
import NoBordersPlayer from '../player.js';
import { copyTextToDevice } from './clipboard.js';
import { isMediaDrawerOpen, playQueueItem, syncMediaDrawerFromFolder } from './media-drawer.js';

let activeRowMenu = null;
let activeMenuTrigger = null;
let lastSearchQuery = { mac: '', phone: '' };
const searchTimers = { mac: null, phone: null };
const scrollPositions = new Map();
const folderEntriesCache = new Map();
const loadingTimers = { mac: null, phone: null };
const loadSeq = { mac: 0, phone: 0 };
const searchControllers = { mac: null, phone: null };
const viewModes = { mac: 'list', phone: 'list' };
try {
  if (localStorage.getItem('nb_view_mode_mac') === 'grid') viewModes.mac = 'grid';
  if (localStorage.getItem('nb_view_mode_phone') === 'grid') viewModes.phone = 'grid';
} catch (_) {}

const THUMB_CACHE_MAX = 150;
const thumbCache = new Map(); // key -> { url: string | null }
let activePreviewNav = null; // { side, items: entry[], index: number }

const NB_DRAG_MIME = 'application/x-noborders-transfer';
let activeInternalDrag = null; // { fromSide, paths: string[], label: string }
let dragGhostEl = null;

function clearDragOverlays() {
  ['mac', 'phone'].forEach((side) => {
    const dz = $(side === 'mac' ? 'dropMac' : 'dropPhone');
    if (dz) {
      dz.classList.remove('drag-over', 'drag-over-warn');
      const wrap = dz.querySelector('.drop-overlay-wrap');
      if (wrap) wrap.remove();
    }
  });
  document.querySelectorAll('.folder-drop-target').forEach((el) => el.classList.remove('folder-drop-target'));
}

function endInternalDrag() {
  activeInternalDrag = null;
  clearDragOverlays();
  document.querySelectorAll('.file-row.is-dragging').forEach((el) => el.classList.remove('is-dragging'));
  if (dragGhostEl) {
    dragGhostEl.remove();
    dragGhostEl = null;
  }
}

function showDropOverlay(side, text, isWarn = false) {
  const dz = $(side === 'mac' ? 'dropMac' : 'dropPhone');
  if (!dz) return;
  dz.classList.toggle('drag-over', !isWarn);
  dz.classList.toggle('drag-over-warn', isWarn);
  let wrap = dz.querySelector('.drop-overlay-wrap');
  if (!wrap) {
    wrap = document.createElement('div');
    wrap.className = 'drop-overlay-wrap';
    wrap.innerHTML = '<div class="drop-overlay"></div>';
    dz.appendChild(wrap);
  }
  const pill = wrap.querySelector('.drop-overlay');
  pill.textContent = text;
  pill.classList.toggle('warn', isWarn);
}

function describeDropTarget(targetSide, targetDirOverride = null) {
  if (!activeInternalDrag) return { ok: false, warn: false, message: '', dstDir: '' };
  const count = activeInternalDrag.paths.length;
  const itemWord = count === 1 ? `“${activeInternalDrag.label}”` : `${count} items`;
  const sideLabel = targetSide === 'mac' ? hostLabel() : 'Phone';
  const isSamePane = activeInternalDrag.fromSide === targetSide;

  if (targetSide === 'mac' && state.role === 'peer' && state.peerReadonly) {
    return { ok: false, warn: true, message: `${sideLabel} is View Only`, dstDir: '' };
  }
  if (isSamePane) {
    if (!targetDirOverride) return { ok: false, warn: false, message: '', dstDir: '' };
    const invalid = activeInternalDrag.paths.some(
      (p) => targetDirOverride === p || targetDirOverride.startsWith(p + '/')
    );
    if (invalid) {
      return { ok: false, warn: true, message: 'Can’t move a folder into itself', dstDir: '' };
    }
    const folderName = targetDirOverride.split('/').filter(Boolean).pop() || targetDirOverride;
    return { ok: true, warn: false, message: `Drop to move ${itemWord} → ${folderName}`, dstDir: targetDirOverride, samePane: true };
  }
  return { ok: false, warn: false, message: '', dstDir: '' };
}

function isInternalDragEvent(e) {
  if (activeInternalDrag) return true;
  const types = e.dataTransfer && e.dataTransfer.types;
  return Boolean(types && Array.from(types).includes(NB_DRAG_MIME));
}

function isExternalFileDrag(e) {
  const types = e.dataTransfer && e.dataTransfer.types;
  return Boolean(types && Array.from(types).includes('Files'));
}

const GRID_ICON_SVG =
  '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/></svg>';
const LIST_ICON_SVG =
  '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/></svg>';

function syncViewModeBtn(side) {
  const btn = $(side === 'mac' ? 'macBtnViewMode' : 'phoneBtnViewMode');
  const listEl = $(side === 'mac' ? 'listMac' : 'listPhone');
  const isGrid = viewModes[side] === 'grid';
  if (listEl) listEl.classList.toggle('is-grid', isGrid);
  if (btn) {
    btn.innerHTML = isGrid ? LIST_ICON_SVG : GRID_ICON_SVG;
    const label = isGrid ? 'Switch to List view' : 'Switch to Grid view';
    btn.title = label;
    btn.setAttribute('aria-label', label);
    btn.setAttribute('aria-pressed', String(isGrid));
  }
}

function getThumbCacheKey(side, entry) {
  const peerPart = side === 'peer' || side === 'phone' ? state.selectedPeerId || '' : 'mac';
  return `${peerPart}:${entry.path}:${entry.mtime || 0}:${entry.size || 0}`;
}

function setThumbCache(key, url) {
  if (thumbCache.has(key)) thumbCache.delete(key);
  thumbCache.set(key, { url });
  if (thumbCache.size > THUMB_CACHE_MAX) {
    const oldestKey = thumbCache.keys().next().value;
    const oldest = thumbCache.get(oldestKey);
    thumbCache.delete(oldestKey);
    if (oldest && oldest.url) {
      try {
        URL.revokeObjectURL(oldest.url);
      } catch (_) {}
    }
  }
}

function isSvgEntry(entry) {
  return Boolean(entry && !entry.is_dir && (/\.svg$/i.test(entry.name || '') || (entry.mime || '') === 'image/svg+xml'));
}

function isPdfEntry(entry) {
  return Boolean(entry && !entry.is_dir && (/\.pdf$/i.test(entry.name || '') || (entry.mime || '') === 'application/pdf'));
}

function isVideoEntry(entry) {
  return Boolean(entry && !entry.is_dir && ((entry.mime || '').startsWith('video/') || /\.(mp4|mov|m4v|webm|mkv|avi|3gp)$/i.test(entry.name || '')));
}

function isHeicEntry(entry) {
  return Boolean(entry && !entry.is_dir && /\.(heic|heif)$/i.test(entry.name || ''));
}

function isOfficeDocEntry(entry) {
  return Boolean(entry && !entry.is_dir && /\.(docx|xlsx|pptx|rtf|pages|numbers|key)$/i.test(entry.name || ''));
}

function isArchiveEntry(entry) {
  return Boolean(entry && !entry.is_dir && /\.(zip|apk|ipa|jar|whl)$/i.test(entry.name || ''));
}

function isTextPreviewable(entry) {
  if (!entry || entry.is_dir) return false;
  if (entry.size > 5 * 1024 * 1024) return false;
  const m = entry.mime || '';
  return (
    entry.editable ||
    m.startsWith('text/') ||
    m === 'application/json' ||
    /\.(txt|md|markdown|json|yaml|yml|toml|ini|cfg|conf|env|py|js|mjs|cjs|ts|tsx|jsx|html|css|scss|xml|csv|tsv|sh|zsh|bash|swift|kt|kts|java|c|h|cpp|hpp|rs|go|sql|log)$/i.test(entry.name || '')
  );
}

function isStaticPreviewable(entry) {
  return Boolean(entry && !entry.is_dir && !NoBordersPlayer.isMediaName(entry.name, entry.mime || ''));
}

export function closeAllMenus(restoreFocus = false) {
  ['macAddMenu', 'phoneAddMenu'].forEach((id) => {
    const el = $(id);
    if (el) el.classList.add('hidden');
  });
  ['macBtnAdd', 'phoneBtnAdd'].forEach((id) => {
    const el = $(id);
    if (el) el.setAttribute('aria-expanded', 'false');
  });
  if (activeRowMenu) {
    activeRowMenu.remove();
    activeRowMenu = null;
  }
  const trigger = activeMenuTrigger;
  activeMenuTrigger = null;
  if (restoreFocus && trigger && trigger.isConnected) {
    try {
      trigger.focus();
    } catch (_) {}
  }
}

export function fileManagerName() {
  const plat = state.networkInfo?.platform || '';
  return plat === 'windows' ? 'Explorer' : 'Finder';
}

export function updateFinderStatusUi() {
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

export function updateAddMenuVisibility(side) {
  const wrap = $(side === 'mac' ? 'macAddMenuWrap' : 'phoneAddMenuWrap');
  if (!wrap) return;
  const atRoot = !state.panes[side].path;
  const peerRo = side === 'mac' && state.role === 'peer' && state.peerReadonly;
  const phoneMissing = side === 'phone' && !state.selectedPeerId;
  wrap.classList.toggle('hidden', atRoot || peerRo || phoneMissing);
}

export function applyPeerAccessUi() {
  const restricted = state.role === 'peer' && state.peerReadonly;
  updateAddMenuVisibility('mac');
  const hideOrShow = (el, hide) => {
    if (el) el.classList.toggle('hidden', hide);
  };
  hideOrShow($('macToPhoneMove'), restricted);
  hideOrShow($('macBtnDelete'), restricted);
  hideOrShow($('phoneToMacCopy'), restricted);
  hideOrShow($('phoneToMacMove'), restricted);
}

export function setPhonePaneEmpty(isEmpty) {
  const pane = $('panePhone');
  if (pane) pane.classList.toggle('is-empty', Boolean(isEmpty));
  updateAddMenuVisibility('phone');
}

function savePaneScroll(side) {
  const dz = $(side === 'mac' ? 'dropMac' : 'dropPhone');
  if (!dz) return;
  const key = `${side}:${state.panes[side].path || ''}`;
  scrollPositions.set(key, dz.scrollTop);
}

function restorePaneScroll(side, vpath, shouldRestore) {
  const dz = $(side === 'mac' ? 'dropMac' : 'dropPhone');
  if (!dz) return;
  const key = `${side}:${vpath || ''}`;
  const targetY = shouldRestore ? scrollPositions.get(key) || 0 : 0;
  requestAnimationFrame(() => {
    dz.scrollTop = targetY;
  });
}

function renderSkeletonRows(side) {
  const listEl = $(side === 'mac' ? 'listMac' : 'listPhone');
  if (!listEl) return;
  listEl.setAttribute('aria-busy', 'true');
  listEl.innerHTML = Array.from({ length: 6 })
    .map(
      () =>
        `<div class="skeleton-row" aria-hidden="true">
          <div class="sk-box sk-chk"></div>
          <div class="sk-box sk-ico"></div>
          <div class="sk-lines">
            <div class="sk-box sk-line"></div>
            <div class="sk-box sk-line short"></div>
          </div>
          <div class="sk-box sk-size"></div>
        </div>`
    )
    .join('');
}

function renderPaneError(side, message, onRetry) {
  const listEl = $(side === 'mac' ? 'listMac' : 'listPhone');
  if (!listEl) return;
  listEl.removeAttribute('aria-busy');
  listEl.innerHTML = '';
  const card = document.createElement('div');
  card.className = 'state-card';
  card.setAttribute('role', 'alert');
  card.innerHTML =
    `<strong>Couldn’t load folder</strong>` +
    `<p>${escapeHtml(message || 'Check your connection and try again.')}</p>` +
    `<div class="state-actions"><button class="btn btn-sm btn-brown" type="button" data-act="retry">Retry</button></div>`;
  card.querySelector('[data-act="retry"]').onclick = () => onRetry();
  listEl.appendChild(card);
}

function updateSearchClearBtn(side) {
  const input = $(side === 'mac' ? 'searchMac' : 'searchPhone');
  const clearBtn = $(side === 'mac' ? 'clearSearchMac' : 'clearSearchPhone');
  if (clearBtn && input) clearBtn.classList.toggle('hidden', !input.value);
}

export function renderEmptyPhoneState() {
  setPhonePaneEmpty(true);
  const crumb = $('crumbPhone');
  if (crumb) crumb.innerHTML = '';
  const list = $('listPhone');
  list.removeAttribute('aria-busy');
  const pin = state.networkInfo?.pairing?.pin || '';
  const formattedPin = pin ? formatPinDisplay(pin) : '--- ---';
  const baseParam = state.qrBaseUrl ? `&base=${encodeURIComponent(state.qrBaseUrl)}` : '';
  const hasNet = Boolean(state.networkInfo && state.token);
  const qrSrc = hasNet ? `${API_BASE}/api/pair/qr.svg?token=${encodeURIComponent(state.token)}${baseParam}` : '';
  const apkHtml = state.apkAvailable
    ? `<a class="btn btn-sm" href="${escapeHtml(API_BASE)}/download/NoBorders.apk" download="NoBorders.apk">Android APK</a>`
    : '';

  list.innerHTML = `
    <div class="onboard-card">
      <div>
        <h3>Link a Phone</h3>
        <p>Scan the QR code or enter the PIN</p>
      </div>
      <div class="onboard-qr-wrap">
        <img id="onboardQrImg" class="${qrSrc ? '' : 'hidden'}" ${qrSrc ? `src="${escapeHtml(qrSrc)}" data-qr-url="${escapeHtml(qrSrc)}"` : ''} alt="QR code to link phone" />
        <span id="onboardQrLoading" class="muted small ${qrSrc ? 'hidden' : ''}">Loading QR…</span>
      </div>
      <div class="onboard-pin-box">
        <div>
          <div class="onboard-pin-label">Pairing PIN</div>
          <div class="onboard-pin" id="onboardPinValue">${escapeHtml(formattedPin)}</div>
        </div>
        <button class="btn btn-sm btn-black" id="btnOnboardCopyPin" type="button">Copy</button>
      </div>
      <div class="onboard-actions">
        ${apkHtml}
        <button class="btn btn-sm btn-ghost" id="btnOnboardMore" type="button">More options</button>
      </div>
    </div>`;

  const copyBtn = document.getElementById('btnOnboardCopyPin');
  if (copyBtn) {
    copyBtn.onclick = () => {
      const livePin = state.networkInfo?.pairing?.pin || '';
      if (!livePin) return;
      copyTextToDevice(livePin, copyBtn);
    };
  }
  const moreBtn = document.getElementById('btnOnboardMore');
  if (moreBtn) moreBtn.onclick = () => hooks.showPairModal && hooks.showPairModal(true, moreBtn);
}

export function renderUnpairedState() {
  const pane = $('paneMac');
  if (pane) pane.classList.add('is-empty');
  const crumb = $('crumbMac');
  if (crumb) crumb.innerHTML = '';
  const list = $('listMac');
  if (!list) return;
  list.removeAttribute('aria-busy');
  list.classList.remove('is-grid', 'has-selection');
  const hostTitle = state.macName || hostLabel() || 'Device';
  const showApk = Boolean(state.apkAvailable && (IS_ANDROID_UA || state.wantsGetApp));
  const apkHtml = showApk
    ? `<a class="btn btn-sm" id="btnUnpairedDownloadApk" href="${escapeHtml(API_BASE)}/download/NoBorders.apk" download="NoBorders.apk">Download Android APK</a>`
    : '';
  list.innerHTML = `
    <div class="onboard-card unpaired-card">
      <div class="pane-icon" style="width:48px;height:48px;border-radius:14px;" aria-hidden="true">
        <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
          <rect x="2" y="4" width="14" height="10" rx="2" stroke="#FFFFFF" />
          <path d="M6 18h6" stroke="#C69A72" />
          <rect x="15" y="9" width="7" height="12" rx="1.8" fill="#8B5A34" stroke="#FFFFFF" stroke-width="1.7" />
        </svg>
      </div>
      <div>
        <h3>Connect to ${escapeHtml(hostTitle)}</h3>
        <p>Enter the 6-digit PIN shown on your computer or scan its QR code to browse files and sync clipboard.</p>
      </div>
      <div class="onboard-actions">
        <button class="btn btn-brown" id="btnUnpairedConnect" type="button">Connect / Enter 6-Digit PIN</button>
        ${apkHtml}
      </div>
    </div>`;
  const btn = document.getElementById('btnUnpairedConnect');
  if (btn) btn.onclick = () => hooks.showPairModal && hooks.showPairModal(false, btn);
}

export async function loadPane(side, vpath, opts = {}) {
  closeAllMenus();
  const restoreScroll = Boolean(opts.restoreScroll);
  const prevPath = state.panes[side].path;
  if (prevPath !== (vpath || '')) {
    savePaneScroll(side);
  }
  if (side === 'phone' && !state.selectedPeerId) {
    renderEmptyPhoneState();
    return;
  }
  if (side === 'mac') {
    const pane = $('paneMac');
    if (pane) pane.classList.remove('is-empty');
  }
  if (side === 'phone') setPhonePaneEmpty(false);
  const pState = state.panes[side];
  pState.path = vpath || '';
  lastSearchQuery[side] = '';
  pState.selected.clear();
  updateSelectionBadge(side);
  updateAddMenuVisibility(side);
  const searchEl = $(side === 'mac' ? 'searchMac' : 'searchPhone');
  if (searchEl) searchEl.value = '';
  updateSearchClearBtn(side);

  const listEl = $(side === 'mac' ? 'listMac' : 'listPhone');
  const seq = ++loadSeq[side];
  if (loadingTimers[side]) clearTimeout(loadingTimers[side]);
  let showedSkeleton = false;
  if (listEl) listEl.setAttribute('aria-busy', 'true');
  loadingTimers[side] = setTimeout(() => {
    if (loadSeq[side] === seq) {
      showedSkeleton = true;
      renderSkeletonRows(side);
    }
  }, 220);

  const hidden = pState.includeHidden ? '1' : '0';
  const base =
    side === 'mac'
      ? `/api/mac/fs/list?path=${encodeURIComponent(pState.path)}&hidden=${hidden}`
      : `/api/peers/${encodeURIComponent(state.selectedPeerId)}/fs/list?path=${encodeURIComponent(pState.path)}&hidden=${hidden}`;

  try {
    const data = await apiFetch(base);
    if (loadSeq[side] !== seq) return;
    clearTimeout(loadingTimers[side]);
    pState.entries = data.entries || [];
    folderEntriesCache.set(`${side}:${pState.path}`, pState.entries);
    renderBreadcrumbs(side);
    renderEntries(side, { handoff: showedSkeleton, stagger: true });
    if (isMediaDrawerOpen()) syncMediaDrawerFromFolder(side);
    if (listEl) listEl.removeAttribute('aria-busy');
    restorePaneScroll(side, pState.path, restoreScroll);
  } catch (err) {
    if (loadSeq[side] !== seq) return;
    clearTimeout(loadingTimers[side]);
    renderBreadcrumbs(side);
    const msg = err.message || 'Please check your connection and try again.';
    renderPaneError(side, msg, () => loadPane(side, pState.path, { restoreScroll }));
    toast(`Couldn’t load ${side === 'mac' ? hostLabel() : 'Phone'}: ${msg}`, 'error');
  }
}

export async function searchPane(side, query) {
  const q = query.trim();
  updateSearchClearBtn(side);
  if (searchControllers[side]) {
    searchControllers[side].abort();
    searchControllers[side] = null;
  }
  if (!q) {
    lastSearchQuery[side] = '';
    return loadPane(side, state.panes[side].path, { restoreScroll: true });
  }
  if (side === 'phone' && !state.selectedPeerId) return;
  const pState = state.panes[side];
  lastSearchQuery[side] = q;
  const seq = ++loadSeq[side];
  const ac = new AbortController();
  searchControllers[side] = ac;
  const listEl = $(side === 'mac' ? 'listMac' : 'listPhone');
  if (loadingTimers[side]) clearTimeout(loadingTimers[side]);
  let showedSkeleton = false;
  if (listEl) listEl.setAttribute('aria-busy', 'true');
  loadingTimers[side] = setTimeout(() => {
    if (loadSeq[side] === seq) {
      showedSkeleton = true;
      renderSkeletonRows(side);
    }
  }, 220);

  const base =
    side === 'mac'
      ? `/api/mac/fs/search?q=${encodeURIComponent(q)}&root=${encodeURIComponent(pState.path)}`
      : `/api/peers/${encodeURIComponent(state.selectedPeerId)}/fs/search?q=${encodeURIComponent(q)}&root=${encodeURIComponent(pState.path)}`;
  try {
    const data = await apiFetch(base, { signal: ac.signal });
    if (loadSeq[side] !== seq) return;
    clearTimeout(loadingTimers[side]);
    pState.entries = data.entries || [];
    pState.selected.clear();
    updateSelectionBadge(side);
    renderEntries(side, { handoff: showedSkeleton, searchQuery: q });
    if (listEl) listEl.removeAttribute('aria-busy');
    announceStatus(
      pState.entries.length === 0
        ? `No matches for ${q}`
        : `${pState.entries.length} result${pState.entries.length === 1 ? '' : 's'} for ${q}`
    );
  } catch (err) {
    if (err && err.name === 'AbortError') return;
    if (loadSeq[side] !== seq) return;
    clearTimeout(loadingTimers[side]);
    renderPaneError(side, err.message || 'Search failed. Try again.', () => searchPane(side, q));
    toast('Search failed: ' + err.message, 'error');
  } finally {
    if (searchControllers[side] === ac) searchControllers[side] = null;
  }
}

export function renderBreadcrumbs(side) {
  const container = $(side === 'mac' ? 'crumbMac' : 'crumbPhone');
  const pState = state.panes[side];
  container.innerHTML = '';

  if (pState.path) {
    const backBtn = document.createElement('button');
    backBtn.type = 'button';
    backBtn.className = 'crumb-back';
    backBtn.textContent = '‹ Back';
    backBtn.onclick = () => goUp(side);
    container.appendChild(backBtn);
  }

  const rootBtn = document.createElement('button');
  rootBtn.type = 'button';
  rootBtn.className = 'crumb' + (pState.path === '' ? ' current' : '');
  rootBtn.textContent = side === 'mac' ? state.macName || 'Device' : 'Phone';
  if (pState.path === '') rootBtn.setAttribute('aria-current', 'page');
  rootBtn.onclick = () => loadPane(side, '', { restoreScroll: true });
  container.appendChild(rootBtn);

  if (!pState.path) return;
  const parts = pState.path.split('/').filter(Boolean);
  let acc = '';
  parts.forEach((part, idx) => {
    const sep = document.createElement('span');
    sep.className = 'crumb-sep';
    sep.setAttribute('aria-hidden', 'true');
    sep.textContent = '/';
    container.appendChild(sep);

    acc = acc ? acc + '/' + part : part;
    const target = acc;
    const isLast = idx === parts.length - 1;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'crumb' + (isLast ? ' current' : '');
    btn.textContent = part;
    if (isLast) btn.setAttribute('aria-current', 'page');
    btn.onclick = () => loadPane(side, target, { restoreScroll: true });
    container.appendChild(btn);
  });
}

export function fileSvgIcon(entry) {
  if (entry.is_root || entry.is_dir) {
    return '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" aria-hidden="true"><path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.93a2 2 0 0 1-1.66-.9l-.82-1.2A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13c0 1.1.9 2 2 2Z"/></svg>';
  }
  const m = entry.mime || '';
  if (m.startsWith('video/')) {
    return '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" aria-hidden="true"><rect x="2" y="6" width="14" height="12" rx="2"/><path d="m22 8-6 4 6 4V8Z"/></svg>';
  }
  if (m.startsWith('audio/')) {
    return '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" aria-hidden="true"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>';
  }
  if (entry.editable) {
    return '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" aria-hidden="true"><path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2Z"/><path d="M8 13h8M8 17h5"/></svg>';
  }
  return '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" aria-hidden="true"><path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2Z"/><polyline points="14 2 14 8 20 8"/></svg>';
}

export function updateSelectionBadge(side) {
  const count = state.panes[side].selected.size;
  const pill = $(side === 'mac' ? 'selCountMac' : 'selCountPhone');
  if (pill) pill.textContent = `${count} selected`;
  const bar = $(side === 'mac' ? 'selActionsMac' : 'selActionsPhone');
  if (bar) bar.classList.toggle('hidden', count === 0);
  const listEl = $(side === 'mac' ? 'listMac' : 'listPhone');
  if (listEl) listEl.classList.toggle('has-selection', count > 0);
}

const previewBlobUrls = [];

function revokePreviewBlobUrls() {
  while (previewBlobUrls.length) {
    const u = previewBlobUrls.pop();
    try {
      URL.revokeObjectURL(u);
    } catch (_) {}
  }
}

function appendPlayBadge(thumb) {
  if (thumb.querySelector('.thumb-play-badge')) return;
  const badge = document.createElement('span');
  badge.className = 'thumb-play-badge';
  badge.setAttribute('aria-hidden', 'true');
  badge.innerHTML =
    '<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><polygon points="8 5 19 12 8 19 8 5"/></svg>';
  thumb.appendChild(badge);
}

function enqueueThumbLoad(thumb, img, apiPath, cacheKey, pState, fallbackHtml, entry) {
  if (isVideoEntry(entry)) appendPlayBadge(thumb);
  if (thumbCache.has(cacheKey)) {
    const hit = thumbCache.get(cacheKey);
    thumbCache.delete(cacheKey);
    thumbCache.set(cacheKey, hit);
    if (hit.url) {
      img.src = hit.url;
      if (isVideoEntry(entry)) appendPlayBadge(thumb);
    } else if (thumb.isConnected) {
      thumb.innerHTML = fallbackHtml;
      thumb.classList.remove('has-media');
      if (isVideoEntry(entry)) appendPlayBadge(thumb);
    }
    return;
  }
  if (!pState._thumbQueue) pState._thumbQueue = [];
  if (!pState._thumbActive) pState._thumbActive = 0;
  const runNext = () => {
    while (pState._thumbActive < 4 && pState._thumbQueue.length) {
      const task = pState._thumbQueue.shift();
      task();
    }
  };
  const startFetch = () => {
    if (!img.isConnected) return;
    pState._thumbQueue.push(() => {
      if (!img.isConnected) {
        runNext();
        return;
      }
      pState._thumbActive++;
      fetchAuthBlobUrl(apiPath)
        .then((blobUrl) => {
          setThumbCache(cacheKey, blobUrl);
          if (!img.isConnected) return;
          img.src = blobUrl;
          if (isVideoEntry(entry)) appendPlayBadge(thumb);
        })
        .catch(() => {
          setThumbCache(cacheKey, null);
          if (thumb.isConnected) {
            thumb.innerHTML = fallbackHtml;
            thumb.classList.remove('has-media');
            if (isVideoEntry(entry)) appendPlayBadge(thumb);
          }
        })
        .finally(() => {
          pState._thumbActive = Math.max(0, (pState._thumbActive || 1) - 1);
          runNext();
        });
    });
    queueMicrotask(runNext);
  };

  if (pState._thumbObserver) {
    thumb._nbStartThumb = startFetch;
    pState._thumbObserver.observe(thumb);
  } else {
    queueMicrotask(startFetch);
  }
}

function wireMenuKeyboard(menu) {
  const getItems = () => Array.from(menu.querySelectorAll('[role="menuitem"]')).filter((el) => el.offsetParent !== null);
  menu.addEventListener('keydown', (e) => {
    const items = getItems();
    if (!items.length) return;
    const idx = items.indexOf(document.activeElement);
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      items[(idx + 1) % items.length].focus();
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      items[(idx - 1 + items.length) % items.length].focus();
    } else if (e.key === 'Home') {
      e.preventDefault();
      items[0].focus();
    } else if (e.key === 'End') {
      e.preventDefault();
      items[items.length - 1].focus();
    } else if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      closeAllMenus(true);
    } else if (e.key === 'Enter' || e.key === ' ') {
      if (document.activeElement && document.activeElement.tagName === 'LABEL') {
        e.preventDefault();
        const input = document.activeElement.querySelector('input');
        if (input) input.click();
      }
    }
  });
}

function openRowActionMenu(side, entry, row, chk, anchorBtn) {
  closeAllMenus();
  const canMutate = !(side === 'mac' && state.role === 'peer' && state.peerReadonly);
  const isSelected = state.panes[side].selected.has(entry.path);
  const menu = document.createElement('div');
  menu.className = 'nb-menu nb-menu-floating';
  menu.setAttribute('role', 'menu');

  const addItem = (label, onClick, isDanger = false) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'nb-menu-item' + (isDanger ? ' danger' : '');
    btn.setAttribute('role', 'menuitem');
    btn.textContent = label;
    btn.onclick = (e) => {
      e.stopPropagation();
      closeAllMenus(false);
      onClick();
    };
    menu.appendChild(btn);
  };

  if (entry.is_dir) {
    addItem('Open', () => loadPane(side, entry.path));
  } else {
    addItem('Preview', () => openPreview(side, entry, anchorBtn));
    if (entry.editable && canMutate) {
      addItem('Edit', () => openEditor(side, entry, anchorBtn));
    }
    addItem('Download', () => {
      downloadFileWithAuth(side, entry.path, entry.name).catch((err) =>
        toast('Download failed: ' + err.message, 'error')
      );
    });
  }

  addItem(isSelected ? 'Deselect' : 'Select', () => {
    if (state.panes[side].selected.has(entry.path)) state.panes[side].selected.delete(entry.path);
    else state.panes[side].selected.add(entry.path);
    const nowSel = state.panes[side].selected.has(entry.path);
    chk.checked = nowSel;
    row.classList.toggle('selected', nowSel);
    updateSelectionBadge(side);
  });

  if (!entry.is_root && canMutate) {
    const sep = document.createElement('div');
    sep.className = 'nb-menu-sep';
    sep.setAttribute('role', 'separator');
    menu.appendChild(sep);
    addItem('Rename', () => renameEntry(side, entry));
    addItem(`Delete ${entry.is_dir ? 'folder' : 'file'}`, () => deleteSingleEntry(side, entry), true);
  }

  wireMenuKeyboard(menu);
  document.body.appendChild(menu);
  activeRowMenu = menu;
  activeMenuTrigger = anchorBtn;

  const rect = anchorBtn.getBoundingClientRect();
  const mw = menu.offsetWidth || 170;
  const mh = menu.offsetHeight || 160;
  let left = rect.right - mw;
  if (left < 8) left = 8;
  let top = rect.bottom + 4;
  let originY = 'top';
  if (top + mh > window.innerHeight - 10) {
    top = Math.max(8, rect.top - mh - 4);
    originY = 'bottom';
  }
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
  // R4.07 origin-aware transform origin pointing right at trigger center
  const originX = Math.max(0, Math.min(mw, rect.left + rect.width / 2 - left));
  menu.style.transformOrigin = `${originX}px ${originY}`;
  if (prefersReducedMotion()) menu.style.animation = 'none';

  const first = menu.querySelector('[role="menuitem"]');
  if (first) first.focus();
}

export function renderEntries(side, opts = {}) {
  const listEl = $(side === 'mac' ? 'listMac' : 'listPhone');
  const pState = state.panes[side];
  const searchQuery = opts.searchQuery !== undefined ? opts.searchQuery : lastSearchQuery[side];
  if (pState._thumbObserver) {
    pState._thumbObserver.disconnect();
    pState._thumbObserver = null;
  }
  pState._thumbQueue = [];
  listEl.innerHTML = '';
  syncViewModeBtn(side);
  const useRowMotion = Boolean(
    (opts.handoff || opts.stagger) &&
      !prefersReducedMotion() &&
      !document.body.classList.contains('nb-fast-nav')
  );
  listEl.classList.toggle('nb-handoff', useRowMotion);
  if ('IntersectionObserver' in window) {
    const dropEl = $(side === 'mac' ? 'dropMac' : 'dropPhone');
    pState._thumbObserver = new IntersectionObserver(
      (entries, obs) => {
        for (const ie of entries) {
          if (ie.isIntersecting) {
            const el = ie.target;
            obs.unobserve(el);
            if (typeof el._nbStartThumb === 'function') {
              const fn = el._nbStartThumb;
              el._nbStartThumb = null;
              fn();
            }
          }
        }
      },
      { root: dropEl || null, rootMargin: '220px 0px' }
    );
  }

  // Show shared disk free space once in the host header pill instead of repeating under every folder
  if (side === 'mac' && !searchQuery) {
    const diskPill = $('diskSummaryMac');
    if (diskPill) {
      const rootWithDisk = pState.path === '' ? pState.entries.find((e) => e.disk_usage && e.disk_usage.total) : null;
      if (rootWithDisk) {
        diskPill.textContent = `${formatBytes(rootWithDisk.disk_usage.free)} free`;
        diskPill.classList.remove('hidden');
      } else {
        diskPill.classList.add('hidden');
      }
    }
  }

  const primaryTotal =
    pState.path === '' ? (pState.entries.find((e) => e.disk_usage && e.disk_usage.total)?.disk_usage?.total ?? null) : null;

  if (side === 'phone' && state.selectedPeerId) {
    const peer = state.peers.find((p) => p.peer_id === state.selectedPeerId);
    if (peer && peer.device_info && peer.device_info.browser_bridge && pState.path === '' && !searchQuery) {
      const banner = document.createElement('div');
      banner.className = 'browser-banner';
      banner.innerHTML =
        `<span>Browser link · Only files picked in Share Files on the phone appear here</span>` +
        (state.apkAvailable
          ? `<a class="icon-btn" href="${escapeHtml(API_BASE)}/download/NoBorders.apk" download="NoBorders.apk">Get APK</a>`
          : '');
      listEl.appendChild(banner);
    }
  }

  if (!pState.entries.length) {
    const card = document.createElement('div');
    card.className = 'state-card';
    if (searchQuery) {
      const cached = folderEntriesCache.get(`${side}:${pState.path}`) || [];
      const suggestions = suggestCloseNames(searchQuery, cached, 3);
      const chipsHtml = suggestions.length
        ? suggestions
            .map((name) => `<button type="button" class="state-chip" data-suggest="${escapeHtml(name)}">${escapeHtml(name)}</button>`)
            .join('')
        : '';
      card.innerHTML =
        `<strong>No matches for “${escapeHtml(searchQuery)}”</strong>` +
        `<p>${suggestions.length ? 'Did you mean one of these, or try a shorter word?' : 'Try a shorter search term or check the spelling.'}</p>` +
        `<div class="state-actions">${chipsHtml}<button type="button" class="btn btn-sm" data-act="clearSearch">Clear search</button></div>`;
      card.querySelectorAll('[data-suggest]').forEach((btn) => {
        btn.onclick = () => {
          const inp = $(side === 'mac' ? 'searchMac' : 'searchPhone');
          if (inp) inp.value = btn.dataset.suggest;
          searchPane(side, btn.dataset.suggest);
        };
      });
      card.querySelector('[data-act="clearSearch"]').onclick = () => {
        const inp = $(side === 'mac' ? 'searchMac' : 'searchPhone');
        if (inp) {
          inp.value = '';
          inp.focus();
        }
        searchPane(side, '');
      };
    } else if (side === 'phone' && pState.path === 'shared') {
      card.innerHTML =
        `<strong>Nothing shared yet</strong>` +
        `<p>Open your phone’s Home tab and tap Share Files — or install the NoBorders Android app for full storage access.</p>`;
    } else {
      const canAdd = pState.path && !(side === 'mac' && state.role === 'peer' && state.peerReadonly);
      card.innerHTML =
        `<strong>This folder is empty</strong>` +
        `<p>${canAdd ? 'Drop files here or use + Add to upload or create a folder.' : 'No files or folders to show here yet.'}</p>` +
        (canAdd
          ? `<div class="state-actions">
              <button type="button" class="btn btn-sm btn-brown" data-act="upload">Upload Files</button>
              <button type="button" class="btn btn-sm" data-act="mkdir">New Folder</button>
            </div>`
          : '');
      if (canAdd) {
        card.querySelector('[data-act="upload"]').onclick = () => $(side === 'mac' ? 'macUploadFiles' : 'phoneUploadFiles')?.click();
        card.querySelector('[data-act="mkdir"]').onclick = () => createFolder(side);
      }
    }
    listEl.appendChild(card);
    return;
  }

  listEl.classList.toggle('has-selection', pState.selected.size > 0);

  pState.entries.forEach((entry, idx) => {
    const row = document.createElement('div');
    row.className = 'file-row' + (pState.selected.has(entry.path) ? ' selected' : '');
    if (useRowMotion && idx < 12) {
      row.classList.add('nb-row-in');
      row.style.setProperty('--nb-i', String(Math.min(idx, 10)));
    }

    const chk = document.createElement('input');
    chk.type = 'checkbox';
    chk.checked = pState.selected.has(entry.path);
    chk.setAttribute('aria-label', `Select ${entry.name}`);
    chk.onclick = (e) => {
      e.stopPropagation();
      if (chk.checked) pState.selected.add(entry.path);
      else pState.selected.delete(entry.path);
      row.classList.toggle('selected', chk.checked);
      updateSelectionBadge(side);
    };

    const thumb = document.createElement('div');
    const svgFile = isSvgEntry(entry);
    const showThumb = Boolean(entry.has_thumb || svgFile);
    let pendingThumbArgs = null;
    thumb.className = 'file-thumb' + (entry.is_dir ? ' is-dir' : '') + (showThumb ? ' has-media' : '');
    if (showThumb) {
      const fallbackSvg = fileSvgIcon(entry);
      const img = document.createElement('img');
      img.decoding = 'async';
      img.alt = entry.name;
      if (isPdfEntry(entry)) img.classList.add('is-pdf');
      img.onerror = () => {
        thumb.innerHTML = fallbackSvg;
        thumb.classList.remove('has-media');
        if (isVideoEntry(entry)) appendPlayBadge(thumb);
      };
      thumb.appendChild(img);
      const apiPath = svgFile ? fileUrl(side, entry.path, false) : thumbUrl(side, entry.path);
      pendingThumbArgs = [thumb, img, apiPath, getThumbCacheKey(side, entry), pState, fallbackSvg, entry];
    } else {
      thumb.innerHTML = fileSvgIcon(entry);
      if (isVideoEntry(entry)) appendPlayBadge(thumb);
    }

    const meta = document.createElement('div');
    meta.className = 'file-meta';
    const nameDiv = document.createElement('div');
    nameDiv.className = 'file-name';
    nameDiv.textContent = entry.name;
    const subDiv = document.createElement('div');
    subDiv.className = 'file-sub';
    if (entry.is_dir) {
      if (entry.disk_usage && primaryTotal !== null && entry.disk_usage.total !== primaryTotal) {
        subDiv.textContent = `${formatBytes(entry.disk_usage.free)} free of ${formatBytes(entry.disk_usage.total)}`;
      } else {
        subDiv.textContent = entry.is_root ? 'Folder' : formatShortDate(entry.mtime) || 'Folder';
      }
    } else {
      const typeLabel = formatFileType(entry.name, entry.mime);
      const dateLabel = formatShortDate(entry.mtime);
      const sz = formatBytes(entry.size);
      subDiv.innerHTML = `<span class="mobile-size">${escapeHtml(sz)} · </span>${escapeHtml(dateLabel ? `${typeLabel} · ${dateLabel}` : typeLabel)}`;
    }
    meta.appendChild(nameDiv);
    meta.appendChild(subDiv);

    const sizeEl = document.createElement('div');
    sizeEl.className = 'file-size';
    sizeEl.textContent = entry.is_dir ? '' : formatBytes(entry.size);

    const actions = document.createElement('div');
    actions.className = 'file-actions';

    if (!entry.is_root) {
      const moreBtn = document.createElement('button');
      moreBtn.type = 'button';
      moreBtn.className = 'more-btn';
      moreBtn.setAttribute('aria-label', `More actions for ${entry.name}`);
      moreBtn.setAttribute('aria-haspopup', 'menu');
      moreBtn.setAttribute('title', 'More actions');
      moreBtn.textContent = '⋯';
      moreBtn.onclick = (e) => {
        e.stopPropagation();
        openRowActionMenu(side, entry, row, chk, moreBtn);
      };
      actions.appendChild(moreBtn);
    }
    if (entry.is_dir) {
      const chev = document.createElement('span');
      chev.className = 'row-chevron';
      chev.setAttribute('aria-hidden', 'true');
      chev.innerHTML =
        '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>';
      actions.appendChild(chev);
    }

    row.appendChild(chk);
    row.appendChild(thumb);
    row.appendChild(meta);
    row.appendChild(sizeEl);
    row.appendChild(actions);

    row.onclick = () => {
      markFreqInstant('row_nav', 4);
      if (entry.is_dir) loadPane(side, entry.path);
      else if (entry.editable && !(side === 'mac' && state.role === 'peer' && state.peerReadonly)) {
        openEditor(side, entry, row);
      } else {
        openPreview(side, entry, row);
      }
    };

    // Drag source: any non-root file or folder can be dragged to the opposite pane
    if (!entry.is_root) {
      row.draggable = true;
      row.addEventListener('dragstart', (e) => {
        closeAllMenus();
        const selectedSet = state.panes[side].selected;
        const paths = selectedSet.has(entry.path) && selectedSet.size > 0
          ? Array.from(selectedSet)
          : [entry.path];
        const label = paths.length === 1 ? entry.name : `${paths.length} items`;
        activeInternalDrag = { fromSide: side, paths, label };
        row.classList.add('is-dragging');
        if (selectedSet.has(entry.path)) {
          listEl.querySelectorAll('.file-row.selected').forEach((r) => r.classList.add('is-dragging'));
        }
        if (e.dataTransfer) {
          e.dataTransfer.effectAllowed = 'copy';
          try {
            e.dataTransfer.setData(NB_DRAG_MIME, JSON.stringify({ fromSide: side, paths }));
            e.dataTransfer.setData('text/plain', paths.join('\n'));
          } catch (_) {}
          if (e.dataTransfer.setDragImage) {
            if (dragGhostEl) dragGhostEl.remove();
            dragGhostEl = document.createElement('div');
            dragGhostEl.className = 'nb-drag-ghost';
            dragGhostEl.textContent = paths.length === 1 ? entry.name : `${paths.length} items`;
            document.body.appendChild(dragGhostEl);
            e.dataTransfer.setDragImage(dragGhostEl, 18, 18);
          }
        }
      });
      row.addEventListener('dragend', () => endInternalDrag());
    }

    // Folder drop target: OS file upload OR moving dragged items into this folder
    if (entry.is_dir) {
      row.addEventListener('dragover', (e) => {
        if (isInternalDragEvent(e)) {
          const targetInfo = describeDropTarget(side, entry.path);
          if (!targetInfo.ok && !targetInfo.warn) return;
          e.preventDefault();
          e.stopPropagation();
          if (e.dataTransfer) e.dataTransfer.dropEffect = targetInfo.ok ? 'move' : 'none';
          document.querySelectorAll('.folder-drop-target').forEach((el) => {
            if (el !== row) el.classList.remove('folder-drop-target');
          });
          if (targetInfo.ok) row.classList.add('folder-drop-target');
          showDropOverlay(side, targetInfo.message, targetInfo.warn);
          return;
        }
        if (isExternalFileDrag(e)) {
          if (side === 'mac' && state.role === 'peer' && state.peerReadonly) return;
          if (side === 'phone' && !state.selectedPeerId) return;
          e.preventDefault();
          e.stopPropagation();
          document.querySelectorAll('.folder-drop-target').forEach((el) => {
            if (el !== row) el.classList.remove('folder-drop-target');
          });
          row.classList.add('folder-drop-target');
          showDropOverlay(side, `Drop files to upload → ${entry.name}`, false);
        }
      });
      row.addEventListener('dragleave', (e) => {
        if (!row.contains(e.relatedTarget)) row.classList.remove('folder-drop-target');
      });
      row.addEventListener('drop', (e) => {
        if (isInternalDragEvent(e)) {
          const drag = activeInternalDrag;
          const targetInfo = describeDropTarget(side, entry.path);
          e.preventDefault();
          e.stopPropagation();
          endInternalDrag();
          if (!targetInfo.ok) {
            if (targetInfo.message) toast(targetInfo.message, 'error');
            return;
          }
          moveEntriesToFolder(side, drag.paths, targetInfo.dstDir);
          return;
        }
        if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
          e.preventDefault();
          e.stopPropagation();
          clearDragOverlays();
          uploadFilesToPane(side, e.dataTransfer.files, entry.path);
        }
      });
    }

    listEl.appendChild(row);
    if (pendingThumbArgs) enqueueThumbLoad(...pendingThumbArgs);
  });
}

export function paneApiPrefix(side) {
  return side === 'mac' ? '/api/mac/fs' : `/api/peers/${encodeURIComponent(state.selectedPeerId)}/fs`;
}

export function goUp(side) {
  const cur = state.panes[side].path;
  if (!cur) return;
  const parts = cur.split('/').filter(Boolean);
  parts.pop();
  loadPane(side, parts.join('/'), { restoreScroll: true });
}

export async function createFolder(side) {
  const cur = state.panes[side].path;
  if (!cur) return toast('Open a folder first', 'error');
  const name = prompt('New folder name:');
  if (!name) return;
  try {
    await apiFetch(paneApiPrefix(side) + '/mkdir', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: cur + '/' + name }),
    });
    toast(`Created folder “${name}”`);
    loadPane(side, cur, { restoreScroll: true });
  } catch (err) {
    toast(`Couldn’t create folder: ${err.message}`, 'error');
  }
}

export async function createTextFile(side) {
  const cur = state.panes[side].path;
  if (!cur) return toast('Open a folder first', 'error');
  const name = prompt('New note name (e.g. notes.txt):');
  if (!name) return;
  const vpath = cur + '/' + name;
  try {
    await apiFetch(paneApiPrefix(side) + '/text', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: vpath, text: '' }),
    });
    await loadPane(side, cur, { restoreScroll: true });
    openEditor(side, { path: vpath, name });
  } catch (err) {
    toast(`Couldn’t create note: ${err.message}`, 'error');
  }
}

export async function renameEntry(side, entry) {
  const next = prompt('Rename to:', entry.name);
  if (!next || next === entry.name) return;
  try {
    await apiFetch(paneApiPrefix(side) + '/rename', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: entry.path, new_name: next }),
    });
    toast(`Renamed to “${next}”`);
    loadPane(side, state.panes[side].path, { restoreScroll: true });
  } catch (err) {
    toast(`Couldn’t rename “${entry.name}”: ${err.message}`, 'error');
  }
}

export async function deleteSingleEntry(side, entry) {
  const permanently = side === 'mac' && state.allowPermanentDelete;
  const msg = permanently
    ? `Delete “${entry.name}” permanently? This cannot be undone.`
    : `Move “${entry.name}” to Trash?`;
  if (!confirm(msg)) return;
  try {
    await apiFetch(paneApiPrefix(side) + '/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: entry.path, to_trash: true }),
    });
    toast(permanently ? `Deleted “${entry.name}”` : `Moved “${entry.name}” to Trash`);
    loadPane(side, state.panes[side].path, { restoreScroll: true });
  } catch (err) {
    toast(`Couldn’t delete “${entry.name}”: ${err.message}`, 'error');
  }
}

export async function deleteSelected(side) {
  const paths = Array.from(state.panes[side].selected);
  if (!paths.length) return;
  const permanently = side === 'mac' && state.allowPermanentDelete;
  const label = `${paths.length} selected item${paths.length === 1 ? '' : 's'}`;
  const msg = permanently
    ? `Delete ${label} permanently? This cannot be undone.`
    : `Move ${label} to Trash?`;
  if (!confirm(msg)) return;
  try {
    for (const p of paths) {
      await apiFetch(paneApiPrefix(side) + '/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: p, to_trash: true }),
      });
    }
    toast(permanently ? `Deleted ${label}` : `Moved ${label} to Trash`);
    loadPane(side, state.panes[side].path, { restoreScroll: true });
  } catch (err) {
    toast(`Delete failed: ${err.message}`, 'error');
  }
}

export async function moveEntriesToFolder(side, srcPaths, dstDir) {
  if (!srcPaths || !srcPaths.length || !dstDir) return;
  const folderName = dstDir.split('/').filter(Boolean).pop() || dstDir;
  let moved = 0;
  try {
    for (const src of srcPaths) {
      const name = src.split('/').filter(Boolean).pop();
      if (!name) continue;
      const dst = `${dstDir}/${name}`;
      if (src === dst) continue;
      await apiFetch(paneApiPrefix(side) + '/move', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ src, dst, overwrite: false }),
      });
      moved++;
    }
    if (moved) {
      toast(`Moved ${moved} item${moved === 1 ? '' : 's'} to “${folderName}”`);
      loadPane(side, state.panes[side].path, { restoreScroll: true });
    }
  } catch (err) {
    toast(`Move failed: ${err.message}`, 'error');
  }
}

export async function downloadSelectedPhone() {
  const paths = Array.from(state.panes.phone.selected);
  if (!paths.length) return;
  let count = 0;
  for (const p of paths) {
    const entry = state.panes.phone.entries.find((e) => e.path === p);
    if (entry && entry.is_dir) continue;
    try {
      await downloadFileWithAuth('phone', p, entry ? entry.name : p.split('/').pop());
      count++;
    } catch (err) {
      toast(`Download failed: ${err.message}`, 'error');
    }
  }
  if (!count) toast('Select files (not folders) to download', 'error');
}

const UPLOAD_CONCURRENCY = 4;
let _uploadHideTimer = null;
let _uploadDismissBound = false;

function _ensureUploadTrayDismiss() {
  if (_uploadDismissBound) return;
  const btn = $('btnDismissUploadTray');
  if (!btn) return;
  _uploadDismissBound = true;
  btn.onclick = () => {
    if (_uploadHideTimer) {
      clearTimeout(_uploadHideTimer);
      _uploadHideTimer = null;
    }
    const tray = $('uploadTray');
    if (tray) tray.classList.add('hidden');
  };
}

function _renderUploadTray(items, folderName) {
  const tray = $('uploadTray');
  const titleEl = $('uploadTrayTitle');
  const sumEl = $('uploadTraySummary');
  const fillEl = $('uploadTrayOverallFill');
  const listEl = $('uploadTrayList');
  if (!tray || !listEl) return;
  _ensureUploadTrayDismiss();
  tray.classList.remove('hidden');

  const totalBytes = items.reduce((acc, it) => acc + it.total, 0);
  const loadedBytes = items.reduce(
    (acc, it) => acc + (it.status === 'done' ? it.total : it.status === 'uploading' ? it.loaded : 0),
    0
  );
  const doneCount = items.filter((it) => it.status === 'done').length;
  const errCount = items.filter((it) => it.status === 'error').length;
  const finished = doneCount + errCount === items.length;
  const overallPct =
    totalBytes > 0
      ? Math.min(100, Math.round((loadedBytes / totalBytes) * 100))
      : items.length > 0
        ? Math.round((doneCount / items.length) * 100)
        : 0;

  if (titleEl) {
    if (!finished) {
      titleEl.textContent = `Sharing ${doneCount + 1 > items.length ? items.length : doneCount + 1} of ${items.length} to “${folderName}”`;
    } else if (errCount > 0) {
      titleEl.textContent = `${doneCount} shared, ${errCount} failed`;
    } else {
      titleEl.textContent = `Shared ${doneCount} file${doneCount === 1 ? '' : 's'} to “${folderName}”`;
    }
  }
  if (sumEl) sumEl.textContent = `${overallPct}%`;
  if (fillEl) fillEl.style.width = `${overallPct}%`;

  listEl.innerHTML = '';
  for (const it of items) {
    const pct =
      it.status === 'done'
        ? 100
        : it.total > 0
          ? Math.min(100, Math.round((it.loaded / it.total) * 100))
          : 0;
    const statusText =
      it.status === 'done'
        ? `Done · ${formatBytes(it.total)}`
        : it.status === 'error'
          ? it.error || 'Failed'
          : it.status === 'uploading'
            ? `${pct}% · ${formatBytes(it.loaded)} / ${formatBytes(it.total)}`
            : `Queued · ${formatBytes(it.total)}`;
    const row = document.createElement('div');
    row.className = 'upload-row';
    const cls = it.status === 'done' ? ' done' : it.status === 'error' ? ' error' : it.status === 'uploading' ? ' uploading' : '';
    row.innerHTML =
      `<div class="upload-row-top">` +
      `<span class="upload-row-name">${escapeHtml(it.name)}</span>` +
      `<span class="upload-row-pct${cls}">${escapeHtml(statusText)}</span>` +
      `</div>` +
      `<div class="upload-progress-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}">` +
      `<div class="upload-progress-fill${cls}" style="width:${pct}%"></div>` +
      `</div>`;
    listEl.appendChild(row);
  }
}

function _uploadSingleFileXhr(url, fileObj, relPath, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', url, true);
    if (state.token) xhr.setRequestHeader('Authorization', 'Bearer ' + state.token);
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable) onProgress(ev.loaded, ev.total);
    };
    xhr.onload = () => {
      if (xhr.status === 401) {
        if (hooks.onAuthRequired) hooks.onAuthRequired();
        reject(new Error('Authentication required'));
        return;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve();
        return;
      }
      let errMsg = xhr.statusText || `HTTP ${xhr.status}`;
      try {
        const j = JSON.parse(xhr.responseText || '{}');
        errMsg = j.message || j.error || errMsg;
      } catch (_) {}
      reject(new Error(errMsg));
    };
    xhr.onerror = () => reject(new Error('Network error'));
    const fd = new FormData();
    fd.append('relpath', relPath);
    fd.append('file', fileObj, fileObj.name);
    xhr.send(fd);
  });
}

export async function uploadFilesToPane(side, fileList, overrideDir = null) {
  const dir = overrideDir !== null ? overrideDir : state.panes[side].path;
  if (!dir) return toast('Open a folder first before uploading', 'error');
  if (side === 'mac' && state.role === 'peer' && state.peerReadonly) {
    return toast(`${hostLabel()} is View Only — uploads are disabled`, 'error');
  }
  if (side === 'phone' && !state.selectedPeerId) {
    return toast('Link a phone first before uploading', 'error');
  }
  if (!fileList || !fileList.length) return;

  if (_uploadHideTimer) {
    clearTimeout(_uploadHideTimer);
    _uploadHideTimer = null;
  }

  const files = Array.from(fileList);
  const folderName = dir.split('/').filter(Boolean).pop() || dir;
  const uploadUrl = API_BASE + paneApiPrefix(side) + '/upload?dir=' + encodeURIComponent(dir);
  const items = files.map((f) => ({
    file: f,
    name: f.webkitRelativePath || f.name,
    relPath: f.webkitRelativePath || f.name,
    total: Number(f.size || 0),
    loaded: 0,
    status: 'queued',
    error: '',
  }));

  let rafPaint = null;
  const schedulePaint = (immediate = false) => {
    if (immediate) {
      if (rafPaint) {
        cancelAnimationFrame(rafPaint);
        rafPaint = null;
      }
      _renderUploadTray(items, folderName);
      return;
    }
    if (rafPaint) return;
    rafPaint = requestAnimationFrame(() => {
      rafPaint = null;
      _renderUploadTray(items, folderName);
    });
  };
  schedulePaint(true);

  let nextIdx = 0;
  const worker = async () => {
    while (nextIdx < items.length) {
      const idx = nextIdx++;
      const it = items[idx];
      it.status = 'uploading';
      schedulePaint(true);
      try {
        await _uploadSingleFileXhr(uploadUrl, it.file, it.relPath, (loaded, total) => {
          it.loaded = it.total > 0 && total > 0
            ? Math.min(it.total, Math.round((loaded / total) * it.total))
            : loaded;
          schedulePaint(false);
        });
        it.loaded = it.total;
        it.status = 'done';
      } catch (err) {
        it.status = 'error';
        it.error = err.message || 'Failed';
      }
      schedulePaint(true);
    }
  };

  const poolSize = Math.min(UPLOAD_CONCURRENCY, items.length);
  await Promise.all(Array.from({ length: poolSize }, () => worker()));

  const doneCount = items.filter((it) => it.status === 'done').length;
  const errCount = items.filter((it) => it.status === 'error').length;
  if (errCount > 0) {
    toast(`Uploaded ${doneCount}/${items.length} (${errCount} failed)`, 'error');
  } else {
    _uploadHideTimer = setTimeout(() => {
      _uploadHideTimer = null;
      const tray = $('uploadTray');
      if (tray) tray.classList.add('hidden');
    }, 4500);
  }
  if (doneCount > 0) {
    loadPane(side, state.panes[side].path, { restoreScroll: true });
  }
}

export async function transferBetweenPanes(fromSide, toSide, moveMode, opts = {}) {
  if (!state.selectedPeerId) return toast('Link a phone first', 'error');
  const srcPaths = Array.isArray(opts.srcPaths) ? opts.srcPaths : Array.from(state.panes[fromSide].selected);
  let dstDir = opts.dstDir !== undefined ? opts.dstDir : state.panes[toSide].path;
  if (!srcPaths.length) return;
  if (!dstDir) {
    if (toSide === 'phone') dstDir = 'inbox';
    else return toast('Open a destination folder on the other side', 'error');
  }

  const srcDevice = fromSide === 'mac' ? 'mac' : state.selectedPeerId;
  const dstDevice = toSide === 'mac' ? 'mac' : state.selectedPeerId;
  const targetLabel = toSide === 'mac' ? hostLabel() : 'Phone';
  const countLabel = srcPaths.length === 1 ? `“${srcPaths[0].split('/').pop()}”` : `${srcPaths.length} items`;
  toast(`${moveMode ? 'Moving' : 'Sending'} ${countLabel} to ${targetLabel}…`);
  try {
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
    toast(`${moveMode ? 'Moved' : 'Sent'} ${countLabel} to ${targetLabel}`);
    if (moveMode || state.panes[fromSide].selected.size > 0) {
      loadPane(fromSide, state.panes[fromSide].path, { restoreScroll: true });
    }
    loadPane(toSide, state.panes[toSide].path, { restoreScroll: true });
  } catch (err) {
    toast(`Transfer failed: ${err.message}`, 'error');
  }
}

export async function downloadZipMac() {
  const paths = Array.from(state.panes.mac.selected);
  if (!paths.length) return;
  try {
    const resp = await apiFetch('/api/mac/fs/zip', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ paths }),
    });
    const blob = await resp.blob();
    triggerBrowserDownload('noborders-bundle.zip', blob);
    toast('ZIP download started');
  } catch (err) {
    toast(`ZIP download failed: ${err.message}`, 'error');
  }
}

export async function openEditor(side, entry, triggerEl = null) {
  try {
    const res = await apiFetch(paneApiPrefix(side) + '/text?path=' + encodeURIComponent(entry.path));
    state.editorTarget = { side, path: entry.path };
    $('editorTitle').textContent = entry.name;
    $('editorPath').textContent = `${side === 'mac' ? hostLabel() : 'Phone'}: ${entry.path}`;
    $('editorTextarea').value = res.text || '';
    openModalFrom('editorModal', triggerEl, 'modal_editor');
  } catch (err) {
    toast(`Couldn’t open “${entry.name}”: ${err.message}`, 'error');
  }
}

export async function saveEditor() {
  if (!state.editorTarget) return;
  const btn = $('btnSaveEditor');
  const { side, path } = state.editorTarget;
  btn.disabled = true;
  try {
    await apiFetch(paneApiPrefix(side) + '/text', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path, text: $('editorTextarea').value }),
    });
    pulseConfirmButton(btn, 'Saved');
    toast('Saved ' + path.split('/').pop());
    loadPane(side, state.panes[side].path, { restoreScroll: true });
  } catch (err) {
    toast(`Save failed: ${err.message}`, 'error');
  } finally {
    btn.disabled = false;
  }
}

function updatePreviewNavUi() {
  const prevBtn = $('btnPreviewPrev');
  const nextBtn = $('btnPreviewNext');
  const counter = $('previewCounter');
  if (!activePreviewNav || activePreviewNav.items.length <= 1) {
    if (prevBtn) prevBtn.classList.add('hidden');
    if (nextBtn) nextBtn.classList.add('hidden');
    if (counter) counter.classList.add('hidden');
    return;
  }
  const { items, index } = activePreviewNav;
  if (prevBtn) {
    prevBtn.classList.remove('hidden');
    prevBtn.disabled = index <= 0;
  }
  if (nextBtn) {
    nextBtn.classList.remove('hidden');
    nextBtn.disabled = index >= items.length - 1;
  }
  if (counter) {
    counter.textContent = `${index + 1} / ${items.length}`;
    counter.classList.remove('hidden');
  }
}

export function stepPreview(delta) {
  if (!activePreviewNav) return;
  const nextIdx = activePreviewNav.index + delta;
  if (nextIdx < 0 || nextIdx >= activePreviewNav.items.length) return;
  activePreviewNav.index = nextIdx;
  const nextEntry = activePreviewNav.items[nextIdx];
  openPreview(activePreviewNav.side, nextEntry, null, { keepNav: true });
}

function parseCsvRows(text, maxRows = 200) {
  const lines = String(text || '').split(/\r?\n/).filter((l, i, arr) => i < arr.length - 1 || l.length > 0).slice(0, maxRows);
  return lines.map((line) => {
    const out = [];
    let cur = '';
    let inQuotes = false;
    for (let i = 0; i < line.length; i++) {
      const ch = line[i];
      if (ch === '"' && line[i + 1] === '"' && inQuotes) { cur += '"'; i++; }
      else if (ch === '"') inQuotes = !inQuotes;
      else if (ch === ',' && !inQuotes) { out.push(cur); cur = ''; }
      else cur += ch;
    }
    out.push(cur);
    return out;
  });
}

function renderMetadataPreviewCard(stage, side, entry) {
  const card = document.createElement('div');
  card.className = 'preview-meta-card';
  const typeLabel = formatFileType(entry.name, entry.mime);
  card.innerHTML =
    `<div class="preview-meta-ico" aria-hidden="true">${fileSvgIcon(entry)}</div>` +
    `<h4 class="preview-meta-title">${escapeHtml(entry.name)}</h4>` +
    `<dl class="preview-meta-grid">` +
    `<dt>Type</dt><dd>${escapeHtml(typeLabel)}</dd>` +
    `<dt>Size</dt><dd>${escapeHtml(formatBytes(entry.size))} (${escapeHtml(Number(entry.size || 0).toLocaleString())} B)</dd>` +
    `<dt>Modified</dt><dd>${escapeHtml(formatTime(entry.mtime) || '—')}</dd>` +
    `<dt>MIME</dt><dd>${escapeHtml(entry.mime || 'application/octet-stream')}</dd>` +
    `<dt>Path</dt><dd>${escapeHtml(entry.path)}</dd>` +
    `</dl>` +
    `<button class="btn btn-sm btn-brown" type="button" data-act="dl">Download File</button>`;
  card.querySelector('[data-act="dl"]').onclick = () =>
    downloadFileWithAuth(side, entry.path, entry.name).catch((err) => toast('Download failed: ' + err.message, 'error'));
  stage.appendChild(card);
}

export function openPreview(side, entry, triggerEl = null, opts = {}) {
  const m = entry.mime || '';
  const isMedia = NoBordersPlayer.isMediaName(entry.name, m);

  // On desktop, play video & audio straight inside the sleek Media Player side drawer beside Clipboard
  if (isMedia && window.innerWidth > 900 && !opts.forceModal) {
    playQueueItem(side, entry);
    return;
  }

  revokePreviewBlobUrls();
  $('previewTitle').textContent = entry.name;
  const dlLink = $('previewDownloadLink');
  dlLink.href = '#';
  dlLink.setAttribute('download', entry.name);
  dlLink.onclick = (e) => {
    e.preventDefault();
    downloadFileWithAuth(side, entry.path, entry.name).catch((err) =>
      toast('Download failed: ' + err.message, 'error')
    );
  };

  const editBtn = $('btnPreviewEdit');
  const canMutate = !(side === 'mac' && state.role === 'peer' && state.peerReadonly);
  if (editBtn) {
    const showEdit = Boolean(entry.editable && canMutate);
    editBtn.classList.toggle('hidden', !showEdit);
    editBtn.onclick = showEdit
      ? () => {
          closePreviewModal();
          openEditor(side, entry, editBtn);
        }
      : null;
  }

  const stage = $('previewStage');
  const modalEl = $('previewModal').querySelector('.modal');
  NoBordersPlayer.destroy();
  stage.innerHTML = '';
  stage.classList.remove('nbp-stage-active');
  if (modalEl) modalEl.classList.remove('nbp-modal-wide');

  if (isMedia) {
    activePreviewNav = null;
    updatePreviewNavUi();
    stage.classList.add('nbp-stage-active');
    if (modalEl) modalEl.classList.add('nbp-modal-wide');
    const entries = (state.panes[side] && state.panes[side].entries) || [];
    const playable = entries.filter((it) => !it.is_dir && NoBordersPlayer.isMediaName(it.name, it.mime || ''));
    const activePeer = state.peers.find((p) => p.peer_id === state.selectedPeerId);
    const sourceLabel = side === 'mac' ? hostLabel() : (activePeer && activePeer.name) || 'Phone';
    const isSafari = /^((?!chrome|android).)*safari/i.test(navigator.userAgent);
    const mediaSide = side === 'mac' ? 'mac' : 'peer';
    const peerId = mediaSide === 'peer' ? state.selectedPeerId : '';
    const items = (playable.length ? playable : [entry]).map((it) => {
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
        onDownload: () => downloadFileWithAuth(side, it.path, it.name),
      };
    });
    const startIndex = Math.max(0, items.findIndex((it) => it.resumeKey === `${side}:${entry.path}`));
    NoBordersPlayer.mount(stage, { items, startIndex });
    if (!opts.keepNav) openModalFrom('previewModal', triggerEl, 'modal_preview');
    return;
  }

  if (!opts.keepNav) {
    const entries = (state.panes[side] && state.panes[side].entries) || [];
    const navItems = entries.filter(isStaticPreviewable);
    const idx = navItems.findIndex((it) => it.path === entry.path);
    activePreviewNav = navItems.length > 1 && idx >= 0 ? { side, items: navItems, index: idx } : null;
  }
  updatePreviewNavUi();

  if (isHeicEntry(entry)) {
    const img = document.createElement('img');
    img.alt = entry.name;
    stage.appendChild(img);
    fetchAuthBlobUrl(thumbUrl(side, entry.path, '', 1400))
      .then((blobUrl) => {
        if (!img.isConnected) { URL.revokeObjectURL(blobUrl); return; }
        previewBlobUrls.push(blobUrl);
        img.src = blobUrl;
      })
      .catch(() => {
        if (stage.isConnected) { stage.innerHTML = ''; renderMetadataPreviewCard(stage, side, entry); }
      });
  } else if (m.startsWith('image/') || isSvgEntry(entry)) {
    const img = document.createElement('img');
    img.alt = entry.name;
    stage.appendChild(img);
    fetchAuthBlobUrl(fileUrl(side, entry.path, false))
      .then((blobUrl) => {
        if (!img.isConnected) { URL.revokeObjectURL(blobUrl); return; }
        previewBlobUrls.push(blobUrl);
        img.src = blobUrl;
      })
      .catch(() => {
        if (stage.isConnected) { stage.innerHTML = ''; renderMetadataPreviewCard(stage, side, entry); }
      });
  } else if (m === 'application/pdf' || isPdfEntry(entry)) {
    const frame = document.createElement('iframe');
    frame.title = entry.name;
    stage.appendChild(frame);
    fetchAuthBlobUrl(fileUrl(side, entry.path, false))
      .then((blobUrl) => {
        if (!frame.isConnected) { URL.revokeObjectURL(blobUrl); return; }
        previewBlobUrls.push(blobUrl);
        frame.src = blobUrl;
      })
      .catch(() => {
        if (stage.isConnected) { stage.innerHTML = ''; renderMetadataPreviewCard(stage, side, entry); }
      });
  } else if (isOfficeDocEntry(entry)) {
    const wrap = document.createElement('div');
    wrap.className = 'preview-doc-wrap';
    stage.appendChild(wrap);
    if (entry.has_thumb) {
      const img = document.createElement('img');
      img.alt = entry.name;
      wrap.appendChild(img);
      fetchAuthBlobUrl(thumbUrl(side, entry.path, '', 1200))
        .then((blobUrl) => {
          if (!img.isConnected) { URL.revokeObjectURL(blobUrl); return; }
          previewBlobUrls.push(blobUrl);
          img.src = blobUrl;
        })
        .catch(() => {
          img.remove();
          if (wrap.isConnected && !wrap.children.length) renderMetadataPreviewCard(wrap, side, entry);
        });
    } else {
      renderMetadataPreviewCard(wrap, side, entry);
    }
  } else if (isTextPreviewable(entry)) {
    const pre = document.createElement('pre');
    pre.className = 'preview-text-box';
    pre.textContent = 'Loading preview…';
    stage.appendChild(pre);
    apiFetch(paneApiPrefix(side) + '/text?path=' + encodeURIComponent(entry.path))
      .then((res) => {
        if (!stage.isConnected) return;
        const text = String(res.text || '');
        if (/\.csv$/i.test(entry.name || '')) {
          const rows = parseCsvRows(text, 200);
          if (rows.length) {
            const wrap = document.createElement('div');
            wrap.className = 'preview-table-wrap';
            const head = rows[0].map((c) => `<th>${escapeHtml(c)}</th>`).join('');
            const body = rows.slice(1).map((r) => `<tr>${r.map((c) => `<td>${escapeHtml(c)}</td>`).join('')}</tr>`).join('');
            wrap.innerHTML = `<table class="preview-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
            stage.innerHTML = '';
            stage.appendChild(wrap);
            return;
          }
        }
        if (/\.json$/i.test(entry.name || '')) {
          try {
            pre.textContent = JSON.stringify(JSON.parse(text), null, 2);
            return;
          } catch (_) {}
        }
        pre.textContent = text || '(Empty file)';
      })
      .catch(() => {
        if (stage.isConnected) { stage.innerHTML = ''; renderMetadataPreviewCard(stage, side, entry); }
      });
  } else if (isArchiveEntry(entry) && side === 'mac') {
    const card = document.createElement('div');
    card.className = 'preview-archive-card';
    card.innerHTML = `<div class="preview-archive-head"><span>Archive contents</span><span class="muted">Loading…</span></div><div class="preview-archive-list"></div>`;
    stage.appendChild(card);
    apiFetch('/api/mac/fs/preview?path=' + encodeURIComponent(entry.path))
      .then((data) => {
        if (!card.isConnected) return;
        const headSpan = card.querySelector('.preview-archive-head .muted');
        headSpan.textContent = `${data.total} item${data.total === 1 ? '' : 's'}${data.truncated ? ' (first 120 shown)' : ''}`;
        const list = card.querySelector('.preview-archive-list');
        list.innerHTML = (data.entries || [])
          .map(
            (it) =>
              `<div class="preview-archive-row"><span class="preview-archive-name">${it.is_dir ? '📁 ' : ''}${escapeHtml(it.name)}</span><span class="muted">${it.is_dir ? '' : escapeHtml(formatBytes(it.size))}</span></div>`
          )
          .join('') || '<div class="muted small" style="padding:12px;">Empty archive</div>';
      })
      .catch(() => {
        if (stage.isConnected) { stage.innerHTML = ''; renderMetadataPreviewCard(stage, side, entry); }
      });
  } else {
    renderMetadataPreviewCard(stage, side, entry);
  }
  if (!opts.keepNav) openModalFrom('previewModal', triggerEl, 'modal_preview');
}

export function closePreviewModal() {
  NoBordersPlayer.destroy();
  revokePreviewBlobUrls();
  activePreviewNav = null;
  updatePreviewNavUi();
  const stage = $('previewStage');
  const modalEl = $('previewModal').querySelector('.modal');
  stage.innerHTML = '';
  stage.classList.remove('nbp-stage-active');
  if (modalEl) modalEl.classList.remove('nbp-modal-wide');
  closeModal('previewModal');
}

function clearSelection(side) {
  state.panes[side].selected.clear();
  const listEl = $(side === 'mac' ? 'listMac' : 'listPhone');
  if (listEl) {
    listEl.querySelectorAll('.file-row.selected').forEach((r) => r.classList.remove('selected'));
    listEl.querySelectorAll('input[type="checkbox"]').forEach((c) => {
      c.checked = false;
    });
  }
  updateSelectionBadge(side);
}

function bindAddMenu(btnId, menuId) {
  const btn = $(btnId);
  const menu = $(menuId);
  if (!btn || !menu) return;
  wireMenuKeyboard(menu);
  btn.onclick = (e) => {
    e.stopPropagation();
    const wasHidden = menu.classList.contains('hidden');
    closeAllMenus();
    if (wasHidden) {
      menu.classList.remove('hidden');
      menu.style.transformOrigin = 'top right';
      if (prefersReducedMotion()) menu.style.animation = 'none';
      btn.setAttribute('aria-expanded', 'true');
      activeMenuTrigger = btn;
      const first = menu.querySelector('[role="menuitem"]');
      if (first) first.focus();
    }
  };
  menu.onclick = (e) => e.stopPropagation();
}

function bindSearchInput(side) {
  const input = $(side === 'mac' ? 'searchMac' : 'searchPhone');
  const clearBtn = $(side === 'mac' ? 'clearSearchMac' : 'clearSearchPhone');
  if (!input) return;
  input.onkeydown = (e) => {
    if (e.key === 'Enter') {
      if (searchTimers[side]) clearTimeout(searchTimers[side]);
      searchPane(side, input.value);
    } else if (e.key === 'Escape' && input.value) {
      e.stopPropagation();
      input.value = '';
      if (searchTimers[side]) clearTimeout(searchTimers[side]);
      searchPane(side, '');
    }
  };
  input.oninput = () => {
    updateSearchClearBtn(side);
    if (searchTimers[side]) clearTimeout(searchTimers[side]);
    searchTimers[side] = setTimeout(() => {
      searchPane(side, input.value);
    }, 220);
  };
  if (clearBtn) {
    clearBtn.onclick = () => {
      input.value = '';
      input.focus();
      if (searchTimers[side]) clearTimeout(searchTimers[side]);
      searchPane(side, '');
    };
  }
}

export function bindExplorerEvents() {
  bindAddMenu('macBtnAdd', 'macAddMenu');
  bindAddMenu('phoneBtnAdd', 'phoneAddMenu');
  bindSearchInput('mac');
  bindSearchInput('phone');

  document.addEventListener('click', () => closeAllMenus());
  window.addEventListener('resize', () => closeAllMenus());
  ['dropMac', 'dropPhone'].forEach((id) => {
    const el = $(id);
    if (el) el.addEventListener('scroll', () => closeAllMenus(), { passive: true });
  });

  $('btnMountFinder').onclick = async () => {
    if (!state.selectedPeerId) return toast('Link a phone first', 'error');
    const fm = fileManagerName();
    try {
      const res = await apiFetch('/api/finder/mount', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ device_id: state.selectedPeerId, open: true }),
      });
      if (res.mounted_path) pulseConfirmButton($('btnMountFinder'), 'Opened');
      toast(res.mounted_path ? `Opened in ${fm}` : res.instructions);
      if (hooks.refreshPeers) hooks.refreshPeers();
    } catch (err) {
      toast(`${fm} error: ` + err.message, 'error');
    }
  };

  $('peerSelect').onchange = (e) => {
    state.selectedPeerId = e.target.value;
    state.panes.phone.path = '';
    updateFinderStatusUi();
    loadPane('phone', '');
  };

  $('macBtnRefresh').onclick = () => loadPane('mac', state.panes.mac.path, { restoreScroll: true });
  ['mac', 'phone'].forEach((side) => {
    syncViewModeBtn(side);
    const btn = $(side === 'mac' ? 'macBtnViewMode' : 'phoneBtnViewMode');
    if (btn) {
      btn.onclick = () => {
        viewModes[side] = viewModes[side] === 'grid' ? 'list' : 'grid';
        try {
          localStorage.setItem(`nb_view_mode_${side}`, viewModes[side]);
        } catch (_) {}
        syncViewModeBtn(side);
      };
    }
  });
  if ($('btnPreviewPrev')) $('btnPreviewPrev').onclick = () => stepPreview(-1);
  if ($('btnPreviewNext')) $('btnPreviewNext').onclick = () => stepPreview(1);
  $('macBtnMkdir').onclick = () => {
    closeAllMenus();
    createFolder('mac');
  };
  $('macBtnNewFile').onclick = () => {
    closeAllMenus();
    createTextFile('mac');
  };
  $('macBtnDelete').onclick = () => deleteSelected('mac');
  if ($('macBtnZip')) $('macBtnZip').onclick = downloadZipMac;
  $('macSelClear').onclick = () => clearSelection('mac');
  $('macUploadFiles').onchange = async (e) => {
    closeAllMenus();
    await uploadFilesToPane('mac', e.target.files);
    e.target.value = '';
  };
  $('macUploadFolder').onchange = async (e) => {
    closeAllMenus();
    await uploadFilesToPane('mac', e.target.files);
    e.target.value = '';
  };

  $('phoneBtnRefresh').onclick = () => loadPane('phone', state.panes.phone.path, { restoreScroll: true });
  $('phoneBtnMkdir').onclick = () => {
    closeAllMenus();
    createFolder('phone');
  };
  $('phoneBtnNewFile').onclick = () => {
    closeAllMenus();
    createTextFile('phone');
  };
  $('phoneBtnDelete').onclick = () => deleteSelected('phone');
  if ($('phoneBtnDownload')) $('phoneBtnDownload').onclick = downloadSelectedPhone;
  $('phoneSelClear').onclick = () => clearSelection('phone');
  $('phoneUploadFiles').onchange = async (e) => {
    closeAllMenus();
    await uploadFilesToPane('phone', e.target.files);
    e.target.value = '';
  };
  $('phoneUploadFolder').onchange = async (e) => {
    closeAllMenus();
    await uploadFilesToPane('phone', e.target.files);
    e.target.value = '';
  };

  document.addEventListener('dragend', () => endInternalDrag());

  ['mac', 'phone'].forEach((side) => {
    const dz = $(side === 'mac' ? 'dropMac' : 'dropPhone');
    dz.addEventListener('dragover', (e) => {
      if (isInternalDragEvent(e)) return;
      if (isExternalFileDrag(e)) {
        const readOnlyHost = side === 'mac' && state.role === 'peer' && state.peerReadonly;
        const noPhone = side === 'phone' && !state.selectedPeerId;
        const atRoot = !state.panes[side].path;
        const label = side === 'mac' ? hostLabel() : 'Phone';
        e.preventDefault();
        if (noPhone) {
          showDropOverlay(side, 'Link a phone first to share files', true);
        } else if (readOnlyHost) {
          showDropOverlay(side, `${label} is View Only`, true);
        } else if (atRoot) {
          showDropOverlay(side, `Drop onto a ${label} folder (or open one first)`, true);
        } else {
          const folderName = state.panes[side].path.split('/').filter(Boolean).pop() || label;
          showDropOverlay(side, `Drop files to upload → ${folderName}`, false);
        }
      }
    });
    dz.addEventListener('dragleave', (e) => {
      if (e.relatedTarget && dz.contains(e.relatedTarget)) return;
      dz.classList.remove('drag-over', 'drag-over-warn');
      const wrap = dz.querySelector('.drop-overlay-wrap');
      if (wrap) wrap.remove();
    });
    dz.addEventListener('drop', (e) => {
      if (isInternalDragEvent(e)) {
        endInternalDrag();
        return;
      }
      clearDragOverlays();
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
        e.preventDefault();
        uploadFilesToPane(side, e.dataTransfer.files);
      }
    });
  });

  $('btnSaveEditor').onclick = saveEditor;
  $('btnCloseEditor').onclick = () => closeModal('editorModal');
  $('btnClosePreview').onclick = closePreviewModal;
}
