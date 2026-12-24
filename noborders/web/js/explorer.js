'use strict';

import {
  $,
  API_BASE,
  api,
  apiFetch,
  closeModal,
  downloadFileWithAuth,
  escapeHtml,
  fetchAuthBlobUrl,
  fileHlsUrl,
  fileUrl,
  formatBytes,
  formatTime,
  guessMimeByName,
  hooks,
  hostLabel,
  markFreqInstant,
  openModalFrom,
  pulseConfirmButton,
  state,
  thumbUrl,
  toast,
  triggerBrowserDownload,
} from './api.js';
import NoBordersPlayer from '../player.js';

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

export function applyPeerAccessUi() {
  const restricted = state.role === 'peer' && state.peerReadonly;
  const hideOrShow = (el, hide) => {
    if (el) el.classList.toggle('hidden', hide);
  };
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

export function renderEmptyPhoneState() {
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
  if (moreBtn) moreBtn.onclick = () => hooks.showPairModal && hooks.showPairModal(true, moreBtn);
}

export async function loadPane(side, vpath) {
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

export async function searchPane(side, query) {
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

export function renderBreadcrumbs(side) {
  const container = $(side === 'mac' ? 'crumbMac' : 'crumbPhone');
  const pState = state.panes[side];
  container.innerHTML = '';

  const rootBtn = document.createElement('button');
  rootBtn.className = 'crumb' + (pState.path === '' ? ' current' : '');
  rootBtn.textContent = side === 'mac' ? state.macName || 'Device Drives' : 'Phone Storage';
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

export function fileSvgIcon(entry) {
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

export function updateSelectionBadge(side) {
  const count = state.panes[side].selected.size;
  const pill = $(side === 'mac' ? 'selCountMac' : 'selCountPhone');
  pill.textContent = `${count} selected`;
  pill.classList.toggle('hidden', count === 0);
  const bar = $(side === 'mac' ? 'selActionsMac' : 'selActionsPhone');
  if (bar) bar.classList.toggle('hidden', count === 0);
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

function enqueueThumbLoad(thumb, img, apiPath, pState, fallbackHtml) {
  if (!pState._thumbQueue) pState._thumbQueue = [];
  if (!pState._thumbActive) pState._thumbActive = 0;
  const runNext = () => {
    while (pState._thumbActive < 6 && pState._thumbQueue.length) {
      const task = pState._thumbQueue.shift();
      task();
    }
  };
  pState._thumbQueue.push(() => {
    if (!img.isConnected) {
      runNext();
      return;
    }
    pState._thumbActive++;
    fetchAuthBlobUrl(apiPath)
      .then((blobUrl) => {
        if (!img.isConnected) {
          URL.revokeObjectURL(blobUrl);
          return;
        }
        pState.thumbBlobUrls.push(blobUrl);
        img.src = blobUrl;
      })
      .catch(() => {
        if (thumb.isConnected) thumb.innerHTML = fallbackHtml;
      })
      .finally(() => {
        pState._thumbActive = Math.max(0, (pState._thumbActive || 1) - 1);
        runNext();
      });
  });
  runNext();
}

export function renderEntries(side) {
  const listEl = $(side === 'mac' ? 'listMac' : 'listPhone');
  const pState = state.panes[side];
  if (Array.isArray(pState.thumbBlobUrls)) {
    for (const u of pState.thumbBlobUrls) {
      try {
        URL.revokeObjectURL(u);
      } catch (_) {}
    }
  }
  pState.thumbBlobUrls = [];
  pState._thumbQueue = [];
  listEl.innerHTML = '';

  if (side === 'phone' && state.selectedPeerId) {
    const peer = state.peers.find((p) => p.peer_id === state.selectedPeerId);
    if (peer && peer.device_info && peer.device_info.browser_bridge && pState.path === '') {
      const banner = document.createElement('div');
      banner.className = 'browser-banner';
      banner.innerHTML =
        `<span>Browser link active · Share files from phone tab</span>` +
        (state.apkAvailable
          ? `<a class="icon-btn" href="${escapeHtml(API_BASE)}/download/NoBorders.apk" download="NoBorders.apk">Get APK</a>`
          : '');
      listEl.appendChild(banner);
    }
  }

  if (!pState.entries.length) {
    const empty = document.createElement('div');
    empty.className = 'empty-state';
    empty.textContent =
      side === 'phone' && pState.path === 'shared'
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
      const fallbackSvg = fileSvgIcon(entry);
      const img = document.createElement('img');
      img.loading = 'lazy';
      img.alt = entry.name;
      img.onerror = () => {
        thumb.innerHTML = fallbackSvg;
      };
      thumb.appendChild(img);
      enqueueThumbLoad(thumb, img, thumbUrl(side, entry.path), pState, fallbackSvg);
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
        bEdit.onclick = (e) => {
          e.stopPropagation();
          openEditor(side, entry, bEdit);
        };
        actions.appendChild(bEdit);
      }
      const bDl = document.createElement('button');
      bDl.type = 'button';
      bDl.className = 'icon-btn';
      bDl.textContent = 'Save';
      bDl.onclick = (e) => {
        e.preventDefault();
        e.stopPropagation();
        downloadFileWithAuth(side, entry.path, entry.name).catch((err) =>
          toast('Download failed: ' + err.message)
        );
      };
      actions.appendChild(bDl);
    }
    if (!entry.is_root && canMutateSide) {
      const bRen = document.createElement('button');
      bRen.className = 'icon-btn';
      bRen.textContent = 'Rename';
      bRen.onclick = (e) => {
        e.stopPropagation();
        renameEntry(side, entry);
      };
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

export function paneApiPrefix(side) {
  return side === 'mac' ? '/api/mac/fs' : `/api/peers/${encodeURIComponent(state.selectedPeerId)}/fs`;
}

export function goUp(side) {
  const cur = state.panes[side].path;
  if (!cur) return;
  const parts = cur.split('/').filter(Boolean);
  parts.pop();
  loadPane(side, parts.join('/'));
}

export async function createFolder(side) {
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

export async function createTextFile(side) {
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

export async function renameEntry(side, entry) {
  const next = prompt('Rename to:', entry.name);
  if (!next || next === entry.name) return;
  await apiFetch(paneApiPrefix(side) + '/rename', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path: entry.path, new_name: next }),
  });
  loadPane(side, state.panes[side].path);
}

export async function deleteSelected(side) {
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

export async function uploadFilesToPane(side, fileList) {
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

export async function transferBetweenPanes(fromSide, toSide, moveMode) {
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

export async function downloadZipMac() {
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

export async function openEditor(side, entry, triggerEl = null) {
  const res = await apiFetch(paneApiPrefix(side) + '/text?path=' + encodeURIComponent(entry.path));
  state.editorTarget = { side, path: entry.path };
  $('editorTitle').textContent = entry.name;
  $('editorPath').textContent = (side === 'mac' ? 'Mac: ' : 'Phone: ') + entry.path;
  $('editorTextarea').value = res.text || '';
  openModalFrom('editorModal', triggerEl, 'modal_editor');
}

export async function saveEditor() {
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

export function openPreview(side, entry, triggerEl = null) {
  revokePreviewBlobUrls();
  $('previewTitle').textContent = entry.name;
  const dlLink = $('previewDownloadLink');
  dlLink.href = '#';
  dlLink.setAttribute('download', entry.name);
  dlLink.onclick = (e) => {
    e.preventDefault();
    downloadFileWithAuth(side, entry.path, entry.name).catch((err) =>
      toast('Download failed: ' + err.message)
    );
  };

  const stage = $('previewStage');
  const modalEl = $('previewModal').querySelector('.modal');
  NoBordersPlayer.destroy();
  stage.innerHTML = '';
  stage.classList.remove('nbp-stage-active');
  if (modalEl) modalEl.classList.remove('nbp-modal-wide');

  const m = entry.mime || '';
  const isMedia = NoBordersPlayer.isMediaName(entry.name, m);
  if (isMedia) {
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
    openModalFrom('previewModal', triggerEl, 'modal_preview');
    return;
  }

  if (m.startsWith('image/')) {
    const img = document.createElement('img');
    img.alt = entry.name;
    stage.appendChild(img);
    fetchAuthBlobUrl(fileUrl(side, entry.path, false))
      .then((blobUrl) => {
        if (!img.isConnected) {
          URL.revokeObjectURL(blobUrl);
          return;
        }
        previewBlobUrls.push(blobUrl);
        img.src = blobUrl;
      })
      .catch((err) => {
        if (stage.isConnected) {
          stage.innerHTML = `<div class="empty-state">Preview failed: ${escapeHtml(err.message)}</div>`;
        }
      });
  } else if (m === 'application/pdf') {
    const frame = document.createElement('iframe');
    stage.appendChild(frame);
    fetchAuthBlobUrl(fileUrl(side, entry.path, false))
      .then((blobUrl) => {
        if (!frame.isConnected) {
          URL.revokeObjectURL(blobUrl);
          return;
        }
        previewBlobUrls.push(blobUrl);
        frame.src = blobUrl;
      })
      .catch((err) => {
        if (stage.isConnected) {
          stage.innerHTML = `<div class="empty-state">Preview failed: ${escapeHtml(err.message)}</div>`;
        }
      });
  } else {
    stage.innerHTML = `<div class="empty-state">Preview not available for <code>${escapeHtml(m)}</code>.<br/><br/>Use Download to save locally.</div>`;
  }
  openModalFrom('previewModal', triggerEl, 'modal_preview');
}

export function closePreviewModal() {
  NoBordersPlayer.destroy();
  revokePreviewBlobUrls();
  const stage = $('previewStage');
  const modalEl = $('previewModal').querySelector('.modal');
  stage.innerHTML = '';
  stage.classList.remove('nbp-stage-active');
  if (modalEl) modalEl.classList.remove('nbp-modal-wide');
  closeModal('previewModal');
}

export function bindExplorerEvents() {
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
      if (hooks.refreshPeers) hooks.refreshPeers();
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
  $('macUploadFiles').onchange = async (e) => {
    await uploadFilesToPane('mac', e.target.files);
    e.target.value = '';
  };
  $('macUploadFolder').onchange = async (e) => {
    await uploadFilesToPane('mac', e.target.files);
    e.target.value = '';
  };
  $('hiddenMac').onchange = (e) => {
    state.panes.mac.includeHidden = e.target.checked;
    loadPane('mac', state.panes.mac.path);
  };
  $('searchMac').onkeydown = (e) => {
    if (e.key === 'Enter') searchPane('mac', e.target.value);
  };

  $('phoneBtnUp').onclick = () => goUp('phone');
  $('phoneBtnRefresh').onclick = () => loadPane('phone', state.panes.phone.path);
  $('phoneBtnMkdir').onclick = () => createFolder('phone');
  $('phoneBtnNewFile').onclick = () => createTextFile('phone');
  $('phoneBtnDelete').onclick = () => deleteSelected('phone');
  $('phoneToMacCopy').onclick = () => transferBetweenPanes('phone', 'mac', false);
  $('phoneToMacMove').onclick = () => transferBetweenPanes('phone', 'mac', true);
  $('phoneUploadFiles').onchange = async (e) => {
    await uploadFilesToPane('phone', e.target.files);
    e.target.value = '';
  };
  $('phoneUploadFolder').onchange = async (e) => {
    await uploadFilesToPane('phone', e.target.files);
    e.target.value = '';
  };
  $('hiddenPhone').onchange = (e) => {
    state.panes.phone.includeHidden = e.target.checked;
    loadPane('phone', state.panes.phone.path);
  };
  $('searchPhone').onkeydown = (e) => {
    if (e.key === 'Enter') searchPane('phone', e.target.value);
  };

  ['mac', 'phone'].forEach((side) => {
    const dz = $(side === 'mac' ? 'dropMac' : 'dropPhone');
    dz.ondragover = (e) => {
      e.preventDefault();
      dz.classList.add('drag-over');
    };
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
}
