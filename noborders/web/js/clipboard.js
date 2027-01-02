'use strict';

import {
  $,
  apiFetch,
  base64ToBytes,
  escapeHtml,
  formatTime,
  hooks,
  hostLabel,
  markFreqInstant,
  pulseConfirmButton,
  state,
  toast,
} from './api.js';

export async function refreshClipboard() {
  const data = await apiFetch('/api/clipboard');
  renderClipboard(data);
}

export function renderClipboard(data) {
  if (typeof data.auto_sync === 'boolean') $('chkAutoClip').checked = data.auto_sync;
  const list = $('clipHistory');
  list.innerHTML = '';
  const items = data.history || [];
  if (!items.length) {
    list.innerHTML = `<div class="empty-state">Clipboard is empty. Copy anything on ${escapeHtml(hostLabel())} or type above to sync across devices.</div>`;
    return;
  }
  for (const item of items) {
    const card = document.createElement('div');
    card.className = 'clip-card';
    const head = document.createElement('div');
    head.className = 'clip-card-head';
    head.innerHTML = `<span>${escapeHtml(item.source_name || 'Device')}</span><span>${escapeHtml(formatTime(item.ts))}</span>`;
    card.appendChild(head);

    if (item.kind === 'image' && item.image_b64) {
      const dataUrl = `data:image/png;base64,${item.image_b64}`;
      const img = document.createElement('img');
      img.className = 'clip-card-img';
      img.src = dataUrl;
      img.alt = item.text || 'Clipboard image';
      card.appendChild(img);

      const acts = document.createElement('div');
      acts.className = 'clip-actions';
      const copyBtn = document.createElement('button');
      copyBtn.className = 'icon-btn';
      copyBtn.type = 'button';
      copyBtn.textContent = 'Copy Image';
      copyBtn.onclick = () => copyImageToDevice(item.image_b64, copyBtn);
      const saveLink = document.createElement('a');
      saveLink.className = 'icon-btn';
      saveLink.textContent = 'Save';
      saveLink.href = dataUrl;
      saveLink.download = `clipboard-${item.id || 'image'}.png`;
      acts.appendChild(copyBtn);
      acts.appendChild(saveLink);
      card.appendChild(acts);
    } else {
      const pre = document.createElement('pre');
      pre.className = 'clip-card-text';
      pre.textContent = item.text;
      card.appendChild(pre);
      const acts = document.createElement('div');
      acts.className = 'clip-actions';
      const copyBtn = document.createElement('button');
      copyBtn.className = 'icon-btn';
      copyBtn.type = 'button';
      copyBtn.textContent = 'Copy';
      copyBtn.onclick = () => copyTextToDevice(item.text, copyBtn);
      acts.appendChild(copyBtn);
      card.appendChild(acts);
    }
    list.appendChild(card);
  }
}

export async function copyImageToDevice(b64, triggerBtn = null) {
  try {
    const bytes = base64ToBytes(b64);
    const blob = new Blob([bytes], { type: 'image/png' });
    if (navigator.clipboard && navigator.clipboard.write && window.ClipboardItem) {
      await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]);
      pulseConfirmButton(triggerBtn, 'Copied');
      toast('Image copied to clipboard');
      return;
    }
  } catch (_) {}
  toast('Use Save to download the image');
}

export async function sendImageBlobClipboard(blob) {
  if (!blob) return;
  if (blob.size > 1_500_000) {
    toast('Image too large for clipboard (max 1.5 MB)', 'error');
    return;
  }
  const reader = new FileReader();
  reader.onerror = () => {
    toast('Couldn’t read clipboard image', 'error');
  };
  reader.onload = async () => {
    try {
      const dataUrl = String(reader.result || '');
      const comma = dataUrl.indexOf(',');
      if (comma < 0) return;
      const b64 = dataUrl.slice(comma + 1);
      await apiFetch('/api/clipboard', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind: 'image', image_b64: b64, text: '[Image]' }),
      });
      toast('Image synced to all devices');
    } catch (err) {
      toast('Couldn’t sync clipboard image: ' + (err?.message || 'error'), 'error');
    }
  };
  reader.readAsDataURL(blob);
}

