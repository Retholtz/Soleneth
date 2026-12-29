(() => {
  'use strict';

  const CLIENT_UI_VERSION = 23;
  const THEME_STORAGE_KEY = 'soleneth_companion_theme_pref';

  const COMPANION_PANEL_CSP_META = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data:; font-src data:; connect-src \'none\';">';
  const COMPANION_ACTION_WINDOW_MS = 2000;
  const COMPANION_ACTION_MAX_BURST = 5;
  const ALLOWED_CUSTOM_PANEL_ACTIONS = new Set([
    'trigger_bind',
    'toggle_chitchat',
    'get_chatter_settings',
    'update_chatter_settings',
    'set_active_plotter_route',
    'copy_next_system',
    'skip_plotter_hop',
    'refresh_snapshot',
    'extension_action',
  ]);

  const HUD_STATE_META = {
    standby: { label: 'Standby', colorKey: 'standby' },
    listening: { label: 'Listening', colorKey: 'listening' },
    hearing: { label: 'Listening', colorKey: 'listening' },
    transcribing: { label: 'Transcribing', colorKey: 'thinking' },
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
    label: 'Chat',
    icon: '💬',
    widget: 'hud',
    source: 'live_hud',
  };

  const WIDGET_PANES = {
    hud: 'pane-hud',
    media: 'pane-widget-media',
    custom_panel: 'pane-widget-custom-panel',
    controls: 'pane-widget-controls',
    documents: 'pane-widget-documents',
    inventory: 'pane-widget-inventory',
    plotter: 'pane-widget-plotter',
    projects: 'pane-widget-projects',
    project_instructions: 'pane-widget-project-instructions',
    project_files: 'pane-widget-project-files',
    objectives: 'pane-widget-objectives',
    ttrpg_party: 'pane-widget-ttrpg-party',
    ttrpg_inventory: 'pane-widget-ttrpg-inventory',
    ttrpg_journal: 'pane-widget-ttrpg-journal',
    games_browser: 'pane-widget-games-browser',
    game_preview: 'pane-widget-game-preview',
  };

  const state = {
    snapshot: null,
    activeGame: null,
    companionTabs: [UNIVERSAL_HUD_TAB],
    baseCompanionTabs: [UNIVERSAL_HUD_TAB],
    mediaState: { active: false, tab_kind: 'music' },
    mediaVolDragging: false,
    mediaVolDebounce: null,
    tabData: {},
    activeTabId: 'hud',
    uiMode: 'chat',
    activeProjectData: null,
    projFileFilter: 'all',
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
    context: { mode: 'chat', context_id: 'default', title: 'General Chat', live_game_running: false, preview_mode: false },
    moduleSource: 'local',
    localModules: [],
    repoModules: [],
    previewModule: null,
    expandedProjectIds: new Set(),
    companionPanel: { has_panel: false, game_id: '', panel_label: 'Bridge' },
    gameTelemetry: {},
    gameFlags: {},
    gameStatus: 'standby',
    mountedCompanionIframe: null,
    mountedCompanionGameId: '',
    companionPanelLoadSeq: 0,
    pendingCompanionSwitchTab: '',
    themePref: 'auto',
    desktopThemePayload: null,
    companionPanelActionTimestamps: [],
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
    if (dot) dot.className = 'conn-dot ' + status;
    if (lbl) {
      if (status === 'connected') lbl.textContent = 'Connected';
      else if (status === 'reconnecting') lbl.textContent = 'Reconnecting';
      else lbl.textContent = 'Disconnected';
    }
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
  function getCompanionModeFlags() {
    const ctxMode = String(
      (state.context && state.context.mode) || (state.activeGame && state.activeGame.mode) || 'chat'
    ).toLowerCase();
    const activeGameMode = String((state.activeGame && state.activeGame.mode) || '').toLowerCase();
    const hasCustomPanel = Boolean(state.companionPanel && state.companionPanel.has_panel && state.companionPanel.game_id);
    const isGameOrPreview =
      ctxMode === 'game_live' ||
      ctxMode === 'game_preview' ||
      ctxMode === 'game' ||
      activeGameMode === 'game' ||
      activeGameMode === 'game_preview' ||
      Boolean(state.context && state.context.preview_mode) ||
      hasCustomPanel;
    const docsVisible = isPaneActive('pane-widget-documents');
    const mediaActive = Boolean(state.mediaState && state.mediaState.active);
    return { ctxMode, isGameOrPreview, docsVisible, mediaActive };
  }

  function rebuildEffectiveCompanionTabs() {
    const { ctxMode, isGameOrPreview, docsVisible, mediaActive } = getCompanionModeFlags();
    let tabs = Array.isArray(state.baseCompanionTabs) && state.baseCompanionTabs.length
      ? [...state.baseCompanionTabs]
      : [UNIVERSAL_HUD_TAB];
    if (!isGameOrPreview && ctxMode === 'chat' && state.uiMode === 'chat' && !docsVisible) {
      tabs = tabs.filter((t) => t && t.id !== 'documents' && t.widget !== 'documents');
    }
    if (mediaActive) {
      const isVideo = String((state.mediaState && state.mediaState.tab_kind) || 'music').toLowerCase() === 'video';
      tabs = [
        ...tabs.filter((t) => t && t.id !== 'media'),
        {
          id: 'media',
          label: isVideo ? 'Video' : 'Music',
          icon: isVideo ? '📺' : '🎵',
          widget: 'media',
          source: 'live_media',
        },
      ];
    }
    state.companionTabs = tabs;
    return tabs;
  }

  function syncBottomTabBarVisibility() {
    const { ctxMode, isGameOrPreview, docsVisible, mediaActive } = getCompanionModeFlags();
    const hideInPlainChat = !isGameOrPreview && ctxMode === 'chat' && state.uiMode === 'chat' && !docsVisible && !mediaActive;
    document.body.classList.toggle('no-bottom-tabs', hideInPlainChat);
  }

  function normalizeTabs(rawTabs) {
    const list = Array.isArray(rawTabs) ? rawTabs.filter((t) => t && t.id && t.id !== 'media') : [];
    const withoutHud = list.filter((t) => t.id !== 'hud');
    const rawHud = list.find((t) => t.id === 'hud') || UNIVERSAL_HUD_TAB;
    const hud = String(rawHud.label || '').trim().toUpperCase() === 'HUD'
      ? { ...rawHud, label: 'Chat', icon: rawHud.icon === '🎙️' ? '💬' : (rawHud.icon || '💬') }
      : rawHud;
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
    syncBottomTabBarVisibility();
  }

  function getActiveTabObj() {
    return state.companionTabs.find((t) => t.id === state.activeTabId) || state.companionTabs[0] || UNIVERSAL_HUD_TAB;
  }

  function renderActiveTabWidget() {
    const tab = getActiveTabObj();
    const data = state.tabData[tab.id];
    if (tab.widget === 'controls') {
      renderControlsWidget(data);
    } else if (tab.widget === 'media') {
      renderMediaWidget();
    } else if (tab.widget === 'documents') {
      renderDocumentsWidget(data);
    } else if (tab.widget === 'inventory') {
      renderInventoryWidget(data);
    } else if (tab.widget === 'plotter') {
      renderPlotterWidget(data);
    } else if (tab.widget === 'projects') {
      renderProjectsWidget(data);
    } else if (tab.widget === 'project_instructions') {
      renderProjectInstructionsWidget(data || state.activeProjectData);
    } else if (tab.widget === 'project_files') {
      renderProjectFilesWidget(data || state.activeProjectData);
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
    if (target.widget === 'documents') {
      state.uiMode = 'documents';
    } else if (target.widget === 'project_instructions' || target.widget === 'project_files') {
      state.uiMode = 'project';
    }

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
    const isCustomPanel = target.widget === 'custom_panel';
    document.body.classList.toggle('custom-panel-active', isCustomPanel);
    const hudBar = document.getElementById('hudControlBar');
    if (hudBar) hudBar.classList.toggle('hidden', !isHud);
    const micFab = document.getElementById('hudMicBtn');
    if (micFab) micFab.classList.toggle('hidden', !isHud);

    syncBottomTabBarVisibility();
    if (isCustomPanel && state.companionPanel?.has_panel && state.companionPanel?.game_id) {
      if (!state.mountedCompanionIframe || state.mountedCompanionGameId !== state.companionPanel.game_id) {
        mountCompanionCustomPanel(state.companionPanel.game_id);
      } else {
        pushCompanionPanelState();
      }
    }
    renderActiveTabWidget();
  }

  const SOLENETH_COMPANION_THEME_SHIM = `<script>
(function(){
  var MAP = {
    bg_core:'--bg-core', bg_panel:'--bg-panel', bg_card:'--bg-card', bg_input:'--bg-input',
    bg_hover:'--bg-hover', bg_elevated:'--bg-elevated', bg_deep:'--bg-deep', bg_glass:'--bg-glass',
    border_subtle:'--border-subtle', border_focus:'--border-focus',
    win_accent:'--win-accent', win_accent_hover:'--win-accent-hover', win_accent_glow:'--win-accent-glow',
    text_main:'--text-main', text_secondary:'--text-secondary', text_dim:'--text-dim', text_bright:'--text-bright',
    accent_cyan:'--accent-cyan', accent_emerald:'--accent-emerald', accent_amber:'--accent-amber',
    accent_rose:'--accent-rose', accent_violet:'--accent-violet',
    status_green:'--status-green', status_yellow:'--status-yellow', status_red:'--status-red', status_gray:'--status-gray'
  };
  function rgba(hex, a){
    if(typeof hex !== 'string') return '';
    var m = /^#([0-9a-f]{6})$/i.exec(hex.trim());
    if(!m) return '';
    var n = parseInt(m[1], 16);
    return 'rgba(' + ((n>>16)&255) + ',' + ((n>>8)&255) + ',' + (n&255) + ',' + a + ')';
  }
  function apply(theme, payload){
    var r = document.documentElement, s = r.style;
    var mode = (String((payload && payload.theme) || theme || '').toLowerCase() === 'light') ? 'light' : 'dark';
    r.setAttribute('data-theme', mode);
    s.colorScheme = mode;
    var t = payload && payload.tokens;
    Object.keys(MAP).forEach(function(k){
      if(t && t[k]) s.setProperty(MAP[k], t[k]);
      else s.removeProperty(MAP[k]);
    });
    if(t && t.text_dim) s.setProperty('--text-muted', t.text_dim); else s.removeProperty('--text-muted');
    if(t && t.win_accent){
      s.setProperty('--win-accent-soft', rgba(t.win_accent, mode === 'light' ? 0.12 : 0.16));
      s.setProperty('--win-accent-border', rgba(t.win_accent, mode === 'light' ? 0.42 : 0.50));
      s.setProperty('--win-accent-hover-bg', rgba(t.win_accent, mode === 'light' ? 0.20 : 0.24));
    } else {
      s.removeProperty('--win-accent-soft');
      s.removeProperty('--win-accent-border');
      s.removeProperty('--win-accent-hover-bg');
    }
  }
  window.addEventListener('message', function(ev){
    var m = ev && ev.data;
    if(!m || typeof m !== 'object') return;
    if(m.type === 'soleneth:theme' || (m.type === 'soleneth:state' && (m.theme || m.themePayload))){
      apply(m.theme, m.themePayload);
    }
  });
})();
<` + `/script>`;

  function injectCompanionPanelCsp(html) {
    const raw = String(html || '');
    const inject = COMPANION_PANEL_CSP_META + '\n' + SOLENETH_COMPANION_THEME_SHIM;
    const headMatch = /<head(?:\s[^>]*)?>/i.exec(raw);
    if (headMatch) {
      const idx = headMatch.index + headMatch[0].length;
      return raw.slice(0, idx) + '\n' + inject + raw.slice(idx);
    }
    return inject + '\n' + raw;
  }

  function unmountCompanionCustomPanel() {
    state.companionPanelActionTimestamps = [];
    if (state.mountedCompanionIframe) {
      try { state.mountedCompanionIframe.srcdoc = ''; } catch (_) {}
      try { state.mountedCompanionIframe.remove(); } catch (_) {}
      state.mountedCompanionIframe = null;
    }
    state.mountedCompanionGameId = '';
    const host = document.getElementById('customPanelFrameHost');
    if (host) host.innerHTML = '';
    document.body.classList.remove('custom-panel-active');
  }

  function getCompanionThemePref() {
    try {
      const saved = String(localStorage.getItem(THEME_STORAGE_KEY) || 'auto').trim().toLowerCase();
      if (saved === 'light' || saved === 'dark' || saved === 'auto') return saved;
    } catch (_) {}
    return 'auto';
  }

  const COMPANION_CUSTOM_VARS = [
    '--bg', '--surface', '--surface-2', '--border', '--text', '--text-dim',
    '--cyan', '--emerald', '--amber', '--rose', '--violet',
  ];

  function resolveCompanionTheme(pref) {
    const clean = String(pref || state.themePref || getCompanionThemePref()).trim().toLowerCase();
    if (clean === 'light' || clean === 'dark') return clean;
    if (
      clean === 'auto' &&
      state.desktopThemePayload &&
      (state.desktopThemePayload.theme === 'light' || state.desktopThemePayload.theme === 'dark') &&
      state.desktopThemePayload.pref !== 'system'
    ) {
      return state.desktopThemePayload.theme;
    }
    if (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches) return 'light';
    return 'dark';
  }

  function getActiveCompanionThemePayload(pref) {
    const clean = String(pref || state.themePref || getCompanionThemePref()).trim().toLowerCase();
    if (
      clean === 'auto' &&
      state.desktopThemePayload &&
      state.desktopThemePayload.is_custom &&
      state.desktopThemePayload.tokens
    ) {
      return state.desktopThemePayload;
    }
    return null;
  }

  function getCompanionIframeThemePayload(pref) {
    const clean = String(pref || state.themePref || getCompanionThemePref()).trim().toLowerCase();
    if (
      clean === 'auto' &&
      state.desktopThemePayload &&
      state.desktopThemePayload.tokens
    ) {
      return state.desktopThemePayload;
    }
    return null;
  }

  function postCompanionTheme(resolvedTheme, themePayload) {
    const iframe = state.mountedCompanionIframe;
    if (!iframe || !iframe.contentWindow) return;
    try {
      iframe.contentWindow.postMessage({
        type: 'soleneth:theme',
        theme: resolvedTheme,
        themePayload: themePayload || null,
      }, '*');
    } catch (_) {}
  }

  function applyCompanionTheme(pref, persist = false) {
    const clean = (pref === 'light' || pref === 'dark' || pref === 'auto') ? pref : 'auto';
    state.themePref = clean;
    if (persist) {
      try { localStorage.setItem(THEME_STORAGE_KEY, clean); } catch (_) {}
    }
    const resolved = resolveCompanionTheme(clean);
    const activePayload = getActiveCompanionThemePayload(clean);
    const rootStyle = document.documentElement.style;
    COMPANION_CUSTOM_VARS.forEach((v) => rootStyle.removeProperty(v));
    document.documentElement.setAttribute('data-theme', resolved);
    rootStyle.colorScheme = resolved;
    let metaColor = resolved === 'light' ? '#f1f5f9' : '#0b0f19';
    if (activePayload && activePayload.tokens) {
      const t = activePayload.tokens;
      if (t.bg_core) { rootStyle.setProperty('--bg', t.bg_core); metaColor = t.bg_core; }
      if (t.bg_card) rootStyle.setProperty('--surface', t.bg_card);
      if (t.bg_panel) rootStyle.setProperty('--surface-2', t.bg_panel);
      if (t.border_subtle) rootStyle.setProperty('--border', t.border_subtle);
      if (t.text_main) rootStyle.setProperty('--text', t.text_main);
      if (t.text_dim) rootStyle.setProperty('--text-dim', t.text_dim);
      if (t.accent_cyan || t.win_accent) rootStyle.setProperty('--cyan', t.accent_cyan || t.win_accent);
      if (t.accent_emerald) rootStyle.setProperty('--emerald', t.accent_emerald);
      if (t.accent_amber) rootStyle.setProperty('--amber', t.accent_amber);
      if (t.accent_rose) rootStyle.setProperty('--rose', t.accent_rose);
      if (t.accent_violet) rootStyle.setProperty('--violet', t.accent_violet);
    }
    const metaTheme = document.getElementById('metaThemeColor');
    if (metaTheme) {
      metaTheme.setAttribute('content', metaColor);
    }
    const btn = document.getElementById('companionThemeBtn');
    const icon = document.getElementById('companionThemeIcon');
    const txt = document.getElementById('companionThemeText');
    const labels = {
      auto: activePayload ? { icon: '🎨', text: 'Theme: Sync' } : { icon: '🌓', text: 'Theme: Auto' },
      light: { icon: '☀️', text: 'Theme: Light' },
      dark: { icon: '🌙', text: 'Theme: Dark' },
    };
    const meta = labels[clean] || labels.auto;
    if (icon) icon.textContent = meta.icon;
    if (txt) txt.textContent = meta.text;
    if (btn) btn.classList.toggle('active', clean !== 'auto' || Boolean(activePayload));
    postCompanionTheme(resolved, getCompanionIframeThemePayload(clean));
    return resolved;
  }

  function pushCompanionPanelState() {
    const iframe = state.mountedCompanionIframe;
    if (!iframe || !iframe.contentWindow) return;
    try {
      iframe.contentWindow.postMessage({
        type: 'soleneth:state',
        theme: resolveCompanionTheme(),
        themePayload: getCompanionIframeThemePayload(),
        game_id: state.companionPanel?.game_id || state.activeGame?.game_id || '',
        active_game: state.activeGame || {},
        tab_data: state.tabData || {},
        telemetry: state.gameTelemetry || {},
        flags: state.gameFlags || {},
        status: state.gameStatus || 'standby',
      }, '*');
    } catch (_) {}
  }

  function postCompanionSwitchTab(tabId) {
    const clean = String(tabId || '').trim().toLowerCase();
    if (!clean) return;
    if (state.companionPanel?.has_panel) {
      const customTab = state.companionTabs.find((t) => t.widget === 'custom_panel');
      if (customTab && state.activeTabId !== customTab.id) {
        switchTab(customTab.id);
      }
      if (state.mountedCompanionIframe && state.mountedCompanionIframe.contentWindow) {
        try {
          state.mountedCompanionIframe.contentWindow.postMessage({
            type: 'soleneth:switch_panel_tab',
            tab: clean,
          }, '*');
          state.pendingCompanionSwitchTab = '';
          return;
        } catch (_) {}
      }
      state.pendingCompanionSwitchTab = clean;
      return;
    }
    // Generic fallback: switch native companion tab matching alias
    const aliases = {
      controls: 'controls',
      bridge: 'controls',
      cargo: 'inventory',
      inventory: 'inventory',
      route: 'plotter',
      plotter: 'plotter',
      system: 'plotter',
      construction: 'projects',
      projects: 'projects',
      hud: 'hud',
    };
    const targetId = aliases[clean] || clean;
    if (state.companionTabs.some((t) => t.id === targetId)) {
      switchTab(targetId);
    }
  }

  async function mountCompanionCustomPanel(gameId, forceReload = false) {
    const gid = String(gameId || '').trim();
    if (!gid) {
      unmountCompanionCustomPanel();
      return;
    }
    if (!forceReload && state.mountedCompanionIframe && state.mountedCompanionGameId === gid) {
      pushCompanionPanelState();
      return;
    }
    const seq = ++state.companionPanelLoadSeq;
    try {
      const cacheBust = forceReload ? `?_t=${Date.now()}` : '';
      const resp = await fetch(`/api/companion/game-panel/${encodeURIComponent(gid)}${cacheBust}`, {
        credentials: 'same-origin',
        cache: 'no-store',
      });
      if (!resp.ok || seq !== state.companionPanelLoadSeq) return;
      const data = await resp.json();
      if (seq !== state.companionPanelLoadSeq) return;
      if (!data || !data.has_panel || !data.html) {
        unmountCompanionCustomPanel();
        return;
      }
      unmountCompanionCustomPanel();
      const host = document.getElementById('customPanelFrameHost');
      if (!host) return;
      const iframe = document.createElement('iframe');
      iframe.className = 'custom-panel-iframe';
      iframe.setAttribute('sandbox', 'allow-scripts');
      iframe.referrerPolicy = 'no-referrer';
      iframe.addEventListener('load', () => {
        if (state.mountedCompanionIframe !== iframe) return;
        postCompanionTheme(resolveCompanionTheme(), getCompanionIframeThemePayload());
        pushCompanionPanelState();
        if (state.pendingCompanionSwitchTab) {
          postCompanionSwitchTab(state.pendingCompanionSwitchTab);
        }
      });
      iframe.srcdoc = injectCompanionPanelCsp(data.html);
      host.appendChild(iframe);
      state.mountedCompanionIframe = iframe;
      state.mountedCompanionGameId = gid;
      const activeTab = getActiveTabObj();
      document.body.classList.toggle('custom-panel-active', activeTab.widget === 'custom_panel');
    } catch (_) {}
  }

  window.addEventListener('message', async (event) => {
    const iframe = state.mountedCompanionIframe;
    if (!iframe || !iframe.contentWindow || event.source !== iframe.contentWindow) return;
    const msg = event.data;
    if (!msg || typeof msg !== 'object') return;
    const msgType = String(msg.type || '').trim();

    if (msgType === 'soleneth:toast') {
      const txt = String(msg.text || '').trim().slice(0, 140);
      if (txt) showToast(txt);
      return;
    }

    if (msgType === 'soleneth:action') {
      const action = String(msg.action || '').trim();
      const requestId = msg.request_id || null;
      if (!ALLOWED_CUSTOM_PANEL_ACTIONS.has(action)) {
        try {
          if (state.mountedCompanionIframe && state.mountedCompanionIframe.contentWindow) {
            state.mountedCompanionIframe.contentWindow.postMessage({
              type: 'soleneth:action_result',
              request_id: requestId,
              action,
              result: { ok: false, status: 'rejected', message: `Action '${action}' is not allowed.` },
            }, '*');
          }
        } catch (_) {}
        return;
      }

      const now = Date.now();
      state.companionPanelActionTimestamps = state.companionPanelActionTimestamps.filter(
        (ts) => (now - ts) < COMPANION_ACTION_WINDOW_MS
      );
      if (state.companionPanelActionTimestamps.length >= COMPANION_ACTION_MAX_BURST) {
        try {
          if (state.mountedCompanionIframe && state.mountedCompanionIframe.contentWindow) {
            state.mountedCompanionIframe.contentWindow.postMessage({
              type: 'soleneth:action_result',
              request_id: requestId,
              action,
              result: { ok: false, status: 'rate_limited', message: 'Rate limit exceeded (max 5 actions per 2s).' },
            }, '*');
          }
        } catch (_) {}
        return;
      }
      state.companionPanelActionTimestamps.push(now);

      const payload = (msg.payload && typeof msg.payload === 'object') ? { ...msg.payload } : {};
      if (state.activeGame && state.activeGame.preview_mode) {
        payload.preview_mode = true;
      }
      const res = await postAction(action, payload);
      if (res && res.snapshot) {
        applySnapshot(res.snapshot);
      } else if (action === 'set_active_plotter_route' && res && res.ok) {
        if (res.route_type) state.selectedRouteType = res.route_type;
        const plotterTab = state.companionTabs.find((t) => t.widget === 'plotter');
        if (plotterTab) {
          state.tabData[plotterTab.id] = { ...(state.tabData[plotterTab.id] || {}), active_route_type: res.route_type || payload.route_type };
        }
        pushCompanionPanelState();
      } else if (action === 'copy_next_system' && res && res.ok) {
        showToast(res.system ? `Copied ${res.system}` : 'Copied next waypoint');
      } else if (res && res.error) {
        showToast(res.error);
      }
      try {
        if (state.mountedCompanionIframe && state.mountedCompanionIframe.contentWindow) {
          state.mountedCompanionIframe.contentWindow.postMessage({
            type: 'soleneth:action_result',
            request_id: requestId,
            action,
            result: res,
          }, '*');
        }
      } catch (_) {}
    }
  });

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
    if (prefs.theme_payload && typeof prefs.theme_payload === 'object') {
      state.desktopThemePayload = prefs.theme_payload;
      applyCompanionTheme(state.themePref || getCompanionThemePref(), false);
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

  function resolveSpeakerName(item) {
    if (item && item.type === 'user') return 'You';
    return String((item && (item.speaker_label || item.speaker_name || item.agent_name)) || 'Soleneth').trim() || 'Soleneth';
  }

  function formatSpeakerBadge(item) {
    if (item && item.type === 'user') return 'You';
    return `[${resolveSpeakerName(item)}]`;
  }

  function formatTranscriptBody(item) {
    const raw = String((item && (item.text || item.content)) || '').trim();
    if (!raw || (item && item.type === 'user')) return raw;
    const hasExplicitSpeaker = Boolean(String((item && (item.speaker_label || item.speaker_name)) || '').trim());
    if (hasExplicitSpeaker) {
      const badge = formatSpeakerBadge(item);
      return raw.startsWith(badge) ? raw : `${badge} ${raw}`;
    }
    return raw;
  }

  function renderTranscript(items) {
    const liveEl = document.getElementById('liveSpeechText');
    const badgeEl = document.getElementById('liveSpeakerBadge');
    const listEl = document.getElementById('transcriptList');
    const convItems = Array.isArray(items)
      ? items.filter((x) => x && (x.type === 'user' || x.type === 'assistant'))
      : [];
    if (convItems.length === 0) {
      if (liveEl) {
        liveEl.textContent = 'Waiting for Soleneth…';
        liveEl.classList.add('muted');
      }
      if (badgeEl) badgeEl.classList.add('hidden');
      if (listEl) listEl.innerHTML = '<div class="empty-state">No recent utterances yet.</div>';
      return;
    }

    const latestSpoken = [...convItems].reverse().find((x) => x.type === 'assistant' && (x.text || x.content)) || convItems[convItems.length - 1];
    if (latestSpoken && liveEl) {
      liveEl.textContent = formatTranscriptBody(latestSpoken);
      liveEl.classList.remove('muted');
      if (badgeEl) {
        badgeEl.textContent = formatSpeakerBadge(latestSpoken);
        badgeEl.classList.remove('hidden');
      }
    }

    if (listEl) {
      const ordered = [...convItems].reverse();
      listEl.innerHTML = ordered
        .map((it) => {
          const kind = it.type === 'user' ? 'user' : 'assistant';
          const speaker = escapeHtml(formatSpeakerBadge(it));
          const text = escapeHtml(formatTranscriptBody(it));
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

  function renderControlsWidget(ctrlData) {
    const ccCard = document.getElementById('controlsChitChatCard');
    const gridEl = document.getElementById('controlsGrid');
    const d = ctrlData && typeof ctrlData === 'object' ? ctrlData : {};
    const cc = d.chitchat && typeof d.chitchat === 'object' ? d.chitchat : { frequency: 'off', paused: true };
    const isPaused = Boolean(cc.paused || String(cc.frequency || 'off').toLowerCase() === 'off');
    const freqLabel = isPaused ? 'MUTED' : String(cc.frequency || 'occasional').toUpperCase();
    const targetGameId = d.game_id || (state.activeGame && state.activeGame.game_id) || '';

    if (ccCard) {
      ccCard.innerHTML = `
        <div class="controls-chitchat-row">
          <div>
            <div class="card-title">Crew Chit-Chat</div>
            <div class="hint-text" style="margin-top:2px;">Status: <strong>${escapeHtml(freqLabel)}</strong></div>
          </div>
          <button
            type="button"
            id="compChitChatToggleBtn"
            class="chitchat-toggle-btn ${isPaused ? 'is-muted' : 'is-active'}"
          >
            ${isPaused ? '🔊 Resume Chit-Chat' : '🔇 Kill Chit-Chat'}
          </button>
        </div>`;
      const ccBtn = document.getElementById('compChitChatToggleBtn');
      if (ccBtn) {
        ccBtn.addEventListener('click', async () => {
          if (state.context && state.context.preview_mode) {
            showToast('Preview Mode — crew setting not changed');
            return;
          }
          ccBtn.disabled = true;
          try {
            const res = await postAction('toggle_chitchat', {
              paused: !isPaused,
              game_id: targetGameId,
            });
            if (res && res.ok) {
              const nextPaused = Boolean(res.paused);
              const nextFreq = String(res.frequency || (nextPaused ? 'off' : 'occasional')).toLowerCase();
              const ctrlTab = state.companionTabs.find((t) => t.widget === 'controls');
              if (ctrlTab) {
                const curTab = state.tabData[ctrlTab.id] || {};
                curTab.chitchat = { ...cc, frequency: nextFreq, paused: nextPaused };
                state.tabData[ctrlTab.id] = curTab;
              }
              renderControlsWidget(ctrlTab ? state.tabData[ctrlTab.id] : d);
              showToast(nextPaused ? '🔇 Crew Chit-Chat muted' : `💬 Chit-Chat resumed (${nextFreq})`);
            } else {
              showToast((res && res.error) || 'Failed to toggle Chit-Chat');
            }
          } catch (err) {
            if (err && err.message !== 'Unauthorized') showToast('Failed to toggle Chit-Chat');
          } finally {
            if (ccBtn.isConnected) ccBtn.disabled = false;
          }
        });
      }
    }

    if (!gridEl) return;
    const controls = Array.isArray(d.controls) ? d.controls : [];
    if (!controls.length) {
      gridEl.innerHTML = '<div class="empty-state">No quick controls configured for this game.</div>';
      return;
    }

    const sectionOrder = [];
    const grouped = new Map();
    controls.forEach((c) => {
      const secName = String(c.section || 'Controls').trim() || 'Controls';
      if (!grouped.has(secName)) {
        grouped.set(secName, []);
        sectionOrder.push(secName);
      }
      grouped.get(secName).push(c);
    });

    const renderBtn = (c) => {
      const hasFlag = Boolean(c.state_flag);
      const cls = [
        'control-deck-btn',
        c.warn ? 'warn' : '',
        c.active ? 'active-toggle' : '',
      ].filter(Boolean).join(' ');
      const stateBadge = hasFlag
        ? `<span class="control-state-pill ${c.active ? 'on' : 'off'}">${c.active ? '● ON' : '○ OFF'}</span>`
        : '';
      return `
        <button
          type="button"
          class="${cls}"
          data-bind-phrase="${escapeHtml(c.phrase || '')}"
          aria-pressed="${c.active ? 'true' : 'false'}"
        >
          <span class="control-deck-main">
            <span class="control-deck-icon">${escapeHtml(c.icon || '⚡')}</span>
            <span class="control-deck-label">${escapeHtml(c.label || c.id)}</span>
          </span>
          ${stateBadge}
        </button>`;
    };

    gridEl.innerHTML = sectionOrder
      .map((secName) => `
        <div class="controls-section">
          <div class="controls-section-title">${escapeHtml(secName)}</div>
          <div class="controls-grid">
            ${grouped.get(secName).map(renderBtn).join('')}
          </div>
        </div>`)
      .join('');

    gridEl.querySelectorAll('.control-deck-btn').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const phrase = btn.getAttribute('data-bind-phrase') || '';
        if (!phrase) return;
        if (state.context && state.context.preview_mode) {
          showToast('Preview Mode — desktop command not sent');
          return;
        }
        btn.classList.add('is-firing');
        setTimeout(() => btn.classList.remove('is-firing'), 220);
        try {
          const res = await postAction('trigger_bind', {
            phrase,
            game_id: targetGameId,
          });
          if (res && res.ok) {
            showToast(res.message || `Sent: ${phrase}`);
          } else {
            showToast((res && (res.message || res.error)) || `Bind failed: ${phrase}`);
          }
        } catch (err) {
          if (err && err.message !== 'Unauthorized') showToast(`Failed: ${phrase}`);
        }
      });
    });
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
          const detailParts = [h.station || '', h.label || '', h.notes || '', h.body || '', h.neutron ? 'Neutron boost' : ''].filter(Boolean);
          const detail = detailParts.join(' • ');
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
    const rawProjects = Array.isArray(projData) ? projData : (projData && Array.isArray(projData.projects) ? projData.projects : []);
    const projects = rawProjects.filter((proj) => {
      if (!proj || typeof proj !== 'object') return false;
      if (proj.complete || proj.failed) return false;
      const totReq = Number(proj.total_required || 0);
      const remTot = Number(proj.remaining_total || 0);
      if (totReq > 0 && remTot <= 0) return false;
      return true;
    });
    if (projects.length === 0) {
      listEl.innerHTML = '<div class="empty-state">No active construction projects detected.</div>';
      return;
    }

    listEl.innerHTML = projects
      .map((proj, idx) => {
        const pid = String(proj.id || `proj_${idx + 1}`);
        const num = Number(proj.site_number || (idx + 1));
        const pct = Number(proj.progress_pct || 0).toFixed(1);
        const projName = String(proj.name || '').trim();
        const siteTitle = projName ? `Project #${num} — ${projName}` : `Project #${num}`;
        const isOpen = projects.length === 1 || state.expandedProjectIds.has(pid);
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
          <details class="project-card project-accordion" data-project-id="${escapeHtml(pid)}" ${isOpen ? 'open' : ''}>
            <summary class="project-head project-accordion-summary">
              <div class="project-summary-main">
                <div class="project-title">${escapeHtml(siteTitle)}</div>
                <div class="project-sub">${escapeHtml(proj.system || '')} • ${Number(proj.remaining_total || 0)} t remaining</div>
              </div>
              <div class="project-summary-right">
                <span class="project-pct">${pct}%</span>
                <span class="project-chevron" aria-hidden="true">▾</span>
              </div>
            </summary>
            <div class="project-accordion-body">
              <div class="progress-track">
                <div class="progress-fill" style="width:${Math.min(100, Number(proj.progress_pct || 0))}%"></div>
              </div>
              <div class="commodity-table">${rowsHtml}</div>
            </div>
          </details>`;
      })
      .join('');

    listEl.querySelectorAll('.project-accordion').forEach((det) => {
      det.addEventListener('toggle', () => {
        const pid = det.getAttribute('data-project-id');
        if (!pid) return;
        if (det.open) state.expandedProjectIds.add(pid);
        else state.expandedProjectIds.delete(pid);
      });
    });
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
        <div class="ttrpg-char-card clickable ${c.is_focused ? 'focused' : ''}" data-char-id="${escapeHtml(c.id)}" role="button" tabindex="0">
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
          <div class="ttrpg-char-tap-hint">Tap for Full Sheet ›</div>
        </div>`;
    }).join('');

    listEl.querySelectorAll('.ttrpg-char-card[data-char-id]').forEach((card) => {
      const openFn = () => {
        const cid = card.getAttribute('data-char-id');
        if (cid) openCharacterSheetModal(cid);
      };
      card.addEventListener('click', openFn);
      card.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          openFn();
        }
      });
    });
  }

  function formatAbilityMod(score) {
    const n = Number(score);
    if (!Number.isFinite(n)) return '';
    const mod = Math.floor((n - 10) / 2);
    return mod >= 0 ? `+${mod}` : `${mod}`;
  }

  function renderCharacterSheetContent(ch) {
    const body = document.getElementById('charSheetBody');
    const nameEl = document.getElementById('charSheetName');
    const subEl = document.getElementById('charSheetSubtitle');
    const kickerEl = document.getElementById('charSheetKicker');
    if (!body) return;

    if (kickerEl) kickerEl.textContent = (ch.ruleset || 'CHARACTER SHEET').toUpperCase().replace(/_/g, ' ');
    if (nameEl) nameEl.textContent = ch.name || 'Character';
    if (subEl) {
      subEl.textContent = [ch.species, ch.class_and_level, ch.background, ch.player_name ? `Player: ${ch.player_name}` : '']
        .filter(Boolean)
        .join(' • ');
    }

    const sections = [];
    // 1. Vitals & Combat Summary
    sections.push(`
      <div class="cs-section">
        <div class="cs-section-title">Combat &amp; Vitals</div>
        <div class="cs-vitals-grid">
          <div class="cs-stat-box">
            <div class="cs-stat-label">HP</div>
            <div class="cs-stat-val">${Number(ch.current_health || 0)}/${Number(ch.max_health || 1)}</div>
            ${ch.temp_hp ? `<div class="cs-stat-mod">+${Number(ch.temp_hp)} temp</div>` : ''}
          </div>
          <div class="cs-stat-box">
            <div class="cs-stat-label">AC</div>
            <div class="cs-stat-val">${Number(ch.armor_class || 10)}</div>
          </div>
          <div class="cs-stat-box">
            <div class="cs-stat-label">Speed</div>
            <div class="cs-stat-val">${escapeHtml(ch.speed || '30 ft.')}</div>
          </div>
          ${ch.initiative ? `<div class="cs-stat-box"><div class="cs-stat-label">Initiative</div><div class="cs-stat-val">${escapeHtml(ch.initiative)}</div></div>` : ''}
          ${ch.prof_bonus ? `<div class="cs-stat-box"><div class="cs-stat-label">Prof Bonus</div><div class="cs-stat-val">${escapeHtml(ch.prof_bonus)}</div></div>` : ''}
          ${ch.hit_dice ? `<div class="cs-stat-box"><div class="cs-stat-label">Hit Dice</div><div class="cs-stat-val">${escapeHtml(ch.hit_dice)}</div></div>` : ''}
        </div>
      </div>
    `);

    // 2. Ability Scores (prefer canonical 6 D&D abilities if present to avoid alias duplicates)
    const attrs = (ch.attributes && typeof ch.attributes === 'object') ? ch.attributes : {};
    const canonicalOrder = ['Strength', 'Dexterity', 'Constitution', 'Intelligence', 'Wisdom', 'Charisma'];
    const hasCanonical = canonicalOrder.some((k) => attrs[k] != null);
    const attrEntries = hasCanonical
      ? canonicalOrder.filter((k) => attrs[k] != null).map((k) => [k, attrs[k]])
      : Object.entries(attrs);
    if (attrEntries.length) {
      sections.push(`
        <div class="cs-section">
          <div class="cs-section-title">Ability Scores</div>
          <div class="cs-attr-grid">
            ${attrEntries.map(([k, v]) => `
              <div class="cs-stat-box">
                <div class="cs-stat-label">${escapeHtml(k.slice(0, 3).toUpperCase())}</div>
                <div class="cs-stat-val">${escapeHtml(v)}</div>
                <div class="cs-stat-mod">${escapeHtml(formatAbilityMod(v))}</div>
              </div>
            `).join('')}
          </div>
        </div>
      `);
    }

    // 3. Saving Throws & Passives
    const saves = (ch.saving_throws && typeof ch.saving_throws === 'object') ? Object.entries(ch.saving_throws) : [];
    const passives = (ch.passives && typeof ch.passives === 'object') ? Object.entries(ch.passives) : [];
    if (saves.length || passives.length) {
      sections.push(`
        <div class="cs-section">
          <div class="cs-section-title">Saving Throws &amp; Passives</div>
          ${saves.length ? `<div class="cs-pills" style="margin-bottom:${passives.length ? '8px' : '0'};">${saves.map(([k, v]) => `<span class="cs-pill">${escapeHtml(k.slice(0, 3).toUpperCase())} ${escapeHtml(v)}</span>`).join('')}</div>` : ''}
          ${passives.length ? `<div class="cs-pills">${passives.map(([k, v]) => `<span class="cs-pill highlight">Passive ${escapeHtml(k)}: ${escapeHtml(v)}</span>`).join('')}</div>` : ''}
        </div>
      `);
    }

    // 4. Weapons & Attacks
    const weapons = Array.isArray(ch.weapons) ? ch.weapons : [];
    if (weapons.length) {
      sections.push(`
        <div class="cs-section">
          <div class="cs-section-title">Weapons &amp; Attacks</div>
          <div class="cs-list">
            ${weapons.map((w) => `
              <div class="cs-row">
                <span class="cs-row-main">${escapeHtml(w.name || 'Attack')}</span>
                <span class="cs-row-meta">${escapeHtml([w.atk_bonus, w.damage].filter(Boolean).join(' • '))}</span>
              </div>
            `).join('')}
          </div>
        </div>
      `);
    }

    // 5. Spellcasting & Spells
    const spells = Array.isArray(ch.spells) ? ch.spells : [];
    const slotEntries = (ch.spell_slots && typeof ch.spell_slots === 'object') ? Object.entries(ch.spell_slots) : [];
    const pact = (ch.pact_slots && typeof ch.pact_slots === 'object') ? ch.pact_slots : {};
    if (spells.length || slotEntries.length || (pact && Number(pact.count || 0) > 0) || ch.spell_save_dc || ch.spell_attack_bonus) {
      const slotPills = [];
      slotEntries.forEach(([k, v]) => {
        if (v && typeof v === 'object' && Number(v.total || v.max || 0) > 0) {
          const tot = Number(v.total || v.max || 0);
          const rem = v.remaining != null ? Number(v.remaining) : Math.max(0, tot - Number(v.used || 0));
          slotPills.push(`<span class="cs-pill highlight">${escapeHtml(k.replace('level_', 'L'))}: ${rem}/${tot}</span>`);
        }
      });
      if (pact && Number(pact.count || 0) > 0) {
        const ptot = Number(pact.count || 0);
        const prem = pact.remaining != null ? Number(pact.remaining) : Math.max(0, ptot - Number(pact.used || 0));
        slotPills.push(`<span class="cs-pill highlight">Pact L${Number(pact.level || 1)}: ${prem}/${ptot}</span>`);
      }
      sections.push(`
        <div class="cs-section">
          <div class="cs-section-title">Spellcasting</div>
          <div class="cs-pills" style="margin-bottom:8px;">
            ${ch.spellcasting_ability ? `<span class="cs-pill">${escapeHtml(ch.spellcasting_ability)}</span>` : ''}
            ${ch.spell_save_dc ? `<span class="cs-pill">Save DC ${escapeHtml(ch.spell_save_dc)}</span>` : ''}
            ${ch.spell_attack_bonus ? `<span class="cs-pill">Atk ${escapeHtml(ch.spell_attack_bonus)}</span>` : ''}
            ${slotPills.join('')}
          </div>
          ${spells.length ? `<div class="cs-list">${spells.map((sp) => {
            const nm = typeof sp === 'string' ? sp : (sp.name || 'Spell');
            const lvl = (sp && typeof sp === 'object' && sp.level != null) ? (Number(sp.level) === 0 ? 'Cantrip' : `L${sp.level}`) : '';
            const meta = (sp && typeof sp === 'object') ? [lvl, sp.range, sp.damage || sp.atk_bonus].filter(Boolean).join(' • ') : '';
            return `<div class="cs-row"><span class="cs-row-main">${escapeHtml(nm)}</span><span class="cs-row-meta">${escapeHtml(meta)}</span></div>`;
          }).join('')}</div>` : ''}
        </div>
      `);
    }

    // 6. Skills
    const skills = ch.skills;
    const skillRows = Array.isArray(skills)
      ? skills.map((s) => [typeof s === 'string' ? s : (s.name || ''), typeof s === 'object' ? (s.bonus || s.value || '') : ''])
      : (skills && typeof skills === 'object' ? Object.entries(skills) : []);
    if (skillRows.length) {
      sections.push(`
        <div class="cs-section">
          <div class="cs-section-title">Skills</div>
          <div class="cs-list">
            ${skillRows.map(([k, v]) => `
              <div class="cs-row">
                <span class="cs-row-main">${escapeHtml(k)}</span>
                <span class="cs-row-meta" style="${String(v).toLowerCase().includes('profic') || String(v).toLowerCase().includes('expert') ? 'color:#7dd3fc;' : ''}">${escapeHtml(v)}</span>
              </div>
            `).join('')}
          </div>
        </div>
      `);
    }

    // 7. Features & Traits
    const feats = Array.isArray(ch.features_and_traits) ? ch.features_and_traits.filter(Boolean) : [];
    if (feats.length) {
      sections.push(`
        <div class="cs-section">
          <div class="cs-section-title">Features &amp; Traits</div>
          <div class="cs-pills">
            ${feats.map((f) => `<span class="cs-pill">${escapeHtml(typeof f === 'string' ? f : (f.name || JSON.stringify(f)))}</span>`).join('')}
          </div>
        </div>
      `);
    }

    // 8. Proficiencies, Senses & Currency
    const profLines = [
      ch.proficiencies_armor ? `Armor: ${ch.proficiencies_armor}` : '',
      ch.proficiencies_weapons ? `Weapons: ${ch.proficiencies_weapons}` : '',
      ch.proficiencies_tools ? `Tools: ${ch.proficiencies_tools}` : '',
      ch.proficiencies_languages ? `Languages: ${ch.proficiencies_languages}` : '',
      ch.senses ? `Senses: ${ch.senses}` : '',
    ].filter(Boolean);
    const curr = (ch.currency && typeof ch.currency === 'object') ? Object.entries(ch.currency).filter(([, v]) => Number(v || 0) > 0) : [];
    if (profLines.length || curr.length) {
      sections.push(`
        <div class="cs-section">
          <div class="cs-section-title">Proficiencies &amp; Coin</div>
          ${curr.length ? `<div class="cs-pills" style="margin-bottom:6px;">${curr.map(([k, v]) => `<span class="cs-pill highlight">${Number(v)} ${escapeHtml(k.toUpperCase())}</span>`).join('')}</div>` : ''}
          ${profLines.length ? `<div class="cs-list">${profLines.map((ln) => `<div class="cs-row"><span class="cs-row-meta" style="text-align:left;">${escapeHtml(ln)}</span></div>`).join('')}</div>` : ''}
        </div>
      `);
    }

    // 9. Inventory
    const inv = Array.isArray(ch.inventory) ? ch.inventory : [];
    if (inv.length) {
      sections.push(`
        <div class="cs-section">
          <div class="cs-section-title">Equipment (${inv.length})</div>
          <div class="cs-list">
            ${inv.map((it) => {
              const nm = typeof it === 'string' ? it : (it.name || it.item || 'Item');
              const qty = (it && typeof it === 'object') ? Number(it.quantity || it.count || it.qty || 1) : 1;
              return `<div class="cs-row"><span class="cs-row-main">${escapeHtml(nm)}</span><span class="cs-row-meta">x${qty}</span></div>`;
            }).join('')}
          </div>
        </div>
      `);
    }

    body.innerHTML = sections.join('') || '<div class="empty-state">No character sheet details recorded.</div>';
  }

  async function openCharacterSheetModal(charId) {
    const modal = document.getElementById('charSheetModal');
    const body = document.getElementById('charSheetBody');
    const nameEl = document.getElementById('charSheetName');
    const subEl = document.getElementById('charSheetSubtitle');
    if (!modal || !body) return;
    if (nameEl) nameEl.textContent = 'Loading…';
    if (subEl) subEl.textContent = '';
    body.innerHTML = '<div class="empty-state">Loading complete character sheet…</div>';
    modal.classList.remove('hidden');

    try {
      const res = await fetch(`/api/companion/ttrpg/character/${encodeURIComponent(charId)}`, { credentials: 'same-origin' });
      const data = await res.json();
      if (data && data.ok && data.character) {
        renderCharacterSheetContent(data.character);
      } else {
        body.innerHTML = `<div class="empty-state">${escapeHtml((data && data.error) || 'Character sheet not found.')}</div>`;
      }
    } catch (_) {
      body.innerHTML = '<div class="empty-state">Network error loading character sheet.</div>';
    }
  }

  function closeCharacterSheetModal() {
    document.getElementById('charSheetModal')?.classList.add('hidden');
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

  function renderMediaWidget() {
    const st = state.mediaState || { active: false };
    const isVideo = String(st.tab_kind || 'music').toLowerCase() === 'video';
    const artWrap = document.getElementById('compMediaArtWrap');
    const artImg = document.getElementById('compMediaArtImg');
    const artFallback = document.getElementById('compMediaArtFallback');
    const titleEl = document.getElementById('compMediaTitle');
    const artistEl = document.getElementById('compMediaArtist');
    const badgeEl = document.getElementById('compMediaBadge');
    const statusEl = document.getElementById('compMediaStatus');
    const playBtn = document.getElementById('compMediaPlayPauseBtn');
    const likeBtn = document.getElementById('compMediaLikeBtn');
    const volRow = document.getElementById('compMediaVolRow');
    const volSlider = document.getElementById('compMediaVolSlider');
    const volVal = document.getElementById('compMediaVolVal');
    const hudCard = document.getElementById('compMediaHudCard');
    const pipBtn = document.getElementById('compMediaPipBtn');

    if (artWrap) artWrap.classList.toggle('is-video', isVideo);
    if (artFallback) artFallback.textContent = isVideo ? '🎬' : '🎵';
    if (artImg && artFallback) {
      if (st.artwork_url) {
        if (artImg.getAttribute('src') !== st.artwork_url) {
          artImg.src = st.artwork_url;
        }
        artImg.classList.remove('hidden');
        artFallback.classList.add('hidden');
      } else {
        artImg.removeAttribute('src');
        artImg.classList.add('hidden');
        artFallback.classList.remove('hidden');
      }
    }
    if (titleEl) titleEl.textContent = st.title || 'Nothing Playing';
    if (artistEl) artistEl.textContent = st.artist || st.service_label || '—';
    if (badgeEl) {
      const srcTag = st.source === 'in_app' ? 'In-App' : 'External';
      const label = `${st.service_label || (isVideo ? 'Video' : 'Music')} · ${srcTag}`;
      badgeEl.textContent = '';
      if (st.icon_url) {
        const bImg = document.createElement('img');
        bImg.className = 'comp-media-badge-icon';
        bImg.alt = '';
        bImg.referrerPolicy = 'no-referrer';
        bImg.src = st.icon_url;
        bImg.addEventListener('error', () => { bImg.style.display = 'none'; });
        badgeEl.appendChild(bImg);
      }
      badgeEl.appendChild(document.createTextNode(label));
    }
    if (statusEl) statusEl.textContent = st.playback_status || '';
    if (playBtn) {
      const isPaused = String(st.playback_status || '').toLowerCase() === 'paused';
      playBtn.textContent = isPaused ? '▶' : '⏸';
      playBtn.title = isPaused ? 'Resume' : 'Pause';
    }
    if (likeBtn) {
      likeBtn.classList.toggle('hidden', !st.can_like);
      likeBtn.classList.toggle('active', Boolean(st.liked));
    }
    if (volRow && volSlider && volVal) {
      if (st.volume === null || st.volume === undefined) {
        volRow.classList.add('hidden');
      } else {
        volRow.classList.remove('hidden');
        const v = Math.max(0, Math.min(100, Number(st.volume)));
        if (!state.mediaVolDragging) {
          volSlider.value = String(v);
          volVal.textContent = `${Math.round(v)}%`;
        }
      }
    }
    if (hudCard) {
      hudCard.classList.toggle('hidden', !st.active);
      const isInApp = st.source === 'in_app';
      hudCard.querySelectorAll('[data-in-app-only="1"]').forEach((btn) => {
        btn.classList.toggle('hidden', !isInApp);
      });
    }
    if (pipBtn) {
      pipBtn.classList.toggle('active', Boolean(st.is_pip));
      pipBtn.textContent = st.is_pip ? '📺 Exit PiP' : '📺 PiP';
    }
  }

  function applyMediaState(nextState) {
    const prevActive = Boolean(state.mediaState && state.mediaState.active);
    const prevKind = String((state.mediaState && state.mediaState.tab_kind) || 'music').toLowerCase();
    state.mediaState = (nextState && typeof nextState === 'object') ? nextState : { active: false, tab_kind: 'music' };
    const nowActive = Boolean(state.mediaState.active);
    const nowKind = String(state.mediaState.tab_kind || 'music').toLowerCase();

    if (prevActive !== nowActive || prevKind !== nowKind) {
      rebuildEffectiveCompanionTabs();
      renderTabBar();
      if (!nowActive && state.activeTabId === 'media') {
        switchTab('hud');
      } else {
        syncBottomTabBarVisibility();
      }
    }
    if (state.activeTabId === 'media') {
      renderMediaWidget();
    }
  }

  async function sendMediaControl(command, extra = {}) {
    const res = await postAction('media_control', { command, ...extra });
    if (res && res.media_state) {
      applyMediaState(res.media_state);
    }
    return res;
  }

  function bindMediaControls() {
    const bindBtn = (id, fn) => {
      const el = document.getElementById(id);
      if (el) el.addEventListener('click', fn);
    };
    bindBtn('compMediaPrevBtn', () => sendMediaControl('previous'));
    bindBtn('compMediaPlayPauseBtn', () => sendMediaControl('toggle'));
    bindBtn('compMediaNextBtn', () => sendMediaControl('next'));
    bindBtn('compMediaSeekBackBtn', () => sendMediaControl('seek_back', { seconds: 15 }));
    bindBtn('compMediaSeekFwdBtn', () => sendMediaControl('seek_forward', { seconds: 15 }));
    bindBtn('compMediaLikeBtn', () => sendMediaControl('like'));
    bindBtn('compMediaStopBtn', () => sendMediaControl('stop'));
    bindBtn('compMediaMuteBtn', () => {
      const curVol = Number((state.mediaState && state.mediaState.volume) || 0);
      sendMediaControl(curVol > 0 ? 'mute' : 'unmute');
    });
    bindBtn('compMediaCycleHudBtn', () => postAction('cycle_hud_mode', {}));
    bindBtn('compMediaCycleTabBtn', () => postAction('cycle_hud_tab', {}));
    bindBtn('compMediaPipBtn', () => {
      sendMediaControl(state.mediaState && state.mediaState.is_pip ? 'show_media_full' : 'show_pip');
    });
    bindBtn('compMediaFullBtn', () => sendMediaControl('show_media_full'));
    bindBtn('compMediaHubBtn', () => sendMediaControl('show_hub'));
    bindBtn('compMediaExitHudBtn', () => sendMediaControl('exit_media_mode'));

    const volSlider = document.getElementById('compMediaVolSlider');
    const volVal = document.getElementById('compMediaVolVal');
    if (volSlider) {
      const pushVol = (val) => {
        const st = state.mediaState || {};
        sendMediaControl('set_volume', {
          volume: Math.max(0, Math.min(100, Math.round(Number(val)))),
          source: st.source || '',
          source_app_id: st.source_app_id || '',
        });
      };
      volSlider.addEventListener('pointerdown', () => { state.mediaVolDragging = true; });
      volSlider.addEventListener('pointerup', () => { state.mediaVolDragging = false; });
      volSlider.addEventListener('pointercancel', () => { state.mediaVolDragging = false; });
      volSlider.addEventListener('input', () => {
        state.mediaVolDragging = true;
        if (volVal) volVal.textContent = `${Math.round(Number(volSlider.value))}%`;
        clearTimeout(state.mediaVolDebounce);
        state.mediaVolDebounce = setTimeout(() => pushVol(volSlider.value), 120);
      });
      volSlider.addEventListener('change', () => {
        clearTimeout(state.mediaVolDebounce);
        state.mediaVolDragging = false;
        pushVol(volSlider.value);
      });
    }
    const artImg = document.getElementById('compMediaArtImg');
    const artFallback = document.getElementById('compMediaArtFallback');
    if (artImg && artFallback) {
      artImg.addEventListener('error', () => {
        artImg.classList.add('hidden');
        artFallback.classList.remove('hidden');
      });
    }
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') {
        postAction('media_refresh', {}).then((res) => {
          if (res && res.media_state) applyMediaState(res.media_state);
        });
      }
    });
  }

  function applyTabsPayload(payload) {
    if (!payload || typeof payload !== 'object') return;
    if (payload.active_game) {
      state.activeGame = payload.active_game;
      renderActiveGameHeader(state.activeGame);
    }
    if (payload.game_telemetry && typeof payload.game_telemetry === 'object') {
      state.gameTelemetry = payload.game_telemetry;
    }
    if (payload.game_flags && typeof payload.game_flags === 'object') {
      state.gameFlags = payload.game_flags;
    }
    if (payload.game_status) {
      state.gameStatus = String(payload.game_status);
    }
    const prevCustomActive = Boolean(state.companionPanel && state.companionPanel.has_panel);
    const panelMeta = payload.companion_panel && typeof payload.companion_panel === 'object'
      ? payload.companion_panel
      : { has_panel: false, game_id: '', panel_label: 'Bridge' };
    state.companionPanel = panelMeta;

    const rawNormalizedTabs = normalizeTabs(payload.companion_tabs);
    state.tabData = payload.tab_data && typeof payload.tab_data === 'object' ? { ...payload.tab_data } : {};

    if (panelMeta.has_panel && panelMeta.game_id) {
      const hudTab = rawNormalizedTabs.find((t) => t.id === 'hud') || UNIVERSAL_HUD_TAB;
      const customDeckTab = {
        id: 'custom_deck',
        label: String(panelMeta.panel_label || 'Bridge'),
        icon: '🚀',
        widget: 'custom_panel',
        source: 'custom_panel',
      };
      state.baseCompanionTabs = [hudTab, customDeckTab];
      if (!prevCustomActive && state.activeTabId === 'hud') {
        // Keep Chat or restore valid selection cleanly
      }
      mountCompanionCustomPanel(panelMeta.game_id);
    } else {
      unmountCompanionCustomPanel();
      state.baseCompanionTabs = rawNormalizedTabs;
    }
    rebuildEffectiveCompanionTabs();

    // Check active plotter route selection if plotter tab is present
    const plotterTab = rawNormalizedTabs.find((t) => t.widget === 'plotter');
    if (plotterTab && state.tabData[plotterTab.id] && state.tabData[plotterTab.id].active_route_type) {
      state.selectedRouteType = state.tabData[plotterTab.id].active_route_type;
    }

    // Fall back to 'hud' if currently selected tab no longer exists in the new game
    if (!state.companionTabs.some((t) => t.id === state.activeTabId)) {
      state.activeTabId = 'hud';
    }

    renderTabBar();
    switchTab(state.activeTabId);
    pushCompanionPanelState();
  }

  function applySnapshot(snap) {
    if (!snap || typeof snap !== 'object') return false;
    const srvUiVer = Number(snap.ui_version || 0);
    if (srvUiVer > CLIENT_UI_VERSION) {
      const reloadKey = `soleneth_reloaded_v${srvUiVer}`;
      try {
        if (!sessionStorage.getItem(reloadKey)) {
          sessionStorage.setItem(reloadKey, '1');
          window.location.reload();
          return true;
        }
      } catch (_) {}
    }
    state.snapshot = snap;
    if (snap.ui_prefs) applyUiPrefs(snap.ui_prefs);
    if (snap.context) applyContextUpdate(snap.context);
    renderStatus(snap.engine_status);
    renderTranscript(snap.recent_transcript);
    if (snap.media_state && typeof snap.media_state === 'object') {
      state.mediaState = snap.media_state;
    }
    applyTabsPayload({
      active_game: snap.active_game,
      companion_tabs: snap.companion_tabs,
      companion_panel: snap.companion_panel,
      tab_data: snap.tab_data,
      game_telemetry: snap.game_telemetry,
      game_flags: snap.game_flags,
      game_status: snap.game_status,
    });
    const docsTab = state.companionTabs.find((t) => t.widget === 'documents');
    if (docsTab && state.tabData[docsTab.id] && Array.isArray(state.tabData[docsTab.id].documents)) {
      if (state.selectedDocCategory === 'dossiers') {
        state.docsList = state.tabData[docsTab.id].documents;
        if (state.activeTabId === docsTab.id) renderDocumentsWidget(state.tabData[docsTab.id]);
      }
    }
    syncBottomTabBarVisibility();
    return false;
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

  function applyPreviewAckPayload(res) {
    if (!res || typeof res !== 'object') return;
    const data = res.data || {};
    const snap = res.snapshot || data.snapshot;
    const ctx = res.context || data.context;
    const okFlag = typeof res.ok === 'boolean' ? res.ok : Boolean(data && data.ok);
    if (snap) {
      applySnapshot(snap);
    }
    if (ctx) {
      applyContextUpdate(ctx);
    }
    if (okFlag && ctx && ctx.preview_mode) {
      state.previewModule = res.module || data.module || { id: ctx.preview_module_id, name: ctx.preview_module_name };
      if (Array.isArray(state.companionTabs) && state.companionTabs.length > 1) {
        switchTab(state.companionTabs[1].id);
      } else if (!snap) {
        showCompanionViewPane('pane-hud');
      }
    } else if (ctx && !ctx.preview_mode) {
      state.previewModule = null;
    }
    syncBottomTabBarVisibility();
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
    } else if (type === 'media_state_updated') {
      applyMediaState(data && data.state ? data.state : data);
    } else if (type === 'full_snapshot') {
      applySnapshot(data);
    } else if (type === 'context_updated') {
      applyContextUpdate(data);
    } else if (type === 'campaign_selected' || type === 'project_selected' || type === 'mode_ack') {
      const snap = msg.snapshot || data.snapshot;
      const ctx = msg.context || data.context;
      if (type === 'project_selected' && msg.ok !== false) {
        state.uiMode = 'project';
        state.activeTabId = 'hud';
      }
      if (snap) applySnapshot(snap);
      if (ctx) applyContextUpdate(ctx);
      syncBottomTabBarVisibility();
    } else if (type === 'project_created') {
      const snap = msg.snapshot || data.snapshot;
      const ctx = msg.context || data.context;
      const okFlag = typeof msg.ok === 'boolean' ? msg.ok : Boolean(data && data.ok);
      const resObj = msg.result || (data && data.result) || {};
      if (okFlag) {
        state.uiMode = 'project';
        state.activeTabId = 'hud';
      }
      if (snap) applySnapshot(snap);
      if (ctx) applyContextUpdate(ctx);
      syncBottomTabBarVisibility();
      if (okFlag) {
        loadDrawerProjects();
        const createdName = (resObj.project && resObj.project.name) || (ctx && ctx.title) || 'Project';
        showToast(`📁 Created & loaded ${createdName}`);
      } else if (resObj.error) {
        showToast(resObj.error);
      }
    } else if (type === 'game_launched') {
      state.previewModule = null;
      applyContextUpdate({
        ...(state.context || {}),
        mode: 'game_live',
        live_game_running: true,
        live_game_id: (data && data.game_id) || '',
        live_game_name: (data && data.game_name) || '',
        title: (data && (data.game_name || data.game_id)) || 'Active Game',
        preview_mode: false,
      });
      showCompanionViewPane('pane-hud');
      showToast(`🎮 Live HUD: ${(data && (data.game_name || data.game_id)) || 'Game Launched'}`);
    } else if (type === 'game_closed') {
      applyContextUpdate({
        ...(state.context || {}),
        mode: 'chat',
        live_game_running: false,
        live_game_id: '',
        live_game_name: '',
        title: 'General Chat',
        preview_mode: false,
      });
      showCompanionViewPane('pane-hud');
    } else if (type === 'modules_updated') {
      if (isPaneActive('pane-widget-games-browser')) {
        loadCompanionModules(false);
      }
      const updatedModId = String((data && (data.module_id || (data.module && data.module.id))) || '').trim().toLowerCase();
      const curGameId = String((state.companionPanel && state.companionPanel.game_id) || (state.activeGame && state.activeGame.game_id) || '').trim().toLowerCase();
      const curMountedId = String(state.mountedCompanionGameId || '').trim().toLowerCase();
      const matchesActive = !updatedModId || updatedModId === curMountedId || (curGameId && (curGameId === updatedModId || curGameId.startsWith(updatedModId + '_')));
      if (matchesActive && curGameId && (state.activeGame?.mode === 'game' || state.activeGame?.mode === 'game_preview')) {
        postAction('refresh_snapshot', {}).then((res) => {
          if (res && res.snapshot) applySnapshot(res.snapshot);
          const nextGid = (state.companionPanel && state.companionPanel.has_panel && state.companionPanel.game_id) || '';
          if (nextGid) {
            mountCompanionCustomPanel(nextGid, true);
          }
        }).catch(() => {
          mountCompanionCustomPanel(curGameId, true);
        });
      }
      if (data && data.removed) {
        showToast(data.reverted_to_bundled ? `↩️ Reverted ${data.module_id || 'module'} to bundled` : `🗑️ Removed ${data.module_id || 'module'}`);
      } else if (data && data.module && data.module.name) {
        showToast(`📦 Installed ${data.module.name}`);
      }
    } else if (type === 'preview_ack') {
      applyPreviewAckPayload(msg);
    } else if (type === 'macro_ack') {
      if (data && data.preview_mode) {
        showToast('Preview Mode — desktop macro not sent');
      }
    } else if (type === 'read_aloud_ack') {
      if (data && data.ok) {
        showToast('🔊 Reading document aloud…');
      } else if (data && data.error) {
        showToast(data.error);
      }
    } else if (type === 'tabs_updated') {
      applyTabsPayload(data);
    } else if (type === 'panel_switch_tab') {
      if (data && data.tab) {
        postCompanionSwitchTab(data.tab);
      }
    } else if (type === 'chatter_settings_updated') {
      try {
        if (state.mountedCompanionIframe && state.mountedCompanionIframe.contentWindow) {
          state.mountedCompanionIframe.contentWindow.postMessage({
            type: 'soleneth:chatter_settings',
            settings: data,
          }, '*');
        }
      } catch (_) {}
    } else if (type === 'status') {
      state.isAiSpeaking = String((data && data.state) || '').toLowerCase() === 'speaking';
      updateStopButtonUi();
      renderStatus(data);
    } else if (type === 'chat_event') {
      if (!data || (data.type !== 'user' && data.type !== 'assistant')) return;
      if (!state.snapshot) state.snapshot = {};
      const list = Array.isArray(state.snapshot.recent_transcript) ? state.snapshot.recent_transcript : [];
      list.push(data);
      if (list.length > 20) list.shift();
      state.snapshot.recent_transcript = list;
      renderTranscript(list);
    } else if (type === 'game_telemetry_update' || type === 'project_update') {
      if (data.game_telemetry && typeof data.game_telemetry === 'object') {
        state.gameTelemetry = data.game_telemetry;
      }
      if (data.game_flags && typeof data.game_flags === 'object') {
        state.gameFlags = data.game_flags;
      }
      if (data.game_status) {
        state.gameStatus = String(data.game_status);
      }
      if (data.tab_data && typeof data.tab_data === 'object') {
        Object.assign(state.tabData, data.tab_data);
        renderActiveTabWidget();
      } else if (type === 'project_update' && state.context && state.context.mode === 'project') {
        loadProjectDetails(data.project_id || state.context.context_id);
      }
      pushCompanionPanelState();
    } else if (type === 'ed_plotter_update') {
      const plotterTab = state.companionTabs.find((t) => t.widget === 'plotter') || { id: 'plotter' };
      state.tabData[plotterTab.id] = data;
      if (getActiveTabObj().id === plotterTab.id) {
        renderPlotterWidget(data);
      }
      pushCompanionPanelState();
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
    let opened = false;

    ws.onopen = () => {
      if (state.ws !== ws) return;
      opened = true;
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
      if (ws.readyState === WebSocket.OPEN) {
        setConnectionStatus('connected');
      }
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
      if (!opened && isPinModalHidden()) {
        apiFetch('/api/companion/snapshot').catch(() => {});
      }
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
        let reloading = false;
        try {
          reloading = Boolean(applySnapshot(snap));
        } catch (err) {
          console.error('[Companion] applySnapshot error:', err);
        }
        if (!reloading) {
          connectWebSocket();
        }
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
        closeNavDrawer();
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

  // =========================================================================
  // Phase 1.5: Navigation Drawer, Remote Modes, Read Aloud & Module Browser
  // =========================================================================

  function isPaneActive(paneId) {
    const el = document.getElementById(paneId);
    return Boolean(el && !el.classList.contains('hidden'));
  }

  function showCompanionViewPane(targetPaneId) {
    document.querySelectorAll('.main-content > .tab-pane').forEach((pane) => {
      const match = pane.id === targetPaneId;
      pane.classList.toggle('hidden', !match);
      pane.classList.toggle('active', match);
    });
    const isHud = targetPaneId === 'pane-hud';
    const micBtn = document.getElementById('hudMicBtn');
    const ctrlBar = document.getElementById('hudControlBar');
    if (micBtn) micBtn.classList.toggle('hidden', !isHud);
    if (ctrlBar) ctrlBar.classList.toggle('hidden', !isHud);
    syncBottomTabBarVisibility();
  }

  function applyContextUpdate(ctx) {
    if (!ctx || typeof ctx !== 'object') return;
    state.context = { ...(state.context || {}), ...ctx };
    const pill = document.getElementById('activeContextPill');
    const prevBanner = document.getElementById('previewModeBanner');
    const prevBannerText = document.getElementById('previewModeBannerText');
    const quickBar = document.getElementById('ttrpgQuickBar');
    const quickParty = document.getElementById('ttrpgQuickParty');

    const mode = String(state.context.mode || 'chat').toLowerCase();
    if (mode === 'project') {
      state.uiMode = 'project';
    } else if (mode === 'chat' && (state.uiMode === 'game_preview' || state.uiMode === 'game_live')) {
      state.uiMode = 'chat';
    } else if (mode !== 'chat') {
      state.uiMode = mode;
    }
    const title = String(state.context.title || 'Chat').trim();
    if (pill) {
      if (mode === 'game_live') {
        pill.textContent = `🎮 ${state.context.live_game_name || title} (Live)`;
      } else if (mode === 'game_preview') {
        pill.textContent = `👁️ Preview: ${state.context.preview_module_name || title}`;
      } else if (mode === 'ttrpg') {
        pill.textContent = `🎲 ${title}`;
      } else if (mode === 'project') {
        pill.textContent = `📁 ${title}`;
      } else {
        pill.textContent = '💬 Chat';
      }
    }

    const inPreview = mode === 'game_preview' && !state.context.live_game_running;
    if (prevBanner) prevBanner.classList.toggle('hidden', !inPreview);
    if (prevBannerText && inPreview) {
      prevBannerText.textContent = `👁️ Preview Mode (Not Live) — ${state.context.preview_module_name || ''}`;
    }

    if (quickBar) {
      const showTtrpg = mode === 'ttrpg';
      quickBar.classList.toggle('hidden', !showTtrpg);
      if (showTtrpg && quickParty) {
        const party = Array.isArray(state.context.ttrpg_party) ? state.context.ttrpg_party : [];
        quickParty.innerHTML = party.length
          ? party.map((c) => `<span>🛡️ <strong>${escapeHtml(c.name)}</strong> ${escapeHtml(c.hp_current)}/${escapeHtml(c.hp_max)} HP</span>`).join(' · ')
          : '<span style="color:#94a3b8;">TTRPG Campaign Active</span>';
      }
    }
    syncBottomTabBarVisibility();
  }

  function sendWsJson(payload) {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify(payload));
      return true;
    }
    return false;
  }

  function openNavDrawer() {
    document.getElementById('navDrawerBackdrop')?.classList.remove('hidden');
    document.getElementById('navDrawer')?.classList.remove('hidden');
  }

  function closeNavDrawer() {
    document.getElementById('navDrawerBackdrop')?.classList.add('hidden');
    document.getElementById('navDrawer')?.classList.add('hidden');
  }

  async function loadDrawerCampaigns() {
    const listEl = document.getElementById('navDrawerCampaignsList');
    if (!listEl) return;
    listEl.innerHTML = '<div class="nav-drawer-empty">Loading campaigns…</div>';
    try {
      const res = await fetch('/api/companion/campaigns', { credentials: 'same-origin' });
      if (!res.ok) throw new Error('Failed to fetch campaigns');
      const data = await res.json();
      const items = Array.isArray(data.campaigns) ? data.campaigns : [];
      if (!items.length) {
        listEl.innerHTML = '<div class="nav-drawer-empty">No saved campaigns yet.</div>';
        return;
      }
      listEl.innerHTML = items.map((c) => `
        <button type="button" class="nav-drawer-subitem" data-camp-id="${escapeHtml(c.id)}">
          🎲 ${escapeHtml(c.title)}
        </button>
      `).join('');
      listEl.querySelectorAll('[data-camp-id]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const cid = btn.getAttribute('data-camp-id');
          sendWsJson({ type: 'select_campaign', campaign_id: cid });
          closeNavDrawer();
          showCompanionViewPane('pane-hud');
          showToast(`🎲 Viewing ${btn.textContent.replace('🎲', '').trim()}…`);
        });
      });
    } catch (_) {
      listEl.innerHTML = '<div class="nav-drawer-empty">Could not load campaigns.</div>';
    }
  }

  async function loadDrawerProjects() {
    const listEl = document.getElementById('navDrawerProjectsList');
    if (!listEl) return;
    listEl.innerHTML = '<div class="nav-drawer-empty">Loading projects…</div>';
    try {
      const res = await fetch('/api/companion/projects', { credentials: 'same-origin' });
      if (!res.ok) throw new Error('Failed to fetch projects');
      const data = await res.json();
      const items = Array.isArray(data.projects) ? data.projects : [];
      if (!items.length) {
        listEl.innerHTML = '<div class="nav-drawer-empty">No saved projects yet.</div>';
        return;
      }
      listEl.innerHTML = items.map((p) => `
        <button type="button" class="nav-drawer-subitem" data-proj-id="${escapeHtml(p.id)}">
          📁 ${escapeHtml(p.name)}
        </button>
      `).join('');
      listEl.querySelectorAll('[data-proj-id]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const pid = btn.getAttribute('data-proj-id');
          state.uiMode = 'project';
          state.activeTabId = 'hud';
          state.activeProjectData = null;
          sendWsJson({ type: 'select_project', project_id: pid });
          closeNavDrawer();
          showCompanionViewPane('pane-hud');
          loadProjectDetails(pid);
          showToast(`📁 Loaded ${btn.textContent.replace('📁', '').trim()}`);
        });
      });
    } catch (_) {
      listEl.innerHTML = '<div class="nav-drawer-empty">Could not load projects.</div>';
    }
  }

  async function loadDrawerGames() {
    const listEl = document.getElementById('navDrawerGamesList');
    if (!listEl) return;
    listEl.innerHTML = '<div class="nav-drawer-empty">Loading games…</div>';
    try {
      const res = await fetch('/api/companion/games', { credentials: 'same-origin' });
      if (!res.ok) throw new Error('Failed to fetch games');
      const data = await res.json();
      const items = Array.isArray(data.games) ? data.games : [];
      if (!items.length) {
        listEl.innerHTML = '<div class="nav-drawer-empty">No linked local games yet.</div>';
        return;
      }
      listEl.innerHTML = items.map((g) => `
        <button type="button" class="nav-drawer-subitem" data-game-id="${escapeHtml(g.id)}" data-mod-id="${escapeHtml(g.module_id || g.id)}">
          🎮 ${escapeHtml(g.name || g.id)}${g.is_running ? ' • Live' : ''}
        </button>
      `).join('');
      listEl.querySelectorAll('[data-game-id]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const gid = btn.getAttribute('data-game-id');
          const mid = btn.getAttribute('data-mod-id') || gid;
          if (!sendWsJson({ type: 'preview_game_module', module_id: gid, game_id: gid, module_hint: mid })) {
            postAction('preview_game_module', { module_id: gid, game_id: gid, module_hint: mid }).then((res) => {
              if (res && res.ok) applyPreviewAckPayload(res);
            });
          }
          closeNavDrawer();
          showCompanionViewPane('pane-hud');
          showToast(`👁️ Previewing ${btn.textContent.replace('🎮', '').trim()}…`);
        });
      });
    } catch (_) {
      listEl.innerHTML = '<div class="nav-drawer-empty">Could not load local games.</div>';
    }
  }

  // =========================================================================
  // Workspace Project Mode: Instructions, Uploaded Files & Web Links
  // =========================================================================
  function getActiveCompanionProjectId() {
    if (state.activeProjectData && state.activeProjectData.id) return String(state.activeProjectData.id);
    if (state.context && state.context.mode === 'project' && state.context.context_id) {
      return String(state.context.context_id);
    }
    if (state.activeGame && state.activeGame.mode === 'project' && state.activeGame.game_id) {
      return String(state.activeGame.game_id);
    }
    return '';
  }

  function renderProjectInstructionsWidget(data) {
    const proj = (data && typeof data === 'object') ? data : (state.activeProjectData || {});
    if (data && typeof data === 'object' && data.id) {
      state.activeProjectData = data;
    }
    const nameEl = document.getElementById('projInstName');
    const descEl = document.getElementById('projInstDesc');
    const ta = document.getElementById('projInstructionsTextarea');
    if (nameEl) nameEl.textContent = proj.name ? `${proj.name} — Instructions` : 'Project Instructions';
    if (descEl) {
      descEl.textContent = proj.description || '';
      descEl.classList.toggle('hidden', !proj.description);
    }
    if (ta && document.activeElement !== ta) {
      ta.value = String(proj.custom_instructions || '');
    }
  }

  function renderProjectFilesWidget(data) {
    const proj = (data && typeof data === 'object') ? data : (state.activeProjectData || {});
    if (data && typeof data === 'object' && data.id) {
      state.activeProjectData = data;
    }
    const listEl = document.getElementById('compProjFilesList');
    const controlsCard = document.getElementById('projFilesControlsCard');
    const previewPanel = document.getElementById('compProjFilePreviewPanel');
    if (controlsCard) controlsCard.classList.remove('hidden');
    if (previewPanel) previewPanel.classList.add('hidden');
    if (listEl) listEl.classList.remove('hidden');

    document.querySelectorAll('[data-proj-file-filter]').forEach((btn) => {
      btn.classList.toggle('active', btn.getAttribute('data-proj-file-filter') === state.projFileFilter);
    });
    if (!listEl) return;

    const allFiles = Array.isArray(proj.files) ? proj.files : [];
    const filtered = allFiles.filter((f) => {
      const isWeb = Boolean(f && (f.source_url || f.source_type === 'scraped_url'));
      if (state.projFileFilter === 'links') return isWeb;
      if (state.projFileFilter === 'files') return !isWeb;
      return true;
    });

    if (!filtered.length) {
      const label = state.projFileFilter === 'links'
        ? 'No imported web links in this project yet.'
        : (state.projFileFilter === 'files' ? 'No uploaded files in this project yet.' : 'No files or web links in this project yet.');
      listEl.innerHTML = `<div class="empty-state">${escapeHtml(label)}</div>`;
      return;
    }

    listEl.innerHTML = filtered.map((f) => {
      const fname = String(f.filename || 'untitled');
      const isWeb = Boolean(f.source_url || f.source_type === 'scraped_url');
      const badgeCls = isWeb ? 'proj-file-badge is-link' : 'proj-file-badge';
      const badgeLabel = isWeb
        ? '🌐 Web Link'
        : (f.source_type === 'google_drive' ? '☁️ Drive Sync' : (f.source_type === 'agent_artifact' ? '🤖 Artifact' : '📄 Uploaded File'));
      const toks = Number(f.estimated_tokens || 0).toLocaleString();
      const metaLine = isWeb
        ? `${escapeHtml(f.source_url || '')} • ~${toks} tokens`
        : `${escapeHtml(f.file_type || '')} • ~${toks} tokens`;
      const openLinkHtml = isWeb && f.source_url
        ? `<a class="btn-ghost-sm" href="${escapeHtml(f.source_url)}" target="_blank" rel="noopener noreferrer" style="text-decoration:none;">🌐 Open ↗</a>`
        : '';
      return `
        <div class="proj-file-card">
          <div class="proj-file-top">
            <div class="proj-file-name">${escapeHtml(fname)}</div>
            <span class="${badgeCls}">${badgeLabel}</span>
          </div>
          <div class="proj-file-meta">${metaLine}</div>
          <div class="proj-file-actions">
            ${openLinkHtml}
            <button type="button" class="btn-ghost-sm btn-proj-view-file" data-proj-file="${escapeHtml(fname)}" data-proj-url="${escapeHtml(f.source_url || '')}">👁️ View</button>
            <button type="button" class="btn-ghost-sm btn-proj-del-file" data-proj-file="${escapeHtml(fname)}">🗑️</button>
          </div>
        </div>
      `;
    }).join('');

    listEl.querySelectorAll('.btn-proj-view-file').forEach((btn) => {
      btn.addEventListener('click', () => {
        openProjectFilePreview(btn.getAttribute('data-proj-file'), btn.getAttribute('data-proj-url'));
      });
    });
    listEl.querySelectorAll('.btn-proj-del-file').forEach((btn) => {
      btn.addEventListener('click', () => {
        deleteCompanionProjectFile(btn.getAttribute('data-proj-file'));
      });
    });
  }

  async function loadProjectDetails(projectId) {
    const pid = String(projectId || getActiveCompanionProjectId() || '').trim();
    if (!pid) return;
    try {
      const resp = await apiFetch(`/api/companion/projects/${encodeURIComponent(pid)}`);
      const data = await resp.json();
      if (resp.ok && data && data.ok && data.project) {
        state.activeProjectData = data.project;
        if (state.tabData) {
          state.tabData.project_instructions = data.project;
          state.tabData.project_files = data.project;
        }
        renderActiveTabWidget();
      }
    } catch (err) {
      if (err.message !== 'Unauthorized') showToast('Could not load project details');
    }
  }

  async function openProjectFilePreview(filename, sourceUrl = '') {
    const pid = getActiveCompanionProjectId();
    if (!pid || !filename) return;
    try {
      const qs = new URLSearchParams({ filename }).toString();
      const resp = await apiFetch(`/api/companion/projects/${encodeURIComponent(pid)}/file?${qs}`);
      const data = await resp.json();
      if (!resp.ok || !data.ok) {
        showToast((data && data.error) || 'Could not open project file');
        return;
      }
      const controlsCard = document.getElementById('projFilesControlsCard');
      const listEl = document.getElementById('compProjFilesList');
      const previewPanel = document.getElementById('compProjFilePreviewPanel');
      const titleEl = document.getElementById('compProjPreviewTitle');
      const bodyEl = document.getElementById('compProjPreviewBody');
      const openUrlEl = document.getElementById('compProjPreviewOpenUrl');
      if (titleEl) titleEl.textContent = filename;
      if (bodyEl) {
        bodyEl.innerHTML = `<pre style="white-space:pre-wrap; word-break:break-word; margin:0; font-family:inherit;">${escapeHtml(data.content || '')}</pre>`;
        bodyEl.scrollTop = 0;
      }
      if (openUrlEl) {
        if (sourceUrl) {
          openUrlEl.href = sourceUrl;
          openUrlEl.classList.remove('hidden');
        } else {
          openUrlEl.removeAttribute('href');
          openUrlEl.classList.add('hidden');
        }
      }
      if (controlsCard) controlsCard.classList.add('hidden');
      if (listEl) listEl.classList.add('hidden');
      if (previewPanel) previewPanel.classList.remove('hidden');
    } catch (err) {
      if (err.message !== 'Unauthorized') showToast('Could not open project file');
    }
  }

  async function deleteCompanionProjectFile(filename) {
    const pid = getActiveCompanionProjectId();
    if (!pid || !filename) return;
    try {
      const qs = new URLSearchParams({ filename }).toString();
      const resp = await apiFetch(`/api/companion/projects/${encodeURIComponent(pid)}/file?${qs}`, {
        method: 'DELETE',
      });
      const data = await resp.json();
      if (resp.ok && data.ok) {
        if (state.activeProjectData) state.activeProjectData.files = Array.isArray(data.files) ? data.files : [];
        if (state.tabData && state.tabData.project_files) state.tabData.project_files.files = state.activeProjectData.files;
        renderProjectFilesWidget(state.activeProjectData);
        showToast(`Deleted ${filename}`);
      } else {
        showToast((data && data.error) || 'Failed to delete file');
      }
    } catch (err) {
      if (err.message !== 'Unauthorized') showToast('Error deleting file');
    }
  }

  async function saveCompanionProjectInstructions() {
    const pid = getActiveCompanionProjectId();
    const ta = document.getElementById('projInstructionsTextarea');
    const btn = document.getElementById('projInstructionsSaveBtn');
    const statusEl = document.getElementById('projInstructionsStatus');
    if (!pid || !ta) return;
    const orig = btn ? btn.textContent : '💾 Save Instructions';
    if (btn) { btn.disabled = true; btn.textContent = 'Saving…'; }
    if (statusEl) statusEl.textContent = 'Saving…';
    try {
      const resp = await apiFetch(`/api/companion/projects/${encodeURIComponent(pid)}/instructions`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ custom_instructions: ta.value || '' }),
      });
      const data = await resp.json();
      if (resp.ok && data.ok) {
        if (!state.activeProjectData) state.activeProjectData = { id: pid };
        state.activeProjectData.custom_instructions = ta.value || '';
        if (statusEl) statusEl.textContent = 'Saved ✓';
        showToast('Project instructions saved');
      } else {
        if (statusEl) statusEl.textContent = (data && data.error) || 'Save failed';
        showToast((data && data.error) || 'Failed to save instructions');
      }
    } catch (err) {
      if (statusEl) statusEl.textContent = 'Error saving';
      if (err.message !== 'Unauthorized') showToast('Error saving instructions');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = orig; }
    }
  }

  async function importCompanionProjectUrl() {
    const pid = getActiveCompanionProjectId();
    const input = document.getElementById('compProjUrlInput');
    const btn = document.getElementById('compProjImportUrlBtn');
    const statusEl = document.getElementById('compProjFilesStatus');
    if (!pid || !input) return;
    let url = (input.value || '').trim();
    if (!url) {
      if (statusEl) statusEl.textContent = 'Enter a web URL first.';
      input.focus();
      return;
    }
    if (!url.startsWith('http://') && !url.startsWith('https://')) {
      url = 'https://' + url;
    }
    const orig = btn ? btn.textContent : '🌐 Import URL';
    if (btn) { btn.disabled = true; btn.textContent = 'Importing…'; }
    if (statusEl) statusEl.textContent = `Importing ${url}…`;
    try {
      const resp = await apiFetch(`/api/companion/projects/${encodeURIComponent(pid)}/import-url`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url }),
      });
      const data = await resp.json();
      if (resp.ok && data.ok) {
        input.value = '';
        if (!state.activeProjectData) state.activeProjectData = { id: pid };
        state.activeProjectData.files = Array.isArray(data.files) ? data.files : [];
        if (state.tabData && state.tabData.project_files) state.tabData.project_files.files = state.activeProjectData.files;
        renderProjectFilesWidget(state.activeProjectData);
        if (statusEl) statusEl.textContent = 'Web link imported ✓';
        showToast('🌐 Web link imported');
      } else {
        const msg = (data && data.error) || 'Failed to import URL';
        if (statusEl) statusEl.textContent = msg;
        showToast(msg);
      }
    } catch (err) {
      if (statusEl) statusEl.textContent = 'Error importing URL';
      if (err.message !== 'Unauthorized') showToast('Error importing URL');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = orig; }
    }
  }

  async function uploadCompanionProjectFiles(fileList) {
    const pid = getActiveCompanionProjectId();
    const statusEl = document.getElementById('compProjFilesStatus');
    const btn = document.getElementById('compProjUploadBtn');
    if (!pid || !fileList || !fileList.length) return;
    const orig = btn ? btn.textContent : '⬆️ Upload File';
    if (btn) { btn.disabled = true; btn.textContent = 'Uploading…'; }
    try {
      for (const file of Array.from(fileList)) {
        if (statusEl) statusEl.textContent = `Uploading ${file.name}…`;
        const b64 = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => {
            const res = String(reader.result || '');
            resolve(res.includes(',') ? res.split(',')[1] : res);
          };
          reader.onerror = reject;
          reader.readAsDataURL(file);
        });
        const resp = await apiFetch(`/api/companion/projects/${encodeURIComponent(pid)}/upload`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ filename: file.name, content_base64: b64 }),
        });
        const data = await resp.json();
        if (resp.ok && data.ok) {
          if (!state.activeProjectData) state.activeProjectData = { id: pid };
          state.activeProjectData.files = Array.isArray(data.files) ? data.files : [];
          if (state.tabData && state.tabData.project_files) state.tabData.project_files.files = state.activeProjectData.files;
        } else {
          showToast((data && data.error) || `Upload failed: ${file.name}`);
        }
      }
      renderProjectFilesWidget(state.activeProjectData);
      if (statusEl) statusEl.textContent = 'Upload complete ✓';
      showToast('📄 File uploaded');
    } catch (err) {
      if (statusEl) statusEl.textContent = 'Error uploading file';
      if (err.message !== 'Unauthorized') showToast('Error uploading file');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = orig; }
    }
  }

  function renderGamePreviewHud(mod) {
    if (!mod) return;
    const titleEl = document.getElementById('gamePreviewTitle');
    const metaEl = document.getElementById('gamePreviewMeta');
    const descEl = document.getElementById('gamePreviewDesc');
    const tabsEl = document.getElementById('gamePreviewTabsList');
    const macrosEl = document.getElementById('gamePreviewMacrosList');
    const schema = mod.hud_schema || {};

    if (titleEl) titleEl.textContent = mod.name || schema.display_name || mod.id;
    if (metaEl) metaEl.textContent = `v${mod.version || '1.0.0'} • ${schema.telemetry_provider || 'none'}`;
    if (descEl) descEl.textContent = mod.description || 'Declarative Soleneth game module HUD preview.';

    if (tabsEl) {
      const tabs = Array.isArray(schema.companion_tabs) ? schema.companion_tabs : [];
      tabsEl.innerHTML = tabs.length
        ? tabs.map((t) => `<div class="mod-card"><div class="mod-card-top"><span>${escapeHtml(t.icon || '📋')} <strong>${escapeHtml(t.label)}</strong></span><span class="mod-card-meta">${escapeHtml(t.widget)}</span></div></div>`).join('')
        : '<div class="empty-state">Standard Live HUD only (no extra telemetry tabs).</div>';
    }

    if (macrosEl) {
      const macros = Array.isArray(schema.macros) ? schema.macros : [];
      if (!macros.length) {
        macrosEl.innerHTML = '<div class="empty-state" style="grid-column: 1 / -1;">No declarative macro buttons defined in this module.</div>';
      } else {
        macrosEl.innerHTML = macros.map((m) => `
          <button type="button" class="preview-macro-btn" data-preview-macro="${escapeHtml(m.id)}">
            ⚡ ${escapeHtml(m.label || m.id)}
          </button>
        `).join('');
        macrosEl.querySelectorAll('[data-preview-macro]').forEach((btn) => {
          btn.addEventListener('click', () => {
            // Preview Mode safety: NEVER emit live desktop macro execution
            showToast('Preview Mode — desktop macro not sent');
          });
        });
      }
    }
  }

  async function loadCompanionModules(forceRefresh = false) {
    const listEl = document.getElementById('compModulesList');
    if (!listEl) return;
    listEl.innerHTML = '<div class="empty-state">Loading game modules…</div>';
    try {
      if (state.moduleSource === 'local') {
        const res = await fetch('/api/companion/modules/local', { credentials: 'same-origin' });
        const data = await res.json();
        state.localModules = Array.isArray(data.modules) ? data.modules : [];
        if (!state.localModules.length) {
          listEl.innerHTML = '<div class="empty-state">No installed game modules found. Switch to GitHub Repo to install one.</div>';
          return;
        }
        listEl.innerHTML = state.localModules.map((m) => `
          <div class="mod-card">
            <div class="mod-card-top">
              <span class="mod-card-title">🎮 ${escapeHtml(m.name)}</span>
              <span class="mod-card-meta">v${escapeHtml(m.version || '1.0.0')}</span>
            </div>
            ${m.description ? `<div class="mod-card-meta">${escapeHtml(m.description)}</div>` : ''}
            <div class="mod-card-actions">
              <button type="button" class="btn-primary btn-preview-mod" data-mod-id="${escapeHtml(m.id)}" style="padding: 6px 12px; font-size: 0.78rem;">👁️ Preview HUD</button>
              <a class="btn-ghost-sm" href="/api/companion/modules/${encodeURIComponent(m.id)}/download" download="${escapeHtml(m.id)}.solenethmodule.json" style="text-decoration:none; display:inline-flex; align-items:center;">⬇️ Download</a>
            </div>
          </div>
        `).join('');
        listEl.querySelectorAll('.btn-preview-mod').forEach((btn) => {
          btn.addEventListener('click', () => {
            const mid = btn.getAttribute('data-mod-id');
            const modObj = state.localModules.find((x) => x.id === mid);
            if (!sendWsJson({ type: 'preview_game_module', module_id: mid }) && modObj) {
              state.previewModule = modObj;
              applyContextUpdate({
                ...(state.context || {}),
                mode: 'game_preview',
                preview_mode: true,
                preview_module_id: modObj.id,
                preview_module_name: modObj.name,
              });
              renderGamePreviewHud(modObj);
              showCompanionViewPane('pane-widget-game-preview');
            }
          });
        });
      } else {
        const res = await fetch(`/api/companion/modules/repo${forceRefresh ? '?refresh=1' : ''}`, { credentials: 'same-origin' });
        const data = await res.json();
        state.repoModules = Array.isArray(data.modules) ? data.modules : [];
        if (!state.repoModules.length) {
          const msg = data.message || data.error || 'No GitHub repository modules available right now.';
          listEl.innerHTML = `<div class="empty-state">${escapeHtml(msg)}</div>`;
          return;
        }
        listEl.innerHTML = state.repoModules.map((m) => {
          const actionHtml = (m.installed && !m.update_available)
            ? `<span class="mod-installed-badge">Installed ✓</span>`
            : `<button type="button" class="btn-primary btn-install-repo-mod" data-mod-id="${escapeHtml(m.id)}" data-game-name="${escapeHtml(m.name || m.game_id || m.id)}" data-author="${escapeHtml(m.author || m.author_id || 'Community')}" data-cur-author="${escapeHtml(m.installed_game_author || '')}" data-other-author="${m.installed_other_author ? '1' : '0'}" data-dl-url="${escapeHtml(m.download_url || '')}" data-panel-url="${escapeHtml(m.panel_url || '')}" data-companion-panel-url="${escapeHtml(m.companion_panel_url || '')}" data-hud-url="${escapeHtml(m.hud_url || '')}" style="padding: 6px 12px; font-size: 0.78rem;">${m.update_available ? '⬆️ Update on PC' : (m.installed_other_author ? '🔄 Switch on PC' : '📥 Install to PC')}</button>`;
          const updStr = m.updated_at ? (() => { const d = new Date(m.updated_at); return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString([], { year: 'numeric', month: 'short', day: 'numeric' }); })() : '';
          const skipFeats = new Set(['Official', 'Desktop Panel', 'Phone Companion']);
          const featBadges = Array.isArray(m.features)
            ? m.features.filter((f) => f && !skipFeats.has(f)).map((f) => `<span class="badge-muted">${escapeHtml(f)}</span>`)
            : [];
          const badges = [
            m.official ? `<span class="badge-muted" style="color:#6ee7b7;border-color:rgba(16,185,129,0.45);">✅ Official</span>` : '',
            updStr ? `<span class="badge-muted">🕒 ${escapeHtml(updStr)}</span>` : '',
            (m.has_panel || m.local_has_panel) ? `<span class="badge-muted">🧩 ${escapeHtml(m.panel_label || 'Bridge')} Panel</span>` : '',
            (m.has_companion_panel || m.local_has_companion_panel) ? `<span class="badge-muted">📱 ${escapeHtml(m.companion_panel_label || m.panel_label || 'Deck')} (Phone)</span>` : '',
            ...featBadges,
          ].filter(Boolean).join(' ');
          return `
            <div class="mod-card">
              <div class="mod-card-top">
                <span class="mod-card-title">🌐 ${escapeHtml(m.name)}</span>
                <span class="mod-card-meta">v${escapeHtml(m.version || '1.0.0')} • ${escapeHtml(m.author || 'Community')}</span>
              </div>
              ${m.description ? `<div class="mod-card-meta">${escapeHtml(m.description)}</div>` : ''}
              ${badges ? `<div class="mod-card-meta" style="display:flex;gap:6px;flex-wrap:wrap;">${badges}</div>` : ''}
              <div class="mod-card-actions">
                ${actionHtml}
                <a class="btn-ghost-sm" href="${escapeHtml(m.download_url || '#')}" target="_blank" rel="noopener noreferrer" download style="text-decoration:none; display:inline-flex; align-items:center;">⬇️ Download JSON</a>
              </div>
            </div>
          `;
        }).join('');
        listEl.querySelectorAll('.btn-install-repo-mod').forEach((btn) => {
          btn.addEventListener('click', async () => {
            const mid = btn.getAttribute('data-mod-id');
            const isOtherAuthor = btn.getAttribute('data-other-author') === '1';
            if (isOtherAuthor) {
              const gName = btn.getAttribute('data-game-name') || mid;
              const curA = btn.getAttribute('data-cur-author') || 'the current author';
              const newA = btn.getAttribute('data-author') || 'this author';
              if (!confirm(`Replace ${curA}'s ${gName} pack with ${newA}'s? Your personal game profile will be preserved.`)) {
                return;
              }
            }
            const dlUrl = btn.getAttribute('data-dl-url');
            const panelUrl = btn.getAttribute('data-panel-url') || null;
            const companionPanelUrl = btn.getAttribute('data-companion-panel-url') || null;
            const hudUrl = btn.getAttribute('data-hud-url') || null;
            btn.disabled = true;
            btn.textContent = 'Installing…';
            try {
              const resp = await fetch('/api/companion/modules/install', {
                method: 'POST',
                credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                  module_id: mid,
                  download_url: dlUrl,
                  panel_url: panelUrl,
                  companion_panel_url: companionPanelUrl,
                  hud_url: hudUrl,
                }),
              });
              const r = await resp.json();
              if (r.ok) {
                showToast(`Installed ${mid} to PC`);
                loadCompanionModules(false);
              } else {
                showToast(r.error || 'Install failed');
                btn.disabled = false;
                btn.textContent = isOtherAuthor ? '🔄 Switch on PC' : '📥 Install to PC';
              }
            } catch (_) {
              showToast('Network error installing module');
              btn.disabled = false;
              btn.textContent = isOtherAuthor ? '🔄 Switch on PC' : '📥 Install to PC';
            }
          });
        });
      }
    } catch (_) {
      listEl.innerHTML = '<div class="empty-state">Unable to load game modules.</div>';
    }
  }

  // Wire Navigation Drawer, Quick Dice, Read Aloud & Module Browser Controls
  document.getElementById('navDrawerToggleBtn')?.addEventListener('click', openNavDrawer);
  document.getElementById('navDrawerCloseBtn')?.addEventListener('click', closeNavDrawer);
  document.getElementById('navDrawerBackdrop')?.addEventListener('click', closeNavDrawer);

  document.querySelectorAll('#navDrawer [data-nav-mode]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const navMode = btn.getAttribute('data-nav-mode');
      if (navMode === 'chat') {
        state.uiMode = 'chat';
        state.activeTabId = 'hud';
        sendWsJson({ type: 'set_mode', mode: 'chat' });
        closeNavDrawer();
        showCompanionViewPane('pane-hud');
        rebuildEffectiveCompanionTabs();
        renderTabBar();
        syncBottomTabBarVisibility();
      } else if (navMode === 'ttrpg') {
        const sub = document.getElementById('navDrawerCampaignsList');
        if (sub) {
          const opening = sub.classList.contains('hidden');
          sub.classList.toggle('hidden', !opening);
          if (opening) loadDrawerCampaigns();
        }
      } else if (navMode === 'projects') {
        const sub = document.getElementById('navDrawerProjectsPanel');
        if (sub) {
          const opening = sub.classList.contains('hidden');
          sub.classList.toggle('hidden', !opening);
          if (opening) loadDrawerProjects();
        }
      } else if (navMode === 'documents') {
        const sub = document.getElementById('navDrawerDocumentsPanel');
        if (sub) {
          const opening = sub.classList.contains('hidden');
          sub.classList.toggle('hidden', !opening);
        }
      } else if (navMode === 'games') {
        const sub = document.getElementById('navDrawerGamesPanel');
        if (sub) {
          const opening = sub.classList.contains('hidden');
          sub.classList.toggle('hidden', !opening);
          if (opening) loadDrawerGames();
        }
      }
    });
  });

  document.querySelectorAll('#navDrawerDocumentsPanel [data-drawer-doc-cat]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const cat = btn.getAttribute('data-drawer-doc-cat') || 'dossiers';
      state.uiMode = 'documents';
      state.activeTabId = 'documents';
      if (state.context && (state.context.mode === 'ttrpg' || state.context.mode === 'project')) {
        sendWsJson({ type: 'set_mode', mode: 'documents' });
      }
      closeNavDrawer();
      showCompanionViewPane('pane-widget-documents');
      rebuildEffectiveCompanionTabs();
      renderTabBar();
      syncBottomTabBarVisibility();
      loadDocumentsCategory(cat, state.docSearch || '');
    });
  });

  document.getElementById('navDrawerBrowseGamesBtn')?.addEventListener('click', () => {
    if (state.context && (state.context.mode === 'ttrpg' || state.context.mode === 'project')) {
      sendWsJson({ type: 'set_mode', mode: 'games' });
    }
    closeNavDrawer();
    state.moduleSource = 'local';
    document.getElementById('compModToggleLocal')?.classList.add('active');
    document.getElementById('compModToggleRepo')?.classList.remove('active');
    showCompanionViewPane('pane-widget-games-browser');
    loadCompanionModules(false);
  });

  document.getElementById('charSheetCloseBtn')?.addEventListener('click', closeCharacterSheetModal);
  document.getElementById('charSheetModal')?.addEventListener('click', (e) => {
    if (e.target && e.target.id === 'charSheetModal') closeCharacterSheetModal();
  });

  document.getElementById('previewBackToGamesBtn')?.addEventListener('click', () => {
    if (!sendWsJson({ type: 'exit_game_preview' })) {
      postAction('exit_game_preview', {}).then((res) => {
        if (res && res.ok) applyPreviewAckPayload(res);
      });
    }
    state.previewModule = null;
    showCompanionViewPane('pane-hud');
  });

  document.getElementById('compModToggleLocal')?.addEventListener('click', () => {
    state.moduleSource = 'local';
    document.getElementById('compModToggleLocal')?.classList.add('active');
    document.getElementById('compModToggleRepo')?.classList.remove('active');
    loadCompanionModules(false);
  });

  document.getElementById('compModToggleRepo')?.addEventListener('click', () => {
    state.moduleSource = 'repo';
    document.getElementById('compModToggleRepo')?.classList.add('active');
    document.getElementById('compModToggleLocal')?.classList.remove('active');
    loadCompanionModules(false);
  });

  document.getElementById('compModRefreshBtn')?.addEventListener('click', () => {
    loadCompanionModules(state.moduleSource === 'repo');
  });

  document.getElementById('docPreviewReadAloudBtn')?.addEventListener('click', () => {
    if (!state.previewDoc || !state.previewDoc.filename) return;
    if (!sendWsJson({
      type: 'read_document_aloud',
      doc_id: state.previewDoc.filename,
      category: state.previewDoc.category || state.selectedDocCategory || 'dossiers',
    })) {
      showToast('Reconnect to read aloud');
    }
  });

  document.querySelectorAll('#ttrpgQuickDice [data-roll]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const expr = btn.getAttribute('data-roll');
      if (expr) {
        sendWsJson({ type: 'text_command', text: `Roll ${expr}` });
        showToast(`🎲 Rolling ${expr}…`);
      }
    });
  });

  // + New Project Modal Controls (Remote Project Creation)
  function openNewProjectModal() {
    closeNavDrawer();
    const modal = document.getElementById('newProjectModal');
    const nameEl = document.getElementById('newProjectNameInput');
    const descEl = document.getElementById('newProjectDescInput');
    if (nameEl) nameEl.value = '';
    if (descEl) descEl.value = '';
    modal?.classList.remove('hidden');
    if (nameEl) nameEl.focus();
  }

  function closeNewProjectModal() {
    document.getElementById('newProjectModal')?.classList.add('hidden');
  }

  document.getElementById('navDrawerNewProjectBtn')?.addEventListener('click', openNewProjectModal);
  document.getElementById('newProjectCancelBtn')?.addEventListener('click', closeNewProjectModal);
  document.getElementById('newProjectModal')?.addEventListener('click', (e) => {
    if (e.target && e.target.id === 'newProjectModal') closeNewProjectModal();
  });

  document.getElementById('newProjectForm')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const nameEl = document.getElementById('newProjectNameInput');
    const descEl = document.getElementById('newProjectDescInput');
    const submitBtn = document.getElementById('newProjectCreateBtn');
    const name = (nameEl?.value || '').trim();
    const description = (descEl?.value || '').trim();
    if (!name) {
      if (nameEl) nameEl.focus();
      return;
    }
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.textContent = 'Creating…';
    }
    try {
      const resp = await fetch('/api/companion/projects/create', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, description }),
      });
      const r = await resp.json();
      if (r && r.ok) {
        closeNewProjectModal();
        state.uiMode = 'project';
        state.activeTabId = 'hud';
        if (r.context) applyContextUpdate(r.context);
        loadDrawerProjects();
        showCompanionViewPane('pane-hud');
        sendWsJson({ type: 'request_snapshot' });
        syncBottomTabBarVisibility();
        showToast(`📁 Created & loaded ${name}`);
      } else {
        showToast((r && r.error) || 'Failed to create project');
      }
    } catch (_) {
      if (sendWsJson({ type: 'create_project', name, description })) {
        closeNewProjectModal();
        state.uiMode = 'project';
        state.activeTabId = 'hud';
        showCompanionViewPane('pane-hud');
        syncBottomTabBarVisibility();
      } else {
        showToast('Network error creating project');
      }
    } finally {
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = 'Create & Load';
      }
    }
  });

  // Companion Project Mode Controls (Instructions, File Upload & Web Links)
  document.getElementById('projInstructionsSaveBtn')?.addEventListener('click', saveCompanionProjectInstructions);
  document.getElementById('compProjImportUrlBtn')?.addEventListener('click', importCompanionProjectUrl);
  document.getElementById('compProjUrlInput')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      importCompanionProjectUrl();
    }
  });
  document.getElementById('compProjUploadBtn')?.addEventListener('click', () => {
    document.getElementById('compProjUploadInput')?.click();
  });
  document.getElementById('compProjUploadInput')?.addEventListener('change', (e) => {
    if (e.target.files && e.target.files.length > 0) {
      uploadCompanionProjectFiles(e.target.files);
      e.target.value = '';
    }
  });
  document.getElementById('compProjFilesRefreshBtn')?.addEventListener('click', () => {
    loadProjectDetails();
  });
  document.querySelectorAll('[data-proj-file-filter]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.projFileFilter = btn.getAttribute('data-proj-file-filter') || 'all';
      renderProjectFilesWidget(state.activeProjectData);
    });
  });
  document.getElementById('compProjPreviewBackBtn')?.addEventListener('click', () => {
    renderProjectFilesWidget(state.activeProjectData);
  });

  // Companion Phone Theme (Auto matches phone setting / Light / Dark)
  bindMediaControls();
  applyCompanionTheme(getCompanionThemePref(), false);
  const themeBtn = document.getElementById('companionThemeBtn');
  if (themeBtn) {
    themeBtn.addEventListener('click', () => {
      const order = ['auto', 'light', 'dark'];
      const cur = state.themePref || getCompanionThemePref();
      const next = order[(order.indexOf(cur) + 1) % order.length];
      applyCompanionTheme(next, true);
    });
  }
  if (window.matchMedia) {
    try {
      const mq = window.matchMedia('(prefers-color-scheme: light)');
      mq.addEventListener('change', () => {
        if ((state.themePref || getCompanionThemePref()) === 'auto') {
          applyCompanionTheme('auto', false);
        }
      });
    } catch (_) {}
  }
})();
