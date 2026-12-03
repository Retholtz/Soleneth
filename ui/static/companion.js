(() => {
  'use strict';

  const HUD_STATE_META = {
    standby: { label: 'Standby', colorKey: 'standby' },
    listening: { label: 'Listening', colorKey: 'listening' },
    hearing: { label: 'Listening', colorKey: 'listening' },
    transcribing: { label: 'Thinking', colorKey: 'thinking' },
    thinking: { label: 'Thinking', colorKey: 'thinking' },
    executing: { label: 'Executing', colorKey: 'executing' },
    tool: { label: 'Executing', colorKey: 'executing' },
    speaking: { label: 'Speaking', colorKey: 'speaking' },
  };

  const DEFAULT_HUD_COLORS = {
    standby: '#8e9bb0',
    listening: '#00d2ff',
    thinking: '#bd00ff',
    executing: '#ff9f1c',
    speaking: '#06d6a0',
  };

  const UNIVERSAL_HUD_TAB = {
    id: 'hud',
    label: 'HUD',
    icon: '🎙️',
    widget: 'hud',
    source: 'live_hud',
  };

  const WIDGET_PANES = {
    hud: 'pane-hud',
    documents: 'pane-widget-documents',
    inventory: 'pane-widget-inventory',
    plotter: 'pane-widget-plotter',
    projects: 'pane-widget-projects',
    objectives: 'pane-widget-objectives',
    ttrpg_party: 'pane-widget-ttrpg-party',
    ttrpg_inventory: 'pane-widget-ttrpg-inventory',
    ttrpg_journal: 'pane-widget-ttrpg-journal',
  };

  const state = {
    snapshot: null,
    activeGame: null,
    companionTabs: [UNIVERSAL_HUD_TAB],
    tabData: {},
    activeTabId: 'hud',
    selectedDocCategory: 'dossiers',
    docSearch: '',
    docsList: [],
    previewDoc: null,
    micHandedness: 'right',
    hudColors: { ...DEFAULT_HUD_COLORS },
    selectedRouteType: 'neutron',
    selectedTtrpgCharId: '',
    ttrpgInvSearch: '',
    invSortByCount: true,
    invSearch: '',
    ws: null,
    reconnectDelayMs: 1000,
    reconnectTimer: null,
    pingTimer: null,
    wakeLock: null,
    wakeEnabled: false,
    wakeLockPending: false,
    authMode: 'pin',
    lockoutTimer: null,
    phoneTtsEnabled: false,
    desiredPhoneTts: false,
    hadWsDisconnect: false,
    needsAudioGesture: false,
    audioCtx: null,
    nextPlayTime: 0,
    activeSources: [],
    ttsSampleRate: 24000,
    isAiSpeaking: false,
    pcmQueue: [],
    pcmQueuedSamples: 0,
    ttsBuffering: true,
    pcmFlushTimer: null,
    ttsUnderrunCount: 0,
    deferredInstallPrompt: null,
    lastStatusObj: { state: 'standby', message: '' },
  };

  function escapeHtml(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function showToast(msg) {
    const el = document.getElementById('toastBanner');
    if (!el) return;
    el.textContent = msg;
    el.classList.remove('hidden');
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.add('hidden'), 2400);
  }

  function setConnectionStatus(status) {
    const dot = document.getElementById('connDot');
    const lbl = document.getElementById('connLabel');
    if (!dot || !lbl) return;
    dot.className = 'conn-dot ' + status;
    if (status === 'connected') lbl.textContent = 'Connected';
    else if (status === 'reconnecting') lbl.textContent = 'Reconnecting';
    else lbl.textContent = 'Disconnected';
  }

  function clearLockoutCountdown() {
    if (state.lockoutTimer) {
      clearInterval(state.lockoutTimer);
      state.lockoutTimer = null;
    }
    const submitBtn = document.getElementById('pinSubmitBtn');
    const inp = document.getElementById('pinInput');
    if (submitBtn) submitBtn.disabled = false;
    if (inp) inp.disabled = false;
  }

  function startLockoutCountdown(seconds) {
    clearLockoutCountdown();
    let remaining = Math.max(1, parseInt(seconds || 0, 10));
    const errEl = document.getElementById('pinError');
    const submitBtn = document.getElementById('pinSubmitBtn');
    const inp = document.getElementById('pinInput');
    if (submitBtn) submitBtn.disabled = true;
    if (inp) inp.disabled = true;

    const renderTick = () => {
      const mins = Math.floor(remaining / 60);
      const secs = remaining % 60;
      const fmt = mins > 0 ? `${mins}m ${String(secs).padStart(2, '0')}s` : `${secs}s`;
      if (errEl) {
        errEl.textContent = `Too many failed attempts. Locked out for ${fmt}.`;
        errEl.classList.remove('hidden');
      }
      if (remaining <= 0) {
        clearLockoutCountdown();
        if (errEl) {
          errEl.textContent = '';
          errEl.classList.add('hidden');
        }
      }
      remaining -= 1;
    };
    renderTick();
    state.lockoutTimer = setInterval(renderTick, 1000);
  }

  function showPinModal(show, errorMsg = '', mode = null) {
    const modal = document.getElementById('pinModal');
    const errEl = document.getElementById('pinError');
    const titleEl = document.getElementById('pinTitle');
    const subEl = document.getElementById('pinSubtitle');
    const inp = document.getElementById('pinInput');
    const submitBtn = document.getElementById('pinSubmitBtn');
    const backBtn = document.getElementById('pinBackBtn');
    if (!modal) return;

    if (mode === 'pin' || mode === '2fa') {
      state.authMode = mode;
    }
    const is2fa = state.authMode === '2fa';

    if (titleEl) {
      titleEl.textContent = is2fa ? 'Google Authenticator (2FA)' : 'Enter 6-Digit PIN';
    }
    if (subEl) {
      subEl.textContent = is2fa
        ? 'Enter the 6-digit code from your authenticator app.'
        : 'Scan the QR code in Desktop Settings or enter the 6-digit PIN shown on your PC.';
    }
    if (submitBtn) {
      submitBtn.textContent = is2fa ? 'Verify 2FA Code' : 'Unlock Companion';
    }
    if (backBtn) {
      backBtn.classList.toggle('hidden', !is2fa);
    }

    modal.classList.toggle('hidden', !show);
    if (!show) {
      clearLockoutCountdown();
    }
    if (errEl && !state.lockoutTimer) {
      errEl.textContent = errorMsg;
      errEl.classList.toggle('hidden', !errorMsg);
    }
    if (show && inp) {
      inp.focus();
    }
  }

  function cleanUrlToken() {
    try {
      const url = new URL(window.location.href);
      if (url.searchParams.has('token')) {
        url.searchParams.delete('token');
        window.history.replaceState({}, document.title, url.pathname + url.search);
      }
    } catch (_) {}
  }

  async function apiFetch(path, options = {}) {
    const headers = options.body instanceof FormData
      ? { ...(options.headers || {}) }
      : { 'Content-Type': 'application/json', ...(options.headers || {}) };
    const resp = await fetch(path, {
      credentials: 'same-origin',
      ...options,
      headers,
    });
    if (resp.status === 401) {
      let nextMode = 'pin';
      try {
        const body = await resp.clone().json();
        if (body && body.requires_2fa) nextMode = '2fa';
      } catch (_) {}
      showPinModal(true, '', nextMode);
      throw new Error('Unauthorized');
    }
    return resp;
  }

  async function postAction(action, payload = {}) {
    try {
      const resp = await apiFetch('/api/companion/action', {
        method: 'POST',
        body: JSON.stringify({ action, payload }),
      });
      const data = await resp.json();
      if (!resp.ok || data.ok === false) {
        showToast(data.error || 'Action failed');
      }
      return data;
    } catch (err) {
      if (err.message !== 'Unauthorized') {
        showToast('Connection error');
      }
      return null;
    }
  }

  // Wake Lock
  function hasActiveWakeLock() {
    return Boolean(state.wakeLock && !state.wakeLock.released);
  }

  async function requestWakeLock(opts = {}) {
    const silent = Boolean(opts && opts.silent);
    const reacquireOnly = Boolean(opts && opts.reacquireOnly);
    if (!('wakeLock' in navigator)) {
      if (!silent) showToast('Screen Wake Lock not supported on this browser');
      return false;
    }
    if (hasActiveWakeLock()) {
      state.wakeEnabled = true;
      updateWakeButton();
      return true;
    }
    if (state.wakeLockPending) return false;
    if (document.visibilityState !== 'visible') {
      if (!reacquireOnly) {
        state.wakeEnabled = true;
        updateWakeButton();
      }
      return false;
    }

    state.wakeLockPending = true;
    try {
      const sentinel = await navigator.wakeLock.request('screen');
      if (reacquireOnly && !state.wakeEnabled) {
        try {
          await sentinel.release();
        } catch (_) {}
        return false;
      }
      state.wakeLock = sentinel;
      state.wakeEnabled = true;
      sentinel.addEventListener('release', () => {
        if (state.wakeLock === sentinel) {
          state.wakeLock = null;
        }
        updateWakeButton();
      });
      updateWakeButton();
      return true;
    } catch (_) {
      state.wakeLock = null;
      if (!reacquireOnly) {
        state.wakeEnabled = false;
      }
      updateWakeButton();
      if (!silent) {
        showToast('Could not keep screen awake (check Battery Saver)');
      }
      return false;
    } finally {
      state.wakeLockPending = false;
    }
  }

  async function releaseWakeLock() {
    state.wakeEnabled = false;
    const lock = state.wakeLock;
    state.wakeLock = null;
    if (lock) {
      try {
        await lock.release();
      } catch (_) {}
    }
    updateWakeButton();
  }

  function reacquireWakeLockIfNeeded() {
    if (state.wakeEnabled && !hasActiveWakeLock() && document.visibilityState === 'visible') {
      requestWakeLock({ silent: true, reacquireOnly: true });
    }
  }

  function updateWakeButton() {
    const btn = document.getElementById('wakeLockBtn');
    const txt = document.getElementById('wakeText');
    if (!btn || !txt) return;
    btn.classList.toggle('active', state.wakeEnabled);
    btn.setAttribute('aria-pressed', state.wakeEnabled ? 'true' : 'false');
    txt.textContent = state.wakeEnabled ? 'Awake: On' : 'Awake: Off';
  }

  function isPinModalHidden() {
    const modal = document.getElementById('pinModal');
    return !modal || modal.classList.contains('hidden');
  }

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible') return;
    reacquireWakeLockIfNeeded();
    if (isPinModalHidden()) {
      if (!state.ws || state.ws.readyState === WebSocket.CLOSED || state.ws.readyState === WebSocket.CLOSING) {
        state.reconnectDelayMs = 1000;
        connectWebSocket();
      } else if (state.ws.readyState === WebSocket.OPEN) {
        try {
          state.ws.send(JSON.stringify({ type: 'ping' }));
        } catch (_) {}
        if (state.desiredPhoneTts && !state.phoneTtsEnabled) {
          sendAudioRouteState(true);
        }
      }
    }
    if (state.desiredPhoneTts && state.audioCtx && state.audioCtx.state === 'suspended' && typeof state.audioCtx.resume === 'function') {
      state.audioCtx.resume().catch(() => {});
    }
  });

  window.addEventListener('focus', reacquireWakeLockIfNeeded);

  window.addEventListener('online', () => {
    if (isPinModalHidden() && (!state.ws || state.ws.readyState === WebSocket.CLOSED || state.ws.readyState === WebSocket.CLOSING)) {
      state.reconnectDelayMs = 1000;
      connectWebSocket();
    }
  });

  document.addEventListener('pointerdown', () => {
    reacquireWakeLockIfNeeded();
    if ((state.phoneTtsEnabled || state.desiredPhoneTts) && state.audioCtx && state.audioCtx.state === 'suspended' && typeof state.audioCtx.resume === 'function') {
      state.audioCtx.resume().then(() => {
        state.needsAudioGesture = false;
      }).catch(() => {});
    }
  }, { passive: true });

  // Dynamic Tab Bar Rendering
  function normalizeTabs(rawTabs) {
    const list = Array.isArray(rawTabs) ? rawTabs.filter((t) => t && t.id) : [];
    const withoutHud = list.filter((t) => t.id !== 'hud');
    const hud = list.find((t) => t.id === 'hud') || UNIVERSAL_HUD_TAB;
    return [hud, ...withoutHud];
  }

  function renderTabBar() {
    const nav = document.getElementById('companion-tab-bar');
    if (!nav) return;

    const tabs = state.companionTabs;
    nav.innerHTML = tabs
      .map((t) => {
        const activeCls = t.id === state.activeTabId ? 'active' : '';
        return `
          <button type="button" class="nav-tab ${activeCls}" data-tab-id="${escapeHtml(t.id)}">
            <span class="nav-icon">${escapeHtml(t.icon || '📋')}</span>
            <span class="nav-label">${escapeHtml(t.label || t.id)}</span>
          </button>`;
      })
      .join('');

    nav.querySelectorAll('.nav-tab').forEach((btn) => {
      btn.addEventListener('click', () => switchTab(btn.getAttribute('data-tab-id')));
    });
  }

  function getActiveTabObj() {
    return state.companionTabs.find((t) => t.id === state.activeTabId) || state.companionTabs[0] || UNIVERSAL_HUD_TAB;
  }

  function renderActiveTabWidget() {
    const tab = getActiveTabObj();
    const data = state.tabData[tab.id];
    if (tab.widget === 'documents') {
      renderDocumentsWidget(data);
    } else if (tab.widget === 'inventory') {
      renderInventoryWidget(data);
    } else if (tab.widget === 'plotter') {
      renderPlotterWidget(data);
    } else if (tab.widget === 'projects') {
      renderProjectsWidget(data);
    } else if (tab.widget === 'objectives') {
      renderObjectivesWidget(data);
    } else if (tab.widget === 'ttrpg_party') {
      renderTtrpgPartyWidget(data);
    } else if (tab.widget === 'ttrpg_inventory') {
      renderTtrpgInventoryWidget(data);
    } else if (tab.widget === 'ttrpg_journal') {
      renderTtrpgJournalWidget(data);
    }
  }

  function switchTab(tabId) {
    const found = state.companionTabs.find((t) => t.id === tabId);
    const target = found || state.companionTabs[0] || UNIVERSAL_HUD_TAB;
    state.activeTabId = target.id;

    const activePaneId = WIDGET_PANES[target.widget] || 'pane-hud';
    Object.values(WIDGET_PANES).forEach((paneId) => {
      const el = document.getElementById(paneId);
      if (el) {
        el.classList.toggle('active', paneId === activePaneId);
        el.classList.toggle('hidden', paneId !== activePaneId);
      }
    });

    document.querySelectorAll('#companion-tab-bar .nav-tab').forEach((btn) => {
      btn.classList.toggle('active', btn.getAttribute('data-tab-id') === state.activeTabId);
    });

    const isHud = target.widget === 'hud';
    const hudBar = document.getElementById('hudControlBar');
    if (hudBar) hudBar.classList.toggle('hidden', !isHud);
    const micFab = document.getElementById('hudMicBtn');
    if (micFab) micFab.classList.toggle('hidden', !isHud);

    renderActiveTabWidget();
  }

  // Renderers
  function applyUiPrefs(prefs) {
    if (!prefs || typeof prefs !== 'object') return;
    if (prefs.mic_handedness === 'left' || prefs.mic_handedness === 'right') {
      state.micHandedness = prefs.mic_handedness;
      const micFab = document.getElementById('hudMicBtn');
      if (micFab) {
        micFab.classList.toggle('hand-left', state.micHandedness === 'left');
        micFab.classList.toggle('hand-right', state.micHandedness !== 'left');
      }
    }
    if (prefs.hud_colors && typeof prefs.hud_colors === 'object') {
      state.hudColors = { ...DEFAULT_HUD_COLORS, ...prefs.hud_colors };
      renderStatus(state.lastStatusObj);
    }
  }

  function renderStatus(statusObj) {
    state.lastStatusObj = statusObj || { state: 'standby', message: '' };
    const st = String((statusObj && statusObj.state) || 'standby').toLowerCase();
    const msg = String((statusObj && statusObj.message) || '').toLowerCase();

    let meta = HUD_STATE_META[st] || null;
    if (!meta && msg.includes('execut')) meta = HUD_STATE_META.executing;
    if (!meta && msg.includes('think')) meta = HUD_STATE_META.thinking;
    if (!meta) meta = HUD_STATE_META.standby;

    const colorHex = state.hudColors[meta.colorKey] || DEFAULT_HUD_COLORS[meta.colorKey] || '#8e9bb0';
    const badge = document.getElementById('hudStateBadge');
    const dot = document.getElementById('hudStateDot');
    const txt = document.getElementById('hudStateBadgeText');
    if (badge) {
      badge.style.color = colorHex;
      badge.style.borderColor = colorHex;
      badge.style.boxShadow = meta.colorKey === 'standby' ? 'none' : `0 0 10px ${colorHex}44`;
    }
    if (dot) {
      dot.style.background = colorHex;
      dot.style.boxShadow = meta.colorKey === 'standby' ? 'none' : `0 0 6px ${colorHex}`;
    }
    if (txt) {
      txt.textContent = meta.label;
    }
  }

  function formatSpeakerBadge(item) {
    const name = String(item.speaker_name || '').trim();
    const pos = String(item.speaker_position || '').trim();
    if (name && pos && name.toLowerCase() !== pos.toLowerCase()) {
      return `${name} • ${pos}`;
    }
    if (name || pos) return name || pos;
    if (item.agent_name) return String(item.agent_name);
    return item.type === 'user' ? 'You' : 'Soleneth';
  }

  function renderTranscript(items) {
    const liveEl = document.getElementById('liveSpeechText');
    const badgeEl = document.getElementById('liveSpeakerBadge');
    const listEl = document.getElementById('transcriptList');
    if (!Array.isArray(items) || items.length === 0) {
      if (liveEl) {
        liveEl.textContent = 'Waiting for Soleneth…';
        liveEl.classList.add('muted');
      }
      if (badgeEl) badgeEl.classList.add('hidden');
      if (listEl) listEl.innerHTML = '<div class="empty-state">No recent utterances yet.</div>';
      return;
    }

    const latestSpoken = [...items].reverse().find((x) => x.type === 'assistant' && x.text) || items[items.length - 1];
    if (latestSpoken && liveEl) {
      liveEl.textContent = latestSpoken.text || '';
      liveEl.classList.remove('muted');
      if (badgeEl) {
        badgeEl.textContent = formatSpeakerBadge(latestSpoken);
        badgeEl.classList.remove('hidden');
      }
    }

    if (listEl) {
      const ordered = [...items].reverse();
      listEl.innerHTML = ordered
        .map((it) => {
          const kind = it.type === 'user' ? 'user' : 'assistant';
          const speaker = escapeHtml(formatSpeakerBadge(it));
          const text = escapeHtml(it.text || '');
          return `
            <div class="transcript-item ${kind}">
              <div class="transcript-meta">
                <span class="transcript-speaker">${speaker}</span>
                <span>${kind === 'user' ? 'Voice' : 'Spoken'}</span>
              </div>
              <div class="transcript-body">${text}</div>
            </div>`;
        })
        .join('');
    }
  }

  function renderActiveGameHeader(gameObj) {
    // Active HUD state is rendered continuously in #hudStateBadge by renderStatus()
    void gameObj;
  }

  function applyDocPreviewDriveState(doc) {
    const driveLink = document.getElementById('docPreviewDriveLink');
    const syncBtn = document.getElementById('docPreviewSyncBtn');
    const driveUrl = doc && doc.drive_url ? String(doc.drive_url) : '';
    const driveState = (doc && doc.drive_sync_state) || (doc && doc.drive_synced ? 'synced' : 'unsynced');

    if (driveLink) {
      if (driveUrl) {
        driveLink.href = driveUrl;
        driveLink.classList.remove('hidden');
      } else {
        driveLink.classList.add('hidden');
        driveLink.removeAttribute('href');
      }
    }

    if (syncBtn) {
      syncBtn.disabled = false;
      syncBtn.classList.remove('is-synced', 'is-outdated');
      if (driveState === 'synced') {
        syncBtn.textContent = '✓ Synced';
        syncBtn.classList.add('is-synced');
        syncBtn.title = 'Re-sync in place';
      } else if (driveState === 'outdated') {
        syncBtn.textContent = '↻ Update Drive';
        syncBtn.classList.add('is-outdated');
        syncBtn.title = 'Local edits detected — update existing Drive file';
      } else {
        syncBtn.textContent = '☁️ Sync to Drive';
        syncBtn.title = 'Sync this document to Google Drive';
      }
    }
  }

  function renderDocumentsListItems(docs) {
    const listEl = document.getElementById('documentsList');
    if (!listEl) return;
    const arr = Array.isArray(docs) ? docs : [];
    const q = state.docSearch.trim().toLowerCase();
    const filtered = q
      ? arr.filter((d) => String(d.title || d.filename || '').toLowerCase().includes(q))
      : arr;
    if (!filtered.length) {
      listEl.innerHTML = `<div class="empty-state">${q ? 'No matching documents.' : 'No saved documents in this category.'}</div>`;
      return;
    }
    listEl.innerHTML = filtered.map((d) => {
      const cat = state.selectedDocCategory || 'dossiers';
      const title = escapeHtml(d.title || d.filename || 'Untitled');
      const fname = escapeHtml(d.filename || '');
      const meta = d.meta_summary || [d.date, d.time].filter(Boolean).join(' ') || fname;
      const driveState = d.drive_sync_state || (d.drive_synced ? 'synced' : 'unsynced');
      let actionsHtml = '';
      if (driveState === 'synced') {
        const chipHtml = d.drive_url
          ? `<a class="doc-drive-chip synced" href="${escapeHtml(d.drive_url)}" target="_blank" rel="noopener noreferrer" data-drive-open="1">✓ Drive ↗</a>`
          : `<span class="doc-drive-chip synced">✓ Synced</span>`;
        actionsHtml = `${chipHtml}<button type="button" class="btn-secondary doc-resync-icon-btn" data-sync-doc="${fname}" data-doc-cat="${escapeHtml(cat)}" title="Re-sync in place">↻</button>`;
      } else if (driveState === 'outdated') {
        actionsHtml = `<button type="button" class="btn-secondary doc-sync-btn is-outdated" data-sync-doc="${fname}" data-doc-cat="${escapeHtml(cat)}">↻ Update</button>`;
      } else {
        actionsHtml = `<button type="button" class="btn-secondary doc-sync-btn" data-sync-doc="${fname}" data-doc-cat="${escapeHtml(cat)}">☁️ Sync</button>`;
      }
      return `
        <div class="doc-row">
          <div class="doc-row-main" data-open-doc="${fname}" data-doc-cat="${escapeHtml(cat)}">
            <div class="doc-row-title">${title}</div>
            <div class="doc-row-meta">${escapeHtml(meta)}</div>
          </div>
          <div class="doc-row-actions">
            ${actionsHtml}
          </div>
        </div>`;
    }).join('');

    listEl.querySelectorAll('[data-open-doc]').forEach((el) => {
      el.addEventListener('click', () => {
        openDocumentPreview(el.getAttribute('data-doc-cat'), el.getAttribute('data-open-doc'));
      });
    });
    listEl.querySelectorAll('[data-drive-open]').forEach((el) => {
      el.addEventListener('click', (ev) => {
        ev.stopPropagation();
      });
    });
    listEl.querySelectorAll('[data-sync-doc]').forEach((btn) => {
      btn.addEventListener('click', async (ev) => {
        ev.stopPropagation();
        await syncDocumentToDrive(btn.getAttribute('data-doc-cat'), btn.getAttribute('data-sync-doc'), btn);
      });
    });
  }

  function renderDocumentsWidget(tabDocData) {
    document.querySelectorAll('.doc-cat-tab').forEach((btn) => {
      btn.classList.toggle('active', btn.getAttribute('data-doc-cat') === state.selectedDocCategory);
    });
    if (tabDocData && Array.isArray(tabDocData.documents) && state.selectedDocCategory === 'dossiers' && state.docsList.length === 0) {
      state.docsList = tabDocData.documents;
    }
    renderDocumentsListItems(state.docsList);
  }

  async function loadDocumentsCategory(category, query = '') {
    state.selectedDocCategory = category || 'dossiers';
    document.querySelectorAll('.doc-cat-tab').forEach((btn) => {
      btn.classList.toggle('active', btn.getAttribute('data-doc-cat') === state.selectedDocCategory);
    });
    const listSection = document.getElementById('docListSection');
    const previewPanel = document.getElementById('docPreviewPanel');
    if (listSection) listSection.classList.remove('hidden');
    if (previewPanel) previewPanel.classList.add('hidden');

    try {
      const qs = new URLSearchParams({ category: state.selectedDocCategory, q: query || '' }).toString();
      const resp = await apiFetch(`/api/companion/documents?${qs}`);
      const data = await resp.json();
      if (resp.ok && data.success !== false) {
        state.docsList = Array.isArray(data.documents) ? data.documents : [];
        renderDocumentsListItems(state.docsList);
      }
    } catch (err) {
      if (err.message !== 'Unauthorized') showToast('Could not load documents');
    }
  }

  async function openDocumentPreview(category, filename) {
    if (!filename) return;
    try {
      const qs = new URLSearchParams({ category: category || 'dossiers', filename }).toString();
      const resp = await apiFetch(`/api/companion/documents/content?${qs}`);
      const data = await resp.json();
      if (!resp.ok || !data.success || !data.document) {
        showToast((data && data.error) || 'Failed loading document');
        return;
      }
      const doc = data.document;
      state.previewDoc = {
        category: data.category || category,
        filename: doc.filename || filename,
        title: doc.title || filename,
        drive_sync_state: doc.drive_sync_state || (doc.drive_synced ? 'synced' : 'unsynced'),
        drive_synced: Boolean(doc.drive_synced),
        drive_url: doc.drive_url || '',
        drive_file_id: doc.drive_file_id || '',
      };
      const listSection = document.getElementById('docListSection');
      const previewPanel = document.getElementById('docPreviewPanel');
      const titleEl = document.getElementById('docPreviewTitle');
      const bodyEl = document.getElementById('docPreviewBody');
      if (titleEl) titleEl.textContent = state.previewDoc.title;
      if (bodyEl) {
        bodyEl.innerHTML = doc.rendered_html || `<pre>${escapeHtml(doc.plain_text || '')}</pre>`;
        bodyEl.querySelectorAll('table:not(.doc-pptx-canvas-table)').forEach((tbl) => {
          if (!tbl.parentElement || !tbl.parentElement.classList.contains('doc-table-wrap')) {
            const wrap = document.createElement('div');
            wrap.className = 'doc-table-wrap';
            tbl.parentNode.insertBefore(wrap, tbl);
            wrap.appendChild(tbl);
          }
        });
        bodyEl.querySelectorAll('.doc-xlsx-tab-btn').forEach((tabBtn) => {
          tabBtn.addEventListener('click', () => {
            const idx = tabBtn.dataset.xlsxSheet;
            bodyEl.querySelectorAll('.doc-xlsx-tab-btn').forEach((b) => {
              b.classList.toggle('active', b.dataset.xlsxSheet === idx);
            });
            bodyEl.querySelectorAll('.doc-xlsx-sheet').forEach((s) => {
              s.classList.toggle('active', s.dataset.sheetIdx === idx);
            });
          });
        });
        const notesChk = bodyEl.querySelector('#togglePptxNotesChk');
        if (notesChk) {
          notesChk.addEventListener('change', () => {
            const hide = !notesChk.checked;
            bodyEl.querySelectorAll('.doc-pptx-notes').forEach((n) => n.classList.toggle('hidden-notes', hide));
          });
        }
        bodyEl.scrollTop = 0;
        bodyEl.scrollLeft = 0;
      }
      applyDocPreviewDriveState(state.previewDoc);
      if (listSection) listSection.classList.add('hidden');
      if (previewPanel) previewPanel.classList.remove('hidden');
    } catch (err) {
      if (err.message !== 'Unauthorized') showToast('Could not open document');
    }
  }

  async function syncDocumentToDrive(category, filename, btnEl = null) {
    if (!filename) return;
    const targetCat = category || 'dossiers';
    const origLabel = btnEl ? btnEl.textContent : '';
    let succeeded = false;
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = btnEl.classList.contains('doc-resync-icon-btn') ? '…' : 'Syncing…';
    }
    try {
      const res = await postAction('sync_document_to_drive', { category: targetCat, filename });
      if (res && res.ok) {
        succeeded = true;
        const driveUrl = res.drive_url || res.url || '';
        const driveFileId = res.file_id || '';
        const driveFolder = res.drive_folder || '';
        showToast(res.updated ? 'Updated existing file in Google Drive!' : 'Synced to Google Drive!');

        if (Array.isArray(state.docsList)) {
          const item = state.docsList.find((d) => d && d.filename === filename);
          if (item) {
            item.drive_synced = true;
            item.drive_sync_state = 'synced';
            item.drive_url = driveUrl;
            item.drive_file_id = driveFileId;
            item.drive_folder = driveFolder;
          }
        }
        if (state.previewDoc && state.previewDoc.filename === filename && state.previewDoc.category === targetCat) {
          state.previewDoc.drive_synced = true;
          state.previewDoc.drive_sync_state = 'synced';
          state.previewDoc.drive_url = driveUrl;
          state.previewDoc.drive_file_id = driveFileId;
          applyDocPreviewDriveState(state.previewDoc);
        }
        renderDocumentsListItems(state.docsList);
      } else {
        showToast((res && res.error) || 'Google Drive sync failed');
      }
    } finally {
      if (btnEl && btnEl.isConnected && !succeeded) {
        btnEl.disabled = false;
        btnEl.textContent = origLabel || '☁️ Sync';
      }
      if (!succeeded && state.previewDoc && state.previewDoc.filename === filename && state.previewDoc.category === targetCat) {
        const previewBtn = document.getElementById('docPreviewSyncBtn');
        if (previewBtn && previewBtn !== btnEl) previewBtn.disabled = false;
      }
    }
  }

  function renderInventoryWidget(inv) {
    const titleEl = document.getElementById('invTitle');
    const capEl = document.getElementById('invCapacityText');
    const barWrap = document.getElementById('invBarWrap');
    const barFill = document.getElementById('invBarFill');
    const listEl = document.getElementById('inventoryList');
    if (!inv || typeof inv !== 'object') {
      if (listEl) listEl.innerHTML = '<div class="empty-state">Inventory is empty.</div>';
      return;
    }

    const count = Number(inv.used != null ? inv.used : inv.count || 0);
    const cap = Number(inv.max != null ? inv.max : inv.capacity || 0);
    if (titleEl) {
      titleEl.textContent = inv.source === 'ttrpg' && inv.character_name
        ? `${inv.character_name} — Inventory`
        : 'Ship Cargo / Inventory';
    }
    if (capEl) {
      capEl.textContent = cap > 0 ? `Cargo: ${count} / ${cap} t` : `${count} items`;
    }
    if (barWrap && barFill) {
      if (cap > 0) {
        barWrap.classList.remove('hidden');
        const pct = Math.min(100, Math.round((count / cap) * 100));
        barFill.style.width = `${pct}%`;
      } else {
        barWrap.classList.add('hidden');
      }
    }

    let items = Array.isArray(inv.items) ? [...inv.items] : [];
    const q = state.invSearch.trim().toLowerCase();
    if (q) {
      items = items.filter((it) => String(it.name || '').toLowerCase().includes(q));
    }
    if (state.invSortByCount) {
      items.sort((a, b) => Number(b.count || 0) - Number(a.count || 0) || String(a.name).localeCompare(String(b.name)));
    } else {
      items.sort((a, b) => String(a.name || '').localeCompare(String(b.name || '')));
    }

    if (listEl) {
      if (!items.length) {
        listEl.innerHTML = `<div class="empty-state">${q ? 'No matching items.' : 'Inventory is empty.'}</div>`;
      } else {
        listEl.innerHTML = items
          .map((it) => `
            <div class="item-row">
              <span class="item-name">${escapeHtml(it.name)}</span>
              <span class="item-count">${Number(it.count || 0)}</span>
            </div>`)
          .join('');
      }
    }
  }

  function renderPlotterWidget(plotter) {
    const nextCard = document.getElementById('routeNextHopCard');
    const hopsEl = document.getElementById('routeHopsList');
    const sumEl = document.getElementById('routeSummaryBadge');
    const routes = (plotter && plotter.routes) || {};

    document.querySelectorAll('.route-pill').forEach((btn) => {
      const rt = btn.getAttribute('data-route');
      btn.classList.toggle('active', rt === state.selectedRouteType);
    });

    const route = routes[state.selectedRouteType];
    if (!route || !Array.isArray(route.hops) || route.hops.length === 0) {
      if (nextCard) nextCard.innerHTML = '<div class="empty-state">No plotted route in this mode.</div>';
      if (hopsEl) hopsEl.innerHTML = '';
      if (sumEl) sumEl.textContent = '';
      return;
    }

    const hops = route.hops;
    const curIdx = Number(route.current_hop_index || 0);
    const nextHop = hops[curIdx] || null;
    const isActive = plotter.active_route_type === state.selectedRouteType;
    const remainingHops = Math.max(0, hops.length - curIdx);

    if (sumEl) {
      sumEl.textContent = `${remainingHops} / ${hops.length} hops left`;
    }

    if (nextCard) {
      if (nextHop) {
        const sysName = String(nextHop.system || 'Unknown');
        const dist = nextHop.distance_ly != null ? `${Number(nextHop.distance_ly).toFixed(1)} ly` : '';
        const remDist = nextHop.remaining_ly != null ? `${Number(nextHop.remaining_ly).toFixed(1)} ly rem` : '';
        const metaParts = [
          nextHop.star_class || (nextHop.neutron ? 'Neutron' : ''),
          dist,
          remDist,
          `${remainingHops} jumps left`,
        ].filter(Boolean);

        nextCard.innerHTML = `
          <div class="next-hop-kicker">NEXT HOP ${isActive ? '• ACTIVE ROUTE' : ''}</div>
          <div class="next-hop-system">${escapeHtml(sysName)}</div>
          <div class="next-hop-meta">${metaParts.map((m) => `<span>${escapeHtml(m)}</span>`).join(' • ')}</div>
          <div class="next-hop-actions">
            <button type="button" id="btnCopyNextHop" class="btn-secondary">Copy System</button>
            <button type="button" id="btnSetActiveRoute" class="btn-primary">${isActive ? 'Active Route' : 'Set Active'}</button>
          </div>`;

        document.getElementById('btnCopyNextHop').onclick = async () => {
          try {
            if (navigator.clipboard && navigator.clipboard.writeText) {
              await navigator.clipboard.writeText(sysName);
            }
          } catch (_) {}
          await postAction('copy_next_system', { system_name: sysName, route_type: state.selectedRouteType });
          showToast(`Copied ${sysName}`);
        };

        document.getElementById('btnSetActiveRoute').onclick = async () => {
          await postAction('set_active_plotter_route', { route_type: state.selectedRouteType });
          showToast(`Active route: ${state.selectedRouteType}`);
        };
      } else {
        nextCard.innerHTML = '<div class="empty-state">Route complete!</div>';
      }
    }

    if (hopsEl) {
      hopsEl.innerHTML = hops
        .map((h, idx) => {
          const cls = idx < curIdx ? 'passed' : idx === curIdx ? 'current' : '';
          const detail = h.station ? `${h.station}` : h.body ? `${h.body}` : (h.neutron ? 'Neutron boost' : '');
          const dist = h.distance_ly != null ? `${Number(h.distance_ly).toFixed(1)} ly` : '';
          return `
            <div class="hop-row ${cls}">
              <div>
                <div style="font-weight:700">${idx + 1}. ${escapeHtml(h.system || '')}</div>
                ${detail ? `<div style="font-size:0.78rem;color:var(--text-dim)">${escapeHtml(detail)}</div>` : ''}
              </div>
              <span class="badge-muted">${escapeHtml(dist)}</span>
            </div>`;
        })
        .join('');
    }
  }

  function renderProjectsWidget(projData) {
    const listEl = document.getElementById('constructionList');
    if (!listEl) return;
    const projects = Array.isArray(projData) ? projData : (projData && Array.isArray(projData.projects) ? projData.projects : []);
    if (projects.length === 0) {
      listEl.innerHTML = '<div class="empty-state">No active construction projects detected.</div>';
      return;
    }

    listEl.innerHTML = projects
      .map((proj) => {
        const pct = Number(proj.progress_pct || 0).toFixed(1);
        const siteTitle = proj.site_number ? `${proj.label || 'Construction Site'} #${proj.site_number}` : (proj.label || 'Construction Site');
        const resources = Array.isArray(proj.resources) ? [...proj.resources] : [];
        resources.sort((a, b) => {
          const aDone = Number(a.remaining || 0) <= 0 ? 1 : 0;
          const bDone = Number(b.remaining || 0) <= 0 ? 1 : 0;
          if (aDone !== bDone) return aDone - bDone;
          return Number(b.remaining || 0) - Number(a.remaining || 0);
        });

        const rowsHtml = resources
          .map((r) => {
            const done = Number(r.remaining || 0) <= 0;
            return `
              <div class="commodity-row ${done ? 'done' : ''}">
                <span>${escapeHtml(r.name)}</span>
                <span class="badge-muted">${Number(r.delivered || 0)} / ${Number(r.required || 0)}</span>
                <span class="commodity-rem">${done ? 'Done' : `${Number(r.remaining || 0)} t`}</span>
              </div>`;
          })
          .join('');

        return `
          <div class="project-card">
            <div class="project-head">
              <div>
                <div class="project-title">${escapeHtml(siteTitle)}: ${escapeHtml(proj.name || '')}</div>
                <div class="project-sub">${escapeHtml(proj.system || '')} • ${Number(proj.remaining_total || 0)} t remaining</div>
              </div>
              <span class="project-pct">${pct}%</span>
            </div>
            <div class="progress-track">
              <div class="progress-fill" style="width:${Math.min(100, Number(proj.progress_pct || 0))}%"></div>
            </div>
            <div class="commodity-table">${rowsHtml}</div>
          </div>`;
      })
      .join('');
  }

  function renderObjectivesWidget(objData) {
    const container = document.getElementById('objectivesContainer');
    if (!container) return;

    const d = objData && typeof objData === 'object' ? objData : {};
    const activeQuest = String(d.active_quest || '').trim();
    const objectives = Array.isArray(d.objectives) ? d.objectives.filter(Boolean) : [];
    const notes = Array.isArray(d.notes) ? d.notes.filter(Boolean) : [];
    const updatedAt = d.updated_at ? new Date(Number(d.updated_at) * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';

    if (!activeQuest && objectives.length === 0 && notes.length === 0) {
      container.innerHTML = `
        <div class="card">
          <div class="empty-state">No active quest tracked yet. Ask Soleneth: 'Track my current quest' or check your quest log.</div>
        </div>`;
      return;
    }

    const headerHtml = `
      <div class="quest-header-card">
        <div class="quest-kicker">ACTIVE QUEST / GOAL</div>
        <div class="quest-title">${escapeHtml(activeQuest || 'Current Objectives')}</div>
        ${updatedAt ? `<div class="updated-ts">Last updated: ${escapeHtml(updatedAt)}</div>` : ''}
      </div>`;

    const objectivesHtml = objectives.length
      ? `<div class="card">
           <div class="card-title">Objective Steps</div>
           <ul class="objective-list">
             ${objectives.map((step) => `<li class="objective-item">${escapeHtml(step)}</li>`).join('')}
           </ul>
         </div>`
      : '';

    const notesHtml = notes.length
      ? `<div class="card">
           <div class="card-title">Recent Vision &amp; Scratchpad Notes</div>
           <ul class="notes-list">
             ${notes.map((n) => `<li class="note-item">${escapeHtml(n)}</li>`).join('')}
           </ul>
         </div>`
      : '';

    container.innerHTML = headerHtml + objectivesHtml + notesHtml;
  }

  function renderTtrpgPartyWidget(data) {
    const initCard = document.getElementById('ttrpgInitiativeCard');
    const listEl = document.getElementById('ttrpgPartyList');
    const d = data && typeof data === 'object' ? data : {};
    const chars = Array.isArray(d.characters) ? d.characters : [];
    const initOrder = Array.isArray(d.initiative_order) ? d.initiative_order : [];
    const activeIdx = Number(d.active_turn_index || 0);

    if (initCard) {
      if (initOrder.length > 0) {
        initCard.classList.remove('hidden');
        const rows = initOrder.map((entry, idx) => {
          const nm = typeof entry === 'string' ? entry : (entry && (entry.name || entry.id)) || 'Combatant';
          const roll = entry && typeof entry === 'object' && entry.initiative != null ? entry.initiative : '';
          return `
            <div class="init-row ${idx === activeIdx ? 'active-turn' : ''}">
              <span>${idx === activeIdx ? '▶ ' : ''}${escapeHtml(nm)}</span>
              <span class="badge-muted">${roll !== '' ? escapeHtml(roll) : ''}</span>
            </div>`;
        }).join('');
        initCard.innerHTML = `
          <div class="capacity-row">
            <span class="card-title">Combat Initiative</span>
            <span class="capacity-text">Round ${Number(d.current_round || 1)}</span>
          </div>
          ${rows}`;
      } else {
        initCard.classList.add('hidden');
        initCard.innerHTML = '';
      }
    }

    if (!listEl) return;
    if (chars.length === 0) {
      listEl.innerHTML = '<div class="empty-state">No party characters loaded in this campaign yet.</div>';
      return;
    }

    listEl.innerHTML = chars.map((c) => {
      const cur = Number(c.current_health || 0);
      const mx = Math.max(1, Number(c.max_health || 1));
      const pct = Math.max(0, Math.min(100, Math.round((cur / mx) * 100)));
      const conds = Array.isArray(c.conditions) ? c.conditions : [];
      const slots = Array.isArray(c.spell_slots) ? c.spell_slots : [];
      return `
        <div class="ttrpg-char-card ${c.is_focused ? 'focused' : ''}">
          <div class="ttrpg-char-head">
            <div>
              <div class="ttrpg-char-name">${escapeHtml(c.name)}</div>
              <div class="ttrpg-char-sub">${escapeHtml([c.species, c.class_and_level].filter(Boolean).join(' • ') || 'Adventurer')}</div>
            </div>
            <span class="capacity-text">${cur} / ${mx} HP${c.temp_hp ? ` (+${Number(c.temp_hp)})` : ''}</span>
          </div>
          <div class="progress-track">
            <div class="progress-fill" style="width:${pct}%"></div>
          </div>
          <div class="ttrpg-stats-row">
            <span class="ttrpg-stat-pill">AC ${Number(c.armor_class || 10)}</span>
            ${c.speed ? `<span class="ttrpg-stat-pill">Speed ${escapeHtml(c.speed)}</span>` : ''}
            ${c.initiative ? `<span class="ttrpg-stat-pill">Init ${escapeHtml(c.initiative)}</span>` : ''}
            ${slots.map((s) => `<span class="ttrpg-stat-pill">${escapeHtml(s)}</span>`).join('')}
            ${conds.map((cd) => `<span class="ttrpg-cond-pill">${escapeHtml(cd)}</span>`).join('')}
          </div>
        </div>`;
    }).join('');
  }

  function renderTtrpgInventoryWidget(data) {
    const pillsEl = document.getElementById('ttrpgCharPills');
    const titleEl = document.getElementById('ttrpgInvTitle');
    const currEl = document.getElementById('ttrpgCurrencyText');
    const listEl = document.getElementById('ttrpgInventoryList');
    const d = data && typeof data === 'object' ? data : {};
    const chars = Array.isArray(d.characters) ? d.characters : [];

    if (!chars.length) {
      if (pillsEl) pillsEl.innerHTML = '';
      if (titleEl) titleEl.textContent = 'Character Gear';
      if (currEl) currEl.textContent = '';
      if (listEl) listEl.innerHTML = '<div class="empty-state">No party characters loaded yet.</div>';
      return;
    }

    if (!chars.some((c) => c.id === state.selectedTtrpgCharId)) {
      state.selectedTtrpgCharId = d.focused_character_id || chars[0].id;
    }
    const activeChar = chars.find((c) => c.id === state.selectedTtrpgCharId) || chars[0];

    if (pillsEl) {
      pillsEl.innerHTML = chars.map((c) => `
        <button type="button" class="ttrpg-char-pill ${c.id === activeChar.id ? 'active' : ''}" data-char-id="${escapeHtml(c.id)}">
          ${escapeHtml(c.name)}
        </button>`).join('');
      pillsEl.querySelectorAll('.ttrpg-char-pill').forEach((btn) => {
        btn.addEventListener('click', () => {
          state.selectedTtrpgCharId = btn.getAttribute('data-char-id') || '';
          renderTtrpgInventoryWidget(d);
        });
      });
    }

    if (titleEl) titleEl.textContent = `${activeChar.name} — Gear`;
    if (currEl) {
      const curObj = activeChar.currency && typeof activeChar.currency === 'object' ? activeChar.currency : {};
      const parts = ['pp', 'gp', 'ep', 'sp', 'cp']
        .filter((k) => Number(curObj[k] || 0) > 0)
        .map((k) => `${Number(curObj[k])} ${k.toUpperCase()}`);
      currEl.textContent = parts.join(' • ') || `${(activeChar.items || []).length} items`;
    }

    let items = Array.isArray(activeChar.items) ? [...activeChar.items] : [];
    const q = state.ttrpgInvSearch.trim().toLowerCase();
    if (q) {
      items = items.filter((it) => String(it.name || '').toLowerCase().includes(q));
    }

    if (listEl) {
      if (!items.length) {
        listEl.innerHTML = `<div class="empty-state">${q ? 'No matching gear.' : 'Backpack is empty.'}</div>`;
      } else {
        listEl.innerHTML = items.map((it) => `
          <div class="item-row">
            <span class="item-name">${escapeHtml(it.name)}</span>
            <span class="item-count">${Number(it.count || 1)}</span>
          </div>`).join('');
      }
    }
  }

  function renderTtrpgJournalWidget(data) {
    const container = document.getElementById('ttrpgJournalContainer');
    if (!container) return;
    const d = data && typeof data === 'object' ? data : {};
    const quest = String(d.active_quest || '').trim();
    const loc = String(d.current_location || '').trim();
    const recap = String(d.latest_recap || '').trim();
    const clues = Array.isArray(d.clues) ? d.clues.filter(Boolean) : [];
    const journal = Array.isArray(d.journal) ? d.journal : [];

    if (!quest && !loc && !recap && clues.length === 0 && journal.length === 0) {
      container.innerHTML = '<div class="card"><div class="empty-state">No campaign quest or journal entries yet.</div></div>';
      return;
    }

    let html = `
      <div class="quest-header-card">
        <div class="quest-kicker">${escapeHtml(d.campaign_title || 'TTRPG CAMPAIGN')}</div>
        <div class="quest-title">${escapeHtml(quest || 'Current Adventure')}</div>
        ${loc ? `<div class="updated-ts">Location: ${escapeHtml(loc)}</div>` : ''}
      </div>`;

    if (recap) {
      html += `
        <div class="card">
          <div class="card-title">Latest Recap</div>
          <p class="hint-text" style="color:var(--text);line-height:1.45">${escapeHtml(recap)}</p>
        </div>`;
    }
    if (clues.length) {
      html += `
        <div class="card">
          <div class="card-title">Discovered Clues</div>
          <ul class="objective-list">${clues.map((c) => `<li class="objective-item">${escapeHtml(c)}</li>`).join('')}</ul>
        </div>`;
    }
    if (journal.length) {
      html += `
        <div class="card">
          <div class="card-title">Campaign Journal</div>
          <ul class="notes-list">${journal.map((j) => `<li class="note-item"><strong>${escapeHtml(j.title)}:</strong> ${escapeHtml(j.text)}</li>`).join('')}</ul>
        </div>`;
    }
    container.innerHTML = html;
  }

  function applyTabsPayload(payload) {
    if (!payload || typeof payload !== 'object') return;
    if (payload.active_game) {
      state.activeGame = payload.active_game;
      renderActiveGameHeader(state.activeGame);
    }
    state.companionTabs = normalizeTabs(payload.companion_tabs);
    state.tabData = payload.tab_data && typeof payload.tab_data === 'object' ? { ...payload.tab_data } : {};

    // Check active plotter route selection if plotter tab is present
    const plotterTab = state.companionTabs.find((t) => t.widget === 'plotter');
    if (plotterTab && state.tabData[plotterTab.id] && state.tabData[plotterTab.id].active_route_type) {
      state.selectedRouteType = state.tabData[plotterTab.id].active_route_type;
    }

    // Fall back to 'hud' if currently selected tab no longer exists in the new game
    if (!state.companionTabs.some((t) => t.id === state.activeTabId)) {
      state.activeTabId = 'hud';
    }

    renderTabBar();
    switchTab(state.activeTabId);
  }

  function applySnapshot(snap) {
    if (!snap || typeof snap !== 'object') return;
    state.snapshot = snap;
    if (snap.ui_prefs) applyUiPrefs(snap.ui_prefs);
    renderStatus(snap.engine_status);
    renderTranscript(snap.recent_transcript);
    applyTabsPayload({
      active_game: snap.active_game,
      companion_tabs: snap.companion_tabs,
      tab_data: snap.tab_data,
    });
    const docsTab = state.companionTabs.find((t) => t.widget === 'documents');
    if (docsTab && state.tabData[docsTab.id] && Array.isArray(state.tabData[docsTab.id].documents)) {
      if (state.selectedDocCategory === 'dossiers') {
        state.docsList = state.tabData[docsTab.id].documents;
        if (state.activeTabId === docsTab.id) renderDocumentsWidget(state.tabData[docsTab.id]);
      }
    }
  }

  function updateAudioRouteUi() {
    const btn = document.getElementById('audioRouteBtn');
    const icon = document.getElementById('audioRouteIcon');
    const txt = document.getElementById('audioRouteText');
    if (btn) {
      btn.classList.toggle('active', state.phoneTtsEnabled);
      btn.setAttribute('aria-pressed', state.phoneTtsEnabled ? 'true' : 'false');
    }
    if (icon) icon.textContent = state.phoneTtsEnabled ? '🔊' : '🔇';
    if (txt) txt.textContent = state.phoneTtsEnabled ? 'Phone Audio' : 'PC Audio';
  }

  function updateStopButtonUi() {
    const stopBtn = document.getElementById('stopSpeechBtn');
    if (!stopBtn) return;
    stopBtn.classList.toggle('hidden', !state.isAiSpeaking && state.activeSources.length === 0);
  }

  function ensureAudioContext(sampleRate) {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return null;
    try {
      if (navigator.audioSession && navigator.audioSession.type !== 'playback') {
        navigator.audioSession.type = 'playback';
      }
    } catch (_) {}
    const rate = Number(sampleRate || state.ttsSampleRate || 24000) || 24000;
    if (!state.audioCtx || state.audioCtx.state === 'closed') {
      try {
        state.audioCtx = new AudioCtx({ sampleRate: rate });
      } catch (_) {
        state.audioCtx = new AudioCtx();
      }
      state.nextPlayTime = 0;
    }
    if (state.audioCtx && state.audioCtx.state === 'suspended' && typeof state.audioCtx.resume === 'function') {
      state.audioCtx.resume().catch(() => {});
    }
    return state.audioCtx;
  }

  function flushPhoneAudio() {
    clearTimeout(state.pcmFlushTimer);
    state.pcmFlushTimer = null;
    state.pcmQueue = [];
    state.pcmQueuedSamples = 0;
    state.ttsBuffering = true;
    state.ttsUnderrunCount = 0;
    const sources = state.activeSources.splice(0, state.activeSources.length);
    for (const src of sources) {
      try {
        src.onended = null;
        src.stop();
        src.disconnect();
      } catch (_) {}
    }
    state.nextPlayTime = 0;
    state.isAiSpeaking = false;
    updateStopButtonUi();
  }

  function getPhonePrebufferSeconds(isRefill = false) {
    return isRefill ? 0.18 : 0.12;
  }

  function drainPcmQueue() {
    clearTimeout(state.pcmFlushTimer);
    state.pcmFlushTimer = null;
    if (!state.phoneTtsEnabled || !state.pcmQueue.length || state.pcmQueuedSamples <= 0) {
      return;
    }
    const ctx = ensureAudioContext(state.ttsSampleRate);
    if (!ctx) return;

    const sr = Number(state.ttsSampleRate || 24000) || 24000;
    const totalSamples = state.pcmQueuedSamples;
    const queued = state.pcmQueue.splice(0, state.pcmQueue.length);
    state.pcmQueuedSamples = 0;
    state.ttsBuffering = false;

    const floatBuf = ctx.createBuffer(1, totalSamples, sr);
    const channel = floatBuf.getChannelData(0);
    let offset = 0;
    for (let c = 0; c < queued.length; c++) {
      const int16 = queued[c];
      for (let i = 0; i < int16.length; i++) {
        channel[offset++] = int16[i] / 32768.0;
      }
    }

    const isStartingFromSilence = state.activeSources.length === 0 || !state.nextPlayTime || state.nextPlayTime <= ctx.currentTime + 0.01;
    if (isStartingFromSilence) {
      const fadeSamples = Math.min(72, totalSamples);
      for (let i = 0; i < fadeSamples; i++) {
        channel[i] *= i / fadeSamples;
      }
    }

    const source = ctx.createBufferSource();
    source.buffer = floatBuf;
    source.connect(ctx.destination);

    // Play raw 24 kHz 16-bit PCM directly at native 1.0x speed
    const startAt = Math.max(ctx.currentTime + 0.04, state.nextPlayTime || 0);
    state.nextPlayTime = startAt + floatBuf.duration;
    state.isAiSpeaking = true;
    state.activeSources.push(source);
    updateStopButtonUi();

    source.onended = () => {
      const idx = state.activeSources.indexOf(source);
      if (idx !== -1) state.activeSources.splice(idx, 1);
      if (state.activeSources.length === 0) {
        updateStopButtonUi();
      }
    };
    source.start(startAt);
  }

  function enqueuePcmChunk(arrayBuffer) {
    if (!state.phoneTtsEnabled || !(arrayBuffer instanceof ArrayBuffer) || arrayBuffer.byteLength < 2) {
      return;
    }
    const ctx = ensureAudioContext(state.ttsSampleRate);
    if (!ctx) return;

    const usableBytes = arrayBuffer.byteLength - (arrayBuffer.byteLength % 2);
    const int16 = new Int16Array(arrayBuffer, 0, usableBytes / 2);
    if (int16.length === 0) return;

    // If previous buffered audio ran dry while stream is still active, re-enter prebuffer
    // instead of scheduling fragmented 30ms underrun hops.
    if (!state.ttsBuffering && state.activeSources.length === 0 && state.nextPlayTime > 0 && ctx.currentTime > state.nextPlayTime + 0.015) {
      state.ttsBuffering = true;
      state.ttsUnderrunCount = (state.ttsUnderrunCount || 0) + 1;
    }

    state.pcmQueue.push(int16);
    state.pcmQueuedSamples += int16.length;

    const sr = Number(state.ttsSampleRate || 24000) || 24000;
    const queuedSec = state.pcmQueuedSamples / sr;
    const targetSec = state.ttsBuffering
      ? getPhonePrebufferSeconds(state.ttsUnderrunCount > 0)
      : 0.12;

    if (queuedSec >= targetSec) {
      drainPcmQueue();
    } else if (!state.pcmFlushTimer) {
      const delayMs = state.ttsBuffering ? 400 : 80;
      state.pcmFlushTimer = setTimeout(() => {
        drainPcmQueue();
      }, delayMs);
    }
  }

  function sendAudioRouteState(enabled) {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify({ type: 'set_audio_route', phone_tts: Boolean(enabled) }));
    }
  }

  function handleWsEvent(msg) {
    if (!msg || typeof msg !== 'object') return;
    const type = msg.type;
    const data = msg.data || {};
    if (type === 'audio_route_ack') {
      state.phoneTtsEnabled = Boolean(msg.phone_tts);
      if (!state.phoneTtsEnabled) flushPhoneAudio();
      updateAudioRouteUi();
    } else if (type === 'tts_start') {
      clearTimeout(state.pcmFlushTimer);
      state.pcmFlushTimer = null;
      state.pcmQueue = [];
      state.pcmQueuedSamples = 0;
      state.ttsBuffering = true;
      state.ttsUnderrunCount = 0;
      if (msg.sample_rate) state.ttsSampleRate = Number(msg.sample_rate) || 24000;
      state.isAiSpeaking = true;
      updateStopButtonUi();
    } else if (type === 'tts_end') {
      drainPcmQueue();
      state.ttsBuffering = true;
      state.isAiSpeaking = false;
      updateStopButtonUi();
    } else if (type === 'tts_flush') {
      flushPhoneAudio();
    } else if (type === 'ui_prefs_updated') {
      applyUiPrefs(data);
    } else if (type === 'full_snapshot') {
      applySnapshot(data);
    } else if (type === 'tabs_updated') {
      applyTabsPayload(data);
    } else if (type === 'status') {
      state.isAiSpeaking = String((data && data.state) || '').toLowerCase() === 'speaking';
      updateStopButtonUi();
      renderStatus(data);
    } else if (type === 'chat_event') {
      if (!state.snapshot) state.snapshot = {};
      const list = Array.isArray(state.snapshot.recent_transcript) ? state.snapshot.recent_transcript : [];
      list.push(data);
      if (list.length > 20) list.shift();
      state.snapshot.recent_transcript = list;
      renderTranscript(list);
    } else if (type === 'game_telemetry_update' || type === 'project_update') {
      if (data.tab_data && typeof data.tab_data === 'object') {
        Object.assign(state.tabData, data.tab_data);
        renderActiveTabWidget();
      }
    } else if (type === 'ed_plotter_update') {
      const plotterTab = state.companionTabs.find((t) => t.widget === 'plotter');
      if (plotterTab) {
        state.tabData[plotterTab.id] = data;
        if (getActiveTabObj().id === plotterTab.id) {
          renderPlotterWidget(data);
        }
      }
    } else if (type === 'ttrpg_update') {
      if (data.tab_data && typeof data.tab_data === 'object') {
        Object.assign(state.tabData, data.tab_data);
        renderActiveTabWidget();
      }
      if (data.dice_roll) {
        const dr = data.dice_roll;
        const summary = dr.summary || (dr.total != null ? `Rolled ${dr.total}` : 'Dice rolled');
        showToast(summary);
      }
    }
  }

  function connectWebSocket() {
    clearTimeout(state.reconnectTimer);
    clearInterval(state.pingTimer);
    if (state.ws) {
      const prevWs = state.ws;
      state.ws = null;
      try {
        prevWs.close();
      } catch (_) {}
    }

    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${proto}//${window.location.host}/ws/companion`;
    setConnectionStatus('reconnecting');

    const ws = new WebSocket(wsUrl);
    ws.binaryType = 'arraybuffer';
    state.ws = ws;

    ws.onopen = () => {
      if (state.ws !== ws) return;
      state.reconnectDelayMs = 1000;
      setConnectionStatus('connected');
      const wasDisconnected = state.hadWsDisconnect;
      state.hadWsDisconnect = false;

      if (state.desiredPhoneTts) {
        sendAudioRouteState(true);
        const ctx = ensureAudioContext(state.ttsSampleRate);
        if (ctx && ctx.state === 'suspended' && typeof ctx.resume === 'function') {
          ctx.resume().then(() => {
            state.needsAudioGesture = false;
            if (wasDisconnected) showToast('Reconnected — Phone Audio restored');
          }).catch(() => {
            state.needsAudioGesture = true;
            showToast('Phone audio reconnected — tap anywhere if muted');
          });
          setTimeout(() => {
            if (state.desiredPhoneTts && state.audioCtx && state.audioCtx.state === 'suspended') {
              state.needsAudioGesture = true;
              showToast('Phone audio reconnected — tap anywhere if muted');
            }
          }, 350);
        } else if (wasDisconnected) {
          showToast('Reconnected — Phone Audio restored');
        }
      }

      state.pingTimer = setInterval(() => {
        if (state.ws === ws && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: 'ping' }));
        }
      }, 20000);
    };

    ws.onmessage = (evt) => {
      if (state.ws !== ws) return;
      if (evt.data instanceof ArrayBuffer) {
        enqueuePcmChunk(evt.data);
        return;
      }
      try {
        const parsed = JSON.parse(evt.data);
        handleWsEvent(parsed);
      } catch (_) {}
    };

    ws.onclose = () => {
      if (state.ws !== ws) return;
      clearInterval(state.pingTimer);
      state.hadWsDisconnect = true;
      state.phoneTtsEnabled = false;
      flushPhoneAudio();
      updateAudioRouteUi();
      setConnectionStatus('reconnecting');
      const delay = state.reconnectDelayMs;
      state.reconnectDelayMs = Math.min(15000, Math.round(delay * 1.6));
      state.reconnectTimer = setTimeout(connectWebSocket, delay);
    };

    ws.onerror = () => {
      if (state.ws !== ws) return;
      setConnectionStatus('reconnecting');
    };
  }

  async function bootstrap() {
    cleanUrlToken();
    renderTabBar();
    try {
      const resp = await apiFetch('/api/companion/snapshot');
      if (resp.ok) {
        const snap = await resp.json();
        showPinModal(false);
        applySnapshot(snap);
        connectWebSocket();
      }
    } catch (_) {
      // 401 opens PIN modal
    }
  }

  function isStandalonePwa() {
    try {
      return (
        window.matchMedia('(display-mode: standalone)').matches ||
        window.navigator.standalone === true
      );
    } catch (_) {
      return false;
    }
  }

  function updateInstallButtonUi() {
    const btn = document.getElementById('installAppBtn');
    const txt = document.getElementById('installAppText');
    if (!btn) return;
    if (isStandalonePwa()) {
      btn.classList.add('hidden');
      btn.classList.remove('ready');
      return;
    }
    btn.classList.remove('hidden');
    btn.classList.toggle('ready', Boolean(state.deferredInstallPrompt));
    if (txt) {
      txt.textContent = state.deferredInstallPrompt ? 'Install App' : 'Add Shortcut';
    }
  }

  function buildInstallHelpHtml() {
    const ua = navigator.userAgent || '';
    const isIos = /iPad|iPhone|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    const isAndroid = /Android/i.test(ua);
    if (isIos) {
      return (
        '<strong>iPhone / iPad (Safari):</strong>' +
        '<ol>' +
        '<li>Tap the <strong>Share</strong> icon in Safari\'s toolbar.</li>' +
        '<li>Scroll down and tap <strong>Add to Home Screen</strong>.</li>' +
        '<li>Tap <strong>Add</strong> — Soleneth Deck will appear with its icon on your Home Screen.</li>' +
        '</ol>'
      );
    }
    if (isAndroid) {
      return (
        '<strong>Android (Chrome / Edge):</strong>' +
        '<ol>' +
        '<li>Tap the browser <strong>⋮ Menu</strong> button in the top-right.</li>' +
        '<li>Tap <strong>Add to Home screen</strong> or <strong>Install app</strong>.</li>' +
        '<li>Confirm <strong>Install</strong> to place the Soleneth icon on your Home Screen.</li>' +
        '</ol>' +
        '<p style="margin:6px 0 0;font-size:0.78rem;">Note: Automated 1-tap install works once HTTPS (Cloudflare Tunnel) is active.</p>'
      );
    }
    return (
      '<strong>Desktop Browser (Chrome / Edge):</strong>' +
      '<ol>' +
      '<li>Look for the <strong>Install</strong> icon on the right side of the address bar, or open the browser <strong>⋮ Menu</strong>.</li>' +
      '<li>Choose <strong>Install Soleneth Companion Deck</strong> (or <strong>Cast, save, and share → Create shortcut</strong> with <em>Open as window</em>).</li>' +
      '<li>Or drag the padlock/URL onto your Desktop — note that PWA Install requires HTTPS (Cloudflare Tunnel).</li>' +
      '</ol>'
    );
  }

  function openInstallHelpModal() {
    const modal = document.getElementById('installHelpModal');
    const body = document.getElementById('installHelpBody');
    if (body) body.innerHTML = buildInstallHelpHtml();
    if (modal) modal.classList.remove('hidden');
  }

  function closeInstallHelpModal() {
    document.getElementById('installHelpModal')?.classList.add('hidden');
  }

  function initPwaInstallControls() {
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/companion/sw.js', { scope: '/companion' }).catch(() => {});
    }
    window.addEventListener('beforeinstallprompt', (e) => {
      e.preventDefault();
      state.deferredInstallPrompt = e;
      updateInstallButtonUi();
    });
    window.addEventListener('appinstalled', () => {
      state.deferredInstallPrompt = null;
      updateInstallButtonUi();
      showToast('Soleneth Deck installed!');
    });

    const installBtn = document.getElementById('installAppBtn');
    if (installBtn) {
      installBtn.addEventListener('click', async () => {
        if (state.deferredInstallPrompt) {
          const promptEvt = state.deferredInstallPrompt;
          state.deferredInstallPrompt = null;
          try {
            await promptEvt.prompt();
            const choice = await promptEvt.userChoice;
            if (choice && choice.outcome === 'accepted') {
              showToast('Installing Soleneth Deck shortcut...');
            }
          } catch (_) {
            openInstallHelpModal();
          }
          updateInstallButtonUi();
          return;
        }
        openInstallHelpModal();
      });
    }

    document.getElementById('installHelpCloseBtn')?.addEventListener('click', closeInstallHelpModal);
    document.getElementById('installHelpModal')?.addEventListener('click', (e) => {
      if (e.target && e.target.id === 'installHelpModal') closeInstallHelpModal();
    });
    document.getElementById('installCopyUrlBtn')?.addEventListener('click', async () => {
      const targetUrl = `${window.location.origin}/companion`;
      try {
        await navigator.clipboard.writeText(targetUrl);
        showToast('Companion URL copied');
      } catch (_) {
        showToast(targetUrl);
      }
    });

    updateInstallButtonUi();
  }

  document.addEventListener('DOMContentLoaded', () => {
    initPwaInstallControls();
    document.querySelectorAll('.route-pill').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.selectedRouteType = btn.getAttribute('data-route') || 'neutron';
        const plotterTab = state.companionTabs.find((t) => t.widget === 'plotter');
        if (plotterTab) {
          renderPlotterWidget(state.tabData[plotterTab.id]);
        }
      });
    });

    const wakeBtn = document.getElementById('wakeLockBtn');
    if (wakeBtn) {
      wakeBtn.addEventListener('click', () => {
        if (state.wakeEnabled) releaseWakeLock();
        else requestWakeLock();
      });
    }

    const audioRouteBtn = document.getElementById('audioRouteBtn');
    if (audioRouteBtn) {
      updateAudioRouteUi();
      audioRouteBtn.addEventListener('click', () => {
        const nextVal = !(state.phoneTtsEnabled || state.desiredPhoneTts);
        state.desiredPhoneTts = nextVal;
        state.phoneTtsEnabled = nextVal;
        state.needsAudioGesture = false;
        if (nextVal) {
          ensureAudioContext(state.ttsSampleRate);
          if (!state.wakeEnabled && ('wakeLock' in navigator)) {
            requestWakeLock({ silent: true });
          }
          showToast(('wakeLock' in navigator) ? 'Audio routed to Phone (Awake On)' : 'Audio routed to Phone');
        } else {
          flushPhoneAudio();
          showToast('Audio reverted to PC');
        }
        updateAudioRouteUi();
        sendAudioRouteState(nextVal);
      });
    }

    const stopSpeechBtn = document.getElementById('stopSpeechBtn');
    if (stopSpeechBtn) {
      stopSpeechBtn.addEventListener('click', () => {
        flushPhoneAudio();
        if (state.ws && state.ws.readyState === WebSocket.OPEN) {
          state.ws.send(JSON.stringify({ type: 'stop_playback' }));
        }
      });
    }

    const invSearch = document.getElementById('invSearchInput');
    if (invSearch) {
      invSearch.addEventListener('input', () => {
        state.invSearch = invSearch.value || '';
        const invTab = state.companionTabs.find((t) => t.widget === 'inventory');
        if (invTab) renderInventoryWidget(state.tabData[invTab.id]);
      });
    }

    const ttrpgSearch = document.getElementById('ttrpgInvSearch');
    if (ttrpgSearch) {
      ttrpgSearch.addEventListener('input', () => {
        state.ttrpgInvSearch = ttrpgSearch.value || '';
        const tTab = state.companionTabs.find((t) => t.widget === 'ttrpg_inventory');
        if (tTab) renderTtrpgInventoryWidget(state.tabData[tTab.id]);
      });
    }

    const invSortBtn = document.getElementById('invSortBtn');
    if (invSortBtn) {
      invSortBtn.addEventListener('click', () => {
        state.invSortByCount = !state.invSortByCount;
        invSortBtn.textContent = state.invSortByCount ? 'Sort: Count' : 'Sort: A-Z';
        const invTab = state.companionTabs.find((t) => t.widget === 'inventory');
        if (invTab) renderInventoryWidget(state.tabData[invTab.id]);
      });
    }

    const refreshBtn = document.getElementById('refreshBtn');
    if (refreshBtn) {
      refreshBtn.addEventListener('click', async () => {
        const res = await postAction('refresh_snapshot');
        if (res && res.snapshot) {
          applySnapshot(res.snapshot);
          showToast('Refreshed');
        }
      });
    }

    // Documents Hub controls
    document.querySelectorAll('.doc-cat-tab').forEach((btn) => {
      btn.addEventListener('click', () => {
        const cat = btn.getAttribute('data-doc-cat') || 'dossiers';
        loadDocumentsCategory(cat, state.docSearch);
      });
    });

    const docSearch = document.getElementById('docSearchInput');
    if (docSearch) {
      docSearch.addEventListener('input', () => {
        state.docSearch = docSearch.value || '';
        renderDocumentsListItems(state.docsList);
      });
    }

    const docRefreshBtn = document.getElementById('docRefreshBtn');
    if (docRefreshBtn) {
      docRefreshBtn.addEventListener('click', () => {
        loadDocumentsCategory(state.selectedDocCategory, state.docSearch);
      });
    }

    const docBackBtn = document.getElementById('docPreviewBackBtn');
    if (docBackBtn) {
      docBackBtn.addEventListener('click', () => {
        const listSection = document.getElementById('docListSection');
        const previewPanel = document.getElementById('docPreviewPanel');
        if (previewPanel) previewPanel.classList.add('hidden');
        if (listSection) listSection.classList.remove('hidden');
      });
    }

    const docPreviewSyncBtn = document.getElementById('docPreviewSyncBtn');
    if (docPreviewSyncBtn) {
      docPreviewSyncBtn.addEventListener('click', async () => {
        if (!state.previewDoc) return;
        await syncDocumentToDrive(state.previewDoc.category, state.previewDoc.filename, docPreviewSyncBtn);
      });
    }

    const pinBackBtn = document.getElementById('pinBackBtn');
    if (pinBackBtn) {
      pinBackBtn.addEventListener('click', () => {
        const inp = document.getElementById('pinInput');
        if (inp) inp.value = '';
        showPinModal(true, '', 'pin');
      });
    }

    const pinForm = document.getElementById('pinForm');
    if (pinForm) {
      pinForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const inp = document.getElementById('pinInput');
        const codeVal = (inp ? inp.value : '').trim();
        const payload = state.authMode === '2fa'
          ? { totp_code: codeVal }
          : { pin: codeVal };
        try {
          const resp = await fetch('/api/companion/auth', {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
          const data = await resp.json();
          if (resp.status === 429) {
            showPinModal(true, data.error || 'Too many attempts');
            startLockoutCountdown(data.retry_after || 900);
            return;
          }
          if (data && data.requires_2fa && !data.ok) {
            if (inp) inp.value = '';
            const errMsg = resp.status === 401 ? (data.error || 'Invalid authenticator code') : '';
            showPinModal(true, errMsg, '2fa');
            return;
          }
          if (resp.ok && data.ok) {
            if (inp) inp.value = '';
            showPinModal(false, '', 'pin');
            await bootstrap();
          } else {
            showPinModal(true, (data && data.error) || 'Invalid PIN');
          }
        } catch (_) {
          showPinModal(true, 'Unable to reach Soleneth');
        }
      });
    }

    // HUD Remote Text Command
    const hudTextForm = document.getElementById('hudTextForm');
    const hudTextInput = document.getElementById('hudTextInput');
    if (hudTextForm && hudTextInput) {
      hudTextForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const text = (hudTextInput.value || '').trim();
        if (!text) return;
        hudTextInput.value = '';
        if (state.ws && state.ws.readyState === WebSocket.OPEN) {
          state.ws.send(JSON.stringify({ type: 'text_command', text }));
          showToast('Sent to Soleneth');
          return;
        }
        try {
          const resp = await apiFetch('/api/companion/command', {
            method: 'POST',
            body: JSON.stringify({ text }),
          });
          const data = await resp.json();
          if (resp.ok && data.success !== false) {
            showToast('Sent to Soleneth');
          } else {
            showToast((data && data.error) || 'Failed sending command');
          }
        } catch (err) {
          if (err.message !== 'Unauthorized') showToast('Connection error');
        }
      });
    }

    // HUD Hold-to-Talk Voice Control (requires HTTPS / secure context)
    wireHoldToTalkMic();

    bootstrap();
  });

  function encodeWav16kMono(floatSamples, srcRate) {
    const targetRate = 16000;
    const outLen = Math.max(1, Math.round(floatSamples.length * (targetRate / srcRate)));
    const pcm = new Int16Array(outLen);
    const ratio = floatSamples.length / outLen;
    for (let i = 0; i < outLen; i++) {
      const idx = i * ratio;
      const i0 = Math.floor(idx);
      const i1 = Math.min(floatSamples.length - 1, i0 + 1);
      const frac = idx - i0;
      const sample = floatSamples[i0] * (1 - frac) + floatSamples[i1] * frac;
      const clamped = Math.max(-1, Math.min(1, sample));
      pcm[i] = clamped < 0 ? Math.round(clamped * 32768) : Math.round(clamped * 32767);
    }

    const buffer = new ArrayBuffer(44 + pcm.byteLength);
    const view = new DataView(buffer);
    const writeStr = (offset, str) => {
      for (let i = 0; i < str.length; i++) view.setUint8(offset + i, str.charCodeAt(i));
    };
    writeStr(0, 'RIFF');
    view.setUint32(4, 36 + pcm.byteLength, true);
    writeStr(8, 'WAVE');
    writeStr(12, 'fmt ');
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, targetRate, true);
    view.setUint32(28, targetRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, 'data');
    view.setUint32(40, pcm.byteLength, true);
    new Uint8Array(buffer, 44).set(new Uint8Array(pcm.buffer));
    return new Blob([buffer], { type: 'audio/wav' });
  }

  async function convertBlobToWav(blob) {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return blob;
    let ctx = null;
    try {
      ctx = new AudioCtx();
      const arrBuf = await blob.arrayBuffer();
      const decoded = await ctx.decodeAudioData(arrBuf);
      const chCount = decoded.numberOfChannels || 1;
      const len = decoded.length;
      const mono = new Float32Array(len);
      for (let c = 0; c < chCount; c++) {
        const chData = decoded.getChannelData(c);
        for (let i = 0; i < len; i++) mono[i] += chData[i] / chCount;
      }
      return encodeWav16kMono(mono, decoded.sampleRate || 48000);
    } catch (_) {
      return blob;
    } finally {
      if (ctx && typeof ctx.close === 'function') {
        try { await ctx.close(); } catch (_) {}
      }
    }
  }

  function wireHoldToTalkMic() {
    const micBtn = document.getElementById('hudMicBtn');
    if (!micBtn) return;

    const isVoiceSupported = Boolean(
      window.isSecureContext
      && navigator.mediaDevices
      && navigator.mediaDevices.getUserMedia
      && typeof MediaRecorder !== 'undefined'
    );

    if (!isVoiceSupported) {
      micBtn.classList.add('disabled-http');
      micBtn.title = 'Hold-to-Talk requires HTTPS (enable HTTPS Tunnel mode in Desktop Settings)';
      micBtn.addEventListener('click', () => {
        showToast('Mic requires HTTPS Tunnel mode');
      });
      return;
    }

    let activeStream = null;
    let recorder = null;
    let chunks = [];
    let recordingActive = false;
    let autoStopTimer = null;

    const cleanupStream = () => {
      clearTimeout(autoStopTimer);
      autoStopTimer = null;
      micBtn.classList.remove('recording');
      if (activeStream) {
        activeStream.getTracks().forEach((t) => t.stop());
        activeStream = null;
      }
      try {
        if (navigator.audioSession) {
          navigator.audioSession.type = 'playback';
        }
      } catch (_) {}
      // Reset idle AudioContext shortly after releasing mic so mobile OS drops VoIP/SCO communication mode
      setTimeout(() => {
        if (state.phoneTtsEnabled && state.audioCtx && state.activeSources.length === 0) {
          try { state.audioCtx.close().catch(() => {}); } catch (_) {}
          state.audioCtx = null;
          state.nextPlayTime = 0;
        }
      }, 250);
    };

    const uploadRecordedChunks = async (mimeType) => {
      if (!chunks.length) return;
      const rawBlob = new Blob(chunks, { type: mimeType || 'audio/webm' });
      chunks = [];
      if (rawBlob.size < 256) return;
      const uploadBlob = await convertBlobToWav(rawBlob);
      const form = new FormData();
      const ext = uploadBlob.type === 'audio/wav' ? 'wav' : 'webm';
      form.append('audio', uploadBlob, `voice.${ext}`);
      try {
        const resp = await apiFetch('/api/companion/voice', {
          method: 'POST',
          body: form,
        });
        const data = await resp.json();
        if (resp.ok && data.success) {
          showToast('Voice sent to Soleneth');
        } else {
          showToast((data && data.error) || 'Voice upload failed');
        }
      } catch (err) {
        if (err.message !== 'Unauthorized') showToast('Voice upload failed');
      }
    };

    const stopRecording = () => {
      if (!recordingActive) return;
      recordingActive = false;
      clearTimeout(autoStopTimer);
      autoStopTimer = null;
      micBtn.classList.remove('recording');
      if (recorder && recorder.state !== 'inactive') {
        try {
          recorder.stop();
        } catch (_) {
          cleanupStream();
        }
      } else {
        cleanupStream();
      }
    };

    micBtn.addEventListener('pointerdown', async (e) => {
      e.preventDefault();
      if (recordingActive) return;
      flushPhoneAudio();
      if (state.ws && state.ws.readyState === WebSocket.OPEN && state.isAiSpeaking) {
        state.ws.send(JSON.stringify({ type: 'stop_playback' }));
      }
      try {
        micBtn.setPointerCapture(e.pointerId);
      } catch (_) {}
      recordingActive = true;
      chunks = [];
      micBtn.classList.add('recording');

      try {
        try {
          activeStream = await navigator.mediaDevices.getUserMedia({
            audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
          });
        } catch (_) {
          activeStream = await navigator.mediaDevices.getUserMedia({ audio: true });
        }
        if (!recordingActive) {
          cleanupStream();
          return;
        }
        const preferredMime = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4']
          .find((m) => MediaRecorder.isTypeSupported(m));
        recorder = preferredMime
          ? new MediaRecorder(activeStream, { mimeType: preferredMime })
          : new MediaRecorder(activeStream);
        const recMime = recorder.mimeType || preferredMime || 'audio/webm';
        recorder.ondataavailable = (ev) => {
          if (ev.data && ev.data.size > 0) chunks.push(ev.data);
        };
        recorder.onstop = () => {
          cleanupStream();
          uploadRecordedChunks(recMime);
        };
        recorder.start(200);
        autoStopTimer = setTimeout(stopRecording, 29500);
      } catch (_) {
        recordingActive = false;
        cleanupStream();
        showToast('Microphone permission denied');
      }
    });

    micBtn.addEventListener('pointerup', stopRecording);
    micBtn.addEventListener('pointercancel', stopRecording);
    micBtn.addEventListener('contextmenu', (e) => e.preventDefault());
  }
})();
