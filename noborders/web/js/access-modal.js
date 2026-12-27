'use strict';

import {
  $,
  apiFetch,
  closeModal,
  getPeerAccessPolicy,
  hooks,
  hostLabel,
  isPathAllowedByPolicy,
  normalizeAccessPolicy,
  normalizePath,
  openModalFrom,
  policySummaryText,
  recordRecentOption,
  saveBrowserAccessPolicy,
  state,
  toast,
} from './api.js';
import { browserRoots } from './browser-bridge.js';

let activeAccessCtx = null;

export function openAccessModal(opts) {
  const normalized = normalizeAccessPolicy(opts.policy, true);
  const initialReadonly = typeof opts.readonly === 'boolean' ? opts.readonly : normalized.readonly;
  const draft = {
    allowed_roots: Array.isArray(normalized.allowed_roots) ? [...normalized.allowed_roots] : null,
    allowed_paths: Array.isArray(normalized.allowed_paths) ? [...normalized.allowed_paths] : null,
    denied_paths: Array.isArray(normalized.denied_paths) ? [...normalized.denied_paths] : [],
  };
  const ctx = {
    draft,
    readonly: Boolean(initialReadonly),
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
    $('btnAccessFull').setAttribute('aria-pressed', String(!ctx.readonly));
    $('btnAccessViewOnly').setAttribute('aria-pressed', String(ctx.readonly));
    $('btnAccessFull').classList.toggle('btn-brown', !ctx.readonly);
    $('btnAccessViewOnly').classList.toggle('btn-brown', ctx.readonly);
  };
  syncRoBtns();
  $('btnAccessFull').onclick = () => {
    ctx.readonly = false;
    syncRoBtns();
  };
  $('btnAccessViewOnly').onclick = () => {
    ctx.readonly = true;
    syncRoBtns();
  };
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

  const ensureChildren = async (path) => {
    if (ctx.cache.has(path)) return ctx.cache.get(path);
    const list = await ctx.loadChildren(path);
    ctx.cache.set(path, list || []);
    return list || [];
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
        if (ctx.draft.allowed_paths) {
          ctx.draft.allowed_paths = ctx.draft.allowed_paths.filter((a) => a !== clean && !a.startsWith(clean + '/'));
        }
      } else {
        if (!ctx.draft.allowed_roots.includes(clean)) ctx.draft.allowed_roots.push(clean);
        ctx.draft.denied_paths = ctx.draft.denied_paths.filter((d) => d !== clean && !d.startsWith(clean + '/'));
      }
    } else if (allowed) {
      if (!ctx.draft.denied_paths.includes(clean)) ctx.draft.denied_paths.push(clean);
      ctx.draft.denied_paths = ctx.draft.denied_paths.filter((d) => d === clean || !d.startsWith(clean + '/'));
      if (ctx.draft.allowed_paths) {
        ctx.draft.allowed_paths = ctx.draft.allowed_paths.filter((a) => a !== clean && !a.startsWith(clean + '/'));
      }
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
      const vp = normalizePath(isRoot ? entry.root_id || entry.path : entry.path);
      const isDir = Boolean(entry.is_dir || isRoot);
      const allowed = isPathAllowedByPolicy(vp, ctx.draft);
      const hasDeniedChild = isDir && allowed && ctx.draft.denied_paths.some((d) => normalizePath(d).startsWith(vp + '/'));
      const mark = hasDeniedChild ? '◐' : allowed ? '☑' : '☐';
      const row = document.createElement('div');
      row.className = 'access-node' + (allowed ? '' : ' blocked');
      row.style.paddingLeft = 6 + depth * 18 + 'px';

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

export async function loadMacAccessChildren(path) {
  if (!path) {
    const res = await apiFetch('/api/mac/fs/roots');
    return res.roots || [];
  }
  const res = await apiFetch('/api/mac/fs/list?path=' + encodeURIComponent(path));
  return res.entries || [];
}

export async function loadBrowserAccessChildren(path) {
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
    } catch (_) {
      return [];
    }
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
      if (!seen.has(folder)) {
        seen.add(folder);
        out.push({ name: folder, path: `${norm}/${folder}`, is_dir: true });
      }
    } else {
      out.push({ name: item.name, path: vp, is_dir: false });
    }
  }
  return out;
}

