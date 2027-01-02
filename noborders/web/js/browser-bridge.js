'use strict';

import {
  $,
  API_BASE,
  IS_RELAY,
  apiFetch,
  base64ToBytes,
  bytesToBase64,
  clientIdentityPayload,
  decryptE2eeV2Envelope,
  defaultDeviceLabel,
  deriveE2eeV2SessionKey,
  deriveStaticSharedKeyBytes,
  detectedPlatform,
  encryptE2eeV2Envelope,
  escapeHtml,
  formatBytes,
  getOrCreateWebCryptoIdentity,
  getSavedClientDeviceName,
  guessMimeByName,
  hasWebCrypto,
  hooks,
  hostLabel,
  isBrowserPathAllowed,
  isEditableMime,
  isImageExt,
  isRootVisibleByPolicy,
  normalizePath,
  state,
  storageKey,
  toast,
  triggerBrowserDownload,
} from './api.js';
import { applyPeerAccessUi, renderEntries } from './explorer.js';

export function browserRoots() {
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

export function visibleBrowserRoots() {
  return browserRoots().filter((r) => isRootVisibleByPolicy(r.root_id || r.path, state.browserAccessPolicy));
}

export async function resolveWritableHandle(vpath, createParents = false) {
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

export function findBrowserFile(vpath) {
  const norm = normalizePath(vpath);
  return state.sharedFiles.get(norm) || state.inboxFiles.get(norm) || null;
}

export function assertBrowserAllowed(vpath, isWrite = false) {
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

export async function handleBrowserStorageRpc(method, params) {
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
          entries.push({
            name,
            path: vp,
            is_dir: true,
            size: 0,
            mtime: Date.now() / 1000,
            mime: 'inode/directory',
            ext: '',
            has_thumb: false,
            editable: false,
          });
        } else {
          const f = await handle.getFile();
          const mime = f.type || guessMimeByName(name);
          entries.push({
            name,
            path: vp,
            is_dir: false,
            size: f.size,
            mtime: f.lastModified / 1000,
            mime,
            ext: '',
            has_thumb: isImageExt(name),
            editable: isEditableMime(name, mime, f.size),
          });
        }
      }
      entries.sort((a, b) => (a.is_dir === b.is_dir ? a.name.localeCompare(b.name) : a.is_dir ? -1 : 1));
      return { path: norm, name: norm.split('/').pop(), entries };
    }

    const map = rootId === 'inbox' ? state.inboxFiles : state.sharedFiles;
    const prefix = norm + '/';
    const seenDirs = new Set();
    const entries = [];

    for (const d of state.sharedDirs) {
      if (d.startsWith(prefix)) {
        const rest = d.slice(prefix.length);
        const first = rest.split('/')[0];
        const vp = `${norm}/${first}`;
        if (first && !seenDirs.has(first) && isBrowserPathAllowed(vp)) {
          seenDirs.add(first);
          entries.push({
            name: first,
            path: vp,
            is_dir: true,
            size: 0,
            mtime: Date.now() / 1000,
            mime: 'inode/directory',
            ext: '',
            has_thumb: false,
            editable: false,
          });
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
          entries.push({
            name: folder,
            path: dvp,
            is_dir: true,
            size: 0,
            mtime: item.mtime,
            mime: 'inode/directory',
            ext: '',
            has_thumb: false,
            editable: false,
          });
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
        return {
          name: res.leaf,
          path: norm,
          is_dir: true,
          size: 0,
          mtime: Date.now() / 1000,
          mime: 'inode/directory',
          has_thumb: false,
          editable: false,
        };
      } catch (_) {
        const fh = await res.dir.getFileHandle(res.leaf);
        const f = await fh.getFile();
        const mime = f.type || guessMimeByName(f.name);
        return {
          name: f.name,
          path: norm,
          is_dir: false,
          size: f.size,
          mtime: f.lastModified / 1000,
          mime,
          has_thumb: isImageExt(f.name),
          editable: isEditableMime(f.name, mime, f.size),
        };
      }
    }
    const item = findBrowserFile(norm);
    if (item) {
      return {
        name: item.name,
        path: norm,
        is_dir: false,
        size: item.size,
        mtime: item.mtime,
        mime: item.mime,
        has_thumb: isImageExt(item.name),
        editable: isEditableMime(item.name, item.mime, item.size),
      };
    }
    const prefix = norm + '/';
    if (
      state.sharedDirs.has(norm) ||
      Array.from(state.sharedFiles.keys()).some((k) => k.startsWith(prefix)) ||
      Array.from(state.inboxFiles.keys()).some((k) => k.startsWith(prefix))
    ) {
      return {
        name: norm.split('/').pop(),
        path: norm,
        is_dir: true,
        size: 0,
        mtime: Date.now() / 1000,
        mime: 'inode/directory',
        has_thumb: false,
        editable: false,
      };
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
      if (!item) {
        const e = new Error('File not found');
        e.status = 404;
        throw e;
      }
      blob = item.file || item.blob;
    }
    const slice = blob.slice(offset, offset + length);
    const bytes = new Uint8Array(await slice.arrayBuffer());
    const eof = offset + bytes.length >= blob.size;
    recordSharedReadProgress(norm, offset + bytes.length, blob.size, eof);
    return {
      path: norm,
      offset,
      length: bytes.length,
      total_size: blob.size,
      eof,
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
      if (!item) {
        const e = new Error('File not found');
        e.status = 404;
        throw e;
      }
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
      if (!item) {
        const e = new Error('Image not found');
        e.status = 404;
        throw e;
      }
      blob = item.file || item.blob;
    }
    const bmp = await createImageBitmap(blob);
    try {
      const max = Number(params.max_size || 320);
      const scale = Math.min(max / bmp.width, max / bmp.height, 1);
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(bmp.width * scale));
      canvas.height = Math.max(1, Math.round(bmp.height * scale));
      canvas.getContext('2d').drawImage(bmp, 0, 0, canvas.width, canvas.height);
      const jpgBlob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.8));
      const bytes = new Uint8Array(await jpgBlob.arrayBuffer());
      return { data_b64: bytesToBase64(bytes), mime: 'image/jpeg' };
    } finally {
      bmp.close();
    }
  }

  if (method === 'fs.write_chunk') {
    const norm = normalizePath(params.path || '');
    assertBrowserAllowed(norm, true);
    return withWriteLock(norm, async () => {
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
        if (!state.writeBuffers.has(norm) && state.writeBuffers.size >= 64) {
          const err = new Error('Too many concurrent writes');
          err.status = 429;
          throw err;
        }
        state.writeBuffers.set(norm, []);
      }
    state.writeBuffers.get(norm).push(bytes);

    const totalExpected = params.total_size;
    const isComplete =
      params.eof === true ||
      (typeof totalExpected === 'number' && Number(params.offset || 0) + bytes.length >= totalExpected) ||
      params.eof === undefined;
    if (isComplete) {
      const chunks = state.writeBuffers.get(norm) || [bytes];
      state.writeBuffers.delete(norm);
      const name = norm.split('/').pop() || 'file';
      const mime = guessMimeByName(name);
      const blob = new Blob(chunks, { type: mime });
      const inboxPath = norm.startsWith('inbox/') ? norm : `inbox/${norm.replace(/^shared\//, '')}`;
      const prevInbox = state.inboxFiles.get(inboxPath);
      if (prevInbox && prevInbox.url) {
        try { URL.revokeObjectURL(prevInbox.url); } catch (_) {}
      }
      const url = URL.createObjectURL(blob);
      state.inboxFiles.set(inboxPath, {
        blob,
        name,
        path: inboxPath,
        size: blob.size,
        mtime: Date.now() / 1000,
        mime,
        url,
      });
      renderLocalShareLists();
      triggerBrowserDownload(name, blob);
      notifyBrowserFilesChanged();
      toast(`Received from ${hostLabel()}: ` + name);
      return { name, path: inboxPath, is_dir: false, size: blob.size, mtime: Date.now() / 1000, mime };
    }
    return {
      name: norm.split('/').pop(),
      path: norm,
      is_dir: false,
      size: 0,
      mtime: Date.now() / 1000,
      mime: 'application/octet-stream',
    };
    });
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
      return {
        name: res.leaf,
        path: norm,
        is_dir: false,
        size: bytes.length,
        mtime: Date.now() / 1000,
        mime: 'text/plain',
        editable: true,
      };
    }
    const name = norm.split('/').pop() || 'note.txt';
    const blob = new Blob([bytes], { type: 'text/plain' });
    const inboxPath = norm.startsWith('inbox/') ? norm : `inbox/${norm.replace(/^shared\//, '')}`;
    const prevInbox = state.inboxFiles.get(inboxPath);
    if (prevInbox && prevInbox.url) {
      try { URL.revokeObjectURL(prevInbox.url); } catch (_) {}
    }
    const url = URL.createObjectURL(blob);
    state.inboxFiles.set(inboxPath, {
      blob,
      name,
      path: inboxPath,
      size: blob.size,
      mtime: Date.now() / 1000,
      mime: 'text/plain',
      url,
    });
    renderLocalShareLists();
    triggerBrowserDownload(name, blob);
    notifyBrowserFilesChanged();
    return {
      name,
      path: inboxPath,
      is_dir: false,
      size: blob.size,
      mtime: Date.now() / 1000,
      mime: 'text/plain',
      editable: true,
    };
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
    notifyBrowserFilesChanged();
    return { name: norm.split('/').pop(), path: norm, is_dir: true, size: 0, mtime: Date.now() / 1000, mime: 'inode/directory' };
  }

  if (method === 'fs.delete') {
    const norm = normalizePath(params.path || '');
    assertBrowserAllowed(norm, true);
    const rootId = norm.split('/')[0];
    if (state.writableDirHandles.has(rootId)) {
      if (norm === rootId) {
        const e = new Error('Cannot delete root folder');
        e.status = 403;
        throw e;
      }
      const res = await resolveWritableHandle(norm, false);
      if (res) {
        await res.dir.removeEntry(res.leaf, { recursive: true });
      }
      notifyBrowserFilesChanged();
      return { deleted: norm };
    }
    const prefix = norm + '/';
    for (const [k, item] of Array.from(state.inboxFiles.entries())) {
      if (k === norm || k.startsWith(prefix)) {
        if (item && item.url) {
          try { URL.revokeObjectURL(item.url); } catch (_) {}
        }
        state.inboxFiles.delete(k);
      }
    }
    for (const k of Array.from(state.sharedFiles.keys())) {
      if (k === norm || k.startsWith(prefix)) state.sharedFiles.delete(k);
    }
    for (const d of Array.from(state.sharedDirs)) {
      if (d === norm || d.startsWith(prefix)) state.sharedDirs.delete(d);
    }
    state.writeBuffers.delete(norm);
    renderLocalShareLists();
    notifyBrowserFilesChanged();
    return { deleted: norm };
  }

  if (method === 'fs.search') {
    const q = String(params.query || '').toLowerCase().trim();
    const out = [];
    if (q) {
      for (const item of [...state.sharedFiles.values(), ...state.inboxFiles.values()]) {
        if (item.name.toLowerCase().includes(q) && isBrowserPathAllowed(item.path)) {
          out.push({
            name: item.name,
            path: item.path,
            is_dir: false,
            size: item.size,
            mtime: item.mtime,
            mime: item.mime,
            has_thumb: isImageExt(item.name),
          });
        }
      }
    }
    return { entries: out };
  }

  const e = new Error('Unsupported in browser mode: ' + method);
  e.status = 400;
  throw e;
}