export async function copyTextToDevice(text, triggerBtn = null) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      pulseConfirmButton(triggerBtn, 'Copied');
      toast('Copied to clipboard');
      return;
    }
  } catch (_) {}
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.position = 'fixed';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try {
    ok = Boolean(document.execCommand('copy'));
  } catch (_) {}
  ta.remove();
  if (ok) {
    pulseConfirmButton(triggerBtn, 'Copied');
    toast('Copied to clipboard');
  } else {
    toast('Browser blocked clipboard copy', 'error');
  }
}

export function bindClipboardEvents() {
  $('btnOpenClipboard').onclick = () => {
    if (!state.token) {
      if (hooks.showPairModal) hooks.showPairModal(false, $('btnOpenClipboard'));
      return;
    }
    markFreqInstant('toggle_clipboard', 2);
    state.clipboardOpen = !state.clipboardOpen;
    if (state.clipboardOpen) $('workspace').classList.remove('with-player');
    $('workspace').classList.toggle('with-clipboard', state.clipboardOpen);
    $('clipBadge').classList.add('hidden');
  };

  $('btnCloseClip').onclick = () => {
    markFreqInstant('toggle_clipboard', 2);
    state.clipboardOpen = false;
    $('workspace').classList.remove('with-clipboard');
  };

  const syncClipSendState = () => {
    const hasText = Boolean(($('clipInput')?.value || '').trim());
    const btn = $('btnSendClip');
    const hint = $('clipHint');
    if (btn) btn.disabled = !hasText;
    if (hint) hint.classList.toggle('hidden', hasText);
  };
  syncClipSendState();
  ['input', 'change', 'keyup'].forEach((evt) => {
    $('clipInput').addEventListener(evt, syncClipSendState);
  });

  $('btnSendClip').onclick = async () => {
    const btn = $('btnSendClip');
    const text = $('clipInput').value;
    if (!text.trim()) {
      syncClipSendState();
      $('clipInput').focus();
      return;
    }
    if (text.length > 2_000_000) {
      toast('Clipboard text too large (max 2,000,000 chars)', 'error');
      return;
    }
    btn.disabled = true;
    try {
      await apiFetch('/api/clipboard', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text }),
      });
      $('clipInput').value = '';
      pulseConfirmButton(btn, 'Sent');
      toast('Clipboard synced to all devices');
    } catch (err) {
      toast('Couldn’t sync clipboard: ' + err.message, 'error');
    } finally {
      syncClipSendState();
    }
  };

  $('btnReadBrowserClip').onclick = async () => {
    try {
      if (navigator.clipboard && navigator.clipboard.read) {
        const items = await navigator.clipboard.read();
        for (const it of items) {
          const imgType = it.types.find((t) => t.startsWith('image/'));
          if (imgType) {
            const blob = await it.getType(imgType);
            await sendImageBlobClipboard(blob);
            return;
          }
        }
      }
      const text = await navigator.clipboard.readText();
      if (text) {
        $('clipInput').value = text;
        syncClipSendState();
      }
    } catch (_) {
      toast('Browser blocked clipboard read — paste into the box directly');
    }
  };

  $('clipInput').addEventListener('paste', async (e) => {
    const items = e.clipboardData && e.clipboardData.items;
    if (!items) return;
    for (const it of items) {
      if (it.type && it.type.startsWith('image/')) {
        const blob = it.getAsFile();
        if (blob) {
          e.preventDefault();
          await sendImageBlobClipboard(blob);
          return;
        }
      }
    }
  });

  $('chkAutoClip').onchange = async (e) => {
    await apiFetch('/api/clipboard/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ auto_sync: e.target.checked }),
    });
  };
}