export function openPeerAccessModal(peer, triggerEl) {
  const currentPolicy = getPeerAccessPolicy(peer);
  openAccessModal({
    title: `Access for ${peer.name}`,
    subtitle: 'Control which folders & files this device can view or edit',
    policy: currentPolicy,
    readonly: currentPolicy.readonly,
    showReadonly: true,
    showApplyExisting: false,
    triggerEl,
    loadChildren: loadMacAccessChildren,
    onSave: async (pol, readonly) => {
      const canonicalPolicy = normalizeAccessPolicy({ ...pol, readonly: Boolean(readonly) }, true);
      await apiFetch('/api/peers/' + encodeURIComponent(peer.peer_id) + '/access', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          access_policy: canonicalPolicy,
          ...canonicalPolicy,
        }),
      });
      recordRecentOption('Device Access Control');
      toast(`${peer.name}: ${policySummaryText(canonicalPolicy, canonicalPolicy.readonly)}`);
      if (hooks.refreshPeers) await hooks.refreshPeers();
      if (hooks.loadNetworkInfo) hooks.loadNetworkInfo();
    },
  });
}

export function openDefaultAccessModal(triggerEl) {
  const currentPolicy = normalizeAccessPolicy(state.defaultAccessPolicy, true);
  openAccessModal({
    title: 'Default Access for New Devices',
    subtitle: 'Applies to newly paired devices (optionally apply to existing)',
    policy: currentPolicy,
    readonly: currentPolicy.readonly,
    showReadonly: true,
    showApplyExisting: true,
    triggerEl,
    loadChildren: loadMacAccessChildren,
    onSave: async (pol, defaultRo, applyExisting) => {
      const canonicalPolicy = normalizeAccessPolicy({ ...pol, readonly: Boolean(defaultRo) }, true);
      const res = await apiFetch('/api/access/default', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          default_access_policy: canonicalPolicy,
          access_policy: canonicalPolicy,
          ...canonicalPolicy,
          apply_to_existing: applyExisting,
        }),
      });
      const nextPolicy = res.default_access_policy || res.access_policy || canonicalPolicy;
      state.defaultAccessPolicy = normalizeAccessPolicy(nextPolicy, true);
      recordRecentOption('Default Device Access');
      toast('Default device access updated');
      if (hooks.updateSettingsSummaries) hooks.updateSettingsSummaries();
      if (hooks.refreshPeers) await hooks.refreshPeers();
    },
  });
}

export function openBrowserAccessModal(triggerEl) {
  const currentPolicy = normalizeAccessPolicy(state.browserAccessPolicy, true);
  openAccessModal({
    title: 'Host Access to My Shared Items',
    subtitle: `Choose which shared folders & files ${hostLabel()} can read or edit`,
    policy: currentPolicy,
    readonly: currentPolicy.readonly,
    showReadonly: true,
    showApplyExisting: false,
    triggerEl,
    loadChildren: loadBrowserAccessChildren,
    onSave: async (pol, ro) => {
      const canonicalPolicy = normalizeAccessPolicy({ ...pol, readonly: Boolean(ro) }, true);
      saveBrowserAccessPolicy(canonicalPolicy);
      recordRecentOption('Shared File Access');
      toast(`Host access: ${policySummaryText(canonicalPolicy, canonicalPolicy.readonly)}`);
      if (hooks.updateSettingsSummaries) hooks.updateSettingsSummaries();
    },
  });
}

export function bindAccessModalEvents() {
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
}