let _bridgeConnecting = false;
let _bridgeAuthed = false;
let _bridgeSendMsg = null;
let _bridgeReconnectTimer = null;
let _bridgePingSeq = 0;
const _bridgePingPending = new Map();
const _writeLocks = new Map();
const _sharedProgress = new Map();
let _progressPaintTimer = null;

function withWriteLock(normPath, fn) {
  const prev = _writeLocks.get(normPath) || Promise.resolve();
  const next = prev.then(fn, fn);
  _writeLocks.set(
    normPath,
    next.finally(() => {
      if (_writeLocks.get(normPath) === next) _writeLocks.delete(normPath);
    })
  );
  return next;
}

function recordSharedReadProgress(normPath, endOffset, totalSize, eof) {
  if (!state.sharedFiles.has(normPath)) return;
  const total = Math.max(0, Number(totalSize || 0));
  const prev = _sharedProgress.get(normPath) || { transferred: 0, total, pct: 0, status: 'ready' };
  const transferred = total > 0 ? Math.min(total, Math.max(prev.transferred, Number(endOffset || 0))) : 0;
  const isDone = Boolean(eof) || (total > 0 && transferred >= total);
  const pct = total > 0 ? Math.min(100, Math.round((transferred / total) * 100)) : isDone ? 100 : 0;
  _sharedProgress.set(normPath, {
    transferred,
    total,
    pct: isDone ? 100 : pct,
    status: isDone ? 'done' : 'sharing',
  });
  scheduleShareProgressPaint(isDone);
}

