'use strict';

import {
  $,
  IS_RELAY,
  apiFetch,
  closeModal,
  defaultDeviceLabel,
  escapeHtml,
  getRecentOptions,
  getSavedClientDeviceName,
  hasWebCrypto,
  openModalFrom,
  policySummaryText,
  pulseConfirmButton,
  recordRecentOption,
  saveClientDeviceName,
  state,
  toast,
} from './api.js';
import { openBrowserAccessModal, openDefaultAccessModal } from './access-modal.js';
import { copyTextToDevice } from './clipboard.js';
import { loadPane } from './explorer.js';
import { refreshPeers, showPairModal } from './pairing.js';

export async function refreshBrowserPermissionsStatus() {
  const list = $('settingsPermList');
  if (!list) return;
  const rows = [];
  if ('Notification' in window) {
    const st = Notification.permission;
    rows.push({
      name: 'Notifications',
      status: st === 'granted' ? 'ok' : st === 'denied' ? 'bad' : 'warn',
      label: st === 'granted' ? 'Allowed' : st === 'denied' ? 'Blocked' : 'Ask',
    });
  }
  if (navigator.permissions && navigator.permissions.query) {
    try {
      const c = await navigator.permissions.query({ name: 'clipboard-read' });
      rows.push({
        name: 'Clipboard Read',
        status: c.state === 'granted' ? 'ok' : c.state === 'denied' ? 'bad' : 'warn',
        label: c.state,
      });
    } catch (_) {}
    try {
      const cam = await navigator.permissions.query({ name: 'camera' });
      rows.push({
        name: 'Camera (QR Scan)',
        status: cam.state === 'granted' ? 'ok' : cam.state === 'denied' ? 'bad' : 'warn',
        label: cam.state,
      });
    } catch (_) {}
  }
  rows.push({
    name: 'Shared Files',
    status: state.sharedFiles.size > 0 ? 'ok' : 'warn',
    label: state.sharedFiles.size > 0 ? `${state.sharedFiles.size} file(s)` : 'None yet',
  });
  list.innerHTML = rows
    .map(
      (r) =>
        `<div class="settings-perm-item"><span>${escapeHtml(r.name)}</span><span class="perm-badge ${r.status}">${escapeHtml(r.label)}</span></div>`
    )
    .join('');
}

export function updateSettingsSummaries() {
  const isAdmin = state.role === 'mac_admin';
  $('settingsAdminAccessRow').classList.toggle('hidden', !isAdmin);
  $('settingsDevicesCard').classList.toggle('hidden', !isAdmin);
  if ($('settingsWebOtaRow')) $('settingsWebOtaRow').classList.toggle('hidden', !isAdmin);
  if ($('settingsPermDeleteRow')) $('settingsPermDeleteRow').classList.toggle('hidden', !isAdmin);
  if ($('settingsAllowPermDelete')) $('settingsAllowPermDelete').checked = Boolean(state.allowPermanentDelete);
  $('settingsPeerAccessRow').classList.toggle('hidden', isAdmin || !state.token);
  if ($('settingsUnlinkRow')) $('settingsUnlinkRow').classList.toggle('hidden', isAdmin || !state.token);
  if ($('settingsDefaultAccessSummary')) {
    $('settingsDefaultAccessSummary').textContent = policySummaryText(
      state.defaultAccessPolicy,
      state.defaultAccessPolicy?.readonly !== false
    );
  }
  if ($('settingsPeerAccessSummary')) {
    $('settingsPeerAccessSummary').textContent = policySummaryText(
      state.browserAccessPolicy,
      state.browserAccessPolicy?.readonly !== false
    );
  }
  if ($('settingsDevicesSummary')) {
    const offline = state.peers.filter((p) => !p.connected).length;
    $('settingsDevicesSummary').textContent = `${state.peers.length} remembered · ${offline} offline`;
  }
  if ($('settingsRelaySummary')) {
    $('settingsRelaySummary').textContent = IS_RELAY
      ? 'Connected via Private Relay'
      : state.networkInfo?.pairing?.relay_web_url
        ? 'Wi-Fi + Relay Ready'
        : 'Same Wi-Fi / Hotspot';
  }
}

