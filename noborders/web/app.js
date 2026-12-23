'use strict';

import {
  $,
  IS_MOBILE_UA,
  attachRubberBand,
  closeModal,
  connectWebSocket,
  hooks,
  markFreqInstant,
  state,
} from './js/api.js';
import { bindAccessModalEvents } from './js/access-modal.js';
import { bindBrowserBridgeEvents, connectPhonePeerBridge, renderLocalShareLists } from './js/browser-bridge.js';
import { bindClipboardEvents, refreshClipboard, renderClipboard } from './js/clipboard.js';
import { bindExplorerEvents, closePreviewModal, loadPane, saveEditor } from './js/explorer.js';
import {
  bindPairingEvents,
  hidePairModal,
  initAuth,
  loadNetworkInfo,
  refreshPeers,
  showPairModal,
  updatePeersList,
} from './js/pairing.js';
import { bindSettingsEvents, renderRecentChips, updateSettingsSummaries } from './js/settings.js';

function onAuthenticated() {
  hidePairModal();
  $('btnSignOut').classList.remove('hidden');
  connectWebSocket({
    onPeersChanged: (peers) => updatePeersList(peers),
    onClipboardChanged: (clip) => renderClipboard(clip),
    onSettingsChanged: () => updateSettingsSummaries(),
  });
  loadPane('mac', '');
  refreshPeers();
  refreshClipboard();
  loadNetworkInfo();

  if (state.role === 'peer') {
    connectPhonePeerBridge();
  }
  if (!IS_MOBILE_UA) {
    renderLocalShareLists();
  }
  if (state.wantsGetApp) {
    state.wantsGetApp = false;
    const shareTab = document.querySelector('.m-tab[data-tab="share"]');
    if (IS_MOBILE_UA && shareTab) shareTab.click();
  }
}

function bindShellEvents() {
  document.querySelectorAll('.m-tab').forEach((btn) => {
    btn.onclick = () => {
      const tab = btn.dataset.tab;
      if (tab === 'connect') {
        showPairModal(Boolean(state.token), btn);
        return;
      }
      markFreqInstant('mobile_tab', 2);
      state.mobileTab = tab;
      document.querySelectorAll('.m-tab').forEach((b) => b.classList.toggle('active', b === btn));
      $('paneMac').classList.toggle('active-mobile', tab === 'mac');
      $('paneShare').classList.toggle('active-mobile', tab === 'share');
      $('clipboardPanel').classList.toggle('active-mobile', tab === 'clipboard');
      if (tab === 'clipboard') $('clipBadge').classList.add('hidden');
    };
  });

  document.addEventListener('keydown', (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's' && !$('editorModal').classList.contains('hidden')) {
      e.preventDefault();
      saveEditor();
    } else if (e.key === 'Escape') {
      if (!$('accessModal').classList.contains('hidden')) {
        closeModal('accessModal');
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

hooks.onAuthRequired = () => showPairModal(false);
hooks.showPairModal = (isPairedView, triggerEl) => showPairModal(isPairedView, triggerEl);
hooks.refreshPeers = () => refreshPeers();
hooks.loadNetworkInfo = () => loadNetworkInfo();
hooks.updateSettingsSummaries = () => updateSettingsSummaries();
hooks.onRecentUpdated = () => renderRecentChips();

bindShellEvents();
bindPairingEvents(onAuthenticated);
bindExplorerEvents();
bindAccessModalEvents();
bindSettingsEvents();
bindClipboardEvents();
bindBrowserBridgeEvents();
initAuth(onAuthenticated);