function scheduleShareProgressPaint(immediate = false) {
  if (immediate) {
    if (_progressPaintTimer) {
      clearTimeout(_progressPaintTimer);
      _progressPaintTimer = null;
    }
    paintShareProgressInPlace();
    return;
  }
  if (_progressPaintTimer) return;
  _progressPaintTimer = setTimeout(() => {
    _progressPaintTimer = null;
    paintShareProgressInPlace();
  }, 80);
}

function formatShareProgressLabel(info, fallbackSize) {
  if (!info || info.status === 'ready') return formatBytes(fallbackSize);
  if (info.status === 'done') return `Shared · ${formatBytes(info.total || fallbackSize)}`;
  return `${info.pct}% · ${formatBytes(info.transferred)} / ${formatBytes(info.total || fallbackSize)}`;
}

function paintShareProgressInPlace() {
  const sharedList = $('localSharedList');
  if (!sharedList) return;
  let activeCount = 0;
  for (const row of sharedList.querySelectorAll('.share-item[data-share-path]')) {
    const vp = row.dataset.sharePath;
    const item = state.sharedFiles.get(vp);
    const info = _sharedProgress.get(vp);
    if (!item || !info) continue;
    if (info.status === 'sharing') activeCount++;
    const metaEl = row.querySelector('.share-item-meta');
    const fillEl = row.querySelector('.share-progress-fill');
    const trackEl = row.querySelector('.share-progress-track');
    if (metaEl) {
      metaEl.textContent = formatShareProgressLabel(info, item.size);
      metaEl.className = 'share-item-meta' + (info.status === 'done' ? ' done' : info.status === 'sharing' ? ' sharing' : '');
    }
    if (fillEl) {
      fillEl.style.width = `${info.pct}%`;
      fillEl.classList.toggle('done', info.status === 'done');
    }
    if (trackEl) trackEl.setAttribute('aria-valuenow', String(info.pct));
  }
  const badge = $('shareActiveBadge');
  if (badge) {
    badge.textContent = activeCount > 0 ? `${activeCount} sending` : '';
    badge.classList.toggle('hidden', activeCount === 0);
  }
}

