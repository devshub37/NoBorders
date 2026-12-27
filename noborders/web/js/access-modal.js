'use strict';

import {
  $,
  apiFetch,
  getPeerAccessPolicy,
  hooks,
  hostLabel,
  isPathAllowedByPolicy,
  normalizeAccessPolicy,
  normalizePath,
  policySummaryText,
  prefersReducedMotion,
  recordRecentOption,
  saveBrowserAccessPolicy,
  state,
  syncModalFocus,
  toast,
} from './api.js';
import { browserRoots } from './browser-bridge.js';

let activeAccessCtx = null;

const ICON_CHEV_RIGHT =
  '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>';
const ICON_CHEV_DOWN =
  '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>';
const ICON_CHK_ON =
  '<svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2zm5.5 14 7-7-1.4-1.4L10.5 14.2 7.9 11.6 6.5 13l4 4z"/></svg>';
const ICON_CHK_PARTIAL =
  '<svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2zm2 8v2h10v-2H7z"/></svg>';
const ICON_CHK_OFF =
  '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="4" y="4" width="16" height="16" rx="3"/></svg>';
const ICON_DRIVE =
  '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M4 6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6zm2 9v3h12v-3H6zm3 1.5a1 1 0 1 0 0 2 1 1 0 0 0 0-2z"/></svg>';
const ICON_FOLDER =
  '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M4 5a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-7.6l-2-2H4z"/></svg>';
const ICON_DOC =
  '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>';

function positionAccessPopover(triggerEl) {
  const pop = $('accessPopover');
  if (!pop) return;
  if (window.innerWidth <= 640 || !triggerEl || !triggerEl.getBoundingClientRect) {
    pop.style.left = '';
    pop.style.top = '';
    pop.style.transformOrigin = 'center center';
    return;
  }
  const rect = triggerEl.getBoundingClientRect();
  const popW = Math.min(410, window.innerWidth - 20);
  pop.style.width = `${popW}px`;
  // Temporarily make measurable
  const popH = Math.min(pop.offsetHeight || 420, window.innerHeight - 24);

  let left = rect.right - popW;
  if (left < 12) left = 12;
  if (left + popW > window.innerWidth - 12) left = window.innerWidth - popW - 12;

  let top = rect.bottom + 8;
  let originY = 'top';
  if (top + popH > window.innerHeight - 12) {
    top = Math.max(12, rect.top - popH - 8);
    originY = 'bottom';
  }
  pop.style.left = `${left}px`;
  pop.style.top = `${top}px`;
  const originX = Math.max(16, Math.min(popW - 16, rect.left + rect.width / 2 - left));
  pop.style.transformOrigin = `${originX}px ${originY}`;
  if (prefersReducedMotion()) pop.style.animation = 'none';
  else pop.style.animation = '';
}

export function closeAccessPopover(restoreFocus = true) {
  const backdrop = $('accessModal');
  if (!backdrop || backdrop.classList.contains('hidden')) return;
  const trigger = activeAccessCtx?.triggerEl || null;
  activeAccessCtx = null;
  backdrop.classList.add('hidden');
  syncModalFocus();
  if (restoreFocus && trigger && trigger.isConnected) {
    try {
      trigger.focus();
    } catch (_) {}
  }
}