export function renderRecentChips() {
  const sec = $('settingsRecentSection');
  const box = $('settingsRecentChips');
  if (!sec || !box) return;
  const recent = getRecentOptions();
  sec.classList.toggle('hidden', !recent.length);
  box.innerHTML = '';
  for (const lbl of recent.slice(0, 6)) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'settings-chip';
    b.textContent = lbl;
    b.onclick = () => {
      if (lbl === 'Default Device Access' && state.role === 'mac_admin') openDefaultAccessModal(b);
      else if (lbl === 'Shared File Access') openBrowserAccessModal(b);
      else if (lbl === 'Permanent Delete' && $('settingsAllowPermDelete') && state.role === 'mac_admin') {
        $('settingsAllowPermDelete').click();
      } else if (lbl === 'Copy Debug Info' && $('btnCopyDebugInfo')) {
        $('btnCopyDebugInfo').click();
      } else if (lbl === 'Clear Offline Devices' && $('btnClearOfflinePeers')) $('btnClearOfflinePeers').click();
      else if (lbl === 'Grant All Permissions' && $('btnGrantAllPerms')) $('btnGrantAllPerms').click();
      else if (lbl === 'Connect / QR') {
        closeModal('settingsModal');
        showPairModal(Boolean(state.token), b);
      } else toast(lbl);
    };
    box.appendChild(b);
  }
}