function clearBridgeReconnectTimer() {
  if (_bridgeReconnectTimer) {
    clearTimeout(_bridgeReconnectTimer);
    _bridgeReconnectTimer = null;
  }
}

export function notifyBrowserFilesChanged() {
  if (!_bridgeAuthed || !_bridgeSendMsg || !state.peerWs || state.peerWs.readyState !== 1) return;
  try {
    _bridgeSendMsg({ type: 'notify', method: 'peer.files_changed', params: {} }).catch(() => {});
  } catch (_) {}
}

function probeOrReconnectBridge() {
  if (!state.token || state.role !== 'peer') return;
  const ws = state.peerWs;
  if (!ws || ws.readyState > 1) {
    clearBridgeReconnectTimer();
    connectPhonePeerBridge();
    return;
  }
  if (!_bridgeAuthed || !_bridgeSendMsg || ws.readyState !== 1) return;
  const pingId = 'ping_' + (++_bridgePingSeq);
  const timer = setTimeout(() => {
    _bridgePingPending.delete(pingId);
    if (state.peerWs === ws) {
      try {
        ws.close();
      } catch (_) {}
    }
  }, 4000);
  _bridgePingPending.set(pingId, timer);
  _bridgeSendMsg({ type: 'req', id: pingId, method: 'peer.ping', params: {} }).catch(() => {
    clearTimeout(timer);
    _bridgePingPending.delete(pingId);
    if (state.peerWs === ws) {
      try {
        ws.close();
      } catch (_) {}
    }
  });
}

export function connectPhonePeerBridge() {
  if (!state.token || state.role !== 'peer') return;
  if (_bridgeConnecting || (state.peerWs && state.peerWs.readyState <= 1)) return;
  clearBridgeReconnectTimer();
  _bridgeConnecting = true;
  _openPhonePeerBridge().finally(() => {
    _bridgeConnecting = false;
  });
}