export function openAccessModal(opts) {
  const normalized = normalizeAccessPolicy(opts.policy, true);
  const initialReadonly = typeof opts.readonly === 'boolean' ? opts.readonly : normalized.readonly;
  const draft = {
    readonly: Boolean(initialReadonly),
    allowed_roots: Array.isArray(normalized.allowed_roots) ? [...normalized.allowed_roots] : null,
    allowed_paths: Array.isArray(normalized.allowed_paths) ? [...normalized.allowed_paths] : null,
    denied_paths: Array.isArray(normalized.denied_paths) ? [...normalized.denied_paths] : [],
  };
  const ctx = {
    draft,
    readonly: Boolean(initialReadonly),
    expanded: new Set(),
    loading: new Set(),
    cache: new Map(),
    triggerEl: opts.triggerEl || null,
    loadChildren: opts.loadChildren,
    onChange: opts.onChange || opts.onSave,
    onApplyAll: opts.onApplyAll || null,
  };
  activeAccessCtx = ctx;

  $('accessModalTitle').textContent = opts.title || 'Access';
  $('accessReadonlyGroup').classList.toggle('hidden', !opts.showReadonly);
  $('btnApplyAccessExisting').classList.toggle('hidden', !opts.showApplyExisting);
  $('accessTipText').textContent = opts.showApplyExisting
    ? 'Tip: expand folders to allow or block individual files.'
    : 'Expand any folder with ▸ to control individual subfolders and files.';

  const syncSummary = () => {
    const lbl = $('accessSummaryLabel');
    if (lbl) lbl.textContent = policySummaryText(ctx.draft, ctx.readonly);
  };

  const syncRoBtns = () => {
    const fullBtn = $('btnAccessFull');
    const roBtn = $('btnAccessViewOnly');
    fullBtn.setAttribute('aria-pressed', String(!ctx.readonly));
    roBtn.setAttribute('aria-pressed', String(ctx.readonly));
    fullBtn.classList.toggle('btn-brown', !ctx.readonly);
    roBtn.classList.toggle('btn-brown', ctx.readonly);
    syncSummary();
  };

  const commitChange = async () => {
    syncSummary();
    ctx.draft.readonly = Boolean(ctx.readonly);
    if (!ctx.onChange) return;
    try {
      await ctx.onChange({ ...ctx.draft }, Boolean(ctx.readonly), false);
    } catch (err) {
      toast('Couldn’t update access: ' + err.message, 'error');
    }
  };

  syncRoBtns();

  $('btnAccessFull').onclick = async () => {
    if (!ctx.readonly) return;
    ctx.readonly = false;
    syncRoBtns();
    await commitChange();
  };
  $('btnAccessViewOnly').onclick = async () => {
    if (ctx.readonly) return;
    ctx.readonly = true;
    syncRoBtns();
    await commitChange();
  };
  $('btnAccessAllowAll').onclick = async () => {
    ctx.draft = { readonly: ctx.readonly, allowed_roots: null, allowed_paths: null, denied_paths: [] };
    renderAccessTree();
    await commitChange();
  };
  $('btnAccessBlockAll').onclick = async () => {
    ctx.draft = { readonly: ctx.readonly, allowed_roots: [], allowed_paths: [], denied_paths: [] };
    renderAccessTree();
    await commitChange();
  };
  $('btnApplyAccessExisting').onclick = async () => {
    if (!ctx.onApplyAll) return;
    try {
      await ctx.onApplyAll({ ...ctx.draft, readonly: ctx.readonly }, ctx.readonly);
    } catch (err) {
      toast('Couldn’t apply access: ' + err.message, 'error');
    }
  };

  const ensureChildren = async (path) => {
    if (ctx.cache.has(path)) return ctx.cache.get(path);
    const list = await ctx.loadChildren(path);
    ctx.cache.set(path, list || []);
    return list || [];
  };

  const hasDeniedDescendant = (vp) =>
    ctx.draft.denied_paths.some((d) => {
      const dc = normalizePath(d);
      return dc && dc.startsWith(vp + '/');
    });

  const hasAllowedDescendant = (vp) =>
    Array.isArray(ctx.draft.allowed_paths) &&
    ctx.draft.allowed_paths.some((a) => {
      const ac = normalizePath(a);
      return ac && ac.startsWith(vp + '/');
    });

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
    await commitChange();
  };

  const renderAccessTree = async () => {
    const box = $('accessTreeContainer');
    if (!box || activeAccessCtx !== ctx) return;
    box.innerHTML = '';
    const roots = await ensureChildren('');
    if (activeAccessCtx !== ctx) return;
    if (!roots.length) {
      box.innerHTML = '<div class="muted small" style="padding:12px;">No shareable folders available yet.</div>';
      return;
    }
    const appendNode = (entry, depth, isRoot) => {
      const vp = normalizePath(isRoot ? entry.root_id || entry.path : entry.path);
      const isDir = Boolean(entry.is_dir || isRoot);
      const allowed = isPathAllowedByPolicy(vp, ctx.draft);
      const partial = isDir && ((allowed && hasDeniedDescendant(vp)) || (!allowed && hasAllowedDescendant(vp)));
      const row = document.createElement('div');
      row.className = 'access-node' + (allowed ? '' : ' blocked');
      row.setAttribute('role', 'treeitem');
      if (isDir) row.setAttribute('aria-expanded', String(ctx.expanded.has(vp)));
      row.style.paddingLeft = `${6 + depth * 16}px`;

      const exp = document.createElement('button');
      exp.type = 'button';
      exp.className = 'access-exp-btn';
      if (isDir) {
        exp.setAttribute('aria-label', ctx.expanded.has(vp) ? `Collapse ${entry.name || vp}` : `Expand ${entry.name || vp}`);
        if (ctx.loading.has(vp)) {
          exp.innerHTML = '<span class="access-spinner" aria-hidden="true"></span>';
        } else {
          exp.innerHTML = ctx.expanded.has(vp) ? ICON_CHEV_DOWN : ICON_CHEV_RIGHT;
        }
        exp.onclick = async (e) => {
          e.stopPropagation();
          if (ctx.expanded.has(vp)) {
            ctx.expanded.delete(vp);
            renderAccessTree();
            return;
          }
          ctx.expanded.add(vp);
          if (!ctx.cache.has(vp)) {
            ctx.loading.add(vp);
            renderAccessTree();
            try {
              await ensureChildren(vp);
            } finally {
              ctx.loading.delete(vp);
            }
          }
          renderAccessTree();
        };
      } else {
        exp.style.visibility = 'hidden';
        exp.tabIndex = -1;
      }

      const chk = document.createElement('button');
      chk.type = 'button';
      chk.className = 'access-chk-btn' + (partial || allowed ? ' active' : '');
      chk.setAttribute('aria-label', `${allowed ? 'Block' : 'Allow'} ${entry.name || vp}`);
      chk.innerHTML = partial ? ICON_CHK_PARTIAL : allowed ? ICON_CHK_ON : ICON_CHK_OFF;
      chk.onclick = () => toggleNode(vp, isRoot);

      const ico = document.createElement('span');
      ico.className = 'access-ico' + (allowed ? (isDir ? ' dir' : '') : ' muted');
      ico.setAttribute('aria-hidden', 'true');
      ico.innerHTML = isRoot ? ICON_DRIVE : isDir ? ICON_FOLDER : ICON_DOC;

      const nm = document.createElement('span');
      nm.className = 'access-name' + (isRoot ? ' root' : '') + (allowed ? '' : ' muted');
      nm.textContent = entry.name || vp;
      nm.onclick = () => toggleNode(vp, isRoot);

      const pill = document.createElement('span');
      pill.className = 'access-pill ' + (partial ? 'partial' : allowed ? 'allow' : 'deny');
      pill.textContent = partial ? 'Partial' : allowed ? 'Allow' : 'Deny';

      row.append(exp, chk, ico, nm, pill);
      box.appendChild(row);
      if (isDir && ctx.expanded.has(vp) && ctx.cache.has(vp)) {
        for (const child of ctx.cache.get(vp)) appendNode(child, depth + 1, false);
      }
    };
    for (const r of roots) appendNode(r, 0, true);
  };

  $('accessModal').classList.remove('hidden');
  syncModalFocus();
  renderAccessTree().finally(() => positionAccessPopover(opts.triggerEl));
  requestAnimationFrame(() => positionAccessPopover(opts.triggerEl));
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
    title: `${peer.name} Access`,
    policy: currentPolicy,
    readonly: currentPolicy.readonly,
    showReadonly: true,
    showApplyExisting: false,
    triggerEl,
    loadChildren: loadMacAccessChildren,
    onChange: async (pol, readonly) => {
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
      if (hooks.refreshPeers) hooks.refreshPeers();
      if (hooks.loadNetworkInfo) hooks.loadNetworkInfo();
    },
  });
}

