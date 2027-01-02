'use strict';

import {
  $,
  attachRubberBand,
  closeModal,
  connectWebSocket,
  hooks,
  markFreqInstant,
  prefersReducedMotion,
  state,
  toast,
} from './js/api.js';
import { bindAccessModalEvents, closeAccessPopover } from './js/access-modal.js';
import { bindBrowserBridgeEvents, connectPhonePeerBridge, renderLocalShareLists } from './js/browser-bridge.js';
import { bindClipboardEvents, refreshClipboard, renderClipboard } from './js/clipboard.js';
import { bindExplorerEvents, closeAllMenus, closePreviewModal, loadPane, saveEditor, stepPreview } from './js/explorer.js';
import { bindMediaDrawerEvents } from './js/media-drawer.js';
import {
  bindPairingEvents,
  enterUnpairedState,
  hidePairModal,
  initAuth,
  loadNetworkInfo,
  refreshPeers,
  showPairModal,
  updatePeersList,
} from './js/pairing.js';
import { bindSettingsEvents, renderRecentChips, updateSettingsSummaries } from './js/settings.js';

function initLaunchAnimation() {
  const rootEl = document.documentElement;
  const overlay = $('nbLaunchOverlay');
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

  hooks.completeLaunch = completeLaunch;

  if (prefersReducedMotion() || document.body.classList.contains('nb-modal-open')) {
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
  timerId = setTimeout(completeLaunch, 2200);
  ['pointerdown', 'click', 'keydown'].forEach((evt) => {
    document.addEventListener(evt, completeLaunch, { once: true, passive: true });
  });
}

function setPeerView(view) {
  const nextView = view === 'storage' ? 'storage' : 'home';
  state.peerView = nextView;
  const ws = $('workspace');
  if (ws && state.role === 'peer') {
    ws.classList.toggle('peer-view-home', nextView === 'home');
    ws.classList.toggle('peer-view-storage', nextView === 'storage');
  }
  const targetTab = nextView === 'storage' ? 'mac' : 'share';
  const targetBtn = document.querySelector(`.m-tab[data-tab="${targetTab}"]`);
  if (targetBtn) {
    state.mobileTab = targetTab;
    document.querySelectorAll('.m-tab').forEach((b) => {
      const isActive = b === targetBtn;
      b.classList.toggle('active', isActive);
      if (isActive) b.setAttribute('aria-current', 'page');
      else b.removeAttribute('aria-current');
    });
    $('paneMac').classList.toggle('active-mobile', targetTab === 'mac');
    $('paneShare').classList.toggle('active-mobile', targetTab === 'share');
    $('clipboardPanel').classList.toggle('active-mobile', false);
    if ($('mediaPlayerPanel')) $('mediaPlayerPanel').classList.remove('active-mobile');
    requestAnimationFrame(() => updateMobileTabIndicator(targetBtn, true));
  }
  if (nextView === 'storage' && state.role === 'peer') {
    loadPane('mac', state.panes.mac.path || '');
  }
}

function applyWorkspaceRole() {
  const isUnpaired = !state.token;
  const isPeer = state.role === 'peer';
  const ws = $('workspace');
  if (ws) {
    ws.classList.toggle('role-unpaired', isUnpaired);
    ws.classList.toggle('role-peer', !isUnpaired && isPeer);
    ws.classList.toggle('role-admin', !isUnpaired && !isPeer);
    ws.classList.toggle('peer-view-home', !isUnpaired && isPeer && state.peerView !== 'storage');
    ws.classList.toggle('peer-view-storage', !isUnpaired && isPeer && state.peerView === 'storage');
  }
  const macTab = document.querySelector('.m-tab[data-tab="mac"]');
  const phoneTab = document.querySelector('.m-tab[data-tab="phone"]');
  const shareTab = document.querySelector('.m-tab[data-tab="share"]');
  const clipTab = document.querySelector('.m-tab[data-tab="clipboard"]');
  if (macTab) macTab.classList.toggle('hidden', !isUnpaired && !isPeer);
  if (shareTab) shareTab.classList.toggle('hidden', isUnpaired || !isPeer);
  if (clipTab) clipTab.classList.toggle('hidden', isUnpaired);
  if (phoneTab) phoneTab.classList.toggle('hidden', isUnpaired || isPeer);

  const defaultTab = isUnpaired ? 'mac' : isPeer ? 'share' : 'phone';
  const targetBtn = document.querySelector(`.m-tab[data-tab="${defaultTab}"]`);
  if (targetBtn) {
    state.mobileTab = defaultTab;
    document.querySelectorAll('.m-tab').forEach((b) => {
      const isActive = b === targetBtn;
      b.classList.toggle('active', isActive);
      if (isActive) b.setAttribute('aria-current', 'page');
      else b.removeAttribute('aria-current');
    });
    $('paneMac').classList.toggle('active-mobile', defaultTab === 'mac');
    $('panePhone').classList.toggle('active-mobile', defaultTab === 'phone');
    $('paneShare').classList.toggle('active-mobile', defaultTab === 'share');
    $('clipboardPanel').classList.toggle('active-mobile', defaultTab === 'clipboard');
    if ($('mediaPlayerPanel')) $('mediaPlayerPanel').classList.remove('active-mobile');
    requestAnimationFrame(() => updateMobileTabIndicator(targetBtn, true));
  }
}

function onAuthenticated() {
  hidePairModal();
  state.peerView = 'home';
  applyWorkspaceRole();
  if ($('settingsUnlinkRow')) $('settingsUnlinkRow').classList.toggle('hidden', state.role === 'mac_admin');
  try {
    const showHidden = localStorage.getItem('nb_show_hidden') === '1';
    state.panes.mac.includeHidden = showHidden;
    state.panes.phone.includeHidden = showHidden;
  } catch (_) {}
  connectWebSocket({
    onPeersChanged: (peers) => updatePeersList(peers),
    onPeerFilesChanged: (peerId) => {
      if (state.role !== 'peer' && peerId && peerId === state.selectedPeerId) {
        loadPane('phone', state.panes.phone.path, { restoreScroll: true });
      }
    },
    onClipboardChanged: (clip) => renderClipboard(clip),
    onSettingsChanged: () => updateSettingsSummaries(),
    onWebOtaUpdated: (payload) => {
      const ver = payload && payload.active ? payload.active.version : '';
      toast(ver ? `Web UI updated (${ver}) — refresh to apply` : 'Web UI updated — refresh to apply');
      updateSettingsSummaries();
    },
  });
  if (state.role === 'peer') {
    if (hooks.updateConnectedHero) hooks.updateConnectedHero();
    loadPane('mac', '');
  }
  refreshPeers();
  refreshClipboard();
  loadNetworkInfo();

  if (state.role === 'peer') {
    connectPhonePeerBridge();
  }
  renderLocalShareLists();
  if (state.wantsGetApp) {
    state.wantsGetApp = false;
    setPeerView('home');
  }
}

let activeTabIdx = 0;

function updateMobileTabIndicator(activeBtn, snap = false) {
  const nav = $('mobileTabs');
  const indicator = $('mTabIndicator');
  if (!nav || !indicator || !activeBtn) return;
  const navRect = nav.getBoundingClientRect();
  const btnRect = activeBtn.getBoundingClientRect();
  if (!navRect.width || !btnRect.width) return;
  const allTabs = Array.from(nav.querySelectorAll('.m-tab'));
  const nextIdx = allTabs.indexOf(activeBtn);
  const movingLeft = nextIdx >= 0 && nextIdx < activeTabIdx;
  activeTabIdx = nextIdx >= 0 ? nextIdx : activeTabIdx;
  indicator.classList.toggle('dir-left', movingLeft);
  if (snap || prefersReducedMotion()) {
    indicator.style.transition = 'none';
  } else {
    indicator.style.transition = '';
  }
  const leftPx = Math.max(0, btnRect.left - navRect.left);
  const rightPx = Math.max(0, navRect.right - btnRect.right);
  indicator.style.left = `${leftPx}px`;
  indicator.style.right = `${rightPx}px`;
  if (snap && !prefersReducedMotion()) {
    void indicator.offsetWidth;
    indicator.style.transition = '';
  }
}

function bindShellEvents() {
  const wrapTextRoll = (el) => {
    if (!el || el.querySelector('.nb-roll-clip')) return;
    const text = (el.textContent || '').trim();
    if (!text) return;
    el.textContent = '';
    const clip = document.createElement('span');
    clip.className = 'nb-roll-clip';
    const inner = document.createElement('span');
    inner.className = 'nb-roll-text';
    inner.dataset.roll = text;
    inner.textContent = text;
    clip.appendChild(inner);
    el.appendChild(clip);
  };
  wrapTextRoll(document.querySelector('#btnBrandHome .brand-title'));
  wrapTextRoll($('btnPopOutPlayer'));

  const brandBtn = $('btnBrandHome');
  if (brandBtn) {
    brandBtn.onclick = () => {
      if (state.role === 'peer') {
        setPeerView('home');
      } else {
        const tabBtn = document.querySelector('.m-tab[data-tab="phone"]');
        if (tabBtn && state.mobileTab !== 'phone' && !tabBtn.classList.contains('hidden')) tabBtn.click();
        if (state.selectedPeerId) loadPane('phone', '');
      }
    };
  }
  const viewStorageBtn = $('btnViewHostStorage');
  if (viewStorageBtn) viewStorageBtn.onclick = () => setPeerView('storage');
  const backHomeBtn = $('btnBackToPeerHome');
  if (backHomeBtn) backHomeBtn.onclick = () => setPeerView('home');

  document.querySelectorAll('.m-tab').forEach((btn) => {
    btn.onclick = () => {
      const tab = btn.dataset.tab;
      if (tab === 'connect') {
        showPairModal(Boolean(state.token), btn);
        return;
      }
      if (state.role === 'peer' && (tab === 'share' || tab === 'mac')) {
        markFreqInstant('mobile_tab', 2);
        setPeerView(tab === 'mac' ? 'storage' : 'home');
        return;
      }
      markFreqInstant('mobile_tab', 2);
      state.mobileTab = tab;
      document.querySelectorAll('.m-tab').forEach((b) => {
        const isActive = b === btn;
        b.classList.toggle('active', isActive);
        if (isActive) b.setAttribute('aria-current', 'page');
        else b.removeAttribute('aria-current');
      });
      updateMobileTabIndicator(btn);
      $('paneMac').classList.toggle('active-mobile', tab === 'mac');
      $('panePhone').classList.toggle('active-mobile', tab === 'phone');
      $('paneShare').classList.toggle('active-mobile', tab === 'share');
      $('clipboardPanel').classList.toggle('active-mobile', tab === 'clipboard');
      if ($('mediaPlayerPanel')) $('mediaPlayerPanel').classList.remove('active-mobile');
      if (tab === 'clipboard') $('clipBadge').classList.add('hidden');
    };
  });

  const nav = $('mobileTabs');
  if (nav && 'ResizeObserver' in window) {
    const ro = new ResizeObserver(() => {
      requestAnimationFrame(() => {
        const current = nav.querySelector('.m-tab.active');
        if (current) updateMobileTabIndicator(current, true);
      });
    });
    ro.observe(nav);
  }
  const initialActive = document.querySelector('.m-tab.active');
  if (initialActive) requestAnimationFrame(() => updateMobileTabIndicator(initialActive, true));

  document.addEventListener('keydown', (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's' && !$('editorModal').classList.contains('hidden')) {
      e.preventDefault();
      saveEditor();
    } else if (
      !$('previewModal').classList.contains('hidden') &&
      !document.querySelector('#previewStage.nbp-stage-active') &&
      (e.key === 'ArrowLeft' || e.key === 'ArrowRight')
    ) {
      stepPreview(e.key === 'ArrowLeft' ? -1 : 1);
    } else if (e.key === 'Escape') {
      const hadMenuOpen =
        !$('macAddMenu')?.classList.contains('hidden') ||
        !$('phoneAddMenu')?.classList.contains('hidden') ||
        Boolean(document.querySelector('.nb-menu-floating'));
      if (hadMenuOpen) {
        closeAllMenus(true);
        return;
      }
      if (!$('accessModal').classList.contains('hidden')) {
        closeAccessPopover(true);
      } else if (!$('settingsModal').classList.contains('hidden')) {
        closeModal('settingsModal');
      } else if ($('guideModal') && !$('guideModal').classList.contains('hidden')) {
        closeModal('guideModal');
      } else if (!$('previewModal').classList.contains('hidden')) {
        closePreviewModal();
      } else if (!$('editorModal').classList.contains('hidden')) {
        closeModal('editorModal');
      } else if (!$('pairOverlay').classList.contains('hidden')) {
        hidePairModal();
      }
    }
  });

  ['dropMac', 'dropPhone', 'clipHistory'].forEach((id) => attachRubberBand($(id)));
  const shareScroll = document.querySelector('#paneShare .share-scroll');
  if (shareScroll) attachRubberBand(shareScroll);
}

hooks.onAuthRequired = () => {
  enterUnpairedState();
  showPairModal(false);
};
hooks.showPairModal = (isPairedView, triggerEl) => showPairModal(isPairedView, triggerEl);
hooks.refreshPeers = () => refreshPeers();
hooks.loadNetworkInfo = () => loadNetworkInfo();
hooks.updateSettingsSummaries = () => updateSettingsSummaries();
hooks.onRecentUpdated = () => renderRecentChips();
hooks.applyWorkspaceRole = () => applyWorkspaceRole();
hooks.enterUnpairedState = () => enterUnpairedState();
hooks.setPeerView = (view) => setPeerView(view);

initLaunchAnimation();
bindShellEvents();
bindPairingEvents(onAuthenticated);
bindExplorerEvents();
bindAccessModalEvents();
bindClipboardEvents();
bindMediaDrawerEvents();
bindSettingsEvents();
bindBrowserBridgeEvents();
initAuth(onAuthenticated);