export function openSettingsModal(triggerEl) {
  $('settingsDeviceName').value = getSavedClientDeviceName() || defaultDeviceLabel();
  $('settingsAutoClip').checked = Boolean($('chkAutoClip').checked);
  try {
    $('settingsShowHidden').checked = localStorage.getItem('nb_show_hidden') === '1';
  } catch (_) {}
  renderRecentChips();
  updateSettingsSummaries();
  refreshBrowserPermissionsStatus();

  $('btnSaveDeviceName').onclick = () => {
    const val = $('settingsDeviceName').value.trim();
    if (!val) return;
    saveClientDeviceName(val);
    recordRecentOption('Device Display Name');
    toast('Saved device name: ' + val);
    renderRecentChips();
  };
  $('settingsShowHidden').onchange = (e) => {
    try {
      localStorage.setItem('nb_show_hidden', e.target.checked ? '1' : '0');
    } catch (_) {}
    state.panes.mac.includeHidden = e.target.checked;
    state.panes.phone.includeHidden = e.target.checked;
    recordRecentOption('Show Hidden Files');
    if (state.role === 'peer') loadPane('mac', state.panes.mac.path);
    if (state.role !== 'peer' && state.selectedPeerId) loadPane('phone', state.panes.phone.path);
  };
  $('settingsAutoClip').onchange = (e) => {
    $('chkAutoClip').checked = e.target.checked;
    $('chkAutoClip').dispatchEvent(new Event('change'));
    recordRecentOption('Auto-sync Clipboard');
  };
  if ($('settingsAllowPermDelete')) {
    $('settingsAllowPermDelete').checked = Boolean(state.allowPermanentDelete);
    $('settingsAllowPermDelete').onchange = async (e) => {
      const nextVal = Boolean(e.target.checked);
      try {
        const res = await apiFetch('/api/finder/settings', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ allow_permanent_delete: nextVal }),
        });
        state.allowPermanentDelete = Boolean(res.allow_permanent_delete);
        $('settingsAllowPermDelete').checked = state.allowPermanentDelete;
        recordRecentOption('Permanent Delete');
        toast(state.allowPermanentDelete ? 'Permanent delete enabled' : 'Deletions use Trash / Recycle Bin');
        renderRecentChips();
      } catch (err) {
        e.target.checked = Boolean(state.allowPermanentDelete);
        toast('Error updating delete setting: ' + err.message);
      }
    };
  }
  if ($('btnCopyDebugInfo')) {
    $('btnCopyDebugInfo').onclick = async () => {
      const summary = {
        generated_at: new Date().toISOString(),
        client: {
          role: state.role || 'unauthenticated',
          transport: IS_RELAY ? 'relay' : 'lan',
          host_name: state.macName,
          host_platform: state.hostPlatform,
          has_webcrypto: hasWebCrypto(),
          user_agent: navigator.userAgent,
          connected_peers: (state.peers || []).filter((p) => p.connected).length,
          total_peers: (state.peers || []).length,
          selected_peer_id: state.selectedPeerId || null,
        },
        hub_diagnostics: null,
      };
      if (state.token) {
        try {
          summary.hub_diagnostics = await apiFetch('/api/diagnostics');
        } catch (err) {
          summary.hub_diagnostics = { error: err.message || 'unavailable' };
        }
      }
      const text = JSON.stringify(summary, null, 2);
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(text);
          pulseConfirmButton($('btnCopyDebugInfo'), 'Copied');
          toast('Copied redacted debug info');
        } else {
          await copyTextToDevice(text, $('btnCopyDebugInfo'));
        }
      } catch (_) {
        await copyTextToDevice(text, $('btnCopyDebugInfo'));
      }
      recordRecentOption('Copy Debug Info');
      renderRecentChips();
    };
  }
  $('btnSettingsDefaultAccess').onclick = (ev) => openDefaultAccessModal(ev.currentTarget);
  $('btnSettingsPeerAccess').onclick = (ev) => openBrowserAccessModal(ev.currentTarget);
  $('btnSettingsOpenPair').onclick = () => {
    recordRecentOption('Connect / QR');
    closeModal('settingsModal');
    showPairModal(Boolean(state.token), $('btnOpenPair'));
  };
  $('btnClearOfflinePeers').onclick = async () => {
    try {
      const res = await apiFetch('/api/peers/offline', { method: 'DELETE' });
      recordRecentOption('Clear Offline Devices');
      await refreshPeers();
      updateSettingsSummaries();
      renderRecentChips();
      toast(res.removed ? `Cleared ${res.removed} offline device(s)` : 'No offline devices to clear');
    } catch (err) {
      toast('Error: ' + err.message);
    }
  };
  $('btnGrantAllPerms').onclick = async () => {
    recordRecentOption('Grant All Permissions');
    if ('Notification' in window && Notification.permission === 'default') {
      try {
        await Notification.requestPermission();
      } catch (_) {}
    }
    if (navigator.clipboard && navigator.clipboard.readText) {
      try {
        await navigator.clipboard.readText();
      } catch (_) {}
    }
    await refreshBrowserPermissionsStatus();
    renderRecentChips();
    toast('Permissions checked');
  };

  const refreshWebOtaStatus = async () => {
    if (state.role !== 'mac_admin' || !$('settingsWebOtaRow')) return;
    try {
      const data = await apiFetch('/api/web-ota/status');
      const active = data.active || {};
      const isOta = active.source === 'ota';
      const label = isOta
        ? `OTA ${active.version || 'active'}`
        : `Bundled ${active.bundled_version || active.version || ''}`.trim();
      if ($('settingsWebOtaSummary')) $('settingsWebOtaSummary').textContent = label;
      if ($('btnResetWebOta')) $('btnResetWebOta').classList.toggle('hidden', !isOta);
      const avail = data.last_check && data.last_check.update_available ? data.last_check.available : null;
      if ($('btnApplyWebOta')) $('btnApplyWebOta').classList.toggle('hidden', !avail);
    } catch (_) {}
  };
  if ($('btnCheckWebOta')) {
    $('btnCheckWebOta').onclick = async () => {
      try {
        const res = await apiFetch('/api/web-ota/check', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({}),
        });
        if (res.update_available && res.available) {
          if ($('settingsWebOtaSummary')) $('settingsWebOtaSummary').textContent = `Update ready: ${res.available.version}`;
          if ($('btnApplyWebOta')) $('btnApplyWebOta').classList.remove('hidden');
          toast(`Web UI update ${res.available.version} available`);
        } else if (!res.compatible) {
          if ($('settingsWebOtaSummary')) $('settingsWebOtaSummary').textContent = res.incompatible_reason || 'Incompatible update';
          toast(res.incompatible_reason || 'Update requires a newer app version');
        } else {
          if ($('settingsWebOtaSummary')) {
            const act = res.active || {};
            $('settingsWebOtaSummary').textContent = act.source === 'ota' ? `Up to date (OTA ${act.version})` : `Up to date (Bundled ${act.version})`;
          }
          if ($('btnApplyWebOta')) $('btnApplyWebOta').classList.add('hidden');
          toast('Web UI is up to date');
        }
      } catch (err) {
        toast('Web UI check failed: ' + err.message);
      }
    };
  }
  if ($('btnApplyWebOta')) {
    $('btnApplyWebOta').onclick = async () => {
      try {
        const res = await apiFetch('/api/web-ota/apply', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({}),
        });
        const ver = res.active?.version || 'latest';
        toast(`Applied Web UI ${ver} — reloading…`);
        setTimeout(() => location.reload(), 600);
      } catch (err) {
        toast('Web UI update failed: ' + err.message);
      }
    };
  }
  if ($('btnResetWebOta')) {
    $('btnResetWebOta').onclick = async () => {
      try {
        await apiFetch('/api/web-ota/reset', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({}),
        });
        toast('Reverted to bundled Web UI — reloading…');
        setTimeout(() => location.reload(), 600);
      } catch (err) {
        toast('Reset failed: ' + err.message);
      }
    };
  }
  refreshWebOtaStatus();

  openModalFrom('settingsModal', triggerEl, 'modal_settings');
}

export function bindSettingsEvents() {
  if ($('btnOpenSettings')) $('btnOpenSettings').onclick = () => openSettingsModal($('btnOpenSettings'));
  if ($('btnCloseSettings')) $('btnCloseSettings').onclick = () => closeModal('settingsModal');
  if ($('btnOpenGuide')) $('btnOpenGuide').onclick = () => openModalFrom('guideModal', $('btnOpenGuide'), 'modal_guide');
  if ($('btnCloseGuide')) $('btnCloseGuide').onclick = () => closeModal('guideModal');
}