export function openDefaultAccessModal(triggerEl) {
  const currentPolicy = normalizeAccessPolicy(state.defaultAccessPolicy, true);
  const commit = async (pol, defaultRo, applyExisting) => {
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
    if (hooks.updateSettingsSummaries) hooks.updateSettingsSummaries();
    if (applyExisting && hooks.refreshPeers) await hooks.refreshPeers();
    if (applyExisting) toast('Applied access rules to existing devices');
  };

  openAccessModal({
    title: 'Default Access',
    policy: currentPolicy,
    readonly: currentPolicy.readonly,
    showReadonly: true,
    showApplyExisting: true,
    triggerEl,
    loadChildren: loadMacAccessChildren,
    onChange: (pol, ro) => commit(pol, ro, false),
    onApplyAll: (pol, ro) => commit(pol, ro, true),
  });
}

export function openBrowserAccessModal(triggerEl) {
  const currentPolicy = normalizeAccessPolicy(state.browserAccessPolicy, true);
  openAccessModal({
    title: 'Shared File Access',
    policy: currentPolicy,
    readonly: currentPolicy.readonly,
    showReadonly: true,
    showApplyExisting: false,
    triggerEl,
    loadChildren: loadBrowserAccessChildren,
    onChange: async (pol, ro) => {
      const canonicalPolicy = normalizeAccessPolicy({ ...pol, readonly: Boolean(ro) }, true);
      saveBrowserAccessPolicy(canonicalPolicy);
      recordRecentOption('Shared File Access');
      if (hooks.updateSettingsSummaries) hooks.updateSettingsSummaries();
    },
  });
}

export function bindAccessModalEvents() {
  if ($('btnCloseAccessModal')) $('btnCloseAccessModal').onclick = () => closeAccessPopover(true);
  const backdrop = $('accessModal');
  if (backdrop) {
    backdrop.addEventListener('click', (e) => {
      if (e.target === backdrop) closeAccessPopover(true);
    });
  }
  window.addEventListener('resize', () => {
    if (activeAccessCtx) positionAccessPopover(activeAccessCtx.triggerEl);
  });
  if ($('btnPeerAccess')) {
    $('btnPeerAccess').onclick = (ev) => {
      const peer = state.peers.find((p) => p.peer_id === state.selectedPeerId);
      if (!peer) return toast('Link a phone first', 'error');
      if (activeAccessCtx && activeAccessCtx.triggerEl === ev.currentTarget) {
        closeAccessPopover(true);
        return;
      }
      openPeerAccessModal(peer, ev.currentTarget);
    };
  }
  if ($('btnBrowserAccess')) {
    $('btnBrowserAccess').onclick = (ev) => openBrowserAccessModal(ev.currentTarget);
  }
}