async function _openPhonePeerBridge() {
  if (!state.token || state.role !== 'peer') return;
  if (state.peerWs && state.peerWs.readyState <= 1) return;

  let useE2ee = false;
  let webIdent = null;
  let ephPair = null;
  let ephPubB64 = '';

  if (hasWebCrypto()) {
    try {
      webIdent = await getOrCreateWebCryptoIdentity();
      if (!state.macPubB64) {
        try {
          const info = await apiFetch('/api/network/status');
          if (info && info.pairing && info.pairing.mac_pub_b64) {
            state.macPubB64 = info.pairing.mac_pub_b64;
          }
          if (info && info.mac_id && !state.macId) state.macId = info.mac_id;
        } catch (_) {}
      }
      if (webIdent && state.macPubB64) {
        ephPair = await window.crypto.subtle.generateKey(
          { name: 'ECDH', namedCurve: 'P-256' },
          true,
          ['deriveBits']
        );
        const ephSpki = await window.crypto.subtle.exportKey('spki', ephPair.publicKey);
        ephPubB64 = bytesToBase64(new Uint8Array(ephSpki));
        useE2ee = true;
      }
    } catch (_) {
      useE2ee = false;
    }
  }

  if (!state.token || state.role !== 'peer') return;

  if (IS_RELAY && !useE2ee) {
    const mobileBadge = $('mobileBridgeBadge');
    if (mobileBadge) {
      mobileBadge.textContent = 'E2EE Required';
      mobileBadge.className = 'pill share-ready-pill warn';
    }
    const statusText = $('bridgeStatusText');
    if (statusText) {
      statusText.textContent = 'Secure encryption (WebCrypto + host key) is required over relay.';
    }
    return;
  }

  if (location.protocol === 'https:' && !useE2ee) {
    return;
  }

  const wsProto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const wsUrl = `${wsProto}//${location.host}${API_BASE}/ws/peer`;
  const ws = new WebSocket(wsUrl);
  state.peerWs = ws;
  let authed = false;
  let e2eeActive = false;
  let sessionKey = null;
  let sendSeq = 0;
  let recvSeq = 0;
  let recvChain = Promise.resolve();
  let sendChain = Promise.resolve();

  const setBadge = (text, ok) => {
    $('bridgePill').textContent = text;
    $('bridgePill').classList.toggle('hidden', !ok);
    const mobileBadge = $('mobileBridgeBadge');
    if (mobileBadge) {
      mobileBadge.textContent = ok ? 'Ready' : text;
      mobileBadge.className = ok ? 'pill share-ready-pill' : 'pill share-ready-pill warn';
    }
    const dot = $('connectedStatusDot');
    if (dot) dot.classList.toggle('reconnecting', !ok);
    if (hooks.updateConnectedHero) hooks.updateConnectedHero();
    const statusText = $('bridgeStatusText');
    if (statusText) {
      statusText.textContent = ok ? '' : `Reconnecting to ${hostLabel()}…`;
    }
  };

  const sendBridgeMsg = (payload) => {
    sendChain = sendChain.then(async () => {
      if (ws.readyState !== 1) return;
      if (e2eeActive && sessionKey) {
        sendSeq += 1;
        const env = await encryptE2eeV2Envelope(sessionKey, payload, sendSeq, 'p2h');
        ws.send(JSON.stringify(env));
      } else {
        ws.send(JSON.stringify(payload));
      }
    });
    return sendChain;
  };
  _bridgeSendMsg = sendBridgeMsg;

  ws.onopen = () => {
    const ident = clientIdentityPayload();
    const authPayload = {
      type: 'peer_auth',
      token: state.token,
      e2ee: useE2ee,
      device_info: {
        platform: ident.platform,
        device_name: ident.device_name,
        device_model: ident.device_model,
        client_type: 'web',
        device_fingerprint: ident.device_fingerprint,
        browser_bridge: true,
      },
    };
    if (useE2ee && ephPubB64) {
      authPayload.ephemeral_pub_b64 = ephPubB64;
    }
    ws.send(JSON.stringify(authPayload));
  };

  ws.onmessage = (ev) => {
    recvChain = recvChain.then(async () => {
      try {
        let msg = JSON.parse(ev.data);
        if (!authed) {
          if (msg.type === 'peer_auth_ok') {
            if (IS_RELAY || useE2ee || msg.e2ee === true) {
              if (!useE2ee || !msg.e2ee || msg.e2ee_v !== 2 || !msg.ephemeral_pub_b64) {
                ws.close(4003, 'E2EE v2 required');
                return;
              }
              const staticShared = await deriveStaticSharedKeyBytes(
                webIdent.ecdhPrivateKey,
                state.macPubB64
              );
              const macId = msg.mac_id || state.macId || '';
              const peerId = msg.peer_id || state.peerId || '';
              if (peerId) state.peerId = peerId;
              sessionKey = await deriveE2eeV2SessionKey(
                staticShared,
                ephPair.privateKey,
                msg.ephemeral_pub_b64,
                macId,
                peerId
              );
              e2eeActive = true;
              sendSeq = 0;
              recvSeq = 0;
            }
            authed = true;
            _bridgeAuthed = true;
            const pol = msg.access_policy && typeof msg.access_policy === 'object' ? msg.access_policy : null;
            state.peerReadonly =
              pol && typeof pol.readonly === 'boolean'
                ? pol.readonly
                : typeof msg.readonly === 'boolean'
                  ? msg.readonly
                  : true;
            applyPeerAccessUi();
            setBadge(state.peerReadonly ? 'View Only' : 'Phone Linked', true);
            if (state.sharedFiles.size > 0 || state.writableDirHandles.size > 0) {
              notifyBrowserFilesChanged();
            }
          } else if (msg.type === 'peer_auth_error') {
            const errCode = String(msg.error || '');
            if (errCode === 'unauthorized' || errCode === 'revoked') {
              try {
                localStorage.removeItem(storageKey('session'));
                localStorage.removeItem(storageKey('token'));
              } catch (_) {}
              ws.close(4003, 'Unauthorized');
              if (hooks.enterUnpairedState) hooks.enterUnpairedState();
              if (hooks.showPairModal) hooks.showPairModal(false);
            } else {
              ws.close(4003, 'Auth rejected');
            }
          } else {
            ws.close();
          }
          return;
        }

        if (e2eeActive) {
          if (!msg || typeof msg !== 'object' || msg.e2ee !== 2) {
            ws.close(4003, 'Plaintext rejected');
            return;
          }
          const dec = await decryptE2eeV2Envelope(sessionKey, msg, recvSeq, 'h2p');
          recvSeq = dec.seq;
          msg = dec.payload;
        }

        if (msg.type === 'res' && msg.id && _bridgePingPending.has(msg.id)) {
          clearTimeout(_bridgePingPending.get(msg.id));
          _bridgePingPending.delete(msg.id);
          return;
        }
        if (msg.type === 'notify' && msg.method === 'peer.access_changed') {
          const params = msg.params || {};
          const pol = params.access_policy && typeof params.access_policy === 'object' ? params.access_policy : null;
          state.peerReadonly =
            pol && typeof pol.readonly === 'boolean'
              ? pol.readonly
              : typeof params.readonly === 'boolean'
                ? params.readonly
                : true;
          applyPeerAccessUi();
          setBadge(state.peerReadonly ? 'View Only' : 'Phone Linked', true);
          toast(state.peerReadonly ? 'View-only mode turned on' : 'Full file access turned on');
          renderEntries('mac');
          return;
        }
        if (msg.type === 'notify' && msg.method === 'peer.unlinked') {
          toast('Device unlinked');
          localStorage.removeItem(storageKey('session'));
          ws.close();
          if (hooks.enterUnpairedState) hooks.enterUnpairedState();
          if (hooks.showPairModal) hooks.showPairModal(false);
          return;
        }
        if (msg.type === 'req') {
          // Dispatch concurrently after ordered E2EE decryption so multiple files share in parallel.
          const reqId = msg.id;
          const reqMethod = msg.method;
          const reqParams = msg.params || {};
          void (async () => {
            try {
              const res = await handleBrowserStorageRpc(reqMethod, reqParams);
              await sendBridgeMsg({ type: 'res', id: reqId, result: res });
            } catch (err) {
              await sendBridgeMsg({
                type: 'res',
                id: reqId,
                error: { code: 'storage_error', status: err.status || 400, message: err.message || 'Error' },
              });
            }
          })();
        } else if (msg.type === 'notify' && msg.method === 'clipboard.changed') {
          const entry = msg.params && msg.params.entry;
          if (entry && entry.text) toast('Clipboard from ' + (entry.source_name || 'Mac'));
        }
      } catch (_) {
        if (e2eeActive) {
          try {
            ws.close(4003, 'Invalid encrypted frame');
          } catch (_) {}
        }
      }
    });
  };

  ws.onclose = (ev) => {
    for (const t of _bridgePingPending.values()) clearTimeout(t);
    _bridgePingPending.clear();
    if (state.peerWs === ws) {
      _bridgeAuthed = false;
      _bridgeSendMsg = null;
      state.peerWs = null;
      state.writeBuffers.clear();
    }
    if (ev && (ev.code === 4001 || ev.code === 4003)) {
      setBadge('Disconnected', false);
      clearBridgeReconnectTimer();
      return;
    }
    setBadge('Reconnecting…', false);
    clearBridgeReconnectTimer();
    _bridgeReconnectTimer = setTimeout(() => {
      _bridgeReconnectTimer = null;
      if (state.token && state.role === 'peer') connectPhonePeerBridge();
    }, 3000);
  };
}

export function addPickedPhoneFiles(fileList) {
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
    _sharedProgress.set(vp, { transferred: 0, total: f.size, pct: 0, status: 'ready' });
    count++;
  }
  renderLocalShareLists();
  toast(`Shared ${count} item(s) to ${hostLabel()} — keep this tab open while browsing`);
  if (state.role === 'peer') {
    if (state.peerWs && state.peerWs.readyState === 1 && _bridgeAuthed) {
      notifyBrowserFilesChanged();
    } else {
      connectPhonePeerBridge();
    }
  }
}

export function renderLocalShareLists() {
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
      const info = _sharedProgress.get(item.path) || { transferred: 0, total: item.size, pct: 0, status: 'ready' };
      const statusCls = info.status === 'done' ? ' done' : info.status === 'sharing' ? ' sharing' : '';
      const row = document.createElement('div');
      row.className = 'share-item';
      row.dataset.sharePath = item.path;
      row.innerHTML =
        `<div class="share-item-top">` +
        `<span class="share-item-name">${escapeHtml(item.path.replace(/^shared\//, ''))}</span>` +
        `<span class="share-item-meta${statusCls}">${escapeHtml(formatShareProgressLabel(info, item.size))}</span>` +
        `</div>` +
        `<div class="share-progress-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${info.pct}">` +
        `<div class="share-progress-fill${info.status === 'done' ? ' done' : ''}" style="width:${info.pct}%"></div>` +
        `</div>`;
      sharedList.appendChild(row);
    }
  }
  paintShareProgressInPlace();

  const inboxItems = Array.from(state.inboxFiles.values());
  $('inboxCountLabel').textContent = String(inboxItems.length);
  inboxList.innerHTML = '';
  if (!inboxItems.length) {
    inboxList.innerHTML = '<div class="muted small">No files received yet</div>';
  } else {
    for (const item of inboxItems) {
      const row = document.createElement('div');
      row.className = 'share-item inbox-row';
      row.innerHTML = `<span class="share-item-name">${escapeHtml(item.name)} (${escapeHtml(formatBytes(item.size))})</span>
          <a class="icon-btn" href="${escapeHtml(item.url)}" download="${escapeHtml(item.name)}">Save</a>`;
      inboxList.appendChild(row);
    }
  }
}

export function bindBrowserBridgeEvents() {
  $('inputSharePhoneFiles').onchange = (e) => {
    addPickedPhoneFiles(e.target.files);
    e.target.value = '';
  };

  $('btnClearShared').onclick = () => {
    state.sharedFiles.clear();
    state.sharedDirs.clear();
    state.writableDirHandles.clear();
    _sharedProgress.clear();
    renderLocalShareLists();
    notifyBrowserFilesChanged();
    toast('Cleared shared files');
  };

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') probeOrReconnectBridge();
  });
  window.addEventListener('pageshow', probeOrReconnectBridge);
  window.addEventListener('online', probeOrReconnectBridge);
}
