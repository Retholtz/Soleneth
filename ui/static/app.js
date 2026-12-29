/**
 * SOLENETH - FRONTEND CONTROLLER
 * Connects the web UI to pywebview.api backend bridge.
 */

(function installSpecIdAliases() {
  const origGetElementById = document.getElementById.bind(document);
  const ID_ALIASES = {
    "agentNameInput": "input-agent-name",
    "input-agent-name": "agentNameInput",
    "wakePhraseInput": "input-wake-phrase",
    "input-wake-phrase": "wakePhraseInput",
    "sleepPhraseInput": "input-sleep-phrase",
    "input-sleep-phrase": "sleepPhraseInput",
    "safePhraseInput": "input-kill-phrase",
    "input-kill-phrase": "safePhraseInput",
    "stt_endpoint": "stt_endpoint",
    "sttSelect": "stt_endpoint",
    "select-stt-model": "stt_endpoint",
    "voiceSelect": "select-output-voice",
    "select-output-voice": "voiceSelect",
    "voiceSpeedSlider": "input-tts-speed",
    "input-tts-speed": "voiceSpeedSlider",
    "voiceAccentSelect": "select-voice-accent",
    "select-voice-accent": "voiceAccentSelect",
    "modelSelect": "select-primary-model",
    "select-primary-model": "modelSelect",
    "proModelSelect": "select-heavy-model",
    "select-heavy-model": "proModelSelect"
  };
  document.getElementById = function(id) {
    const el = origGetElementById(id);
    if (el) return el;
    const mapped = ID_ALIASES[id];
    return mapped ? origGetElementById(mapped) : null;
  };
})();

window.solenethUI = {
  currentConfig: null,
  isAssistantRunning: false,
  agentName: "Soleneth",
  pttType: "hold",
  pttKey: "Space",
  pttKeyDisplay: "Space",
  pttVk: 32,
  pttModifiers: [],
  isPttActive: false,
  isRecordingKeybind: false,
  hudMode: "normal",
  hudModeKey: "Ctrl+Space",
  hudModeKeyDisplay: "Ctrl+Space",
  hudModeVk: 32,
  hudModeModifiers: ["Control"],
  isRecordingHudModeKeybind: false,
  isRecordingHudTabCycleKeybind: false,
  _hudTabCycleCallback: null,
  logEntries: [],
  activeLogFilter: "all",
  edgeCatalog: null,
  storedSessions: [],
  selectedStoredSessionId: null,
  dossiers: [],
  selectedDossierFilename: null,
  selectedDossierMarkdown: "",
  dossierDarkMode: false,
  _windowsIsDark: true,
  _windowsAccentColor: null,
  _lastResolvedThemeState: null,
  dossierZoom: "fit",
  _isConfigLoaded: false,
  _isConfigLoading: false,
  FOLLOW_DEFAULT_VAL: "__windows_default__",
  FOLLOW_DEFAULT_NAME: "Follow Windows Default",
  _autoSaveTimer: null,
  _pendingAutoSave: false,
  _pendingAutoSaveLabel: "Saved",
  _toastTimer: null,

  isFollowWindowsDefaultName: function(name) {
    if (!name) return true;
    let s = String(name).trim();
    const low = s.toLowerCase();
    if (!low || low === "default" || low === "system default" || low === "follow windows default" || low === "__windows_default__" || low.startsWith("follow windows default")) {
      return true;
    }
    if (s.endsWith("kHz)") && s.lastIndexOf(" (") !== -1) {
      s = s.slice(0, s.lastIndexOf(" (")).trim();
    }
    const cleaned = s.replace(/\[Default\]/gi, "").replace(/^\[\d+\]\s*/, "").trim().toLowerCase();
    return !cleaned || cleaned === "default" || cleaned === "system default" || cleaned === "follow windows default" || cleaned === "__windows_default__";
  },

  showSettingsToast: function(message, isError = false) {
    const text = String(message || "✓ Saved").trim();
    const toast = document.getElementById("settingsSaveToast");
    if (toast) {
      toast.textContent = text;
      toast.classList.toggle("error", Boolean(isError));
      toast.classList.add("visible");
      if (this._toastTimer) clearTimeout(this._toastTimer);
      this._toastTimer = setTimeout(() => {
        toast.classList.remove("visible");
      }, isError ? 4200 : 2200);
    }
    const topMsg = document.getElementById("topSaveStatusMsg");
    if (topMsg) {
      topMsg.textContent = text;
      topMsg.style.color = isError ? "var(--accent-rose)" : "var(--accent-emerald)";
      if (this._topMsgTimer) clearTimeout(this._topMsgTimer);
      this._topMsgTimer = setTimeout(() => {
        topMsg.textContent = "";
      }, isError ? 4200 : 2200);
    }
  },

  scheduleAutoSave: function(toastLabel = "Saved", delayMs = 100) {
    if (this._isConfigLoading || !this._isConfigLoaded) return;
    this._pendingAutoSaveLabel = toastLabel || "Saved";
    if (this._autoSaveTimer) clearTimeout(this._autoSaveTimer);
    this._autoSaveTimer = setTimeout(() => {
      this._autoSaveTimer = null;
      if (this._isSaving) {
        this._pendingAutoSave = true;
        return;
      }
      this.saveSettings(true, { skipReload: true, toastLabel: this._pendingAutoSaveLabel });
    }, delayMs);
  },

  applyAudioDeviceChange: async function(changedKind = "audio") {
    this.updateTelemetryDeviceLabels();
    if (this._isConfigLoading || !this._isConfigLoaded) return;
    if (!window.pywebview || !window.pywebview.api) return;

    const inSel = document.getElementById("inputDeviceSelect");
    const outSel = document.getElementById("outputDeviceSelect");

    const readSel = (sel) => {
      if (!sel || !sel.selectedOptions || !sel.selectedOptions.length) {
        return { idx: null, name: "" };
      }
      const opt = sel.selectedOptions[0];
      if (sel.value === this.FOLLOW_DEFAULT_VAL) {
        return { idx: this.FOLLOW_DEFAULT_VAL, name: this.FOLLOW_DEFAULT_NAME };
      }
      const parsed = parseInt(sel.value, 10);
      return {
        idx: Number.isFinite(parsed) ? parsed : null,
        name: opt.dataset.deviceName || opt.text || ""
      };
    };

    const inChoice = readSel(inSel);
    const outChoice = readSel(outSel);

    if (typeof window.pywebview.api.set_audio_devices === "function") {
      try {
        const res = await window.pywebview.api.set_audio_devices(
          inChoice.idx,
          inChoice.name,
          outChoice.idx,
          outChoice.name
        );
        if (res && res.success) {
          if (this.currentConfig && this.currentConfig.audio) {
            this.currentConfig.audio.input_device_index = res.input_device_index;
            this.currentConfig.audio.input_device_name = res.input_device_name;
            this.currentConfig.audio.output_device_index = res.output_device_index;
            this.currentConfig.audio.output_device_name = res.output_device_name;
          }
          const targetLabel = changedKind === "mic"
            ? (inChoice.idx === this.FOLLOW_DEFAULT_VAL ? this.FOLLOW_DEFAULT_NAME : (res.active_input_name || inChoice.name))
            : (outChoice.idx === this.FOLLOW_DEFAULT_VAL ? this.FOLLOW_DEFAULT_NAME : (res.active_output_name || outChoice.name));
          const prefix = changedKind === "mic" ? "Microphone" : "Speakers";
          this.showSettingsToast(`✓ ${prefix}: ${targetLabel}`);
        } else {
          this.showSettingsToast(`⚠ ${(res && res.error) || "Failed to switch audio device"}`, true);
        }
      } catch (e) {
        this.showSettingsToast(`⚠ Failed to switch audio device: ${e}`, true);
      }
    } else {
      this.scheduleAutoSave("Audio device saved");
    }
  },

  init: async function() {
    this._isConfigLoading = true;
    this._isConfigLoaded = false;
    try {
      this.setupTabs();
      await this.applyWindowsTheme();
      let configLoaded = await this.loadConfig();
      if (!configLoaded && window.pywebview?.api && typeof window.pywebview.api.get_config === "function") {
        await new Promise((r) => setTimeout(r, 150));
        configLoaded = await this.loadConfig();
      }
      await this.loadAccents();
      await this.loadAudioDevices();
      await this.loadMonitors();
      await this.loadVoiceProfileStatus();
      await this.loadUserName();
      await this.loadUserPreferences();
      await this.loadUserFacts();
      await this.loadDictionaryTerms();
      await this.loadRecentLogs();
      this.setupEventHandlers();
      this.startTelemetryLoop();
      this.log("Soleneth initialized and ready.");
      if (!this.currentConfig || this.currentConfig.auto_check_updates !== false) {
        this._hasDeferredStartupChecks = true;
      } else {
        this._hasDeferredStartupChecks = false;
      }
      if (configLoaded && this.currentConfig && typeof this.currentConfig === "object") {
        const hasApiKey = Boolean(this.currentConfig?.api?.has_key);
        this.syncTrayLockForApiKey(hasApiKey);

        if (!hasApiKey && window.SolenethSetupHelper && typeof window.SolenethSetupHelper.open === "function") {
          window.SolenethSetupHelper.open({ mode: "auto", startStep: 1 });
        } else {
          this.runDeferredStartupChecks();
        }
      } else {
        console.warn("[Soleneth] Skipping Setup Helper auto-open because config could not be loaded from backend.");
      }
    } finally {
      this._isConfigLoading = false;
      this._isConfigLoaded = true;
    }
  },

  runDeferredStartupChecks: function() {
    if (!this._hasDeferredStartupChecks || this._deferredChecksStarted) return;
    this._deferredChecksStarted = true;
    if (!this.currentConfig || this.currentConfig.auto_check_updates !== false) {
      setTimeout(() => {
        this.checkForUpdates(false);
      }, 1200);
      setTimeout(() => {
        if (typeof window.runAutoUpdateModulesOnStartup === "function") {
          window.runAutoUpdateModulesOnStartup();
        }
      }, 2200);
    }
  },

  syncTrayLockForApiKey: function(overrideHasKey) {
    const hasKey = overrideHasKey !== undefined
      ? Boolean(overrideHasKey)
      : Boolean(this.currentConfig?.api?.has_key);
    const startMinEl = document.getElementById("toggle-start-minimized");
    const minTrayEl = document.getElementById("minimizeToTrayCheck");
    [startMinEl, minTrayEl].forEach((inputEl) => {
      if (!inputEl) return;
      inputEl.disabled = !hasKey;
      const wrap = inputEl.closest(".toggle-container");
      if (wrap) {
        wrap.classList.toggle("setup-toggle-locked", !hasKey);
        if (!hasKey) {
          wrap.title = "Locked until a Gemini API key is configured";
        } else {
          wrap.removeAttribute("title");
        }
      }
    });
  },

  // =========================================================================
  // Windows Theme Integration
  // =========================================================================
  applyTheme: function(themePref, overrideCustomTheme) {
    const pref = String(themePref || this.currentConfig?.ui?.theme || "system").trim();
    const tm = window.SolenethTheme;
    let resolved = "dark";
    let resolvedState = null;

    if (tm && typeof tm.resolveThemeState === "function" && typeof tm.applyResolvedTheme === "function") {
      resolvedState = tm.resolveThemeState(pref, {
        customTheme: overrideCustomTheme || this.currentConfig?.ui?.custom_theme || {},
        userPresets: this.currentConfig?.ui?.custom_theme_presets || [],
        windowsIsDark: this._windowsIsDark,
        windowsAccentColor: this._windowsAccentColor,
      });
      resolved = resolvedState.resolvedBase;
      tm.applyResolvedTheme(resolvedState, this._windowsAccentColor);
      if (typeof tm.renderActiveThemeSummary === "function") {
        tm.renderActiveThemeSummary(resolvedState);
      }
      this._lastResolvedThemeState = resolvedState;
    } else {
      const low = pref.toLowerCase();
      resolved = low;
      if (low !== "light" && low !== "dark") {
        if (typeof this._windowsIsDark === "boolean") {
          resolved = this._windowsIsDark ? "dark" : "light";
        } else if (window.matchMedia) {
          resolved = window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
        } else {
          resolved = "dark";
        }
      }
      document.documentElement.setAttribute("data-theme", resolved);
      document.documentElement.style.colorScheme = resolved;
    }

    const themePayload = (tm && typeof tm.buildCrossSurfacePayload === "function" && resolvedState)
      ? tm.buildCrossSurfacePayload(resolvedState)
      : { theme: resolved, pref: resolved, label: resolved === "light" ? "Light Theme" : "Dark Theme", is_custom: false, tokens: null };

    if (typeof window.syncSandboxedPanelTheme === "function") {
      try {
        window.syncSandboxedPanelTheme(resolved, themePayload);
      } catch (e) {}
    }
    if (window.pywebview?.api?.set_overlay_theme) {
      try {
        window.pywebview.api.set_overlay_theme(resolved, themePayload);
      } catch (e) {}
    }
    return resolvedState;
  },

  applyWindowsTheme: async function() {
    if (!window.pywebview || !window.pywebview.api) {
      this.applyTheme(this.currentConfig?.ui?.theme || "system");
      return;
    }
    try {
      const theme = await window.pywebview.api.get_windows_theme();
      if (theme) {
        if (typeof theme.is_dark === "boolean") {
          this._windowsIsDark = theme.is_dark;
        }
        if (theme.accent_color) {
          this._windowsAccentColor = theme.accent_color;
        }
      }
    } catch (e) {
      console.warn("Could not query Windows theme:", e);
    }
    this.applyTheme(this.currentConfig?.ui?.theme || "system");
  },

  // =========================================================================
  // Tab Switching
  // =========================================================================
  setupTabs: function() {
    const tabs = document.querySelectorAll(".hud-tab, .nav-btn");
    tabs.forEach(tab => {
      if (tab.dataset.tabWired === "1") return;
      tab.dataset.tabWired = "1";
      tab.addEventListener("click", () => {
        tabs.forEach(t => t.classList.remove("active"));
        document.querySelectorAll(".tab-pane").forEach(p => {
          p.classList.remove("active");
          p.classList.add("hidden");
        });

        tab.classList.add("active");
        const tabKey = (tab.dataset.tab || "").replace(/^tab-/, "");
        if (tabKey !== "games" && typeof window.onGamesTabHidden === "function") {
          window.onGamesTabHidden();
        }
        let targetPane = document.getElementById("tab-" + tabKey) || document.getElementById(tab.dataset.tab);
        if (!targetPane && (tabKey === "stored" || tabKey === "chats")) {
          targetPane = document.getElementById("tab-chats") || document.getElementById("tab-stored");
        }
        if (targetPane) {
          targetPane.classList.add("active");
          targetPane.classList.remove("hidden");
          if (tabKey === "chat") {
            targetPane.focus();
            if (window.pywebview && window.pywebview.api && window.pywebview.api.set_active_workspace) {
              window.pywebview.api.set_active_workspace("general", "default", "Desktop Assistant");
            }
            const bottomInput = document.getElementById("chatTextInput");
            if (bottomInput) bottomInput.placeholder = "Type a message or speak into your microphone...";
          } else if (tabKey === "settings") {
            targetPane.focus();
            this.loadAudioDevices(false);
            if (typeof loadSettingsUI === "function") {
              loadSettingsUI();
            }
            this.loadConfig();
          } else if (tabKey === "preferences") {
            targetPane.focus();
            this.loadUserName();
            this.loadUserPreferences();
            this.loadUserFacts();
            this.loadDictionaryTerms();
            if (typeof loadOAuthStatusUI === "function") {
              loadOAuthStatusUI();
            }
          } else if (tabKey === "chats" || tabKey === "stored") {
            targetPane.focus();
            this.loadStoredSessions();
          } else if (tabKey === "dossiers") {
            targetPane.focus();
            this.loadDossiers();
          } else if (tabKey === "games") {
            targetPane.focus();
            if (typeof loadGamesUI === "function") {
              loadGamesUI();
            }
            if (typeof window.onGamesTabShown === "function") {
              window.onGamesTabShown();
            }
          } else if (tabKey === "programs") {
            targetPane.focus();
            if (typeof loadProgramsUI === "function") {
              loadProgramsUI();
            }
          } else if (tabKey === "projects") {
            targetPane.focus();
            if (typeof loadProjectsUI === "function") {
              loadProjectsUI();
            }
          } else if (tabKey === "roleplay") {
            targetPane.focus();
            if (typeof loadRolePlayUI === "function") {
              loadRolePlayUI();
            }
          } else if (tabKey === "accounts") {
            targetPane.focus();
            if (typeof loadOAuthStatusUI === "function") {
              loadOAuthStatusUI();
            }
          }
        }
      });
    });

    // Smooth wheel scrolling for Settings, User Preferences, Stored Chats, Games, Programs, and Accounts tab panes
    ["tab-settings", "tab-preferences", "tab-chats", "tab-games", "tab-programs", "tab-accounts"].forEach(paneId => {
      const pane = document.getElementById(paneId);
      if (pane) {
        pane.addEventListener("wheel", (e) => {
          if (e.target.tagName === "TEXTAREA" || e.target.closest(".facts-table-wrap") || e.target.closest(".stored-sessions-list") || e.target.closest(".stored-turns-scroll") || e.target.closest(".programs-sidebar") || e.target.closest(".programs-main-panel")) {
            const el = e.target.tagName === "TEXTAREA" ? e.target : (e.target.closest(".facts-table-wrap") || e.target.closest(".stored-sessions-list") || e.target.closest(".stored-turns-scroll") || e.target.closest(".programs-sidebar") || e.target.closest(".programs-main-panel"));
            const atTop = el.scrollTop === 0 && e.deltaY < 0;
            const atBottom = (el.scrollHeight - el.clientHeight <= el.scrollTop + 1) && e.deltaY > 0;
            if (!atTop && !atBottom) return;
          }
          pane.scrollBy({
            top: e.deltaY,
            behavior: "auto"
          });
        }, { passive: true });
      }
    });
  },

  // =========================================================================
  // DOM & User Event Handlers
  // =========================================================================
  setupEventHandlers: function() {
    // Temperature slider display sync
    const tempSlider = document.getElementById("temperatureSlider");
    const tempDisplay = document.getElementById("tempValDisplay");
    if (tempSlider) {
      tempSlider.addEventListener("input", (e) => {
        const val = parseFloat(e.target.value).toFixed(2);
        if (tempDisplay) tempDisplay.innerText = val;
        const tel = document.getElementById("telTemp");
        if (tel) tel.innerText = val;
      });
      tempSlider.addEventListener("change", () => {
        this.scheduleAutoSave("Temperature saved");
      });
    }

    // Agent name real-time sync
    const nameInput = document.getElementById("input-agent-name");
    if (nameInput) {
      nameInput.addEventListener("input", (e) => {
        const name = e.target.value.trim() || "Soleneth";
        this.agentName = name;
        this.updateAgentNameUI(name);

        // Automatically update Wake Phrase input if it uses Hey <Name>
        const wakeInput = document.getElementById("input-wake-phrase");
        const audioWakeInput = document.getElementById("audio-wake-phrase-input");
        if (wakeInput && (!wakeInput.value || wakeInput.value.toLowerCase().startsWith("hey "))) {
          wakeInput.value = `Hey ${name}`;
          if (audioWakeInput) audioWakeInput.value = `Hey ${name}`;
        }

        // Automatically update Stop Listening Phrase input if it uses <Name> stop listening
        const sleepInput = document.getElementById("input-sleep-phrase");
        const audioSleepInput = document.getElementById("audio-sleep-phrase-input");
        if (sleepInput && (!sleepInput.value || sleepInput.value.toLowerCase().includes("stop listening"))) {
          sleepInput.value = `${name} stop listening`;
          if (audioSleepInput) audioSleepInput.value = `${name} stop listening`;
        }

        // Also automatically update Kill Phrase input if it contains stop
        const killInput = document.getElementById("input-kill-phrase");
        if (killInput && (!killInput.value || killInput.value.toLowerCase().includes("stop"))) {
          killInput.value = `${name} stop`;
          const telSafe = document.getElementById("telSafePhrase");
          if (telSafe) telSafe.innerText = `"${name} stop"`;
        }
      });
      nameInput.addEventListener("change", () => {
        this.scheduleAutoSave("Agent name saved");
      });
    }

    // Always-On sub-mode radio buttons (1: always_on, 2: wake_word, 3: wake_sleep_toggle)
    document.querySelectorAll("input[name='alwaysOnMode']").forEach(radio => {
      radio.addEventListener("change", () => {
        const curAudioMode = document.querySelector("input[name='audioMode']:checked")?.value || "always_on";
        this.updateAudioModeUI(curAudioMode);
        this.scheduleAutoSave("Listening mode saved");
      });
    });

    // Toggle API Key visibility & handle stored asterisks placeholder
    const keyInput = document.getElementById("apiKeyInput");
    const toggleKeyBtn = document.getElementById("toggleKeyVisibilityBtn");

    if (keyInput) {
      keyInput.addEventListener("focus", () => {
        if (keyInput.dataset.stored === "true" && (keyInput.value.includes("***") || keyInput.value.includes("•••"))) {
          keyInput.value = "";
          keyInput.dataset.stored = "false";
          keyInput.placeholder = "Enter new Gemini API key to update...";
        }
      });

      keyInput.addEventListener("blur", () => {
        if (!keyInput.value.trim() && (keyInput.dataset.hadKey === "true" || this.currentConfig?.api?.has_key)) {
          keyInput.value = "********************************";
          keyInput.dataset.stored = "true";
          keyInput.placeholder = "**************** (DPAPI Key Stored)";
        }
      });

      keyInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          this.saveSettings(false, { skipReload: false, toastLabel: "API key encrypted & saved" });
        }
      });
    }

    if (toggleKeyBtn && keyInput) {
      toggleKeyBtn.addEventListener("click", () => {
        if (keyInput.type === "password") {
          keyInput.type = "text";
          toggleKeyBtn.innerText = "HIDE";
          if ((keyInput.dataset.stored === "true" || keyInput.dataset.hadKey === "true") && this.currentConfig?.api?.api_key_display) {
            keyInput.value = this.currentConfig.api.api_key_display;
          }
        } else {
          keyInput.type = "password";
          toggleKeyBtn.innerText = "SHOW";
          if (keyInput.dataset.stored === "true" || keyInput.dataset.hadKey === "true") {
            keyInput.value = "********************************";
          }
        }
      });
    }

    // Explicit Save Key button (for DPAPI-encrypted API key)
    const saveApiKeyBtn = document.getElementById("saveApiKeyBtn");
    if (saveApiKeyBtn) {
      saveApiKeyBtn.addEventListener("click", () => {
        this.saveSettings(false, { skipReload: false, toastLabel: "API key encrypted & saved" });
      });
    }

    // Reusable Setup Helper trigger button in Settings toolbar
    const openSetupHelperBtn = document.getElementById("btnOpenSetupHelper");
    if (openSetupHelperBtn) {
      openSetupHelperBtn.addEventListener("click", () => {
        if (window.SolenethSetupHelper && typeof window.SolenethSetupHelper.open === "function") {
          window.SolenethSetupHelper.open({ mode: "manual", startStep: 1 });
        }
      });
    }

    // Application Update Check & Modal Controls
    const checkUpdBtn = document.getElementById("btn-check-updates");
    if (checkUpdBtn) {
      checkUpdBtn.addEventListener("click", () => this.checkForUpdates(true));
    }
    const closeUpdBtn = document.getElementById("btn-close-update-modal");
    if (closeUpdBtn) closeUpdBtn.addEventListener("click", () => this.closeUpdateModal());
    const laterUpdBtn = document.getElementById("btn-later-update");
    if (laterUpdBtn) laterUpdBtn.addEventListener("click", () => this.closeUpdateModal());
    const skipUpdBtn = document.getElementById("btn-skip-update");
    if (skipUpdBtn) skipUpdBtn.addEventListener("click", () => this.skipPendingUpdate());
    const installUpdBtn = document.getElementById("btn-install-update");
    if (installUpdBtn) installUpdBtn.addEventListener("click", () => this.installPendingUpdate());
    const openRelBtn = document.getElementById("btn-open-release-page");
    if (openRelBtn) {
      openRelBtn.addEventListener("click", async () => {
        if (window.pywebview?.api?.open_release_page) {
          const url = this._pendingUpdateInfo?.release_url || "";
          await window.pywebview.api.open_release_page(url);
        }
      });
    }


    // Refresh Audio Hardware
    const handleRefreshHardware = async () => {
      await this.loadAudioDevices(true);
      this.log("Audio devices re-enumerated (matched with System\\Sound).");
    };
    const refreshBtn1 = document.getElementById("refreshDevicesBtn");
    if (refreshBtn1) refreshBtn1.addEventListener("click", handleRefreshHardware);
    const refreshBtn2 = document.getElementById("btn-refresh-audio");
    if (refreshBtn2) refreshBtn2.addEventListener("click", handleRefreshHardware);

    const inDevSel = document.getElementById("inputDeviceSelect");
    if (inDevSel) {
      inDevSel.addEventListener("change", () => this.applyAudioDeviceChange("mic"));
    }
    const outDevSel = document.getElementById("outputDeviceSelect");
    if (outDevSel) {
      outDevSel.addEventListener("change", () => this.applyAudioDeviceChange("speaker"));
    }

    // Start / Stop Assistant button
    document.getElementById("toggleAssistantBtn").addEventListener("click", () => this.toggleAssistant());

    // Voice Playback Kill button
    document.getElementById("killAudioBtn").addEventListener("click", () => this.killAudio());

    // Chat text form submit
    document.getElementById("chatForm").addEventListener("submit", (e) => {
      e.preventDefault();
      this.sendChatMessage();
    });

    // Clear Chat button
    document.getElementById("clearChatBtn").addEventListener("click", () => {
      document.getElementById("chatHistory").innerHTML = "";
    });

    // Refresh Connection button
    const refreshConnectionBtn = document.getElementById("refreshConnectionBtn");
    if (refreshConnectionBtn) {
      refreshConnectionBtn.addEventListener("click", () => this.refreshConnection());
    }

    // New Task / Reset Context button
    const newSessionBtn = document.getElementById("newSessionBtn");
    if (newSessionBtn) {
      newSessionBtn.addEventListener("click", () => this.resetContext());
    }

    // Log filter buttons
    document.querySelectorAll(".logs-filter-bar button").forEach(btn => {
      btn.addEventListener("click", () => {
        this.setLogFilter(btn.dataset.filter);
      });
    });

    // Copy logs to clipboard
    const copyLogsBtn = document.getElementById("copyLogsBtn");
    if (copyLogsBtn) {
      copyLogsBtn.addEventListener("click", async () => {
        const visibleLines = this.logEntries
          .filter(item => this.shouldShowLog(item.category))
          .map(item => item.entry.formatted || item.entry.message || "")
          .join("\n");
        try {
          await navigator.clipboard.writeText(visibleLines);
          const origText = copyLogsBtn.innerText;
          copyLogsBtn.innerText = "COPIED!";
          setTimeout(() => { copyLogsBtn.innerText = origText; }, 1500);
        } catch (e) {
          console.error("Clipboard copy failed:", e);
        }
      });
    }

    // Open logs directory in Windows Explorer
    const openLogsBtn = document.getElementById("openLogsFolderBtn");
    if (openLogsBtn) {
      openLogsBtn.addEventListener("click", async () => {
        if (window.pywebview && window.pywebview.api && window.pywebview.api.open_logs_folder) {
          await window.pywebview.api.open_logs_folder();
        }
      });
    }

    // Export diagnostic log files (.zip) from Settings footer
    const exportLogsSettingsBtn = document.getElementById("btnExportLogsSettings");
    if (exportLogsSettingsBtn) {
      exportLogsSettingsBtn.addEventListener("click", async () => {
        if (!window.pywebview?.api?.export_log_files_dialog) {
          this.showSettingsToast("Log export is unavailable in this environment", true);
          return;
        }
        const origText = exportLogsSettingsBtn.textContent;
        exportLogsSettingsBtn.disabled = true;
        exportLogsSettingsBtn.textContent = "Exporting...";
        try {
          const res = await window.pywebview.api.export_log_files_dialog();
          if (res && res.cancelled) {
            return;
          }
          if (res && res.success) {
            this.showSettingsToast("✓ Exported log files (.zip)");
          } else {
            this.showSettingsToast((res && res.error) || "Failed to export log files", true);
          }
        } catch (err) {
          this.showSettingsToast(`Failed to export log files: ${err}`, true);
        } finally {
          exportLogsSettingsBtn.disabled = false;
          exportLogsSettingsBtn.textContent = origText;
        }
      });
    }

    // Clear Logs button
    const clearLogsBtn = document.getElementById("clearLogsBtn");
    if (clearLogsBtn) {
      clearLogsBtn.addEventListener("click", async () => {
        const consoleEl = document.getElementById("logConsole");
        if (consoleEl) consoleEl.innerHTML = "";
        this.logEntries = [];
        if (window.pywebview && window.pywebview.api && window.pywebview.api.clear_log_console) {
          await window.pywebview.api.clear_log_console();
        }
      });
    }

    // Audio Mode Radios (PTT vs Always-On)
    document.querySelectorAll("input[name='audioMode']").forEach(radio => {
      radio.addEventListener("change", (e) => {
        this.updateAudioModeUI(e.target.value);
        this.scheduleAutoSave("Audio mode saved");
      });
    });

    // PTT Behavior Radios (Hold vs Toggle)
    document.querySelectorAll("input[name='pttType']").forEach(radio => {
      radio.addEventListener("change", (e) => {
        this.pttType = e.target.value;
        this.updatePttButtonUI();
        this.log(`PTT Behavior set to: ${this.pttType === "hold" ? "Hold to Speak" : "Toggle on/off"}`);
        this.scheduleAutoSave("PTT mode saved");
      });
    });

    // PTT Keybind Recorder Controls
    const keybindBtn = document.getElementById("pttKeybindBtn");
    if (keybindBtn) {
      keybindBtn.addEventListener("click", () => {
        if (this.isRecordingKeybind) {
          this.stopKeybindRecording();
        } else {
          this.startKeybindRecording();
        }
      });
    }

    const resetKeybindBtn = document.getElementById("pttKeybindResetBtn");
    if (resetKeybindBtn) {
      resetKeybindBtn.addEventListener("click", () => {
        this.pttKey = "Space";
        this.pttKeyDisplay = "Space";
        this.pttVk = 32;
        this.pttModifiers = [];
        const disp = document.getElementById("pttKeybindDisplay");
        if (disp) disp.innerText = "Space";
        this.updatePttButtonUI();
        this.saveSettings(true);
        this.log("PTT Keybind reset to default (Space).");
      });
    }

    // Dual-Slot PTT Controller / HOTAS Button Recorder Popup
    const ctrlBindBtn = document.getElementById("pttControllerBindBtn");
    const ctrlClearBtn = document.getElementById("pttControllerClearBtn");
    const ctrlModal = document.getElementById("pttControllerCaptureModal");
    const ctrlCancelBtn = document.getElementById("pttControllerCaptureCancelBtn");
    const ctrlStatus = document.getElementById("pttControllerCaptureStatus");

    const closeCtrlModal = () => {
      if (ctrlModal) ctrlModal.style.display = "none";
    };

    // Shared Controller / HOTAS Button Recorder Popup helper
    window.solenethCaptureControllerButton = async (promptText, apiMethodName = "capture_ptt_controller_button") => {
      this.stopKeybindRecording();
      this.stopHudTabCycleKeybindRecording();
      if (ctrlStatus) {
        ctrlStatus.textContent = promptText || "Press any button on your Gamepad or HOTAS stick/throttle...";
      }
      if (ctrlModal) ctrlModal.style.display = "flex";
      try {
        const fn = window.pywebview?.api?.[apiMethodName];
        if (typeof fn !== "function") {
          closeCtrlModal();
          return { success: false, error: "Controller capture API unavailable." };
        }
        const res = await fn(10.0);
        closeCtrlModal();
        return res;
      } catch (err) {
        closeCtrlModal();
        console.error(`${apiMethodName} error:`, err);
        return { success: false, error: String(err) };
      }
    };

    if (ctrlBindBtn) {
      ctrlBindBtn.addEventListener("click", async () => {
        const res = await window.solenethCaptureControllerButton(
          "Press any button on your Gamepad or HOTAS stick/throttle to bind it to Push-to-Talk...",
          "capture_ptt_controller_button"
        );
        if (res && res.success && res.binding) {
          this.pttControllerBinding = res.binding;
          this.pttControllerDisplay = res.display || res.binding;
          const cDisp = document.getElementById("pttControllerBindDisplay");
          if (cDisp) cDisp.innerText = this.pttControllerDisplay;
          this.saveSettings(true);
          this.log(`PTT Controller Binding set to: ${this.pttControllerDisplay}`);
        } else if (res && res.timeout) {
          this.log("PTT Controller capture timed out (no button pressed).");
        }
      });
    }

    if (ctrlCancelBtn) {
      ctrlCancelBtn.addEventListener("click", async () => {
        closeCtrlModal();
        try {
          if (window.pywebview?.api?.cancel_ptt_controller_capture) {
            await window.pywebview.api.cancel_ptt_controller_capture();
          }
        } catch (_) {}
      });
    }

    if (ctrlClearBtn) {
      ctrlClearBtn.addEventListener("click", () => {
        this.pttControllerBinding = "";
        this.pttControllerDisplay = "";
        const cDisp = document.getElementById("pttControllerBindDisplay");
        if (cDisp) cDisp.innerText = "Not Set";
        this.saveSettings(true);
        this.log("PTT Controller Binding cleared.");
      });
    }

    // Capture Mouse4/Mouse5/Middle clicks while PTT keybind recorder is active
    window.addEventListener("mousedown", (e) => {
      if (!this.isRecordingKeybind) return;
      if (e.button === 1 || e.button === 3 || e.button === 4) {
        e.preventDefault();
        e.stopPropagation();
        const mouseMap = {
          1: { key: "Mouse3", display: "Middle Mouse", vk: 4 },
          3: { key: "Mouse4", display: "Mouse4 (Side Back)", vk: 5 },
          4: { key: "Mouse5", display: "Mouse5 (Side Forward)", vk: 6 },
        };
        const chosen = mouseMap[e.button];
        if (chosen) {
          this.pttKey = chosen.key;
          this.pttKeyDisplay = chosen.display;
          this.pttVk = chosen.vk;
          this.pttModifiers = [];
          this.stopKeybindRecording();
          this.updatePttButtonUI();
          this.saveSettings(true);
          this.log(`PTT Keybind set to: ${this.pttKeyDisplay}`);
        }
      }
    }, true);

    // HUD Mode Keybind Recorder Controls
    const hudModeBtn = document.getElementById("hudModeKeybindBtn");
    if (hudModeBtn) {
      hudModeBtn.addEventListener("click", () => {
        if (this.isRecordingHudTabCycleKeybind) {
          this.stopHudTabCycleKeybindRecording(this.hudTabCycleKeyDisplay || "Not Set");
        }
        if (this.isRecordingHudModeKeybind) {
          this.stopHudModeKeybindRecording();
        } else {
          this.startHudModeKeybindRecording();
        }
      });
    }

    const resetHudModeBtn = document.getElementById("hudModeKeybindResetBtn");
    if (resetHudModeBtn) {
      resetHudModeBtn.addEventListener("click", () => {
        this.hudModeKey = "Ctrl+Space";
        this.hudModeKeyDisplay = "Ctrl+Space";
        this.hudModeVk = 32;
        this.hudModeModifiers = ["Control"];
        const disp = document.getElementById("hudModeKeybindDisplay");
        if (disp) disp.innerText = "Ctrl+Space";
        this.saveSettings(true);
        this.log("HUD Mode Keybind reset to default (Ctrl+Space).");
      });
    }

    // Universal Cycle HUD Tab Keybind Recorder Controls (Settings <-> Games synced)
    const settingsTabCycleBtn = document.getElementById("settingsHudTabCycleKeybindBtn");
    if (settingsTabCycleBtn) {
      settingsTabCycleBtn.addEventListener("click", () => {
        if (this.isRecordingHudTabCycleKeybind) {
          this.stopHudTabCycleKeybindRecording(this.hudTabCycleKeyDisplay || "Not Set");
          return;
        }
        this.startHudTabCycleKeybindRecording(async (rec) => {
          if (!rec) {
            this.syncHudTabCycleKeybindUI(this.hudTabCycleKeyDisplay || "Not Set");
            return;
          }
          if (window.pywebview?.api?.set_hud_tab_cycle_hotkey) {
            const res = await window.pywebview.api.set_hud_tab_cycle_hotkey(rec.hotkey, rec.vk, rec.modifiers);
            if (res && res.success) {
              this.syncHudTabCycleKeybindUI(rec.hotkey);
              this.showSettingsToast("✓ Cycle HUD Tab hotkey saved");
              if (typeof window.refreshGameHudTabSettings === "function") {
                try { await window.refreshGameHudTabSettings(); } catch (_) {}
              }
            }
          }
        }, "settingsHudTabCycleKeybindBtn", "settingsHudTabCycleKeybindDisplay");
      });
    }

    const settingsTabCycleResetBtn = document.getElementById("settingsHudTabCycleKeybindResetBtn");
    if (settingsTabCycleResetBtn) {
      settingsTabCycleResetBtn.addEventListener("click", async () => {
        this.stopHudTabCycleKeybindRecording("Not Set");
        if (window.pywebview?.api?.reset_hud_tab_cycle_hotkey) {
          await window.pywebview.api.reset_hud_tab_cycle_hotkey();
        }
        this.syncHudTabCycleKeybindUI("Not Set");
        this.showSettingsToast("✓ Cycle HUD Tab hotkey cleared");
        if (typeof window.refreshGameHudTabSettings === "function") {
          try { await window.refreshGameHudTabSettings(); } catch (_) {}
        }
      });
    }

    const defaultHudModeSel = document.getElementById("defaultHudModeSelect");
    if (defaultHudModeSel) {
      defaultHudModeSel.addEventListener("change", async (e) => {
        this.hudMode = e.target.value;
        if (window.pywebview && window.pywebview.api && window.pywebview.api.set_mode) {
          await window.pywebview.api.set_mode(e.target.value);
          this.showSettingsToast("✓ HUD mode saved");
        } else {
          this.scheduleAutoSave("HUD mode saved");
        }
      });
    }

    // Push-To-Talk Button Events (Supports both Hold and Toggle interactions)
    const pttBtn = document.getElementById("pttButton");
    const blurActiveInput = () => {
      const active = document.activeElement;
      if (active && (active.tagName === "INPUT" || active.tagName === "TEXTAREA")) {
        active.blur();
        if (window.pywebview?.api?.set_input_focused) {
          window.pywebview.api.set_input_focused(false);
        }
      }
    };
    const startHoldPTT = (e) => {
      blurActiveInput();
      if (this.pttType === "hold") {
        if (e && e.type === "touchstart") e.preventDefault();
        if (window.pywebview && window.pywebview.api) {
          window.pywebview.api.set_ptt(true);
        }
      }
    };
    const stopHoldPTT = (e) => {
      if (this.pttType === "hold") {
        if (e && e.type === "touchend") e.preventDefault();
        if (window.pywebview && window.pywebview.api) {
          window.pywebview.api.set_ptt(false);
        }
      }
    };

    if (pttBtn) {
      pttBtn.addEventListener("mousedown", startHoldPTT);
      pttBtn.addEventListener("mouseup", stopHoldPTT);
      pttBtn.addEventListener("mouseleave", stopHoldPTT);
      pttBtn.addEventListener("touchstart", startHoldPTT);
      pttBtn.addEventListener("touchend", stopHoldPTT);

      pttBtn.addEventListener("click", (e) => {
        blurActiveInput();
        if (this.pttType === "toggle") {
          if (window.pywebview && window.pywebview.api && window.pywebview.api.toggle_ptt) {
            window.pywebview.api.toggle_ptt();
          }
        }
      });
    }

    // Window Key Listeners for Keybind Recording & In-Window PTT Trigger
    window.addEventListener("keydown", (e) => {
      if (this.isRecordingHudTabCycleKeybind) {
        e.preventDefault();
        e.stopPropagation();
        this.handleRecordedHudTabCycleKey(e);
        return;
      }
      if (this.isRecordingHudModeKeybind) {
        e.preventDefault();
        e.stopPropagation();
        this.handleRecordedHudModeKey(e);
        return;
      }
      if (this.isRecordingKeybind) {
        e.preventDefault();
        e.stopPropagation();
        this.handleRecordedKey(e);
        return;
      }
      // If PTT mode is active and user presses keybind while window is focused
      if (this.currentConfig?.audio?.mode === "ptt" && !this.isRecordingKeybind) {
        const activeTag = document.activeElement ? document.activeElement.tagName : "";
        const isTyping = (activeTag === "INPUT" || activeTag === "TEXTAREA");
        // Only suppress if typing in an input and no modifiers are required
        if (isTyping && (!this.pttModifiers || this.pttModifiers.length === 0)) {
          return;
        }
        if (this.matchesPttKey(e)) {
          // Suppress browser default behaviors (e.g. space scrolling or character input)
          // Global hotkey processing is handled directly by Windows WH_KEYBOARD_LL hook.
          e.preventDefault();
        }
      }
    });

    window.addEventListener("keyup", (e) => {
      if (this.isRecordingKeybind) return;
      if (this.currentConfig?.audio?.mode === "ptt") {
        const activeTag = document.activeElement ? document.activeElement.tagName : "";
        const isTyping = (activeTag === "INPUT" || activeTag === "TEXTAREA");
        if (isTyping && (!this.pttModifiers || this.pttModifiers.length === 0)) {
          return;
        }
        if (this.matchesPttKey(e)) {
          e.preventDefault();
        }
      }
    });

    // Notify backend when text inputs gain/lose focus to suppress single-key global hotkeys while typing
    document.addEventListener("focusin", (e) => {
      const tag = e.target ? e.target.tagName : "";
      if (tag === "INPUT" || tag === "TEXTAREA") {
        if (window.pywebview?.api?.set_input_focused) {
          window.pywebview.api.set_input_focused(true);
        }
      }
    });
    document.addEventListener("focusout", (e) => {
      const tag = e.target ? e.target.tagName : "";
      if (tag === "INPUT" || tag === "TEXTAREA") {
        if (window.pywebview?.api?.set_input_focused) {
          window.pywebview.api.set_input_focused(false);
        }
      }
    });

    // Deselect input on clicking outside so global hotkey (Space) immediately works
    document.addEventListener("pointerdown", (e) => {
      if (e.target && e.target.closest && e.target.closest("#solenethSpellcheckMenu")) {
        return;
      }
      const active = document.activeElement;
      if (active && (active.tagName === "INPUT" || active.tagName === "TEXTAREA")) {
        if (e.target !== active) {
          active.blur();
          if (window.pywebview?.api?.set_input_focused) {
            window.pywebview.api.set_input_focused(false);
          }
        }
      }
    });

    // Clear focused input flag when window itself blurs
    window.addEventListener("blur", () => {
      if (window.pywebview?.api?.set_input_focused) {
        window.pywebview.api.set_input_focused(false);
      }
    });

    const chatInputEl = document.getElementById("chatTextInput");
    if (chatInputEl) {
      chatInputEl.addEventListener("keydown", (e) => {
        if (e.key === "Escape") {
          if (window.SolenethSpellcheck && window.SolenethSpellcheck.isOpen && window.SolenethSpellcheck.isOpen()) {
            return;
          }
          chatInputEl.blur();
          if (window.pywebview?.api?.set_input_focused) {
            window.pywebview.api.set_input_focused(false);
          }
        }
      });
    }

    // Voice Biometrics Toggle & Sensitivity Slider
    const bioCheck = document.getElementById("voiceBiometricsCheck");
    if (bioCheck) {
      bioCheck.addEventListener("change", async (e) => {
        const threshold = parseFloat(document.getElementById("bioThresholdSlider")?.value || "0.40");
        if (window.pywebview && window.pywebview.api && window.pywebview.api.save_voice_biometrics_settings) {
          await window.pywebview.api.save_voice_biometrics_settings(e.target.checked, threshold);
          this.log(`Target speaker filter ${e.target.checked ? "ENABLED" : "DISABLED"} (Threshold: ${threshold})`);
          this.showSettingsToast("✓ Voice filter saved");
        }
      });
    }

    const bioSlider = document.getElementById("bioThresholdSlider");
    const bioVal = document.getElementById("bioThresholdVal");
    if (bioSlider) {
      bioSlider.addEventListener("input", (e) => {
        if (bioVal) bioVal.innerText = parseFloat(e.target.value).toFixed(2);
      });
      bioSlider.addEventListener("change", async (e) => {
        const enabled = document.getElementById("voiceBiometricsCheck")?.checked || false;
        const threshold = parseFloat(e.target.value);
        if (window.pywebview && window.pywebview.api && window.pywebview.api.save_voice_biometrics_settings) {
          await window.pywebview.api.save_voice_biometrics_settings(enabled, threshold);
          this.log(`Speaker verification sensitivity updated to ${threshold}`);
          this.showSettingsToast("✓ Sensitivity saved");
        }
      });
    }

    // Hardware Telemetry & Thermal Warning Sliders / Toggle
    const syncHardwareTelemetrySettings = async () => {
      const alertsEnabled = document.getElementById("hwWarningsEnabledCheck") ? document.getElementById("hwWarningsEnabledCheck").checked : true;
      const cpuTemp = parseInt(document.getElementById("cpuTempThresholdSlider")?.value || "95", 10);
      const gpuTemp = parseInt(document.getElementById("gpuTempThresholdSlider")?.value || "85", 10);
      const vramPct = parseInt(document.getElementById("vramThresholdSlider")?.value || "95", 10);
      const sustainedSec = parseInt(document.getElementById("hwSustainedDurationSlider")?.value || "15", 10);
      if (window.pywebview && window.pywebview.api && window.pywebview.api.save_hardware_telemetry_settings) {
        await window.pywebview.api.save_hardware_telemetry_settings(alertsEnabled, cpuTemp, gpuTemp, vramPct, sustainedSec);
        this.log(`Hardware warnings ${alertsEnabled ? "ENABLED" : "DISABLED"} (CPU: ${cpuTemp}°C, GPU: ${gpuTemp}°C, VRAM: ${vramPct}%, Sustained: ${sustainedSec}s)`);
        this.showSettingsToast("✓ Thermal alerts saved");
      }
    };

    const hwWarnCheckEl = document.getElementById("hwWarningsEnabledCheck");
    if (hwWarnCheckEl) {
      hwWarnCheckEl.addEventListener("change", syncHardwareTelemetrySettings);
    }

    const cpuTempSliderEl = document.getElementById("cpuTempThresholdSlider");
    const cpuTempValEl = document.getElementById("cpuTempThresholdVal");
    if (cpuTempSliderEl) {
      cpuTempSliderEl.addEventListener("input", (e) => {
        if (cpuTempValEl) cpuTempValEl.innerText = `${e.target.value}°C`;
      });
      cpuTempSliderEl.addEventListener("change", syncHardwareTelemetrySettings);
    }

    const gpuTempSliderEl = document.getElementById("gpuTempThresholdSlider");
    const gpuTempValEl = document.getElementById("gpuTempThresholdVal");
    if (gpuTempSliderEl) {
      gpuTempSliderEl.addEventListener("input", (e) => {
        if (gpuTempValEl) gpuTempValEl.innerText = `${e.target.value}°C`;
      });
      gpuTempSliderEl.addEventListener("change", syncHardwareTelemetrySettings);
    }

    const vramSliderEl = document.getElementById("vramThresholdSlider");
    const vramValEl = document.getElementById("vramThresholdVal");
    if (vramSliderEl) {
      vramSliderEl.addEventListener("input", (e) => {
        if (vramValEl) vramValEl.innerText = `${e.target.value}%`;
      });
      vramSliderEl.addEventListener("change", syncHardwareTelemetrySettings);
    }

    const sustainedSliderEl = document.getElementById("hwSustainedDurationSlider");
    const sustainedValEl = document.getElementById("hwSustainedDurationVal");
    if (sustainedSliderEl) {
      sustainedSliderEl.addEventListener("input", (e) => {
        if (sustainedValEl) sustainedValEl.innerText = `${e.target.value}s`;
      });
      sustainedSliderEl.addEventListener("change", syncHardwareTelemetrySettings);
    }

    // Voice Calibration Wizard Buttons
    const recStep1Btn = document.getElementById("recStep1Btn");
    if (recStep1Btn) {
      recStep1Btn.addEventListener("click", () => this.recordVoiceStep(1));
    }
    const recStep2Btn = document.getElementById("recStep2Btn");
    if (recStep2Btn) {
      recStep2Btn.addEventListener("click", () => this.recordVoiceStep(2));
    }
    const recStep3Btn = document.getElementById("recStep3Btn");
    if (recStep3Btn) {
      recStep3Btn.addEventListener("click", () => this.recordVoiceStep(3));
    }
    const retrainProfileBtn = document.getElementById("retrainProfileBtn");
    if (retrainProfileBtn) {
      retrainProfileBtn.addEventListener("click", () => this.retrainVoiceProfile());
    }

    // Voice Library, Accent & Server-Side Pace Listeners
    const browseVoiceBtn = document.getElementById("btn-browse-voice-library");
    if (browseVoiceBtn) {
      browseVoiceBtn.addEventListener("click", () => {
        if (!window.VoiceLibraryModal) return;
        const hiddenVoice = document.getElementById("select-output-voice") || document.getElementById("voiceSelect");
        const curVoiceId = hiddenVoice?.value || this.currentConfig?.tts_voice || this.currentConfig?.api?.voice_name || "Achernar";
        const activePace = typeof window.getVoicePaceFromUI === "function" ? window.getVoicePaceFromUI(this.currentConfig) : "natural";
        window.VoiceLibraryModal.open({
          title: "Voice Library",
          currentVoiceId: curVoiceId,
          accent: this.getSelectedVoiceAccent(),
          voicePace: activePace,
          onSelect: (voiceObj) => {
            this.setSelectedOutputVoice(voiceObj.id, voiceObj);
            this.scheduleAutoSave("Voice updated");
          },
        });
      });
    }

    const voiceAccentSelect = document.getElementById("select-voice-accent") || document.getElementById("voiceAccentSelect");
    if (voiceAccentSelect) {
      voiceAccentSelect.addEventListener("change", () => {
        this.syncGeneralCustomAccentVisibility();
        this.updateVoiceLabels();
        const customVal = document.getElementById("input-general-custom-accent")?.value.trim();
        if (voiceAccentSelect.value !== "__custom__" || customVal) {
          this.scheduleAutoSave("Voice accent saved");
        }
      });
    }

    const customAccentInput = document.getElementById("input-general-custom-accent");
    if (customAccentInput) {
      customAccentInput.addEventListener("input", () => {
        this.updateVoiceLabels();
      });
      customAccentInput.addEventListener("change", () => {
        this.scheduleAutoSave("Voice accent saved");
      });
    }

    const testGeneralVoiceBtn = document.getElementById("btn-test-general-voice");
    if (testGeneralVoiceBtn) {
      testGeneralVoiceBtn.addEventListener("click", async () => {
        if (testGeneralVoiceBtn.dataset.playing === "true") {
          if (window.pywebview?.api?.stop_voice_preview) {
            await window.pywebview.api.stop_voice_preview();
          }
          return;
        }
        const voiceInput = document.getElementById("select-output-voice") || document.getElementById("voiceSelect");
        const vName = voiceInput?.value || this.currentConfig?.tts_voice || this.currentConfig?.api?.voice_name || "Achernar";
        const vAccent = this.getSelectedVoiceAccent();
        const vPace = typeof window.getVoicePaceFromUI === "function" ? window.getVoicePaceFromUI(this.currentConfig) : "natural";
        try {
          if (window.pywebview?.api?.preview_voice) {
            await window.pywebview.api.preview_voice(vName, vAccent, vPace);
          } else if (window.pywebview?.api?.preview_tts_voice) {
            await window.pywebview.api.preview_tts_voice(vName, vAccent, null, null, vPace);
          }
        } catch (err) {
          console.error("preview_voice error:", err);
        }
      });
    }

    const speedSlider = document.getElementById("input-tts-speed");
    const speedVal = document.getElementById("voiceSpeedVal");
    const resetSpeedBtn = document.getElementById("btn-reset-voice-speed");
    const applyPaceUi = (rawOrIdx) => {
      const paceKey = typeof rawOrIdx === "number"
        ? (typeof window.indexToVoicePace === "function" ? window.indexToVoicePace(rawOrIdx) : "natural")
        : (typeof window.normalizeVoicePace === "function" ? window.normalizeVoicePace(rawOrIdx, "natural") : "natural");
      const stopIdx = typeof window.voicePaceToIndex === "function" ? window.voicePaceToIndex(paceKey) : 1;
      const label = (window.VOICE_PACE_LABELS && window.VOICE_PACE_LABELS[paceKey]) || "Natural";
      if (speedSlider) speedSlider.value = String(stopIdx);
      if (speedVal) speedVal.innerText = label;
    };
    if (speedSlider) {
      speedSlider.addEventListener("input", (e) => {
        applyPaceUi(parseInt(e.target.value, 10));
      });
      speedSlider.addEventListener("change", () => {
        this.scheduleAutoSave("Voice pace saved");
      });
    }
    if (speedVal) {
      speedVal.addEventListener("click", () => {
        applyPaceUi("natural");
        this.scheduleAutoSave("Voice pace saved");
      });
    }
    if (resetSpeedBtn) {
      resetSpeedBtn.addEventListener("click", () => {
        applyPaceUi("natural");
        this.scheduleAutoSave("Voice pace saved");
      });
    }
    document.querySelectorAll(".slider-ticks-pace [data-pace-stop]").forEach((el) => {
      el.addEventListener("click", () => {
        const idx = parseInt(el.dataset.paceStop, 10);
        if (Number.isFinite(idx)) {
          applyPaceUi(idx);
          this.scheduleAutoSave("Voice pace saved");
        }
      });
    });

    // Auto-save remaining Settings controls on change
    const wireAutoSaveChange = (id, label) => {
      const el = document.getElementById(id);
      if (el && !el.dataset.wiredAutoSave) {
        el.dataset.wiredAutoSave = "1";
        el.addEventListener("change", () => this.scheduleAutoSave(label));
      }
    };
    const wireModelSelectAutoSave = (selectId, customInputId, label) => {
      const sel = document.getElementById(selectId);
      const inp = document.getElementById(customInputId);
      if (sel && !sel.dataset.wiredAutoSave) {
        sel.dataset.wiredAutoSave = "1";
        sel.addEventListener("change", () => {
          if (sel.value !== "custom" || (inp && inp.value.trim())) {
            this.scheduleAutoSave(label);
          }
        });
      }
      if (inp && !inp.dataset.wiredAutoSave) {
        inp.dataset.wiredAutoSave = "1";
        inp.addEventListener("change", () => this.scheduleAutoSave(label));
      }
    };

    wireAutoSaveChange("input-kill-phrase", "Kill phrase saved");
    wireAutoSaveChange("stt_endpoint", "STT endpoint saved");
    wireAutoSaveChange("systemPromptInput", "Instructions saved");
    wireAutoSaveChange("input-wake-phrase", "Wake phrase saved");
    wireAutoSaveChange("input-sleep-phrase", "Sleep phrase saved");
    wireAutoSaveChange("preferredLanguageSelect", "Language saved");
    wireAutoSaveChange("softwareGateCheck", "Audio gate saved");
    wireAutoSaveChange("visionFps", "Vision frame rate saved");
    wireAutoSaveChange("monitorSelect", "Capture source saved");
    wireAutoSaveChange("visionEndpointSelect", "Vision endpoint saved");
    wireAutoSaveChange("floatingOverlayMode", "Overlay mode saved");
    wireAutoSaveChange("minimizeToTrayCheck", "Tray preference saved");
    wireAutoSaveChange("toggle-boot-startup", "Startup setting saved");
    wireAutoSaveChange("toggle-start-minimized", "Startup setting saved");
    wireAutoSaveChange("toggle-auto-check-updates", "Update preference saved");
    wireAutoSaveChange("slider-moderate-level", "Model settings saved");
    wireAutoSaveChange("slider-heavy-level", "Model settings saved");
    wireAutoSaveChange("slider-ttrpg-level", "Model settings saved");
    wireModelSelectAutoSave("select-primary-model", "input-primary-custom-model", "Model settings saved");
    wireModelSelectAutoSave("select-moderate-model", "input-moderate-custom-model", "Model settings saved");
    wireModelSelectAutoSave("select-heavy-model", "input-heavy-custom-model", "Model settings saved");
    wireModelSelectAutoSave("select-ttrpg-model", "input-ttrpg-custom-model", "Model settings saved");
    wireModelSelectAutoSave("select-image-model", "input-image-custom-model", "Image settings saved");
    wireAutoSaveChange("slider-image-resolution", "Image settings saved");
    wireAutoSaveChange("toggle-settings-chat-images", "Image settings saved");
    wireAutoSaveChange("toggle-settings-doc-images", "Image settings saved");
    wireAutoSaveChange("input-max-doc-images", "Image settings saved");
    wireAutoSaveChange("input-max-pptx-images", "Image settings saved");

    this.setupPreferencesHandlers();
    this.setupStoredChatsHandlers();
    this.setupDossiersHandlers();
  },

  syncGeneralCustomAccentVisibility: function() {
    const select = document.getElementById("select-voice-accent") || document.getElementById("voiceAccentSelect");
    const customRow = document.getElementById("general-custom-accent-row");
    if (!select || !customRow) return;
    customRow.classList.toggle("hidden", select.value !== "__custom__");
  },

  getSelectedVoiceAccent: function() {
    const select = document.getElementById("select-voice-accent") || document.getElementById("voiceAccentSelect");
    const customInput = document.getElementById("input-general-custom-accent");
    if (!select) {
      return this.currentConfig?.voice_accent || this.currentConfig?.api?.voice_accent || "default";
    }
    if (select.value === "__custom__") {
      return (customInput?.value || "").trim() || "default";
    }
    return select.value || "default";
  },

  setSelectedVoiceAccent: function(rawVal) {
    const select = document.getElementById("select-voice-accent") || document.getElementById("voiceAccentSelect");
    const customInput = document.getElementById("input-general-custom-accent");
    if (!select) return;
    const clean = String(rawVal || "default").trim();
    const low = clean.toLowerCase();
    if (!clean || low === "default") {
      select.value = "default";
      if (customInput) customInput.value = "";
    } else {
      const matchedOpt = Array.from(select.options).find(
        o => o.value !== "__custom__" && o.value.toLowerCase() === low
      );
      if (matchedOpt) {
        select.value = matchedOpt.value;
        if (customInput) customInput.value = "";
      } else if (Array.from(select.options).some(o => o.value === "__custom__")) {
        select.value = "__custom__";
        if (customInput) customInput.value = clean;
      }
    }
    this.syncGeneralCustomAccentVisibility();
  },

  setSelectedOutputVoice: function(voiceId, voiceMeta = null) {
    const cleanId = String(voiceId || "Achernar").trim() || "Achernar";
    const hiddenEl = document.getElementById("select-output-voice") || document.getElementById("voiceSelect");
    if (hiddenEl) hiddenEl.value = cleanId;
    const meta = voiceMeta || (window.VoiceLibraryModal ? window.VoiceLibraryModal.findVoice(cleanId) : null);
    const nameEl = document.getElementById("settings-voice-display-name");
    const subEl = document.getElementById("settings-voice-subtitle");
    if (nameEl) nameEl.innerText = meta ? meta.display_name : cleanId;
    if (subEl) {
      subEl.innerText = meta && window.VoiceLibraryModal
        ? window.VoiceLibraryModal.formatSubtitle(meta)
        : "Gemini Live 1 voice";
    }
    this.updateVoiceLabels();
  },

  updateVoiceLabels: function() {
    const inputEl = document.getElementById("select-output-voice") || document.getElementById("voiceSelect");
    const v = inputEl?.value || "Achernar";
    const meta = window.VoiceLibraryModal ? window.VoiceLibraryModal.findVoice(v) : null;
    const a = this.getSelectedVoiceAccent();
    const accentSuffix = (a && a !== "default") ? ` (${a})` : "";
    const displayVoice = meta ? meta.display_name : v;

    if (document.getElementById("threadVoiceLabel")) {
      document.getElementById("threadVoiceLabel").innerText = `VOICE: ${displayVoice}${accentSuffix}`;
    }
    if (document.getElementById("telVoice")) {
      document.getElementById("telVoice").innerText = `${displayVoice}${accentSuffix}`;
    }
  },

  updateAgentNameUI: function(name) {
    const title = document.getElementById("hudAgentTitle");
    if (title) title.innerText = name.toUpperCase();
    const tel = document.getElementById("telAgentName");
    if (tel) tel.innerText = name;
    if (!this.isAssistantRunning) {
      const fab = document.getElementById("fabButtonText");
      if (fab) fab.innerText = `START ${name.toUpperCase()}`;
    }
  },

  updateAudioModeUI: function(mode) {
    const pttBtn = document.getElementById("pttButton");
    const pttGroup = document.getElementById("pttSettingsGroup");
    const alwaysOnGroup = document.getElementById("alwaysOnSettingsGroup");
    const alwaysOnSub = document.querySelector("input[name='alwaysOnMode']:checked")?.value || "wake_word";
    const telMode = document.getElementById("telAudioMode");

    if (mode === "ptt") {
      if (telMode) telMode.innerText = "PUSH-TO-TALK";
      if (pttBtn) pttBtn.style.display = "block";
      if (pttGroup) pttGroup.style.display = "block";
      if (alwaysOnGroup) alwaysOnGroup.style.display = "none";
    } else {
      if (telMode) {
        if (alwaysOnSub === "always_on") telMode.innerText = "ALWAYS-ON (OPEN)";
        else if (alwaysOnSub === "wake_sleep_toggle") telMode.innerText = "WAKE/SLEEP TOGGLE";
        else telMode.innerText = "WAKE WORD";
      }
      if (pttBtn) pttBtn.style.display = "none";
      if (pttGroup) pttGroup.style.display = "none";
      if (alwaysOnGroup) alwaysOnGroup.style.display = "block";
    }
    this.updatePttButtonUI();
  },

  updatePttButtonUI: function() {
    const pttBtn = document.getElementById("pttButton");
    const label = document.getElementById("pttButtonLabel") || pttBtn?.querySelector("span");
    if (!pttBtn || !label) return;

    const keyText = (this.pttKeyDisplay || "SPACE").toUpperCase();
    if (this.pttType === "hold") {
      if (this.isPttActive) {
        label.innerText = `🎙️ TRANSMITTING (HOLD [${keyText}])`;
        pttBtn.classList.add("active");
      } else {
        label.innerText = `🎙️ HOLD [${keyText}] TO SPEAK`;
        pttBtn.classList.remove("active");
      }
    } else if (this.pttType === "toggle") {
      if (this.isPttActive) {
        label.innerText = `🎙️ MIC LIVE (PRESS [${keyText}] TO MUTE)`;
        pttBtn.classList.add("active");
      } else {
        label.innerText = `🎙️ MIC MUTED (PRESS [${keyText}] TO SPEAK)`;
        pttBtn.classList.remove("active");
      }
    }
  },

  startKeybindRecording: function() {
    this.isRecordingKeybind = true;
    const btn = document.getElementById("pttKeybindBtn");
    const display = document.getElementById("pttKeybindDisplay");
    if (btn) btn.classList.add("recording");
    if (display) display.innerText = "PRESS ANY KEY...";
  },

  stopKeybindRecording: function() {
    this.isRecordingKeybind = false;
    const btn = document.getElementById("pttKeybindBtn");
    const display = document.getElementById("pttKeybindDisplay");
    if (btn) btn.classList.remove("recording");
    if (display) display.innerText = this.pttKeyDisplay || "Space";
  },

  handleRecordedKey: function(e) {
    // Ignore lone modifier presses while waiting for the key
    if (["Control", "Shift", "Alt", "Meta"].includes(e.key)) {
      return;
    }

    const mods = [];
    if (e.ctrlKey) mods.push("Control");
    if (e.altKey) mods.push("Alt");
    if (e.shiftKey) mods.push("Shift");

    let keyName = e.code || e.key;
    if (keyName.startsWith("Key")) keyName = keyName.substring(3);
    if (keyName.startsWith("Digit")) keyName = keyName.substring(5);

    let displayKey = keyName;
    if (keyName === "Space") displayKey = "Space";
    else if (keyName === "Backquote") displayKey = "~";
    else if (keyName === "Escape") displayKey = "Esc";

    const displayParts = [];
    if (e.ctrlKey) displayParts.push("Ctrl");
    if (e.altKey) displayParts.push("Alt");
    if (e.shiftKey) displayParts.push("Shift");
    displayParts.push(displayKey.toUpperCase());

    this.pttKey = keyName;
    this.pttKeyDisplay = displayParts.join(" + ");
    this.pttVk = e.keyCode || 32;
    this.pttModifiers = mods;

    this.stopKeybindRecording();
    this.updatePttButtonUI();
    this.saveSettings(true);
    this.log(`PTT Keybind set to: ${this.pttKeyDisplay}`);
  },

  startHudModeKeybindRecording: function() {
    this.isRecordingHudModeKeybind = true;
    this.stopKeybindRecording();
    const btn = document.getElementById("hudModeKeybindBtn");
    const display = document.getElementById("hudModeKeybindDisplay");
    if (btn) btn.classList.add("recording");
    if (display) display.innerText = "PRESS ANY KEY COMBO...";
  },

  stopHudModeKeybindRecording: function() {
    this.isRecordingHudModeKeybind = false;
    const btn = document.getElementById("hudModeKeybindBtn");
    const display = document.getElementById("hudModeKeybindDisplay");
    if (btn) btn.classList.remove("recording");
    if (display) display.innerText = this.hudModeKeyDisplay || "Ctrl+Space";
  },

  handleRecordedHudModeKey: function(e) {
    if (["Control", "Shift", "Alt", "Meta"].includes(e.key)) {
      return;
    }

    const mods = [];
    if (e.ctrlKey) mods.push("Control");
    if (e.altKey) mods.push("Alt");
    if (e.shiftKey) mods.push("Shift");

    let keyName = e.code || e.key;
    if (keyName.startsWith("Key")) keyName = keyName.substring(3);
    if (keyName.startsWith("Digit")) keyName = keyName.substring(5);

    let displayKey = keyName;
    if (keyName === "Space") displayKey = "Space";
    else if (keyName === "Backquote") displayKey = "~";
    else if (keyName === "Escape") displayKey = "Esc";

    const displayParts = [];
    if (e.ctrlKey) displayParts.push("Ctrl");
    if (e.altKey) displayParts.push("Alt");
    if (e.shiftKey) displayParts.push("Shift");
    displayParts.push(displayKey);

    this.hudModeKey = displayParts.join("+");
    this.hudModeKeyDisplay = displayParts.join("+");
    this.hudModeVk = e.keyCode || 32;
    this.hudModeModifiers = mods;

    this.stopHudModeKeybindRecording();
    this.saveSettings(true);
    this.log(`HUD Mode Keybind set to: ${this.hudModeKeyDisplay}`);
  },

  syncHudTabCycleKeybindUI: function(displayText) {
    const val = String(displayText || "").trim() || "Not Set";
    this.hudTabCycleKeyDisplay = val;
    ["hudTabCycleKeybindDisplay", "settingsHudTabCycleKeybindDisplay"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.innerText = val;
    });
  },

  startHudTabCycleKeybindRecording: function(onRecorded, targetBtnId = "hudTabCycleKeybindBtn", targetDisplayId = "hudTabCycleKeybindDisplay") {
    this.isRecordingHudTabCycleKeybind = true;
    this._hudTabCycleCallback = typeof onRecorded === "function" ? onRecorded : null;
    this.stopKeybindRecording();
    this.stopHudModeKeybindRecording();
    ["hudTabCycleKeybindBtn", "settingsHudTabCycleKeybindBtn"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.classList.remove("recording");
    });
    const btn = document.getElementById(targetBtnId);
    const display = document.getElementById(targetDisplayId);
    if (btn) btn.classList.add("recording");
    if (display) display.innerText = "PRESS ANY KEY COMBO...";
  },

  stopHudTabCycleKeybindRecording: function(fallbackDisplay = null) {
    this.isRecordingHudTabCycleKeybind = false;
    ["hudTabCycleKeybindBtn", "settingsHudTabCycleKeybindBtn"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.classList.remove("recording");
    });
    if (fallbackDisplay !== null) {
      this.syncHudTabCycleKeybindUI(fallbackDisplay || "Not Set");
    }
  },

  handleRecordedHudTabCycleKey: function(e) {
    if (["Control", "Shift", "Alt", "Meta"].includes(e.key)) {
      return;
    }
    if (e.key === "Escape") {
      this.stopHudTabCycleKeybindRecording();
      if (typeof this._hudTabCycleCallback === "function") {
        this._hudTabCycleCallback(null);
      }
      return;
    }

    const mods = [];
    if (e.ctrlKey) mods.push("Control");
    if (e.altKey) mods.push("Alt");
    if (e.shiftKey) mods.push("Shift");

    let keyName = e.code || e.key;
    if (keyName.startsWith("Key")) keyName = keyName.substring(3);
    if (keyName.startsWith("Digit")) keyName = keyName.substring(5);

    let displayKey = keyName;
    if (keyName === "Space") displayKey = "Space";
    else if (keyName === "Backquote") displayKey = "~";

    const displayParts = [];
    if (e.ctrlKey) displayParts.push("Ctrl");
    if (e.altKey) displayParts.push("Alt");
    if (e.shiftKey) displayParts.push("Shift");
    displayParts.push(displayKey);

    const hotkeyStr = displayParts.join("+");
    const vk = e.keyCode || null;
    this.stopHudTabCycleKeybindRecording(hotkeyStr);
    if (typeof this._hudTabCycleCallback === "function") {
      this._hudTabCycleCallback({ hotkey: hotkeyStr, vk: vk, modifiers: mods });
    }
  },

  matchesPttKey: function(e) {
    if (this.pttVk && e.keyCode === this.pttVk) {
      const reqCtrl = this.pttModifiers.includes("Control");
      const reqAlt = this.pttModifiers.includes("Alt");
      const reqShift = this.pttModifiers.includes("Shift");
      return e.ctrlKey === reqCtrl && e.altKey === reqAlt && e.shiftKey === reqShift;
    }
    return false;
  },

  // =========================================================================
  // Data Loading from Python Backend
  // =========================================================================
  loadAccents: async function() {
    if (!window.pywebview || !window.pywebview.api) return;
    try {
      const accents = await window.pywebview.api.get_available_accents();
      const select = document.getElementById("select-voice-accent") || document.getElementById("voiceAccentSelect");
      if (!select) return;
      const prevVal = this.currentConfig?.voice_accent || this.currentConfig?.api?.voice_accent || select.value || "default";
      select.innerHTML = "";
      accents.forEach(a => {
        const opt = document.createElement("option");
        opt.value = a.id;
        opt.innerText = a.label;
        select.appendChild(opt);
      });
      const customOpt = document.createElement("option");
      customOpt.value = "__custom__";
      customOpt.innerText = "Custom...";
      select.appendChild(customOpt);
      this.setSelectedVoiceAccent(prevVal);
    } catch (e) {
      console.error("Failed to load accents:", e);
    }
  },

  updateTtsUiVisibility: function() {
    // Legacy TTS endpoint controls removed; Gemini 4 Live is exclusive
  },

  loadVoices: async function(_ttsEngine, selectedVoice) {
    const targetVoice = selectedVoice || document.getElementById("select-output-voice")?.value || "Achernar";
    this.setSelectedOutputVoice(targetVoice);
    if (window.VoiceLibraryModal && typeof window.VoiceLibraryModal.getCatalog === "function") {
      try {
        await window.VoiceLibraryModal.getCatalog(false);
        this.setSelectedOutputVoice(targetVoice);
      } catch (e) {
        console.debug("Voice catalog preload skipped:", e);
      }
    }
  },

  selectAudioDeviceOption: function(selectEl, targetIdx, targetName) {
    if (!selectEl || selectEl.options.length === 0) return;

    const cleanName = (str) => {
      if (!str) return "";
      let s = str.trim();
      if (s.endsWith("kHz)") && s.lastIndexOf(" (") !== -1) {
        s = s.slice(0, s.lastIndexOf(" (")).trim();
      }
      return s.replace(/\[Default\]/gi, "").replace(/^\[\d+\]\s*/, "").trim().toLowerCase();
    };

    const followOpt = Array.from(selectEl.options).find(o => o.value === this.FOLLOW_DEFAULT_VAL);
    if (
      String(targetIdx ?? "") === this.FOLLOW_DEFAULT_VAL
      || this.isFollowWindowsDefaultName(targetName)
    ) {
      if (followOpt) {
        selectEl.value = followOpt.value;
        return;
      }
      const defOpt = Array.from(selectEl.options).find(o => o.dataset.isDefault === "true");
      if (defOpt) {
        selectEl.value = defOpt.value;
        return;
      }
    }

    const wantedName = cleanName(targetName);
    if (wantedName) {
      // Exact device name match first (handles PortAudio index shifts cleanly)
      for (const opt of selectEl.options) {
        if (opt.value === this.FOLLOW_DEFAULT_VAL) continue;
        const optBase = (opt.dataset.deviceName || cleanName(opt.innerText)).toLowerCase();
        if (optBase === wantedName) {
          selectEl.value = opt.value;
          return;
        }
      }
      // Substring match fallback
      for (const opt of selectEl.options) {
        if (opt.value === this.FOLLOW_DEFAULT_VAL) continue;
        const optBase = (opt.dataset.deviceName || cleanName(opt.innerText)).toLowerCase();
        if (optBase && (optBase.includes(wantedName) || wantedName.includes(optBase))) {
          selectEl.value = opt.value;
          return;
        }
      }
    }

    if (targetIdx !== undefined && targetIdx !== null && String(targetIdx) !== this.FOLLOW_DEFAULT_VAL) {
      for (const opt of selectEl.options) {
        if (opt.value !== this.FOLLOW_DEFAULT_VAL && parseInt(opt.value, 10) === parseInt(targetIdx, 10)) {
          selectEl.value = opt.value;
          return;
        }
      }
    }

    if (followOpt) {
      selectEl.value = followOpt.value;
      return;
    }
    const defOpt = Array.from(selectEl.options).find(o => o.dataset.isDefault === "true");
    if (defOpt) {
      selectEl.value = defOpt.value;
    } else if (selectEl.options.length > 0) {
      selectEl.selectedIndex = 0;
    }
  },

  loadAudioDevices: async function(forceRefresh = false, preloadedData = null) {
    if (!preloadedData && (!window.pywebview || !window.pywebview.api)) return;
    try {
      const inSelect = document.getElementById("inputDeviceSelect");
      const outSelect = document.getElementById("outputDeviceSelect");
      if (!inSelect || !outSelect) return;

      const prevInOpt = inSelect.selectedOptions[0];
      const prevOutOpt = outSelect.selectedOptions[0];
      const prevInIdx = inSelect.value;
      const prevOutIdx = outSelect.value;
      const prevInText = prevInOpt ? (prevInOpt.dataset.deviceName || prevInOpt.innerText) : (this.currentConfig?.audio?.input_device_name || "");
      const prevOutText = prevOutOpt ? (prevOutOpt.dataset.deviceName || prevOutOpt.innerText) : (this.currentConfig?.audio?.output_device_name || "");

      const data = preloadedData || await window.pywebview.api.get_audio_devices(!!forceRefresh);

      inSelect.innerHTML = "";
      outSelect.innerHTML = "";

      if (data.inputs && data.inputs.length > 0) {
        const defIn = data.inputs.find(d => d.is_default) || data.inputs[0];
        const followInOpt = document.createElement("option");
        followInOpt.value = this.FOLLOW_DEFAULT_VAL;
        followInOpt.innerText = defIn?.name
          ? `${this.FOLLOW_DEFAULT_NAME} (Currently: ${defIn.name})`
          : this.FOLLOW_DEFAULT_NAME;
        followInOpt.dataset.deviceName = this.FOLLOW_DEFAULT_NAME;
        followInOpt.dataset.isFollowDefault = "true";
        followInOpt.dataset.activeDeviceName = defIn?.name || "";
        inSelect.appendChild(followInOpt);

        data.inputs.forEach(dev => {
          const opt = document.createElement("option");
          opt.value = dev.index;
          opt.innerText = dev.label || dev.name;
          opt.dataset.deviceName = dev.name || "";
          opt.dataset.isDefault = dev.is_default ? "true" : "false";
          inSelect.appendChild(opt);
        });
      } else {
        const opt = document.createElement("option");
        opt.value = "-1";
        opt.innerText = "No available microphones detected";
        inSelect.appendChild(opt);
      }

      if (data.outputs && data.outputs.length > 0) {
        const defOut = data.outputs.find(d => d.is_default) || data.outputs[0];
        const followOutOpt = document.createElement("option");
        followOutOpt.value = this.FOLLOW_DEFAULT_VAL;
        followOutOpt.innerText = defOut?.name
          ? `${this.FOLLOW_DEFAULT_NAME} (Currently: ${defOut.name})`
          : this.FOLLOW_DEFAULT_NAME;
        followOutOpt.dataset.deviceName = this.FOLLOW_DEFAULT_NAME;
        followOutOpt.dataset.isFollowDefault = "true";
        followOutOpt.dataset.activeDeviceName = defOut?.name || "";
        outSelect.appendChild(followOutOpt);

        data.outputs.forEach(dev => {
          const opt = document.createElement("option");
          opt.value = dev.index;
          opt.innerText = dev.label || dev.name;
          opt.dataset.deviceName = dev.name || "";
          opt.dataset.isDefault = dev.is_default ? "true" : "false";
          outSelect.appendChild(opt);
        });
      } else {
        const opt = document.createElement("option");
        opt.value = "-1";
        opt.innerText = "No available speakers detected";
        outSelect.appendChild(opt);
      }

      const targetInIdx = data.selected_input_index !== undefined
        ? data.selected_input_index
        : (this.currentConfig?.audio?.input_device_index ?? prevInIdx);
      const targetInName = data.selected_input_name !== undefined
        ? data.selected_input_name
        : (this.currentConfig?.audio?.input_device_name ?? prevInText);
      const targetOutIdx = data.selected_output_index !== undefined
        ? data.selected_output_index
        : (this.currentConfig?.audio?.output_device_index ?? prevOutIdx);
      const targetOutName = data.selected_output_name !== undefined
        ? data.selected_output_name
        : (this.currentConfig?.audio?.output_device_name ?? prevOutText);

      this.selectAudioDeviceOption(inSelect, targetInIdx, targetInName);
      this.selectAudioDeviceOption(outSelect, targetOutIdx, targetOutName);
      this.updateTelemetryDeviceLabels();
    } catch (e) {
      console.error("Failed to load audio devices:", e);
    }
  },

  loadMonitors: async function() {
    if (!window.pywebview || !window.pywebview.api) return;
    try {
      const monitors = await window.pywebview.api.get_monitors();
      const select = document.getElementById("monitorSelect");
      if (!select || !monitors) return;
      const curVal = this.currentConfig?.vision?.monitor || select.value || "auto";
      select.innerHTML = `
        <option value="auto">Auto (Follow Active / Focused Window)</option>
        <option value="all">All Displays Combined (Virtual Desktop)</option>
      `;
      monitors.forEach(m => {
        if (m.id !== "auto" && m.id !== "all") {
          const opt = document.createElement("option");
          opt.value = String(m.id);
          opt.innerText = `${m.name} (${m.details})`;
          select.appendChild(opt);
        }
      });
      if (Array.from(select.options).some(o => String(o.value) === String(curVal))) {
        select.value = String(curVal);
      }

      // Also populate Dot Target Monitor dropdown (Auto + Monitor 1, 2, 3, ...)
      const dotMonSelect = document.getElementById("dotMonitorSelect");
      if (dotMonSelect) {
        const curDotMon = String(this.currentConfig?.ui?.dot_monitor || dotMonSelect.value || "auto");
        dotMonSelect.innerHTML = `
          <option value="auto">Auto (Active Game / Primary Monitor)</option>
        `;
        monitors.forEach(m => {
          if (m.id !== "auto" && m.id !== "all") {
            const opt = document.createElement("option");
            opt.value = String(m.id);
            opt.innerText = `${m.name} (${m.details})`;
            dotMonSelect.appendChild(opt);
          }
        });
        if (Array.from(dotMonSelect.options).some(o => String(o.value) === curDotMon)) {
          dotMonSelect.value = curDotMon;
        }
      }
    } catch (e) {
      console.error("Failed to load monitors:", e);
    }
  },

  loadConfig: async function() {
    if (!window.pywebview || !window.pywebview.api || typeof window.pywebview.api.get_config !== "function") {
      return false;
    }
    const wasLoading = this._isConfigLoading;
    this._isConfigLoading = true;
    try {
      const cfg = await window.pywebview.api.get_config();
      if (!cfg || typeof cfg !== "object") {
        return false;
      }
      this.currentConfig = cfg;

      const api = cfg.api || {};
      const audio = cfg.audio || {};
      const vision = cfg.vision || {};
      const security = cfg.security || {};
      const uiCfg = cfg.ui || {};

      // Dossier Viewer theme: honor explicit saved preference, else default to Windows system theme
      if (uiCfg.dossier_theme === "dark") {
        this.dossierDarkMode = true;
      } else if (uiCfg.dossier_theme === "paper") {
        this.dossierDarkMode = false;
      } else {
        this.dossierDarkMode = Boolean(this._windowsIsDark);
      }
      this.applyDossierThemeUI();

      // Agent Name, Wake Phrase & Stop Listening Phrase
      const resolvedAgentName = cfg.agent_name || api.agent_name || "Soleneth";
      this.agentName = resolvedAgentName;
      const agentInput = document.getElementById("input-agent-name");
      if (agentInput) agentInput.value = resolvedAgentName;
      this.updateAgentNameUI(resolvedAgentName);

      const resolvedWakePhrase = cfg.wake_phrase || api.wake_phrase || audio.wake_phrase || `Hey ${resolvedAgentName}`;
      const wakeInput = document.getElementById("input-wake-phrase");
      const audioWakeInput = document.getElementById("audio-wake-phrase-input");
      if (wakeInput) wakeInput.value = resolvedWakePhrase;
      if (audioWakeInput) audioWakeInput.value = resolvedWakePhrase;

      const resolvedSleepPhrase = cfg.sleep_phrase || cfg.stop_listening_phrase || audio.sleep_phrase || audio.stop_listening_phrase || api.sleep_phrase || `${resolvedAgentName} stop listening`;
      const sleepInput = document.getElementById("input-sleep-phrase");
      const audioSleepInput = document.getElementById("audio-sleep-phrase-input");
      if (sleepInput) sleepInput.value = resolvedSleepPhrase;
      if (audioSleepInput) audioSleepInput.value = resolvedSleepPhrase;

      // Gemini & Voice
      const keyInput = document.getElementById("apiKeyInput");
      if (keyInput) {
        if (api.has_key) {
          keyInput.value = "********************************";
          keyInput.dataset.stored = "true";
          keyInput.dataset.hadKey = "true";
          keyInput.placeholder = "**************** (DPAPI Key Stored)";
          const keyHint = document.getElementById("apiKeyHint");
          if (keyHint) keyHint.innerText = `Active Key: ${api.api_key_display} (DPAPI Encrypted)`;
        } else {
          keyInput.value = "";
          keyInput.dataset.stored = "false";
          keyInput.dataset.hadKey = "false";
          keyInput.placeholder = "Enter Gemini API key...";
          const keyHint = document.getElementById("apiKeyHint");
          if (keyHint) keyHint.innerText = "No key saved. Enter your Gemini API key above.";
        }
      }

      // Populate model endpoint dropdowns from curated defaults & Custom overrides
      if (typeof updateSettingsModelDropdowns === "function") {
        updateSettingsModelDropdowns({}, cfg);
      } else if (typeof updateAllModelDropdowns === "function") {
        updateAllModelDropdowns({}, cfg);
      } else if (typeof populateModelDropdowns === "function") {
        populateModelDropdowns({}, cfg);
      }

      const activePrimary = cfg.primary_model_endpoint || api.model_id || cfg.tier1_fast_model || "gemini-live-1";
      const primSel = document.getElementById("select-primary-model") || document.getElementById("modelSelect") || document.querySelector('select[name="primary_model_endpoint"]');
      const activeModerate = cfg.tier2_moderate_model || api.moderate_model_id || "gemini-helium:medium";
      const modSel = document.getElementById("select-moderate-model") || document.querySelector('select[name="tier2_moderate_model"]');
      const activeHeavy = cfg.tier3_heavy_model || cfg.tier2_heavy_model || api.pro_model_id || "gemini-4-neon:high";
      const heavySel = document.getElementById("select-heavy-model") || document.getElementById("proModelSelect") || document.querySelector('select[name="tier3_heavy_model"]') || document.querySelector('select[name="tier2_heavy_model"]');
      if (typeof syncTierEndpointsToUI === "function") {
        syncTierEndpointsToUI(cfg);
      } else {
        if (primSel) primSel.value = activePrimary;
        if (modSel) modSel.value = activeModerate.split(":")[0];
        if (heavySel) heavySel.value = activeHeavy.split(":")[0];
      }
      const currentStt = cfg.stt_endpoint || cfg.stt_model_endpoint || api.stt_model_id || api.stt_endpoint || "gemini_live_audio";
      const sttEl = document.getElementById("stt_endpoint") || document.getElementById("sttSelect") || document.getElementById("select-stt-model");
      if (sttEl) {
        sttEl.value = currentStt;
      }

      // Voice, Accent & Server-Side Pace (Gemini 4 Live)
      await this.loadAccents();
      this.setSelectedVoiceAccent(api.voice_accent || cfg.voice_accent || "default");
      await this.loadVoices("gemini_live", api.voice_name || cfg.tts_voice);
      const rawPace = cfg.voice_pace !== undefined
        ? cfg.voice_pace
        : (api.voice_pace !== undefined
            ? api.voice_pace
            : (cfg.voice_playback_speed !== undefined
                ? cfg.voice_playback_speed
                : (api.voice_playback_speed !== undefined
                    ? api.voice_playback_speed
                    : (api.voice_speed !== undefined ? api.voice_speed : (cfg.tts_speed !== undefined ? cfg.tts_speed : "natural")))));
      const paceKey = typeof window.normalizeVoicePace === "function" ? window.normalizeVoicePace(rawPace, "natural") : "natural";
      const paceIdx = typeof window.voicePaceToIndex === "function" ? window.voicePaceToIndex(paceKey) : 1;
      const paceLabel = (window.VOICE_PACE_LABELS && window.VOICE_PACE_LABELS[paceKey]) || "Natural";
      const speedSlider = document.getElementById("input-tts-speed");
      if (speedSlider) speedSlider.value = String(paceIdx);
      const speedValDisplay = document.getElementById("voiceSpeedVal");
      if (speedValDisplay) speedValDisplay.innerText = paceLabel;
      this.updateVoiceLabels();
      if (vision.endpoint && document.getElementById("visionEndpointSelect")) {
        document.getElementById("visionEndpointSelect").value = vision.endpoint;
      }
      if (api.temperature !== undefined) {
        const tempVal = parseFloat(api.temperature).toFixed(2);
        const tempSlider = document.getElementById("temperatureSlider");
        if (tempSlider) tempSlider.value = api.temperature;
        const tempDisp = document.getElementById("tempValDisplay");
        if (tempDisp) tempDisp.innerText = tempVal;
        const telTempEl = document.getElementById("telTemp");
        if (telTempEl) telTempEl.innerText = tempVal;
      }
      if (api.system_instruction && document.getElementById("systemPromptInput")) {
        document.getElementById("systemPromptInput").value = api.system_instruction;
      }

      // Audio & Mode
      const activeAudioMode = (audio.mode || cfg.mode || "always_on").toLowerCase();
      const pttRadioEl = document.getElementById("modePTT") || document.querySelector("input[name='audioMode'][value='ptt']");
      const aoRadioEl = document.getElementById("modeAlwaysOn") || document.querySelector("input[name='audioMode'][value='always_on']");
      if (activeAudioMode === "ptt") {
        if (pttRadioEl) pttRadioEl.checked = true;
        if (aoRadioEl) aoRadioEl.checked = false;
      } else {
        if (aoRadioEl) aoRadioEl.checked = true;
        if (pttRadioEl) pttRadioEl.checked = false;
      }

      const resolvedAlwaysOnMode = cfg.always_on_mode || audio.always_on_mode || api.always_on_mode || (cfg.wake_word_enabled === false ? "always_on" : "wake_word");
      const aoRadio = document.querySelector(`input[name='alwaysOnMode'][value='${resolvedAlwaysOnMode}']`) || document.getElementById("alwaysOnModeWakeWord");
      if (aoRadio) aoRadio.checked = true;

      const resolvedPttType = audio.ptt_type || cfg.ptt_type || this.pttType || "hold";
      this.pttType = resolvedPttType;
      const pttRadio = document.querySelector(`input[name='pttType'][value='${resolvedPttType}']`) || document.getElementById("pttTypeHold");
      if (pttRadio) pttRadio.checked = true;

      const resolvedPttKey = audio.ptt_key || cfg.ptt_key || this.pttKey || "Space";
      this.pttKey = resolvedPttKey;

      const resolvedPttDisplay = audio.ptt_key_display || cfg.ptt_key_display || this.pttKeyDisplay || resolvedPttKey;
      this.pttKeyDisplay = resolvedPttDisplay;
      const disp = document.getElementById("pttKeybindDisplay");
      if (disp) disp.innerText = resolvedPttDisplay;

      if (audio.ptt_vk !== undefined) {
        this.pttVk = audio.ptt_vk;
      } else if (cfg.ptt_vk !== undefined) {
        this.pttVk = cfg.ptt_vk;
      }

      if (audio.ptt_modifiers !== undefined) {
        this.pttModifiers = audio.ptt_modifiers;
      } else if (cfg.ptt_modifiers !== undefined) {
        this.pttModifiers = cfg.ptt_modifiers;
      }
      this.pttControllerBinding = audio.ptt_controller_binding || "";
      this.pttControllerDisplay = audio.ptt_controller_display || (this.pttControllerBinding ? this.pttControllerBinding : "");
      const ctrlDisp = document.getElementById("pttControllerBindDisplay");
      if (ctrlDisp) ctrlDisp.innerText = this.pttControllerDisplay || "Not Set";
      this.updateAudioModeUI(activeAudioMode);
      const resolvedKillPhrase = cfg.kill_phrase || audio.safe_phrase || audio.kill_phrase || api.kill_phrase || `${this.agentName} stop`;
      const killInput = document.getElementById("input-kill-phrase");
      if (killInput) killInput.value = resolvedKillPhrase;
      const telSafe = document.getElementById("telSafePhrase");
      if (telSafe) telSafe.innerText = `"${resolvedKillPhrase}"`;

      if (audio.preferred_language && document.getElementById("preferredLanguageSelect")) {
        document.getElementById("preferredLanguageSelect").value = audio.preferred_language;
      }
      const resolvedSoftwareGate = audio.software_gate !== undefined ? audio.software_gate : (cfg.software_gate !== undefined ? cfg.software_gate : false);
      const swGateEl = document.getElementById("softwareGateCheck");
      if (swGateEl) {
        swGateEl.checked = Boolean(resolvedSoftwareGate);
      }

      // Trailing Silence Pause Duration (VAD)
      const silenceVal = cfg.vad_trailing_silence_ms || audio.vad_trailing_silence_ms || 1400;
      const vadSlider = document.getElementById("vadSilenceSlider");
      if (vadSlider) vadSlider.value = silenceVal;
      const vadVal = document.getElementById("vadSilenceValue");
      if (vadVal) vadVal.innerText = `${silenceVal} ms`;

      if (audio.voice_biometrics) {
        const bio = audio.voice_biometrics;
        if (bio.enabled !== undefined && document.getElementById("voiceBiometricsCheck")) {
          document.getElementById("voiceBiometricsCheck").checked = !!bio.enabled;
        }
        if (bio.threshold !== undefined && document.getElementById("bioThresholdSlider")) {
          document.getElementById("bioThresholdSlider").value = bio.threshold;
          const valDisplay = document.getElementById("bioThresholdVal");
          if (valDisplay) valDisplay.innerText = parseFloat(bio.threshold).toFixed(2);
        }
      }
      // Audio Devices
      const inSel = document.getElementById("inputDeviceSelect");
      if (inSel) {
        this.selectAudioDeviceOption(inSel, audio.input_device_index, audio.input_device_name);
      }
      const outSel = document.getElementById("outputDeviceSelect");
      if (outSel) {
        this.selectAudioDeviceOption(outSel, audio.output_device_index, audio.output_device_name);
      }

      // Vision
      const resolvedVisionEnabled = vision.enabled !== undefined ? vision.enabled : (cfg.vision_enabled !== undefined ? cfg.vision_enabled : false);
      const visEnabledEl = document.getElementById("visionEnabledCheck");
      if (visEnabledEl) {
        visEnabledEl.checked = Boolean(resolvedVisionEnabled);
        if (!visEnabledEl.dataset.wiredCostWarning) {
          visEnabledEl.dataset.wiredCostWarning = "1";
          const costModal = document.getElementById("modal-live-video-cost-warning");
          const closeBtn = document.getElementById("btn-close-live-video-cost-modal");
          const cancelBtn = document.getElementById("btn-cancel-live-video-cost");
          const confirmBtn = document.getElementById("btn-confirm-live-video-cost");

          const hideCostModal = () => {
            if (costModal) costModal.classList.add("hidden");
          };
          const cancelEnable = () => {
            visEnabledEl.checked = false;
            hideCostModal();
          };
          const confirmEnable = () => {
            visEnabledEl.checked = true;
            hideCostModal();
            this.scheduleAutoSave("Live vision enabled");
          };

          if (closeBtn) closeBtn.addEventListener("click", cancelEnable);
          if (cancelBtn) cancelBtn.addEventListener("click", cancelEnable);
          if (confirmBtn) confirmBtn.addEventListener("click", confirmEnable);
          if (costModal) {
            costModal.addEventListener("click", (ev) => {
              if (ev.target === costModal) cancelEnable();
            });
          }
          document.addEventListener("keydown", (ev) => {
            if (ev.key === "Escape" && costModal && !costModal.classList.contains("hidden")) {
              cancelEnable();
            }
          });

          visEnabledEl.addEventListener("change", () => {
            if (visEnabledEl.checked) {
              // Hold unchecked until user explicitly confirms the 10x API cost warning modal
              visEnabledEl.checked = false;
              if (costModal) {
                costModal.classList.remove("hidden");
              } else {
                const ok = window.confirm(
                  "High API Cost Warning: Enabling Continuous Live Video Stream will increase your Gemini API cost ~10-fold (60 frames/minute). On-demand vision works without this. Proceed?"
                );
                visEnabledEl.checked = Boolean(ok);
                if (ok) {
                  this.scheduleAutoSave("Live vision enabled");
                }
              }
            } else {
              this.scheduleAutoSave("Live vision disabled");
            }
          });
        }
      }
      if (vision.fps !== undefined && vision.fps !== null) {
        const fpsEl = document.getElementById("visionFps");
        if (fpsEl) fpsEl.value = parseFloat(vision.fps).toFixed(1);
      }
      if (vision.monitor && document.getElementById("monitorSelect")) {
        document.getElementById("monitorSelect").value = vision.monitor;
      }
      if (vision.endpoint && document.getElementById("visionEndpointSelect")) {
        document.getElementById("visionEndpointSelect").value = vision.endpoint;
      }

      // Security
      if (security.app_whitelist && document.getElementById("whitelistInput")) {
        document.getElementById("whitelistInput").value = security.app_whitelist.join(", ");
      }

      // Floating HUD Overlay & System Tray
      if (cfg.ui) {
        const overlayMode = cfg.ui.floating_overlay || "on_minimize";
        const overlaySel = document.getElementById("floatingOverlayMode");
        if (overlaySel) overlaySel.value = overlayMode;

        const trayCheck = document.getElementById("minimizeToTrayCheck");
        if (trayCheck) trayCheck.checked = (cfg.ui.minimize_to_tray !== false);

        const resolvedHudMode = cfg.ui?.hud_mode || cfg.hud_mode || this.hudMode || "normal";
        this.hudMode = resolvedHudMode;
        const hudModeSel = document.getElementById("defaultHudModeSelect");
        if (hudModeSel) hudModeSel.value = resolvedHudMode;

        // Dot Mode Position, Monitor, Size & 5 Custom Status Colors
        const dotPosSel = document.getElementById("dotPositionSelect");
        if (dotPosSel) dotPosSel.value = cfg.ui.dot_position || "top_right";

        const dotMonSel = document.getElementById("dotMonitorSelect");
        if (dotMonSel) {
          const targetMon = String(cfg.ui.dot_monitor || "auto");
          if (Array.from(dotMonSel.options).some(o => String(o.value) === targetMon)) {
            dotMonSel.value = targetMon;
          }
        }

        const dotSizeVal = Number(cfg.ui.dot_size || 22);
        const dotSlider = document.getElementById("dotSizeSlider");
        const dotSliderDisp = document.getElementById("dotSizeVal");
        if (dotSlider) dotSlider.value = String(dotSizeVal);
        if (dotSliderDisp) dotSliderDisp.innerText = `${dotSizeVal} px`;

        const desktopHudOpacityPct = Math.round(Number(cfg.ui.hud_opacity ?? 1.0) * 100);
        const desktopHudOpacitySlider = document.getElementById("desktopHudOpacitySlider");
        const desktopHudOpacityDisp = document.getElementById("desktopHudOpacityVal");
        if (desktopHudOpacitySlider) desktopHudOpacitySlider.value = String(desktopHudOpacityPct);
        if (desktopHudOpacityDisp) desktopHudOpacityDisp.innerText = `${desktopHudOpacityPct}%`;

        // Unified VR Overlay (OpenVR / SteamVR: Dot, Mini, Normal, Max) controls
        const fmtSignedM = (v) => `${v > 0 ? "+" : ""}${Number(v).toFixed(2)} m`;
        const vrHudEnabledChk = document.getElementById("vrHudEnabledCheck");
        if (vrHudEnabledChk) vrHudEnabledChk.checked = (cfg.ui.vr_hud_enabled !== false);

        const vrRuntimeSel = document.getElementById("vrRuntimeSelect");
        if (vrRuntimeSel) vrRuntimeSel.value = cfg.ui.vr_runtime || "auto";

        const vrHudAnchorSel = document.getElementById("vrHudAnchorSelect");
        if (vrHudAnchorSel) vrHudAnchorSel.value = cfg.ui.vr_hud_anchor || "cockpit";

        const vrHudDepthNum = Number(cfg.ui.vr_hud_depth ?? 1.25);
        const vrHudDepthSlider = document.getElementById("vrHudDepthSlider");
        const vrHudDepthDisp = document.getElementById("vrHudDepthVal");
        if (vrHudDepthSlider) vrHudDepthSlider.value = vrHudDepthNum.toFixed(2);
        if (vrHudDepthDisp) vrHudDepthDisp.innerText = `${vrHudDepthNum.toFixed(2)} m`;

        const vrHudScaleNum = Number(cfg.ui.vr_hud_scale ?? 1.0);
        const vrHudScaleSlider = document.getElementById("vrHudScaleSlider");
        const vrHudScaleDisp = document.getElementById("vrHudScaleVal");
        if (vrHudScaleSlider) vrHudScaleSlider.value = vrHudScaleNum.toFixed(2);
        if (vrHudScaleDisp) vrHudScaleDisp.innerText = `${vrHudScaleNum.toFixed(2)}x`;

        const vrOpacityPct = Math.round(Number(cfg.ui.vr_opacity ?? 0.95) * 100);
        const vrOpacitySlider = document.getElementById("vrHudOpacitySlider");
        const vrOpacityDisp = document.getElementById("vrHudOpacityVal");
        if (vrOpacitySlider) vrOpacitySlider.value = String(vrOpacityPct);
        if (vrOpacityDisp) vrOpacityDisp.innerText = `${vrOpacityPct}%`;

        const vrHudOffsetXNum = Number(cfg.ui.vr_hud_offset_x ?? 0.0);
        const vrHudOffsetXSlider = document.getElementById("vrHudOffsetXSlider");
        const vrHudOffsetXDisp = document.getElementById("vrHudOffsetXVal");
        if (vrHudOffsetXSlider) vrHudOffsetXSlider.value = vrHudOffsetXNum.toFixed(2);
        if (vrHudOffsetXDisp) vrHudOffsetXDisp.innerText = fmtSignedM(vrHudOffsetXNum);

        const vrHudOffsetYNum = Number(cfg.ui.vr_hud_offset_y ?? -0.12);
        const vrHudOffsetYSlider = document.getElementById("vrHudOffsetYSlider");
        const vrHudOffsetYDisp = document.getElementById("vrHudOffsetYVal");
        if (vrHudOffsetYSlider) vrHudOffsetYSlider.value = vrHudOffsetYNum.toFixed(2);
        if (vrHudOffsetYDisp) vrHudOffsetYDisp.innerText = fmtSignedM(vrHudOffsetYNum);

        const vrHudCurvPct = Math.round(Number(cfg.ui.vr_hud_curvature ?? 0.12) * 100);
        const vrHudCurvSlider = document.getElementById("vrHudCurvatureSlider");
        const vrHudCurvDisp = document.getElementById("vrHudCurvatureVal");
        if (vrHudCurvSlider) vrHudCurvSlider.value = String(vrHudCurvPct);
        if (vrHudCurvDisp) vrHudCurvDisp.innerText = `${vrHudCurvPct}%`;

        const fmtDeg = (v) => `${v > 0 ? "+" : ""}${Math.round(Number(v))}°`;
        const vrHudRollNum = Math.round(Number(cfg.ui.vr_hud_roll ?? 0));
        const vrHudRollSlider = document.getElementById("vrHudRollSlider");
        const vrHudRollDisp = document.getElementById("vrHudRollVal");
        if (vrHudRollSlider) vrHudRollSlider.value = String(vrHudRollNum);
        if (vrHudRollDisp) vrHudRollDisp.innerText = fmtDeg(vrHudRollNum);

        const vrHudYawNum = Math.round(Number(cfg.ui.vr_hud_yaw ?? 0));
        const vrHudYawSlider = document.getElementById("vrHudYawSlider");
        const vrHudYawDisp = document.getElementById("vrHudYawVal");
        if (vrHudYawSlider) vrHudYawSlider.value = String(vrHudYawNum);
        if (vrHudYawDisp) vrHudYawDisp.innerText = fmtDeg(vrHudYawNum);

        const vrHudPitchNum = Math.round(Number(cfg.ui.vr_hud_pitch ?? 0));
        const vrHudPitchSlider = document.getElementById("vrHudPitchSlider");
        const vrHudPitchDisp = document.getElementById("vrHudPitchVal");
        if (vrHudPitchSlider) vrHudPitchSlider.value = String(vrHudPitchNum);
        if (vrHudPitchDisp) vrHudPitchDisp.innerText = fmtDeg(vrHudPitchNum);

        const vrWristAutoHideChk = document.getElementById("vrWristAutoHideCheck");
        if (vrWristAutoHideChk) vrWristAutoHideChk.checked = (cfg.ui.vr_wrist_auto_hide !== false);

        const vrWristSmoothPct = Math.round(Number(cfg.ui.vr_wrist_smoothing ?? 0.60) * 100);
        const vrWristSmoothSlider = document.getElementById("vrWristSmoothingSlider");
        const vrWristSmoothDisp = document.getElementById("vrWristSmoothingVal");
        if (vrWristSmoothSlider) vrWristSmoothSlider.value = String(vrWristSmoothPct);
        if (vrWristSmoothDisp) vrWristSmoothDisp.innerText = `${vrWristSmoothPct}%`;

        const vrHmdSmoothPct = Math.round(Number(cfg.ui.vr_hmd_smoothing ?? 0.60) * 100);
        const vrHmdSmoothSlider = document.getElementById("vrHmdSmoothingSlider");
        const vrHmdSmoothDisp = document.getElementById("vrHmdSmoothingVal");
        if (vrHmdSmoothSlider) vrHmdSmoothSlider.value = String(vrHmdSmoothPct);
        if (vrHmdSmoothDisp) vrHmdSmoothDisp.innerText = `${vrHmdSmoothPct}%`;

        const vrStatusHint = document.getElementById("vrDotStatusHint");
        const btnToggleXrLayer = document.getElementById("btnToggleOpenXrLayer");
        const refreshVrStatusUi = () => {
          const statusFn = window.pywebview?.api?.get_vr_status || window.pywebview?.api?.get_vr_dot_status;
          if (!statusFn) return;
          statusFn().then((st) => {
            if (!st || !st.success) return;
            const xrTag = st.openxr_runtime_name && st.openxr_runtime_name !== "None"
              ? ` • System OpenXR: ${st.openxr_runtime_name}`
              : "";
            const layerTag = st.openxr_layer_installed
              ? (st.openxr_layer_registered ? " • OpenXR Layer: Enabled" : " • OpenXR Layer: Ready (Not Enabled)")
              : "";
            if (btnToggleXrLayer) {
              btnToggleXrLayer.dataset.registered = st.openxr_layer_registered ? "1" : "0";
              btnToggleXrLayer.innerText = st.openxr_layer_registered ? "DISABLE OPENXR LAYER" : "ENABLE OPENXR LAYER";
            }
            if (vrStatusHint) {
              if (st.connected) {
                const label = st.active_backend === "openxr" ? "OpenXR API Layer" : "OpenVR (SteamVR)";
                vrStatusHint.innerText = `Connected via ${label}${xrTag}${layerTag}`;
              } else if (!st.openvr_installed && !st.openxr_layer_installed) {
                vrStatusHint.innerText = `Install 'openvr' (SteamVR) or build OpenXR layer to enable VR overlays${xrTag}`;
              } else if (st.hmd_present) {
                vrStatusHint.innerText = `VR headset detected (ready)${xrTag}${layerTag}`;
              } else {
                vrStatusHint.innerText = `VR ready (auto-activates when SteamVR or an OpenXR game runs)${xrTag}${layerTag}`;
              }
            }
          }).catch(() => {});
        };
        refreshVrStatusUi();

        const defaultHudColors = {
          standby: "#8e9bb0",
          listening: "#00d2ff",
          thinking: "#bd00ff",
          executing: "#ff9f1c",
          speaking: "#06d6a0"
        };
        const savedColors = Object.assign({}, defaultHudColors, cfg.ui.hud_colors || {});
        const colorFieldMap = {
          standby: "hudColorStandby",
          listening: "hudColorListening",
          thinking: "hudColorThinking",
          executing: "hudColorExecuting",
          speaking: "hudColorSpeaking"
        };
        Object.entries(colorFieldMap).forEach(([k, elId]) => {
          const inp = document.getElementById(elId);
          if (inp) inp.value = savedColors[k] || defaultHudColors[k];
        });

        if (!this._dotHudControlsWired) {
          this._dotHudControlsWired = true;
          const collectHudColors = () => ({
            standby: document.getElementById("hudColorStandby")?.value || defaultHudColors.standby,
            listening: document.getElementById("hudColorListening")?.value || defaultHudColors.listening,
            thinking: document.getElementById("hudColorThinking")?.value || defaultHudColors.thinking,
            executing: document.getElementById("hudColorExecuting")?.value || defaultHudColors.executing,
            speaking: document.getElementById("hudColorSpeaking")?.value || defaultHudColors.speaking
          });
          let hudPreviewTimer = null;
          const pushHudPreview = () => {
            if (hudPreviewTimer) clearTimeout(hudPreviewTimer);
            hudPreviewTimer = setTimeout(() => {
              hudPreviewTimer = null;
              if (window.pywebview?.api?.preview_hud_settings) {
                const vrEnabled = document.getElementById("vrHudEnabledCheck") ? document.getElementById("vrHudEnabledCheck").checked : true;
                const vrAnchor = document.getElementById("vrHudAnchorSelect")?.value || "cockpit";
                const vrX = parseFloat(document.getElementById("vrHudOffsetXSlider")?.value || "0.0");
                const vrY = parseFloat(document.getElementById("vrHudOffsetYSlider")?.value || "-0.12");
                const vrDepth = parseFloat(document.getElementById("vrHudDepthSlider")?.value || "1.25");
                const vrScale = parseFloat(document.getElementById("vrHudScaleSlider")?.value || "1.0");
                const vrOpacity = parseInt(document.getElementById("vrHudOpacitySlider")?.value || "95", 10) / 100.0;
                const vrCurv = parseInt(document.getElementById("vrHudCurvatureSlider")?.value || "12", 10) / 100.0;
                const vrYaw = parseFloat(document.getElementById("vrHudYawSlider")?.value || "0");
                const vrPitch = parseFloat(document.getElementById("vrHudPitchSlider")?.value || "0");
                const vrRoll = parseFloat(document.getElementById("vrHudRollSlider")?.value || "0");
                const vrWristAutoHide = document.getElementById("vrWristAutoHideCheck") ? document.getElementById("vrWristAutoHideCheck").checked : true;
                const vrWristSmoothing = parseInt(document.getElementById("vrWristSmoothingSlider")?.value || "60", 10) / 100.0;
                const vrHmdSmoothing = parseInt(document.getElementById("vrHmdSmoothingSlider")?.value || "60", 10) / 100.0;
                const vrRuntime = document.getElementById("vrRuntimeSelect")?.value || "auto";
                const desktopHudOpacity = parseInt(document.getElementById("desktopHudOpacitySlider")?.value || "100", 10) / 100.0;
                window.pywebview.api.preview_hud_settings({
                  dot_size: parseInt(document.getElementById("dotSizeSlider")?.value || "22", 10),
                  hud_opacity: desktopHudOpacity,
                  dot_position: document.getElementById("dotPositionSelect")?.value || "top_right",
                  dot_monitor: document.getElementById("dotMonitorSelect")?.value || "auto",
                  vr_dot_enabled: vrEnabled,
                  vr_dot_anchor: vrAnchor,
                  vr_dot_x: vrX,
                  vr_dot_y: vrY,
                  vr_dot_depth: vrDepth,
                  vr_dot_scale: vrScale,
                  vr_hud_enabled: vrEnabled,
                  vr_hud_anchor: vrAnchor,
                  vr_hud_depth: vrDepth,
                  vr_hud_scale: vrScale,
                  vr_opacity: vrOpacity,
                  vr_hud_offset_x: vrX,
                  vr_hud_offset_y: vrY,
                  vr_hud_curvature: vrCurv,
                  vr_hud_yaw: vrYaw,
                  vr_hud_pitch: vrPitch,
                  vr_hud_roll: vrRoll,
                  vr_wrist_auto_hide: vrWristAutoHide,
                  vr_wrist_smoothing: vrWristSmoothing,
                  vr_hmd_smoothing: vrHmdSmoothing,
                  vr_runtime: vrRuntime,
                  hud_colors: collectHudColors()
                });
              }
            }, 70);
          };
          dotSlider?.addEventListener("input", () => {
            if (dotSliderDisp) dotSliderDisp.innerText = `${dotSlider.value} px`;
            pushHudPreview();
          });
          dotSlider?.addEventListener("change", () => this.scheduleAutoSave("HUD setting saved"));
          desktopHudOpacitySlider?.addEventListener("input", () => {
            if (desktopHudOpacityDisp) desktopHudOpacityDisp.innerText = `${desktopHudOpacitySlider.value}%`;
            pushHudPreview();
          });
          desktopHudOpacitySlider?.addEventListener("change", () => this.scheduleAutoSave("HUD setting saved"));
          dotPosSel?.addEventListener("change", () => {
            pushHudPreview();
            this.scheduleAutoSave("HUD setting saved");
          });
          dotMonSel?.addEventListener("change", () => {
            pushHudPreview();
            this.scheduleAutoSave("HUD setting saved");
          });
          vrHudEnabledChk?.addEventListener("change", () => {
            pushHudPreview();
            this.scheduleAutoSave("VR HUD setting saved");
          });
          vrRuntimeSel?.addEventListener("change", () => {
            pushHudPreview();
            this.scheduleAutoSave("VR runtime saved");
          });
          vrHudAnchorSel?.addEventListener("change", () => {
            pushHudPreview();
            this.scheduleAutoSave("VR anchor saved");
          });
          vrHudDepthSlider?.addEventListener("input", () => {
            if (vrHudDepthDisp) vrHudDepthDisp.innerText = `${parseFloat(vrHudDepthSlider.value).toFixed(2)} m`;
            pushHudPreview();
          });
          vrHudDepthSlider?.addEventListener("change", () => this.scheduleAutoSave("VR HUD saved"));
          vrHudScaleSlider?.addEventListener("input", () => {
            if (vrHudScaleDisp) vrHudScaleDisp.innerText = `${parseFloat(vrHudScaleSlider.value).toFixed(2)}x`;
            pushHudPreview();
          });
          vrHudScaleSlider?.addEventListener("change", () => this.scheduleAutoSave("VR HUD saved"));
          vrOpacitySlider?.addEventListener("input", () => {
            if (vrOpacityDisp) vrOpacityDisp.innerText = `${vrOpacitySlider.value}%`;
            pushHudPreview();
          });
          vrOpacitySlider?.addEventListener("change", () => this.scheduleAutoSave("VR HUD saved"));
          vrHudOffsetXSlider?.addEventListener("input", () => {
            if (vrHudOffsetXDisp) vrHudOffsetXDisp.innerText = fmtSignedM(parseFloat(vrHudOffsetXSlider.value));
            pushHudPreview();
          });
          vrHudOffsetXSlider?.addEventListener("change", () => this.scheduleAutoSave("VR HUD saved"));
          vrHudOffsetYSlider?.addEventListener("input", () => {
            if (vrHudOffsetYDisp) vrHudOffsetYDisp.innerText = fmtSignedM(parseFloat(vrHudOffsetYSlider.value));
            pushHudPreview();
          });
          vrHudOffsetYSlider?.addEventListener("change", () => this.scheduleAutoSave("VR HUD saved"));
          vrHudCurvSlider?.addEventListener("input", () => {
            if (vrHudCurvDisp) vrHudCurvDisp.innerText = `${vrHudCurvSlider.value}%`;
            pushHudPreview();
          });
          vrHudCurvSlider?.addEventListener("change", () => this.scheduleAutoSave("VR HUD saved"));
          vrHudRollSlider?.addEventListener("input", () => {
            if (vrHudRollDisp) vrHudRollDisp.innerText = fmtDeg(parseFloat(vrHudRollSlider.value));
            pushHudPreview();
          });
          vrHudRollSlider?.addEventListener("change", () => this.scheduleAutoSave("VR HUD saved"));
          vrHudYawSlider?.addEventListener("input", () => {
            if (vrHudYawDisp) vrHudYawDisp.innerText = fmtDeg(parseFloat(vrHudYawSlider.value));
            pushHudPreview();
          });
          vrHudYawSlider?.addEventListener("change", () => this.scheduleAutoSave("VR HUD saved"));
          vrHudPitchSlider?.addEventListener("input", () => {
            if (vrHudPitchDisp) vrHudPitchDisp.innerText = fmtDeg(parseFloat(vrHudPitchSlider.value));
            pushHudPreview();
          });
          vrHudPitchSlider?.addEventListener("change", () => this.scheduleAutoSave("VR HUD saved"));
          vrWristAutoHideChk?.addEventListener("change", () => {
            pushHudPreview();
            this.scheduleAutoSave("VR HUD saved");
          });
          vrWristSmoothSlider?.addEventListener("input", () => {
            if (vrWristSmoothDisp) vrWristSmoothDisp.innerText = `${vrWristSmoothSlider.value}%`;
            pushHudPreview();
          });
          vrWristSmoothSlider?.addEventListener("change", () => this.scheduleAutoSave("VR HUD saved"));
          vrHmdSmoothSlider?.addEventListener("input", () => {
            if (vrHmdSmoothDisp) vrHmdSmoothDisp.innerText = `${vrHmdSmoothSlider.value}%`;
            pushHudPreview();
          });
          vrHmdSmoothSlider?.addEventListener("change", () => this.scheduleAutoSave("VR HUD saved"));
          document.getElementById("btnToggleOpenXrLayer")?.addEventListener("click", () => {
            const btn = document.getElementById("btnToggleOpenXrLayer");
            const currentlyEnabled = btn?.dataset?.registered === "1";
            if (window.pywebview?.api?.set_openxr_layer_registered) {
              window.pywebview.api.set_openxr_layer_registered(!currentlyEnabled).then(() => {
                refreshVrStatusUi();
              }).catch(() => {});
            }
          });
          document.getElementById("btnRecenterVrHud")?.addEventListener("click", () => {
            if (window.pywebview?.api?.recenter_vr_hud) {
              window.pywebview.api.recenter_vr_hud().catch(() => {});
            }
          });
          document.getElementById("btnResetVrSettings")?.addEventListener("click", () => {
            if (vrHudEnabledChk) vrHudEnabledChk.checked = true;
            if (vrHudAnchorSel) vrHudAnchorSel.value = "cockpit";
            if (vrHudOffsetXSlider) vrHudOffsetXSlider.value = "0.00";
            if (vrHudOffsetXDisp) vrHudOffsetXDisp.innerText = "0.00 m";
            if (vrHudOffsetYSlider) vrHudOffsetYSlider.value = "-0.12";
            if (vrHudOffsetYDisp) vrHudOffsetYDisp.innerText = "-0.12 m";
            if (vrHudDepthSlider) vrHudDepthSlider.value = "1.25";
            if (vrHudDepthDisp) vrHudDepthDisp.innerText = "1.25 m";
            if (vrHudScaleSlider) vrHudScaleSlider.value = "1.00";
            if (vrHudScaleDisp) vrHudScaleDisp.innerText = "1.00x";
            if (vrOpacitySlider) vrOpacitySlider.value = "95";
            if (vrOpacityDisp) vrOpacityDisp.innerText = "95%";
            if (vrHudCurvSlider) vrHudCurvSlider.value = "12";
            if (vrHudCurvDisp) vrHudCurvDisp.innerText = "12%";
            if (vrHudRollSlider) vrHudRollSlider.value = "0";
            if (vrHudRollDisp) vrHudRollDisp.innerText = "0°";
            if (vrHudYawSlider) vrHudYawSlider.value = "0";
            if (vrHudYawDisp) vrHudYawDisp.innerText = "0°";
            if (vrHudPitchSlider) vrHudPitchSlider.value = "0";
            if (vrHudPitchDisp) vrHudPitchDisp.innerText = "0°";
            if (vrWristAutoHideChk) vrWristAutoHideChk.checked = true;
            if (vrWristSmoothSlider) vrWristSmoothSlider.value = "60";
            if (vrWristSmoothDisp) vrWristSmoothDisp.innerText = "60%";
            if (vrHmdSmoothSlider) vrHmdSmoothSlider.value = "60";
            if (vrHmdSmoothDisp) vrHmdSmoothDisp.innerText = "60%";
            if (vrRuntimeSel) vrRuntimeSel.value = "auto";
            if (window.pywebview?.api?.reset_vr_settings) {
              window.pywebview.api.reset_vr_settings().catch(() => {});
            }
            pushHudPreview();
            this.showSettingsToast("✓ VR defaults restored");
          });
          Object.values(colorFieldMap).forEach(elId => {
            const el = document.getElementById(elId);
            el?.addEventListener("input", pushHudPreview);
            el?.addEventListener("change", () => this.scheduleAutoSave("HUD colors saved"));
          });
          document.getElementById("btnResetHudColors")?.addEventListener("click", () => {
            Object.entries(colorFieldMap).forEach(([k, elId]) => {
              const inp = document.getElementById(elId);
              if (inp) inp.value = defaultHudColors[k];
            });
            pushHudPreview();
            this.scheduleAutoSave("HUD colors reset");
          });
        }

        const themePref = cfg.ui.theme || "system";
        const themeSel = document.getElementById("select-ui-theme");
        const tm = window.SolenethTheme;
        if (tm && typeof tm.initModal === "function") {
          tm.initModal(this);
        }
        if (themeSel) {
          if (tm && typeof tm.populateThemeDropdown === "function") {
            tm.populateThemeDropdown(themeSel, cfg.ui.custom_theme_presets || [], themePref);
          } else {
            themeSel.value = themePref;
          }
          if (!themeSel.dataset.wired) {
            themeSel.dataset.wired = "1";
            themeSel.addEventListener("change", () => {
              const prevResolved = this._lastResolvedThemeState;
              const nextPref = themeSel.value;
              if (!this.currentConfig.ui) this.currentConfig.ui = {};
              this.currentConfig.ui.theme = nextPref;
              if (nextPref === "custom") {
                const existingColors = this.currentConfig.ui.custom_theme?.colors;
                const hasCustomColors = existingColors && typeof existingColors === "object" && Object.keys(existingColors).length > 0;
                if (!hasCustomColors) {
                  const seedColors = prevResolved?.colors ? Object.assign({}, prevResolved.colors) : {};
                  const seedBase = prevResolved?.resolvedBase || "dark";
                  this.currentConfig.ui.custom_theme = { base: seedBase, colors: seedColors };
                  this.applyTheme("custom");
                  if (tm && typeof tm.openCustomizer === "function") {
                    tm.openCustomizer(this, { base: seedBase, colors: seedColors });
                  }
                  return;
                }
              }
              this.applyTheme(nextPref);
              this.scheduleAutoSave("Theme saved");
            });
          }
        }
        const btnCustomizeTheme = document.getElementById("btn-open-theme-customizer");
        if (btnCustomizeTheme && !btnCustomizeTheme.dataset.wired) {
          btnCustomizeTheme.dataset.wired = "1";
          btnCustomizeTheme.addEventListener("click", () => {
            if (window.SolenethTheme && typeof window.SolenethTheme.openCustomizer === "function") {
              window.SolenethTheme.openCustomizer(this);
            }
          });
        }
        this.applyTheme(themeSel?.value || themePref);

        const resolvedHudHotkey = cfg.ui?.hud_mode_hotkey || cfg.hud_mode_hotkey || this.hudModeKey || "Ctrl+Space";
        this.hudModeKey = resolvedHudHotkey;

        const resolvedHudDisplay = cfg.ui?.hud_mode_key_display || cfg.hud_mode_key_display || this.hudModeKeyDisplay || resolvedHudHotkey;
        this.hudModeKeyDisplay = resolvedHudDisplay;
        const disp = document.getElementById("hudModeKeybindDisplay");
        if (disp) disp.innerText = resolvedHudDisplay;

        if (cfg.ui?.hud_mode_vk !== undefined) {
          this.hudModeVk = cfg.ui.hud_mode_vk;
        } else if (cfg.hud_mode_vk !== undefined) {
          this.hudModeVk = cfg.hud_mode_vk;
        }

        if (cfg.ui?.hud_mode_modifiers) {
          this.hudModeModifiers = cfg.ui.hud_mode_modifiers;
        } else if (cfg.hud_mode_modifiers) {
          this.hudModeModifiers = cfg.hud_mode_modifiers;
        }

        const resolvedTabCycleDisplay = cfg.ui?.hud_tab_cycle_key_display || cfg.ui?.hud_tab_cycle_hotkey || "";
        this.syncHudTabCycleKeybindUI(resolvedTabCycleDisplay || "Not Set");
      }

      // Hardware Telemetry & Thermal Warnings
      const hwCfg = cfg.hardware_telemetry || {};
      const hwWarnCheck = document.getElementById("hwWarningsEnabledCheck");
      if (hwWarnCheck) {
        const warnEnabled = hwCfg.alerts_enabled !== undefined ? hwCfg.alerts_enabled : (hwCfg.verbal_warnings !== undefined ? hwCfg.verbal_warnings : true);
        hwWarnCheck.checked = Boolean(warnEnabled);
      }
      const cpuTempLimit = hwCfg.cpu_temp_alert_threshold_c !== undefined ? parseInt(hwCfg.cpu_temp_alert_threshold_c, 10) : 95;
      const cpuSlider = document.getElementById("cpuTempThresholdSlider");
      if (cpuSlider) cpuSlider.value = cpuTempLimit;
      const cpuValEl = document.getElementById("cpuTempThresholdVal");
      if (cpuValEl) cpuValEl.innerText = `${cpuTempLimit}°C`;

      const gpuTempLimit = hwCfg.gpu_temp_alert_threshold_c !== undefined ? parseInt(hwCfg.gpu_temp_alert_threshold_c, 10) : 85;
      const gpuSlider = document.getElementById("gpuTempThresholdSlider");
      if (gpuSlider) gpuSlider.value = gpuTempLimit;
      const gpuValEl = document.getElementById("gpuTempThresholdVal");
      if (gpuValEl) gpuValEl.innerText = `${gpuTempLimit}°C`;

      const vramLimit = hwCfg.vram_alert_threshold_pct !== undefined ? parseInt(hwCfg.vram_alert_threshold_pct, 10) : 95;
      const vramSlider = document.getElementById("vramThresholdSlider");
      if (vramSlider) vramSlider.value = vramLimit;
      const vramValEl = document.getElementById("vramThresholdVal");
      if (vramValEl) vramValEl.innerText = `${vramLimit}%`;

      const sustainedSec = hwCfg.alert_sustained_seconds !== undefined ? parseInt(hwCfg.alert_sustained_seconds, 10) : 15;
      const sustainedSlider = document.getElementById("hwSustainedDurationSlider");
      if (sustainedSlider) sustainedSlider.value = sustainedSec;
      const sustainedValEl = document.getElementById("hwSustainedDurationVal");
      if (sustainedValEl) sustainedValEl.innerText = `${sustainedSec}s`;

      // Application & Startup Behavior
      const bootStartupToggle = document.getElementById("toggle-boot-startup");
      if (bootStartupToggle) {
        bootStartupToggle.checked = Boolean(cfg.boot_on_startup);
      }
      const startMinimizedToggle = document.getElementById("toggle-start-minimized");
      if (startMinimizedToggle) {
        startMinimizedToggle.checked = Boolean(cfg.start_minimized);
      }
      const autoUpdateToggle = document.getElementById("toggle-auto-check-updates");
      if (autoUpdateToggle) {
        autoUpdateToggle.checked = cfg.auto_check_updates !== undefined ? Boolean(cfg.auto_check_updates) : true;
      }
      if (cfg.app_version) {
        const verLabel = `${cfg.app_channel || "Alpha"} v${cfg.app_version}`;
        const verEl = document.getElementById("appVersionDisplay");
        if (verEl) verEl.textContent = verLabel;
        const tagEl = document.getElementById("hudVersionTag");
        if (tagEl) tagEl.textContent = verLabel;
      }

      this.syncTrayLockForApiKey(Boolean(cfg?.api?.has_key));
      this.updateTelemetryDeviceLabels();
      return true;

    } catch (e) {
      console.error("Failed to load config:", e);
      return false;
    } finally {
      this._isConfigLoading = wasLoading;
    }
  },

  updateTelemetryDeviceLabels: function() {
    const formatOpt = (sel) => {
      if (!sel || !sel.selectedOptions || sel.selectedOptions.length === 0) return "";
      const opt = sel.selectedOptions[0];
      if (sel.value === this.FOLLOW_DEFAULT_VAL) {
        const active = opt.dataset.activeDeviceName;
        return active ? `${active} (Windows Default)` : this.FOLLOW_DEFAULT_NAME;
      }
      return opt.text;
    };
    const inSel = document.getElementById("inputDeviceSelect");
    const outSel = document.getElementById("outputDeviceSelect");
    if (inSel && inSel.selectedOptions && inSel.selectedOptions.length > 0) {
      const telMic = document.getElementById("telMicName");
      if (telMic) telMic.innerText = formatOpt(inSel);
    }
    if (outSel && outSel.selectedOptions && outSel.selectedOptions.length > 0) {
      const telSpk = document.getElementById("telSpeakerName");
      if (telSpk) telSpk.innerText = formatOpt(outSel);
    }
  },

  // =========================================================================
  // Saving Settings
  // =========================================================================
  saveSettings: async function(silent = false, options = {}) {
    if (this._isConfigLoading) {
      for (let i = 0; i < 20 && this._isConfigLoading; i++) {
        await new Promise(r => setTimeout(r, 100));
      }
    }
    if (!this._isConfigLoaded) {
      console.warn("Skipping saveSettings because config is not fully loaded yet.");
      return false;
    }
    if (this._isSaving) {
      for (let i = 0; i < 20 && this._isSaving; i++) {
        await new Promise(r => setTimeout(r, 100));
      }
    }
    this._isSaving = true;
    if (!window.pywebview || !window.pywebview.api) {
      this._isSaving = false;
      return false;
    }
    const skipReload = Boolean(options && options.skipReload);
    const toastLabel = options && options.toastLabel ? String(options.toastLabel) : null;
    const saveMsg = document.getElementById("saveStatusMsg");
    const topSaveMsg = document.getElementById("topSaveStatusMsg");
    const updateSaveStatus = (msg) => {
      if (!silent) {
        if (saveMsg) saveMsg.innerText = msg;
        if (topSaveMsg) topSaveMsg.innerText = msg;
      }
    };
    updateSaveStatus("Encrypting & saving...");

    try {
      const mode = document.querySelector("input[name='audioMode']:checked")?.value || this.currentConfig?.audio?.mode || this.currentConfig?.mode || "always_on";
      const alwaysOnMode = document.querySelector("input[name='alwaysOnMode']:checked")?.value || this.currentConfig?.audio?.always_on_mode || this.currentConfig?.always_on_mode || "wake_word";
      const wakeWordEnabled = (alwaysOnMode !== "always_on");
      const inSel = document.getElementById("inputDeviceSelect");
      const outSel = document.getElementById("outputDeviceSelect");

      const rawKey = document.getElementById("apiKeyInput") ? document.getElementById("apiKeyInput").value.trim() : "";
      const newKey = (rawKey.includes("***") || rawKey.includes("••••")) ? "" : rawKey;
      const agentName = document.getElementById("input-agent-name")?.value.trim() || this.agentName || this.currentConfig?.agent_name || "Soleneth";
      const wakePhrase = (document.getElementById("input-wake-phrase")?.value || document.getElementById("audio-wake-phrase-input")?.value || "").trim() || this.currentConfig?.wake_phrase || `Hey ${agentName}`;
      const sleepPhrase = (document.getElementById("input-sleep-phrase")?.value || document.getElementById("audio-sleep-phrase-input")?.value || "").trim() || this.currentConfig?.sleep_phrase || `${agentName} stop listening`;
      const killPhrase = document.getElementById("input-kill-phrase")?.value.trim() || this.currentConfig?.kill_phrase || `${agentName} stop`;

      const whitelistRaw = document.getElementById("whitelistInput") ? document.getElementById("whitelistInput").value : "";
      let whitelist = whitelistRaw.split(",").map(s => s.trim()).filter(Boolean);
      if (whitelist.length === 0 && this.currentConfig && this.currentConfig.security && Array.isArray(this.currentConfig.security.app_whitelist)) {
        whitelist = this.currentConfig.security.app_whitelist;
      }

      const voiceName = document.getElementById("select-output-voice")?.value || this.currentConfig?.tts_voice || "Achernar";

      const vadSilenceMs = parseInt(document.getElementById("vadSilenceSlider")?.value || (this.currentConfig?.vad_trailing_silence_ms || "1400"), 10);
      const voicePaceVal = typeof window.getVoicePaceFromUI === "function" ? window.getVoicePaceFromUI(this.currentConfig) : "natural";
      const voiceAccentVal = this.getSelectedVoiceAccent();

      const sttModelVal = (document.getElementById("stt_endpoint") || document.getElementById("sttSelect") || document.getElementById("select-stt-model"))?.value || this.currentConfig?.stt_endpoint || "gemini_live_audio";
      const ttsModelVal = "gemini_live";
      const tierEndpoints = typeof readTierEndpointsFromUI === "function"
        ? readTierEndpointsFromUI(this.currentConfig)
        : {
            primaryModelVal: (document.getElementById("select-primary-model") || document.getElementById("modelSelect") || document.querySelector('select[name="primary_model_endpoint"]'))?.value || this.currentConfig?.primary_model_endpoint || "gemini-live-1",
            moderateModelVal: this.currentConfig?.tier2_moderate_model || "gemini-helium:medium",
            modLevel: this.currentConfig?.tier2_moderate_level || "medium",
            heavyModelVal: this.currentConfig?.tier3_heavy_model || this.currentConfig?.tier2_heavy_model || "gemini-4-neon:high",
            heavyLevel: this.currentConfig?.tier3_thinking_level || this.currentConfig?.tier2_thinking_level || "high",
            ttrpgModelVal: this.currentConfig?.ttrpg_model_endpoint || "gemini-helium:medium",
            ttrpgLevel: this.currentConfig?.ttrpg_thinking_level || "medium"
          };
      const primaryModelVal = tierEndpoints.primaryModelVal;
      const moderateModelVal = tierEndpoints.moderateModelVal;
      const heavyModelVal = tierEndpoints.heavyModelVal;
      const ttrpgModelVal = tierEndpoints.ttrpgModelVal || this.currentConfig?.ttrpg_model_endpoint || "gemini-helium:medium";

      const readAudioSel = (sel, fallbackIdx, fallbackName) => {
        if (!sel || !sel.value || sel.value === "-1") {
          return { idx: fallbackIdx ?? null, name: fallbackName || "" };
        }
        if (sel.value === this.FOLLOW_DEFAULT_VAL) {
          return { idx: -1, name: this.FOLLOW_DEFAULT_NAME };
        }
        const parsed = parseInt(sel.value, 10);
        const opt = sel.selectedOptions?.[0];
        return {
          idx: Number.isFinite(parsed) ? parsed : (fallbackIdx ?? null),
          name: opt ? (opt.dataset.deviceName || opt.text || "") : (fallbackName || "")
        };
      };
      const inDevPicked = readAudioSel(inSel, this.currentConfig?.audio?.input_device_index, this.currentConfig?.audio?.input_device_name);
      const outDevPicked = readAudioSel(outSel, this.currentConfig?.audio?.output_device_index, this.currentConfig?.audio?.output_device_name);
      const inIdx = inDevPicked.idx;
      const inName = inDevPicked.name;
      const outIdx = outDevPicked.idx;
      const outName = outDevPicked.name;

      const payload = {
        mode: mode,
        ptt_type: document.querySelector("input[name='pttType']:checked")?.value || this.pttType || this.currentConfig?.audio?.ptt_type || "hold",
        ptt_key: this.pttKey || this.currentConfig?.audio?.ptt_key || "Space",
        ptt_key_display: this.pttKeyDisplay || this.currentConfig?.audio?.ptt_key_display || "Space",
        ptt_vk: this.pttVk !== undefined ? this.pttVk : (this.currentConfig?.audio?.ptt_vk ?? 32),
        ptt_modifiers: this.pttModifiers || this.currentConfig?.audio?.ptt_modifiers || [],
        ptt_controller_binding: this.pttControllerBinding !== undefined ? this.pttControllerBinding : (this.currentConfig?.audio?.ptt_controller_binding || ""),
        ptt_controller_display: this.pttControllerDisplay !== undefined ? this.pttControllerDisplay : (this.currentConfig?.audio?.ptt_controller_display || ""),
        hud_mode: document.getElementById("defaultHudModeSelect")?.value || this.hudMode || this.currentConfig?.ui?.hud_mode || "normal",
        agent_name: agentName,
        wake_phrase: wakePhrase,
        sleep_phrase: sleepPhrase,
        stop_listening_phrase: sleepPhrase,
        kill_phrase: killPhrase,
        always_on_mode: alwaysOnMode,
        tts_endpoint: ttsModelVal,
        tts_model_endpoint: ttsModelVal,
        stt_endpoint: sttModelVal,
        stt_model_endpoint: sttModelVal,
        primary_model_endpoint: primaryModelVal,
        tier1_fast_model: primaryModelVal,
        tier2_moderate_model: moderateModelVal,
        tier2_moderate_level: tierEndpoints.modLevel,
        tier3_heavy_model: heavyModelVal,
        tier2_heavy_model: heavyModelVal,
        tier3_thinking_level: tierEndpoints.heavyLevel,
        tier2_thinking_level: tierEndpoints.heavyLevel,
        image_model_endpoint: tierEndpoints.imageModelVal || this.currentConfig?.image_model_endpoint || "gemini-nano-banana-3",
        image_resolution: tierEndpoints.imageResolution || this.currentConfig?.image_resolution || "1K",
        chat_images_enabled: tierEndpoints.chatImagesEnabled !== undefined ? Boolean(tierEndpoints.chatImagesEnabled) : Boolean(this.currentConfig?.chat_images_enabled ?? false),
        doc_images_enabled: tierEndpoints.docImagesEnabled !== undefined ? Boolean(tierEndpoints.docImagesEnabled) : Boolean(this.currentConfig?.doc_images_enabled ?? true),
        max_doc_images: tierEndpoints.maxDocImages ?? this.currentConfig?.max_doc_images ?? 3,
        max_pptx_images: tierEndpoints.maxPptxImages ?? this.currentConfig?.max_pptx_images ?? 5,
        ttrpg_model_endpoint: ttrpgModelVal,
        ttrpg_thinking_level: tierEndpoints.ttrpgLevel || "medium",
        tts_voice: voiceName,
        voice_pace: voicePaceVal,
        voice_accent: voiceAccentVal,
        wake_word_enabled: wakeWordEnabled,
        idle_timeout_seconds: this.currentConfig?.idle_timeout_seconds !== undefined ? this.currentConfig.idle_timeout_seconds : 8.0,
        vad_trailing_silence_ms: vadSilenceMs,
        software_gate: document.getElementById("softwareGateCheck") ? document.getElementById("softwareGateCheck").checked : (this.currentConfig?.audio?.software_gate ?? false),
        api: {
          new_api_key: newKey,
          agent_name: agentName,
          wake_phrase: wakePhrase,
          sleep_phrase: sleepPhrase,
          kill_phrase: killPhrase,
          always_on_mode: alwaysOnMode,
          voice_name: voiceName,
          voice_accent: voiceAccentVal,
          voice_pace: voicePaceVal,
          model_id: primaryModelVal,
          pipeline_mode: primaryModelVal.includes("live") ? "live" : "modular",
          moderate_model_id: moderateModelVal,
          stt_model_id: sttModelVal,
          tts_model_id: ttsModelVal,
          live_model_id: primaryModelVal.includes("live") ? primaryModelVal : "gemini-live-1",
          stt_endpoint: sttModelVal,
          tts_endpoint: ttsModelVal,
          pro_model_id: heavyModelVal,
          tier2_moderate_level: tierEndpoints.modLevel,
          tier2_thinking_level: tierEndpoints.heavyLevel,
          tier3_thinking_level: tierEndpoints.heavyLevel,
          image_model_id: tierEndpoints.imageModelVal || this.currentConfig?.api?.image_model_id || "gemini-nano-banana-3",
          image_resolution: tierEndpoints.imageResolution || this.currentConfig?.api?.image_resolution || "1K",
          chat_images_enabled: tierEndpoints.chatImagesEnabled !== undefined ? Boolean(tierEndpoints.chatImagesEnabled) : Boolean(this.currentConfig?.api?.chat_images_enabled ?? false),
          doc_images_enabled: tierEndpoints.docImagesEnabled !== undefined ? Boolean(tierEndpoints.docImagesEnabled) : Boolean(this.currentConfig?.api?.doc_images_enabled ?? true),
          max_doc_images: tierEndpoints.maxDocImages ?? this.currentConfig?.api?.max_doc_images ?? 3,
          max_pptx_images: tierEndpoints.maxPptxImages ?? this.currentConfig?.api?.max_pptx_images ?? 5,
          ttrpg_model_id: ttrpgModelVal,
          ttrpg_thinking_level: tierEndpoints.ttrpgLevel || "medium",
          temperature: document.getElementById("temperatureSlider") ? parseFloat(document.getElementById("temperatureSlider").value) : (this.currentConfig?.api?.temperature ?? 0.7),
          system_instruction: document.getElementById("systemPromptInput") ? document.getElementById("systemPromptInput").value : (this.currentConfig?.api?.system_instruction || "")
        },
        audio: {
          vad_trailing_silence_ms: vadSilenceMs,
          preferred_language: document.getElementById("preferredLanguageSelect")?.value || this.currentConfig?.audio?.preferred_language || "en-US",
          voice_biometrics: {
            enabled: document.getElementById("voiceBiometricsCheck") ? document.getElementById("voiceBiometricsCheck").checked : (this.currentConfig?.audio?.voice_biometrics?.enabled ?? false),
            threshold: document.getElementById("bioThresholdSlider") ? parseFloat(document.getElementById("bioThresholdSlider").value || "0.40") : (this.currentConfig?.audio?.voice_biometrics?.threshold ?? 0.40)
          },
          mode: mode,
          always_on_mode: alwaysOnMode,
          ptt_type: document.querySelector("input[name='pttType']:checked")?.value || this.pttType || this.currentConfig?.audio?.ptt_type || "hold",
          ptt_key: this.pttKey || this.currentConfig?.audio?.ptt_key || "Space",
          ptt_key_display: this.pttKeyDisplay || this.currentConfig?.audio?.ptt_key_display || "Space",
          ptt_vk: this.pttVk !== undefined ? this.pttVk : (this.currentConfig?.audio?.ptt_vk ?? 32),
          ptt_modifiers: this.pttModifiers || this.currentConfig?.audio?.ptt_modifiers || [],
          wake_phrase: wakePhrase,
          sleep_phrase: sleepPhrase,
          stop_listening_phrase: sleepPhrase,
          safe_phrase: killPhrase,
          kill_phrase: killPhrase,
          wake_word_enabled: wakeWordEnabled,
          idle_timeout_seconds: this.currentConfig?.idle_timeout_seconds !== undefined ? this.currentConfig.idle_timeout_seconds : 8.0,
          software_gate: document.getElementById("softwareGateCheck") ? document.getElementById("softwareGateCheck").checked : (this.currentConfig?.audio?.software_gate ?? false),
          input_device_index: inIdx,
          input_device_name: inName,
          output_device_index: outIdx,
          output_device_name: outName,
          input_sample_rate: 16000,
          output_sample_rate: 24000
        },
        vision: {
          enabled: document.getElementById("visionEnabledCheck") ? document.getElementById("visionEnabledCheck").checked : (this.currentConfig?.vision?.enabled ?? false),
          fps: document.getElementById("visionFps") ? (parseFloat(document.getElementById("visionFps").value) || 1.0) : (this.currentConfig?.vision?.fps ?? 1.0),
          monitor: document.getElementById("monitorSelect")?.value || this.currentConfig?.vision?.monitor || "auto",
          endpoint: document.getElementById("visionEndpointSelect")?.value || this.currentConfig?.vision?.endpoint || "gemini-3.8-flash-snapshot",
          resolution: this.currentConfig?.vision?.resolution || [768, 768],
          jpeg_quality: this.currentConfig?.vision?.jpeg_quality || 70
        },
        security: {
          app_whitelist: whitelist,
          require_verbal_confirmation: true
        },
        ui: {
          theme: document.getElementById("select-ui-theme")?.value || this.currentConfig?.ui?.theme || "system",
          custom_theme: this.currentConfig?.ui?.custom_theme || { base: "auto", colors: {} },
          custom_theme_presets: Array.isArray(this.currentConfig?.ui?.custom_theme_presets) ? this.currentConfig.ui.custom_theme_presets : [],
          floating_overlay: document.getElementById("floatingOverlayMode")?.value || this.currentConfig?.ui?.floating_overlay || "on_minimize",
          minimize_to_tray: document.getElementById("minimizeToTrayCheck") ? document.getElementById("minimizeToTrayCheck").checked : (this.currentConfig?.ui?.minimize_to_tray ?? true),
          hud_mode: document.getElementById("defaultHudModeSelect")?.value || this.hudMode || this.currentConfig?.ui?.hud_mode || "normal",
          dot_size: document.getElementById("dotSizeSlider") ? parseInt(document.getElementById("dotSizeSlider").value, 10) : (this.currentConfig?.ui?.dot_size ?? 22),
          hud_opacity: document.getElementById("desktopHudOpacitySlider") ? (parseInt(document.getElementById("desktopHudOpacitySlider").value, 10) / 100.0) : (this.currentConfig?.ui?.hud_opacity ?? 1.0),
          dot_position: document.getElementById("dotPositionSelect")?.value || this.currentConfig?.ui?.dot_position || "top_right",
          dot_monitor: document.getElementById("dotMonitorSelect")?.value || this.currentConfig?.ui?.dot_monitor || "auto",
          vr_dot_enabled: document.getElementById("vrHudEnabledCheck") ? document.getElementById("vrHudEnabledCheck").checked : (this.currentConfig?.ui?.vr_hud_enabled ?? true),
          vr_dot_anchor: document.getElementById("vrHudAnchorSelect")?.value || this.currentConfig?.ui?.vr_hud_anchor || "cockpit",
          vr_dot_x: document.getElementById("vrHudOffsetXSlider") ? parseFloat(document.getElementById("vrHudOffsetXSlider").value) : (this.currentConfig?.ui?.vr_hud_offset_x ?? 0.0),
          vr_dot_y: document.getElementById("vrHudOffsetYSlider") ? parseFloat(document.getElementById("vrHudOffsetYSlider").value) : (this.currentConfig?.ui?.vr_hud_offset_y ?? -0.12),
          vr_dot_depth: document.getElementById("vrHudDepthSlider") ? parseFloat(document.getElementById("vrHudDepthSlider").value) : (this.currentConfig?.ui?.vr_hud_depth ?? 1.25),
          vr_dot_scale: document.getElementById("vrHudScaleSlider") ? parseFloat(document.getElementById("vrHudScaleSlider").value) : (this.currentConfig?.ui?.vr_hud_scale ?? 1.0),
          vr_hud_enabled: document.getElementById("vrHudEnabledCheck") ? document.getElementById("vrHudEnabledCheck").checked : (this.currentConfig?.ui?.vr_hud_enabled ?? true),
          vr_hud_anchor: document.getElementById("vrHudAnchorSelect")?.value || this.currentConfig?.ui?.vr_hud_anchor || "cockpit",
          vr_hud_depth: document.getElementById("vrHudDepthSlider") ? parseFloat(document.getElementById("vrHudDepthSlider").value) : (this.currentConfig?.ui?.vr_hud_depth ?? 1.25),
          vr_hud_scale: document.getElementById("vrHudScaleSlider") ? parseFloat(document.getElementById("vrHudScaleSlider").value) : (this.currentConfig?.ui?.vr_hud_scale ?? 1.0),
          vr_opacity: document.getElementById("vrHudOpacitySlider") ? (parseInt(document.getElementById("vrHudOpacitySlider").value, 10) / 100.0) : (this.currentConfig?.ui?.vr_opacity ?? 0.95),
          vr_hud_offset_x: document.getElementById("vrHudOffsetXSlider") ? parseFloat(document.getElementById("vrHudOffsetXSlider").value) : (this.currentConfig?.ui?.vr_hud_offset_x ?? 0.0),
          vr_hud_offset_y: document.getElementById("vrHudOffsetYSlider") ? parseFloat(document.getElementById("vrHudOffsetYSlider").value) : (this.currentConfig?.ui?.vr_hud_offset_y ?? -0.12),
          vr_hud_curvature: document.getElementById("vrHudCurvatureSlider") ? (parseInt(document.getElementById("vrHudCurvatureSlider").value, 10) / 100.0) : (this.currentConfig?.ui?.vr_hud_curvature ?? 0.12),
          vr_hud_yaw: document.getElementById("vrHudYawSlider") ? parseFloat(document.getElementById("vrHudYawSlider").value) : (this.currentConfig?.ui?.vr_hud_yaw ?? 0.0),
          vr_hud_pitch: document.getElementById("vrHudPitchSlider") ? parseFloat(document.getElementById("vrHudPitchSlider").value) : (this.currentConfig?.ui?.vr_hud_pitch ?? 0.0),
          vr_hud_roll: document.getElementById("vrHudRollSlider") ? parseFloat(document.getElementById("vrHudRollSlider").value) : (this.currentConfig?.ui?.vr_hud_roll ?? 0.0),
          vr_wrist_auto_hide: document.getElementById("vrWristAutoHideCheck") ? document.getElementById("vrWristAutoHideCheck").checked : (this.currentConfig?.ui?.vr_wrist_auto_hide ?? true),
          vr_wrist_smoothing: document.getElementById("vrWristSmoothingSlider") ? (parseInt(document.getElementById("vrWristSmoothingSlider").value, 10) / 100.0) : (this.currentConfig?.ui?.vr_wrist_smoothing ?? 0.60),
          vr_hmd_smoothing: document.getElementById("vrHmdSmoothingSlider") ? (parseInt(document.getElementById("vrHmdSmoothingSlider").value, 10) / 100.0) : (this.currentConfig?.ui?.vr_hmd_smoothing ?? 0.60),
          vr_runtime: document.getElementById("vrRuntimeSelect")?.value || this.currentConfig?.ui?.vr_runtime || "auto",
          hud_colors: {
            standby: document.getElementById("hudColorStandby")?.value || this.currentConfig?.ui?.hud_colors?.standby || "#8e9bb0",
            listening: document.getElementById("hudColorListening")?.value || this.currentConfig?.ui?.hud_colors?.listening || "#00d2ff",
            thinking: document.getElementById("hudColorThinking")?.value || this.currentConfig?.ui?.hud_colors?.thinking || "#bd00ff",
            executing: document.getElementById("hudColorExecuting")?.value || this.currentConfig?.ui?.hud_colors?.executing || "#ff9f1c",
            speaking: document.getElementById("hudColorSpeaking")?.value || this.currentConfig?.ui?.hud_colors?.speaking || "#06d6a0"
          },
          hud_mode_hotkey: this.hudModeKey || this.currentConfig?.ui?.hud_mode_hotkey || "Ctrl+Space",
          hud_mode_key_display: this.hudModeKeyDisplay || this.currentConfig?.ui?.hud_mode_key_display || "Ctrl+Space",
          hud_mode_vk: this.hudModeVk !== undefined ? this.hudModeVk : (this.currentConfig?.ui?.hud_mode_vk ?? 32),
          hud_mode_modifiers: this.hudModeModifiers || this.currentConfig?.ui?.hud_mode_modifiers || ["Control"]
        },
        hardware_telemetry: {
          enabled: true,
          alerts_enabled: document.getElementById("hwWarningsEnabledCheck") ? document.getElementById("hwWarningsEnabledCheck").checked : (this.currentConfig?.hardware_telemetry?.alerts_enabled ?? true),
          verbal_warnings: document.getElementById("hwWarningsEnabledCheck") ? document.getElementById("hwWarningsEnabledCheck").checked : (this.currentConfig?.hardware_telemetry?.verbal_warnings ?? true),
          cpu_temp_alert_threshold_c: document.getElementById("cpuTempThresholdSlider") ? parseInt(document.getElementById("cpuTempThresholdSlider").value, 10) : (this.currentConfig?.hardware_telemetry?.cpu_temp_alert_threshold_c ?? 95),
          gpu_temp_alert_threshold_c: document.getElementById("gpuTempThresholdSlider") ? parseInt(document.getElementById("gpuTempThresholdSlider").value, 10) : (this.currentConfig?.hardware_telemetry?.gpu_temp_alert_threshold_c ?? 85),
          vram_alert_threshold_pct: document.getElementById("vramThresholdSlider") ? parseInt(document.getElementById("vramThresholdSlider").value, 10) : (this.currentConfig?.hardware_telemetry?.vram_alert_threshold_pct ?? 95),
          alert_sustained_seconds: document.getElementById("hwSustainedDurationSlider") ? parseInt(document.getElementById("hwSustainedDurationSlider").value, 10) : (this.currentConfig?.hardware_telemetry?.alert_sustained_seconds ?? 15)
        },
        primary_model_endpoint: primaryModelVal,
        tier2_heavy_model: heavyModelVal,
        boot_on_startup: document.getElementById("toggle-boot-startup") ? document.getElementById("toggle-boot-startup").checked : Boolean(this.currentConfig?.boot_on_startup),
        start_minimized: document.getElementById("toggle-start-minimized") ? document.getElementById("toggle-start-minimized").checked : Boolean(this.currentConfig?.start_minimized),
        auto_check_updates: document.getElementById("toggle-auto-check-updates") ? document.getElementById("toggle-auto-check-updates").checked : (this.currentConfig?.auto_check_updates ?? true)
      };

      const res = await window.pywebview.api.save_config(payload);
      if (res.success) {
        if (this.currentConfig && typeof this.currentConfig === "object") {
          Object.assign(this.currentConfig, {
            mode: payload.mode,
            ptt_type: payload.ptt_type,
            ptt_key: payload.ptt_key,
            ptt_key_display: payload.ptt_key_display,
            ptt_vk: payload.ptt_vk,
            ptt_modifiers: payload.ptt_modifiers,
            agent_name: payload.agent_name,
            wake_phrase: payload.wake_phrase,
            sleep_phrase: payload.sleep_phrase,
            kill_phrase: payload.kill_phrase,
            always_on_mode: payload.always_on_mode,
            tts_voice: payload.tts_voice,
            voice_pace: payload.voice_pace,
            voice_accent: payload.voice_accent,
            wake_word_enabled: payload.wake_word_enabled,
            vad_trailing_silence_ms: payload.vad_trailing_silence_ms,
            software_gate: payload.software_gate,
            primary_model_endpoint: payload.primary_model_endpoint,
            tier1_fast_model: payload.tier1_fast_model,
            tier2_moderate_model: payload.tier2_moderate_model,
            tier2_moderate_level: payload.tier2_moderate_level,
            tier3_heavy_model: payload.tier3_heavy_model,
            tier2_heavy_model: payload.tier2_heavy_model,
            tier3_thinking_level: payload.tier3_thinking_level,
            tier2_thinking_level: payload.tier2_thinking_level,
            ttrpg_model_endpoint: payload.ttrpg_model_endpoint,
            ttrpg_thinking_level: payload.ttrpg_thinking_level,
            stt_endpoint: payload.stt_endpoint,
            stt_model_endpoint: payload.stt_model_endpoint,
            boot_on_startup: payload.boot_on_startup,
            start_minimized: payload.start_minimized,
            auto_check_updates: payload.auto_check_updates,
          });
          this.currentConfig.api = Object.assign({}, this.currentConfig.api || {}, payload.api);
          delete this.currentConfig.api.new_api_key;
          this.currentConfig.audio = Object.assign({}, this.currentConfig.audio || {}, payload.audio);
          this.currentConfig.vision = Object.assign({}, this.currentConfig.vision || {}, payload.vision);
          this.currentConfig.ui = Object.assign({}, this.currentConfig.ui || {}, payload.ui);
          this.currentConfig.hardware_telemetry = Object.assign({}, this.currentConfig.hardware_telemetry || {}, payload.hardware_telemetry);
        }

        if (!skipReload) {
          const keyEl = document.getElementById("apiKeyInput");
          if (keyEl && (newKey || keyEl.dataset.stored === "true" || keyEl.dataset.hadKey === "true" || this.currentConfig?.api?.has_key)) {
            keyEl.value = "********************************";
            keyEl.dataset.stored = "true";
            keyEl.dataset.hadKey = "true";
          }
          await this.loadConfig();
        }

        const toastText = toastLabel ? (toastLabel.startsWith("✓") ? toastLabel : `✓ ${toastLabel}`) : "✓ Settings saved";
        this.showSettingsToast(toastText);
        if (!silent) {
          updateSaveStatus("✓ Settings Saved (DPAPI Encrypted)");
          setTimeout(() => {
            if (saveMsg) saveMsg.innerText = "✓ All settings save automatically on change";
          }, 3000);
        }

        // Dynamically reflect floating overlay & mode setting change
        const overlayMode = payload.ui.floating_overlay;
        if (overlayMode === "always") {
          await window.pywebview.api.set_mode(payload.ui.hud_mode);
          window.pywebview.api.show_overlay();
        } else if (overlayMode === "disabled") {
          window.pywebview.api.hide_overlay();
        } else if (payload.ui.hud_mode) {
          window.pywebview.api.set_mode(payload.ui.hud_mode);
        }

        return true;
      } else {
        updateSaveStatus("Error: " + res.error);
        this.showSettingsToast(`⚠ ${res.error || "Failed to save settings"}`, true);
        this.renderChatBubble({
          type: "error",
          content: `Settings Error: ${res.error}`
        });
        return false;
      }
    } catch (e) {
      updateSaveStatus("Failed to save: " + e);
      this.showSettingsToast(`⚠ Failed to save: ${e}`, true);
      this.renderChatBubble({
        type: "error",
        content: `Failed to save settings: ${e}`
      });
      return false;
    } finally {
      this._isSaving = false;
      if (this._pendingAutoSave) {
        this._pendingAutoSave = false;
        const queuedLabel = this._pendingAutoSaveLabel || "Saved";
        setTimeout(() => {
          this.saveSettings(true, { skipReload: true, toastLabel: queuedLabel });
        }, 0);
      }
    }
  },

  // =========================================================================
  // Assistant Lifecycle & Controls
  // =========================================================================
  toggleAssistant: async function() {
    if (!window.pywebview || !window.pywebview.api) return;
    if (this._isTogglingAssistant) return;
    this._isTogglingAssistant = true;
    const btn = document.getElementById("toggleAssistantBtn");
    const label = document.getElementById("fabButtonText");

    try {
      if (!this.isAssistantRunning) {
        if (!this.currentConfig && typeof window.pywebview.api.get_config === "function") {
          await this.loadConfig();
        }
        if (!this.currentConfig?.api?.has_key && window.SolenethSetupHelper && typeof window.SolenethSetupHelper.open === "function") {
          window.SolenethSetupHelper.open({ mode: "auto", startStep: 1 });
          return;
        }
        btn.disabled = true;
        label.innerText = "STARTING...";

        label.innerText = "CONNECTING...";
        this.log("Starting assistant...");
        
        const res = await window.pywebview.api.start_assistant();
        btn.disabled = false;
        if (res.success) {
          this.isAssistantRunning = true;
          this.updateAssistantButtonState(true);
        } else {
          this.updateAssistantButtonState(false);
          this.renderChatBubble({
            type: "error",
            content: `Failed to start assistant: ${res.error || "Unknown error"}\n\nPlease verify your API key and audio devices in Settings.`
          });
        }
      } else {
        btn.disabled = true;
        label.innerText = "STOPPING...";
        try {
          await window.pywebview.api.stop_assistant();
        } catch (err) {
          console.warn("stop_assistant error:", err);
        }
        btn.disabled = false;
        this.isAssistantRunning = false;
        this.updateAssistantButtonState(false);
        this.updateStatus("disconnected", "Assistant stopped.");
      }
    } finally {
      this._isTogglingAssistant = false;
    }
  },

  refreshConnection: async function() {
    if (this._isRefreshingConnection || this._isTogglingAssistant) return;
    const btn = document.getElementById("refreshConnectionBtn");
    const origText = btn ? btn.innerText : "↻ REFRESH CONNECTION";
    this._isRefreshingConnection = true;
    if (btn) {
      btn.disabled = true;
      btn.innerText = "↻ REFRESHING...";
    }
    try {
      const res = await window.pywebview.api.refresh_connection();
      if (res && res.success) {
        this.isAssistantRunning = true;
        this.updateAssistantButtonState(true);
        this.renderChatBubble({
          type: "system",
          content: "Connection refreshed and audio/session buffers cleared."
        });
      } else {
        this.renderChatBubble({
          type: "error",
          content: `Failed to refresh connection: ${(res && res.error) || "Unknown error"}`
        });
      }
    } catch (err) {
      this.renderChatBubble({
        type: "error",
        content: `Refresh connection error: ${err}`
      });
    } finally {
      this._isRefreshingConnection = false;
      if (btn) {
        btn.disabled = false;
        btn.innerText = origText;
      }
    }
  },

  updateAssistantButtonState: function(running) {
    const btn = document.getElementById("toggleAssistantBtn");
    const label = document.getElementById("fabButtonText");
    const name = (this.agentName || "Soleneth").toUpperCase();

    if (running) {
      btn.className = "hud-fab-assistant stop";
      btn.querySelector(".fab-icon").innerText = "■";
      label.innerText = `STOP ${name}`;
    } else {
      btn.className = "hud-fab-assistant start";
      btn.querySelector(".fab-icon").innerText = "▶";
      label.innerText = `START ${name}`;
    }

    // If Soleneth assistant is stopped, ensure Role Play adventure button resets to inactive
    if (!running && window.roleplayApp && typeof window.roleplayApp.updateAdventureButtonState === 'function') {
      window.roleplayApp.updateAdventureButtonState(false);
    }
  },

  killAudio: async function() {
    if (!window.pywebview || !window.pywebview.api) return;
    await window.pywebview.api.kill_audio();
    this.log("Voice Playback Kill executed.");
  },

  resetContext: async function() {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.reset_chat_context) {
      await window.pywebview.api.reset_chat_context();
    }
    this.appendBubble("system", "✨ AI context reset. Starting fresh task.", "SYSTEM");
    this.log("Conversation context reset by user.");
  },

  sendChatMessage: async function() {
    const input = document.getElementById("chatTextInput");
    const text = input ? input.value.trim() : "";
    if (!text) return;
    if (input) {
      input.value = "";
      input.blur();
    }
    if (window.pywebview && window.pywebview.api && window.pywebview.api.set_input_focused) {
      window.pywebview.api.set_input_focused(false);
    }

    if (!window.pywebview || !window.pywebview.api) return;

    // Route message according to active workspace tab
    const activeTabBtn = document.querySelector(".hud-tab.active, .nav-btn.active");
    const activeTab = activeTabBtn ? activeTabBtn.dataset.tab : "tab-chat";

    if (activeTab === "projects" && window.activeProjectId) {
      if (window.pywebview.api.send_workspace_message) {
        await window.pywebview.api.send_workspace_message("project", window.activeProjectId, text);
        return;
      }
    }

    // The HUD/Projects/Chat window text entry box is all-purpose.
    // The Role Play tab has its own dedicated in-panel chat box (#rpStoryChatInput) locked strictly to TTRPG.
    await window.pywebview.api.send_text_message(text);
  },

  // =========================================================================
  // Backend Event Dispatcher Receiver
  // =========================================================================
  handleEvent: function(event) {
    if (!event) return;
    const type = event.type;
    const data = event.data || {};

    if (type === "status") {
      this.updateStatus(data.state, data.message);
    } else if (type === "user_speech_stream") {
      this.updateLiveUserBubble(data.text);
    } else if (type === "chat_event") {
      this.renderChatBubble(data);
    } else if (type === "voice_preview_state") {
      if (window.VoiceLibraryModal && typeof window.VoiceLibraryModal.onPreviewState === "function") {
        window.VoiceLibraryModal.onPreviewState(data);
      }
      if (window.SolenethSetupHelper && typeof window.SolenethSetupHelper.onVoicePreviewState === "function") {
        window.SolenethSetupHelper.onVoicePreviewState(data);
      }
      if (window.SolenethGameSetupHelper && typeof window.SolenethGameSetupHelper.onVoicePreviewState === "function") {
        window.SolenethGameSetupHelper.onVoicePreviewState(data);
      }
      const playing = Boolean(data && data.playing);
      const genBtn = document.getElementById("btn-test-general-voice");
      if (genBtn) {
        const curV = (document.getElementById("select-output-voice")?.value || "").toLowerCase();
        const match = playing && curV && String(data.voice_id || "").toLowerCase() === curV;
        genBtn.dataset.playing = match ? "true" : "false";
        genBtn.textContent = match ? "⏹" : "▶";
      }
      const rosBtn = document.getElementById("btn-roster-test-voice");
      if (rosBtn) {
        const curRV = (document.getElementById("select-roster-char-voice")?.value || "").toLowerCase();
        const match = playing && curRV && String(data.voice_id || "").toLowerCase() === curRV;
        rosBtn.dataset.playing = match ? "true" : "false";
        rosBtn.textContent = match ? "⏹" : "▶";
      }
    } else if (type === "config_updated") {
      if (data && typeof window.syncImageTogglePills === "function") {
        const ci = data.chat_images_enabled !== undefined ? Boolean(data.chat_images_enabled) : (data.api?.chat_images_enabled !== undefined ? Boolean(data.api.chat_images_enabled) : undefined);
        const di = data.doc_images_enabled !== undefined ? Boolean(data.doc_images_enabled) : (data.api?.doc_images_enabled !== undefined ? Boolean(data.api.doc_images_enabled) : undefined);
        window.syncImageTogglePills(ci, di);
        if (this.currentConfig) {
          if (ci !== undefined) this.currentConfig.chat_images_enabled = ci;
          if (di !== undefined) this.currentConfig.doc_images_enabled = di;
          if (data.image_model_endpoint) this.currentConfig.image_model_endpoint = data.image_model_endpoint;
          if (data.image_resolution) this.currentConfig.image_resolution = data.image_resolution;
          if (data.max_doc_images !== undefined) this.currentConfig.max_doc_images = data.max_doc_images;
          if (data.max_pptx_images !== undefined) this.currentConfig.max_pptx_images = data.max_pptx_images;
        }
      }
      if (data && data.security && Array.isArray(data.security.app_whitelist)) {
        const input = document.getElementById("whitelistInput");
        if (input) {
          input.value = data.security.app_whitelist.join(", ");
        }
        if (this.currentConfig && this.currentConfig.security) {
          this.currentConfig.security.app_whitelist = data.security.app_whitelist;
        }
      }
    } else if (type === "hud_mode_changed") {
      if (data && data.mode) {
        this.hudMode = data.mode;
        const sel = document.getElementById("defaultHudModeSelect");
        if (sel) sel.value = data.mode;
        if (this.currentConfig) {
          if (!this.currentConfig.ui) this.currentConfig.ui = {};
          this.currentConfig.ui.hud_mode = data.mode;
        }
      }
    } else if (type === "audio_devices_updated") {
      if (this.currentConfig && this.currentConfig.audio) {
        if (data.selected_input_index !== undefined) {
          this.currentConfig.audio.input_device_index = data.selected_input_index;
        }
        if (data.selected_input_name) {
          this.currentConfig.audio.input_device_name = data.selected_input_name;
        }
        if (data.selected_output_index !== undefined) {
          this.currentConfig.audio.output_device_index = data.selected_output_index;
        }
        if (data.selected_output_name) {
          this.currentConfig.audio.output_device_name = data.selected_output_name;
        }
      }
      this.loadAudioDevices(false, data);
      this.log(
        `Audio hardware updated -> Mic: ${data.selected_input_name || "Default"} | Speaker: ${data.selected_output_name || "Default"}`
      );
    } else if (type === "log_event") {
      this.appendLogEntry(data);
    } else if (type === "telemetry_update") {
      this.updateTelemetryMetrics(data);
    } else if (type === "voice_profile_updated") {
      this.updateVoiceProfileUI(data);
    } else if (type === "oauth_status_updated") {
      if (typeof window.renderOAuthStatus === "function") {
        window.renderOAuthStatus(data);
      }
    } else if (type === "drive_sync_status") {
      if (typeof window.renderDriveSyncStatus === "function") {
        window.renderDriveSyncStatus(data);
      }
    } else if (type === "vr_settings_updated") {
      if (typeof window.applyVrSettingsToSliders === "function") {
        window.applyVrSettingsToSliders(data);
      }
    } else if (type === "companion_deck_clients") {
      if (typeof window.updateCompanionConnectedCount === "function") {
        window.updateCompanionConnectedCount(data.connected_count || 0);
      }
    } else if (type === "companion_deck_status_updated") {
      if (typeof window.renderCompanionDeckStatus === "function") {
        window.renderCompanionDeckStatus(data);
      }
    } else if (type === "steam_status_changed") {
      if (typeof window.renderOAuthStatus === "function") {
        window.renderOAuthStatus({ steam: data });
      }
    } else if (type === "desktop_notifications_status_changed") {
      if (typeof window.renderOAuthStatus === "function") {
        window.renderOAuthStatus({ desktop_notifications: data });
      }
    } else if (type === "desktop_notification") {
      this.handleDesktopNotification(data);
    } else if (type === "update_progress") {
      this.handleUpdateProgress(data);
    } else if (type === "mic_status") {
      this.isPttActive = !!data.ptt_active;
      this.updatePttButtonUI();
    } else if (type === "dice_roll_event") {
      if (typeof window.handleRoleplayDiceEvent === "function") {
        window.handleRoleplayDiceEvent(data);
      }
    } else if (type === "dice_mode_updated") {
      if (typeof window.handleRoleplayDiceModeEvent === "function") {
        window.handleRoleplayDiceModeEvent(data);
      }
    } else if (type === "initiative_updated") {
      if (typeof window.handleRoleplayInitiativeEvent === "function") {
        window.handleRoleplayInitiativeEvent(data);
      }
    } else if (type === "ttrpg_state_updated" || type === "roster_updated") {
      if (type === "roster_updated" && typeof window.handleRoleplayRosterEvent === "function") {
        window.handleRoleplayRosterEvent(data);
      } else if (typeof window.handleRoleplayStateEvent === "function") {
        window.handleRoleplayStateEvent(data);
      }
    } else if (type === "modules_updated") {
      window.dispatchEvent(new CustomEvent('soleneth_modules_updated', { detail: data }));
      if (typeof window.handleDesktopModulesUpdated === "function") {
        window.handleDesktopModulesUpdated(data);
      }
    } else if (type === "ttrpg_voices_updated") {
      window.dispatchEvent(new CustomEvent('soleneth_ttrpg_voices_updated', { detail: data }));
      if (typeof window.handleRoleplayVoicesUpdated === "function") {
        window.handleRoleplayVoicesUpdated(data);
      }
    } else if (type === "ttrpg_session_mode_changed") {
      if (typeof window.handleRoleplayAdventureModeChanged === "function") {
        window.handleRoleplayAdventureModeChanged(data);
      } else if (window.roleplayApp && typeof window.roleplayApp.updateAdventureButtonState === "function") {
        window.roleplayApp.updateAdventureButtonState(!!(data && data.active));
      }
    } else if (type === "project_update") {
      if (typeof window.refreshProjectFilesList === "function") {
        window.refreshProjectFilesList();
      }
    } else if (type === "documents_updated") {
      if (typeof this.loadDossiers === "function") {
        const query = document.getElementById("dossiersSearch")?.value?.trim() || "";
        this.loadDossiers(query);
      }
    } else if (type === "vault_character_updated") {
      if (typeof window.handleRoleplayVaultEvent === "function") {
        window.handleRoleplayVaultEvent(data);
      }
    } else if (type === "speaker_focused") {
      window.dispatchEvent(new CustomEvent('soleneth_speaker_focused', { detail: data }));
      if (typeof window.handleRoleplaySpeakerFocused === "function") {
        window.handleRoleplaySpeakerFocused(data);
      }
    } else if (type === "clarification_requested") {
      window.dispatchEvent(new CustomEvent('soleneth_clarification_requested', { detail: data }));
      if (typeof window.handleRoleplayClarificationRequested === "function") {
        window.handleRoleplayClarificationRequested(data);
      }
    } else if (type === "party_caller_updated") {
      window.dispatchEvent(new CustomEvent('soleneth_party_caller_updated', { detail: data }));
      if (typeof window.handleRoleplayStateEvent === "function") {
        window.handleRoleplayStateEvent(data);
      }
    } else if (type === "shop_opened") {
      window.dispatchEvent(new CustomEvent('soleneth_shop_opened', { detail: data }));
      if (typeof window.handleRoleplayShopOpened === "function") {
        window.handleRoleplayShopOpened(data);
      }
    } else if (type === "rest_prompt_opened") {
      window.dispatchEvent(new CustomEvent('soleneth_rest_prompt_opened', { detail: data }));
      if (typeof window.handleRoleplayRestOpened === "function") {
        window.handleRoleplayRestOpened(data);
      }
    } else if (type === "level_up_prompt_opened" || type === "level_up_ready") {
      window.dispatchEvent(new CustomEvent('soleneth_level_up_prompt_opened', { detail: data }));
      if (typeof window.handleRoleplayLevelUpEvent === "function") {
        window.handleRoleplayLevelUpEvent(data);
      } else if (typeof window.handleRoleplayLevelUpOpened === "function") {
        window.handleRoleplayLevelUpOpened(data);
      }
    } else if (type === "panel_switch_tab") {
      if (typeof window.switchCustomPanelTab === "function") {
        window.switchCustomPanelTab(data.tab);
      }
    }
  },

  // =========================================================================
  // Application Updates (GitHub Releases)
  // =========================================================================
  _pendingUpdateInfo: null,

  checkForUpdates: async function(manual = false) {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.check_for_updates) {
      return null;
    }
    const statusEl = document.getElementById("updateStatusText");
    const btnEl = document.getElementById("btn-check-updates");
    if (manual && statusEl) {
      statusEl.textContent = "Checking GitHub Releases...";
      statusEl.style.color = "var(--accent-cyan)";
    }
    if (btnEl) {
      btnEl.disabled = true;
    }

    try {
      const res = await window.pywebview.api.check_for_updates(Boolean(manual));
      if (!res) return null;

      if (!res.success) {
        if (manual && statusEl) {
          statusEl.textContent = res.error || "Update check failed.";
          statusEl.style.color = "var(--accent-rose)";
        }
        return res;
      }

      if (res.update_available) {
        this._pendingUpdateInfo = res;
        if (statusEl) {
          statusEl.textContent = `Update available: v${res.latest_version} (Current: v${res.current_version})`;
          statusEl.style.color = "var(--accent-emerald)";
        }
        if (manual || !res.skipped) {
          this.showUpdateModal(res);
        }
      } else if (res.no_releases) {
        if (statusEl) {
          statusEl.textContent = `No releases published on GitHub yet (Local: v${res.current_version}).`;
          statusEl.style.color = "var(--text-muted)";
        }
      } else {
        if (statusEl) {
          statusEl.textContent = `Up to date (v${res.current_version}).`;
          statusEl.style.color = "var(--accent-emerald)";
        }
      }
      return res;
    } catch (err) {
      console.warn("Update check failed:", err);
      if (manual && statusEl) {
        statusEl.textContent = `Update check error: ${err}`;
        statusEl.style.color = "var(--accent-rose)";
      }
      return null;
    } finally {
      if (btnEl) {
        btnEl.disabled = false;
      }
    }
  },

  showUpdateModal: function(info) {
    if (!info) return;
    this._pendingUpdateInfo = info;
    const modal = document.getElementById("modal-app-update");
    if (!modal) return;

    const curEl = document.getElementById("update-current-ver");
    const latEl = document.getElementById("update-latest-ver");
    const notesEl = document.getElementById("update-release-notes");
    const progWrap = document.getElementById("update-progress-wrap");
    const progBar = document.getElementById("update-progress-bar");
    const progText = document.getElementById("update-progress-text");
    const errEl = document.getElementById("update-modal-error");
    const installBtn = document.getElementById("btn-install-update");
    const openRelBtn = document.getElementById("btn-open-release-page");
    const skipBtn = document.getElementById("btn-skip-update");
    const laterBtn = document.getElementById("btn-later-update");

    if (curEl) curEl.textContent = `v${info.current_version || "0.81"}`;
    if (latEl) latEl.textContent = `v${info.latest_version || ""}`;
    if (notesEl) {
      notesEl.textContent = info.release_notes || "No release notes provided for this release.";
    }
    if (progWrap) progWrap.style.display = "none";
    if (progBar) progBar.style.width = "0%";
    if (progText) progText.textContent = "Preparing download...";

    if (errEl) {
      errEl.style.display = "none";
      errEl.textContent = "";
    }
    if (skipBtn) skipBtn.disabled = false;
    if (laterBtn) laterBtn.disabled = false;

    if (!info.download_url) {
      if (errEl) {
        errEl.textContent = "No .zip release package was found on this GitHub release. You can open the release page to download manually.";
        errEl.style.display = "block";
      }
      if (installBtn) installBtn.style.display = "none";
      if (openRelBtn) openRelBtn.style.display = "inline-flex";
    } else if (info.is_frozen === false) {
      if (errEl) {
        errEl.textContent = "Running from Python source (dev mode). Auto-replace only runs in the packaged Soleneth.exe build.";
        errEl.style.display = "block";
      }
      if (installBtn) installBtn.style.display = "none";
      if (openRelBtn) openRelBtn.style.display = "inline-flex";
    } else {
      if (installBtn) {
        installBtn.style.display = "inline-flex";
        installBtn.disabled = false;
        installBtn.textContent = "Download & Install";
      }
      if (openRelBtn) openRelBtn.style.display = "none";
    }

    modal.classList.remove("hidden");
  },

  closeUpdateModal: function() {
    const modal = document.getElementById("modal-app-update");
    if (modal) modal.classList.add("hidden");
  },

  skipPendingUpdate: async function() {
    const ver = this._pendingUpdateInfo?.latest_version;
    if (ver && window.pywebview?.api?.skip_update_version) {
      try {
        await window.pywebview.api.skip_update_version(ver);
      } catch (e) {
        console.warn("Could not save skipped update version:", e);
      }
    }
    this.closeUpdateModal();
  },

  installPendingUpdate: async function() {
    const url = this._pendingUpdateInfo?.download_url || "";
    const expectedSha256 = this._pendingUpdateInfo?.expected_sha256 || "";
    if (!window.pywebview?.api?.download_and_install_update) return;

    const installBtn = document.getElementById("btn-install-update");
    const skipBtn = document.getElementById("btn-skip-update");
    const laterBtn = document.getElementById("btn-later-update");
    const progWrap = document.getElementById("update-progress-wrap");
    const progText = document.getElementById("update-progress-text");
    const errEl = document.getElementById("update-modal-error");

    if (errEl) errEl.style.display = "none";
    if (progWrap) progWrap.style.display = "block";
    if (progText) progText.textContent = "Starting download...";
    if (installBtn) {
      installBtn.disabled = true;
      installBtn.textContent = "Updating...";
    }
    if (skipBtn) skipBtn.disabled = true;
    if (laterBtn) laterBtn.disabled = true;

    try {
      const res = await window.pywebview.api.download_and_install_update(url, expectedSha256);
      if (res && !res.success) {
        this.handleUpdateProgress({ stage: "error", message: res.error || "Update failed." });
      }
    } catch (err) {
      this.handleUpdateProgress({ stage: "error", message: String(err) });
    }
  },

  handleUpdateProgress: function(data) {
    if (!data) return;
    const progWrap = document.getElementById("update-progress-wrap");
    const progBar = document.getElementById("update-progress-bar");
    const progText = document.getElementById("update-progress-text");
    const errEl = document.getElementById("update-modal-error");
    const installBtn = document.getElementById("btn-install-update");
    const skipBtn = document.getElementById("btn-skip-update");
    const laterBtn = document.getElementById("btn-later-update");

    if (data.stage === "error") {
      if (errEl) {
        errEl.textContent = data.message || "Update failed.";
        errEl.style.display = "block";
      }
      if (progWrap) progWrap.style.display = "none";
      if (installBtn) {
        installBtn.disabled = false;
        installBtn.textContent = "Retry Install";
      }
      if (skipBtn) skipBtn.disabled = false;
      if (laterBtn) laterBtn.disabled = false;
      return;
    }

    if (progWrap) progWrap.style.display = "block";
    if (progBar && typeof data.percent === "number") {
      progBar.style.width = `${Math.max(0, Math.min(100, data.percent))}%`;
    }
    if (progText && data.message) {
      progText.textContent = data.message;
    }
  },

handleDesktopNotification: function(notif) {
    if (!notif) return;
    const title = notif.title || "";
    const body = notif.body || "";
    const app = notif.app_name || "Desktop";
    this.appendLogEntry({
      timestamp: notif.timestamp || new Date().toISOString(),
      level: "INFO",
      category: "notification",
      message: `[${app}] ${title}: ${body}`
    });
    const listEl = document.getElementById('discordRecentNotifsList');
    if (listEl) {
      const emptyNotice = listEl.querySelector('div');
      if (emptyNotice && emptyNotice.textContent.includes('No recent notifications')) {
        listEl.innerHTML = '';
      }
      const itemEl = document.createElement('div');
      itemEl.style.cssText = 'background: var(--bg-panel); border: 1px solid rgba(56, 189, 248, 0.15); border-radius: 6px; padding: 8px 10px; margin-bottom: 6px;';
      const timeStr = new Date().toLocaleTimeString();

      const headerRow = document.createElement('div');
      headerRow.style.cssText = 'display: flex; justify-content: space-between; align-items: center; margin-bottom: 2px;';
      const titleSpan = document.createElement('span');
      titleSpan.style.cssText = 'color: var(--accent-cyan); font-weight: 600; font-size: 0.8rem;';
      titleSpan.textContent = `[${app}] ${title}`;
      const timeSpan = document.createElement('span');
      timeSpan.style.cssText = 'color: var(--text-muted); font-size: 0.72rem;';
      timeSpan.textContent = timeStr;
      headerRow.appendChild(titleSpan);
      headerRow.appendChild(timeSpan);

      const bodyDiv = document.createElement('div');
      bodyDiv.style.cssText = 'color: var(--text-secondary); font-size: 0.78rem; word-break: break-word;';
      bodyDiv.textContent = body;

      itemEl.appendChild(headerRow);
      itemEl.appendChild(bodyDiv);
      listEl.insertBefore(itemEl, listEl.firstChild);
    }
  },

  updateLiveUserBubble: function(text) {
    if (!text) return;
    const container = document.getElementById("chatHistory");
    let bubble = document.getElementById("activeLiveUserBubble");

    if (!bubble) {
      bubble = document.createElement("div");
      bubble.id = "activeLiveUserBubble";
      bubble.className = "chat-bubble user live";
      const timeStr = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
      bubble.innerHTML = `
        <div class="bubble-meta">
          <span class="sender-tag user">USER [VOICE]</span>
          <span class="timestamp">${timeStr}</span>
        </div>
        <div class="bubble-body"></div>
      `;
      container.appendChild(bubble);
    }

    const body = bubble.querySelector(".bubble-body");
    if (body) {
      body.innerText = text;
    }
    container.scrollTop = container.scrollHeight;
  },

  updateStatus: function(state, message) {
    const badge = document.getElementById("statusBadge");
    const text = document.getElementById("statusText");
    const telCore = document.getElementById("telCoreState");

    const normalizedState = (state === "active") ? "listening" : state;
    if (badge) badge.className = "status-pill " + normalizedState;
    if (text) text.innerText = normalizedState.toUpperCase();
    if (telCore) telCore.innerText = normalizedState.toUpperCase();

    if (state === "connected" || state === "listening" || state === "speaking" || state === "active" || state === "standby") {
      this.isAssistantRunning = true;
      this.updateAssistantButtonState(true);
    } else if (state === "disconnected" || state === "offline") {
      this.isAssistantRunning = false;
      this.updateAssistantButtonState(false);
    } else if (state === "error") {
      this.isAssistantRunning = false;
      this.updateAssistantButtonState(false);
      // Directly render error in Chat Window for immediate user visibility!
      if (message) {
        this.renderChatBubble({
          type: "error",
          content: `⚠️ ${message}`
        });
      }
    }

    if (message) this.log(`[STATUS] ${message}`);
  },

  renderChatBubble: function(item) {
    // Route to dedicated workspace chats if applicable
    if (item && item.workspace_type === "project") {
      if (typeof window.renderProjectChatBubble === "function") {
        window.renderProjectChatBubble(item);
      }
      return;
    } else if (item && item.workspace_type === "campaign") {
      if (typeof window.renderRolePlayStoryBubble === "function") {
        window.renderRolePlayStoryBubble(item);
      }
      return;
    }

    const itemType = String((item && item.type) || "").toLowerCase();
    if (itemType !== "user" && itemType !== "assistant" && itemType !== "error") {
      const tag = itemType === "tool" ? ((item && item.name) || "TOOL") : "SYSTEM";
      if (item && item.content) {
        this.log(`[${tag}] ${item.content}`);
      }
      return;
    }

    // If an active live speech bubble exists, handle consolidation
    const liveBubble = document.getElementById("activeLiveUserBubble");
    if (item.type === "user" && item.source === "voice") {
      if (liveBubble) {
        liveBubble.removeAttribute("id");
        liveBubble.classList.remove("live");
        const body = liveBubble.querySelector(".bubble-body");
        if (body && item.content) {
          body.innerText = item.content;
        }
        return;
      }
    } else if (liveBubble) {
      // Finalize live bubble before rendering assistant response or error
      liveBubble.removeAttribute("id");
      liveBubble.classList.remove("live");
    }

    const container = document.getElementById("chatHistory");
    const bubble = document.createElement("div");
    bubble.className = "chat-bubble " + item.type;

    const timeStr = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });

    let senderLabel = "SYSTEM";
    const explicitLabel = String(item.speaker_label || "").trim();
    const resolvedSpeaker = explicitLabel
      ? explicitLabel
      : ((item.speaker_name && item.speaker_position && item.speaker_name.toLowerCase() !== item.speaker_position.toLowerCase())
          ? `${item.speaker_name} — ${item.speaker_position}`
          : (item.speaker_name || item.agent_name || this.agentName || "SOLENETH"));
    const agentLabel = resolvedSpeaker.toUpperCase();

    if (item.type === "user") {
      senderLabel = item.source === "voice" ? "USER [VOICE]" : "USER [TEXT]";
    } else if (item.type === "assistant") {
      senderLabel = agentLabel;
    } else if (item.type === "tool") {
      senderLabel = item.name || "TOOL";
    } else if (item.type === "error") {
      senderLabel = "ERROR / DIAGNOSTIC";
    }

    const safeType = String(item.type || "system").replace(/[^a-zA-Z0-9_-]/g, "");
    const imgCardHtml = (typeof window.buildChatImageCardHtml === "function")
      ? window.buildChatImageCardHtml(item)
      : "";
    const textBodyHtml = (imgCardHtml && item.image_caption && item.content === item.image_caption)
      ? ""
      : `<div class="bubble-body">${this.escapeHtml(item.content)}</div>`;
    bubble.innerHTML = `
      <div class="bubble-meta">
        <span class="sender-tag ${safeType}">${this.escapeHtml(senderLabel)}</span>
        <span class="timestamp">${this.escapeHtml(timeStr)}</span>
      </div>
      ${textBodyHtml}
      ${imgCardHtml}
    `;
    if (imgCardHtml && typeof window.bindChatImageCardEvents === "function") {
      window.bindChatImageCardEvents(bubble, item);
    }

    container.appendChild(bubble);
    container.scrollTop = container.scrollHeight;
  },

  escapeHtml: function(text) {
    const div = document.createElement("div");
    div.innerText = text;
    return div.innerHTML;
  },

  log: function(msg) {
    const timeStr = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    this.appendLogEntry({
      time: timeStr,
      level: "INFO",
      name: "HUD",
      message: msg,
      formatted: `[${timeStr}] [INFO ] [HUD] ${msg}`
    });
  },

  classifyLogEntry: function(entry) {
    const msg = (entry && entry.message) ? String(entry.message) : "";
    const lvl = (entry && entry.level) ? String(entry.level).toUpperCase() : "";
    const name = (entry && entry.name) ? String(entry.name) : "";

    if (lvl === "ERROR" || msg.includes("ERROR") || msg.includes("Exception") || msg.includes("Traceback")) {
      return { category: "error", cssClass: "error" };
    }
    if (lvl === "WARNING" || lvl === "WARN" || msg.includes("WARN")) {
      return { category: "warn", cssClass: "warn" };
    }
    if (msg.includes("[LATENCY") || name === "Latency") {
      return { category: "latency", cssClass: "latency" };
    }
    if (msg.includes("[SCRIPT") || name === "ScriptRunner") {
      return { category: "script", cssClass: "script" };
    }
    if (msg.includes("[TOOL") || name === "ToolDispatcher" || msg.includes("[SEARCH GROUNDING]")) {
      return { category: "tool", cssClass: "tool" };
    }
    if (msg.includes("[STATUS]") || lvl === "DEBUG") {
      return { category: "status", cssClass: "status" };
    }
    return { category: "info", cssClass: "info" };
  },

  shouldShowLog: function(category) {
    if (this.activeLogFilter === "all") return true;
    if (this.activeLogFilter === "script") return category === "script" || category === "tool";
    if (this.activeLogFilter === "latency") return category === "latency";
    if (this.activeLogFilter === "error") return category === "error" || category === "warn";
    return true;
  },

  appendLogEntry: function(entry) {
    const consoleEl = document.getElementById("logConsole");
    if (!consoleEl || !entry) return;

    const classification = this.classifyLogEntry(entry);
    const lineDiv = document.createElement("div");
    lineDiv.className = `log-line ${classification.cssClass}`;
    lineDiv.dataset.category = classification.category;
    lineDiv.textContent = entry.formatted || `[${entry.time || new Date().toLocaleTimeString()}] [${entry.level || 'INFO'}] [${entry.name || 'System'}] ${entry.message || ''}`;

    this.logEntries.push({
      entry: entry,
      category: classification.category,
      element: lineDiv
    });

    if (this.logEntries.length > 500) {
      const removed = this.logEntries.shift();
      if (removed && removed.element && removed.element.parentNode) {
        removed.element.parentNode.removeChild(removed.element);
      }
    }

    if (this.shouldShowLog(classification.category)) {
      lineDiv.style.display = "";
    } else {
      lineDiv.style.display = "none";
    }

    const isNearBottom = (consoleEl.scrollHeight - consoleEl.scrollTop - consoleEl.clientHeight) < 80;
    consoleEl.appendChild(lineDiv);
    if (isNearBottom) {
      consoleEl.scrollTop = consoleEl.scrollHeight;
    }
  },

  setLogFilter: function(filterName) {
    this.activeLogFilter = filterName;
    document.querySelectorAll(".logs-filter-bar button").forEach(btn => {
      btn.classList.toggle("active", btn.dataset.filter === filterName);
    });
    const consoleEl = document.getElementById("logConsole");
    if (!consoleEl) return;
    for (const item of this.logEntries) {
      item.element.style.display = this.shouldShowLog(item.category) ? "" : "none";
    }
    consoleEl.scrollTop = consoleEl.scrollHeight;
  },

  loadRecentLogs: async function() {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.get_recent_logs) return;
    try {
      const logs = await window.pywebview.api.get_recent_logs();
      if (Array.isArray(logs)) {
        logs.forEach(entry => this.appendLogEntry(entry));
      }
    } catch (e) {
      console.warn("Could not load recent logs:", e);
    }
  },

  updateTelemetryMetrics: function(data) {
    if (!data) return;
    const telTotal = document.getElementById("telTotalLatency");
    const telStt = document.getElementById("telSttLatency");
    const telLlm = document.getElementById("telLlmlatency");
    const telTools = document.getElementById("telToolsLatency");
    const telTts = document.getElementById("telTtsLatency");

    if (telTotal && data.total_ms !== undefined) telTotal.innerText = `${data.total_ms} ms`;
    if (telStt && data.stt_ms !== undefined) telStt.innerText = `${data.stt_ms} ms`;
    if (telLlm && data.llm_ms !== undefined) telLlm.innerText = `${data.llm_ms} ms`;
    if (telTools && data.tools_ms !== undefined) telTools.innerText = `${data.tools_ms} ms`;
    if (telTts && data.tts_ms !== undefined) telTts.innerText = `${data.tts_ms} ms`;
  },

  // =========================================================================
  // Telemetry Polling Loop (Mic Level Meter & State Sync)
  // =========================================================================
  startTelemetryLoop: function() {
    if (this._telemetryLoopTimer) return;
    const meterFill = document.getElementById("micMeterFill");
    let inFlight = false;
    window.addEventListener("beforeprint", () => { this._isPrintingDossier = true; });
    window.addEventListener("afterprint", () => { this._isPrintingDossier = false; });
    this._telemetryLoopTimer = setInterval(async () => {
      if (this._isPrintingDossier || inFlight || document.hidden || !window.pywebview || !window.pywebview.api) return;
      inFlight = true;
      try {
        const tel = await window.pywebview.api.get_telemetry();
        if (tel && meterFill) {
          const pct = Math.min(100, Math.round((tel.mic_level || 0) * 100));
          meterFill.style.width = pct + "%";
        }
      } catch (e) {
        // Suppress polling error
      } finally {
        inFlight = false;
      }
    }, 150);
  },

  appendBubble: function(type, content, sender) {
    this.renderChatBubble({
      type: type,
      content: content,
      agent_name: sender
    });
  },

  // =========================================================================
  // Voice Biometrics & Calibration Wizard
  // =========================================================================
  loadVoiceProfileStatus: async function() {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.get_voice_profile_status) return;
    try {
      const status = await window.pywebview.api.get_voice_profile_status();
      if (status.success) {
        this.updateVoiceProfileUI(status);
      }
    } catch (e) {
      console.warn("Could not load voice profile status:", e);
    }
  },

  updateVoiceProfileUI: function(data) {
    if (!data) return;
    const badge = document.getElementById("voiceProfileBadge");
    const check = document.getElementById("voiceBiometricsCheck");
    const slider = document.getElementById("bioThresholdSlider");
    const sliderVal = document.getElementById("bioThresholdVal");
    const feedback = document.getElementById("calibrationFeedback");
    const feedbackText = document.getElementById("calibrationFeedbackText");

    const isEnrolled = !!data.enrolled;
    if (badge) {
      if (isEnrolled) {
        badge.className = "card-tag enrolled";
        badge.innerText = data.enabled ? "ACTIVE / ENROLLED" : "ENROLLED (OFF)";
      } else {
        badge.className = "card-tag not-enrolled";
        badge.innerText = "NOT CALIBRATED";
      }
    }

    if (check && data.enabled !== undefined) {
      check.checked = data.enabled;
    }
    if (slider && data.threshold !== undefined) {
      slider.value = data.threshold;
      if (sliderVal) sliderVal.innerText = parseFloat(data.threshold).toFixed(2);
    }

    // Update wizard steps state if enrolled or in-progress
    const staged = data.staged_samples || (isEnrolled ? 3 : 0);
    for (let i = 1; i <= 3; i++) {
      const card = document.getElementById(`calibStep${i}Card`);
      const btn = document.getElementById(`recStep${i}Btn`);
      const pill = document.getElementById(`step${i}Status`);
      if (!card || !btn || !pill) continue;

      const btnText = btn.querySelector(".rec-btn-text");
      if (i <= staged) {
        card.className = "calibration-step-card completed";
        btn.disabled = false;
        if (btnText) btnText.innerText = `RE-RECORD ${i}`;
        pill.className = "step-status-pill completed";
        pill.innerText = "✓ RECORDED";
      } else if (i === staged + 1) {
        card.className = "calibration-step-card active";
        btn.disabled = false;
        if (btnText) btnText.innerText = `RECORD SAMPLE ${i}`;
        pill.className = "step-status-pill pending";
        pill.innerText = "READY";
      } else {
        card.className = "calibration-step-card";
        btn.disabled = true;
        if (btnText) btnText.innerText = `RECORD SAMPLE ${i}`;
        pill.className = "step-status-pill pending";
        pill.innerText = "PENDING";
      }
    }

    if (feedback && feedbackText) {
      if (isEnrolled) {
        feedback.className = "calibration-feedback-banner success";
        feedbackText.innerText = "✓ Voiceprint calibrated and verified! Soleneth only responds to your voice when filtering is enabled.";
      } else if (staged > 0) {
        feedback.className = "calibration-feedback-banner";
        feedbackText.innerText = `Recorded ${staged} of 3 samples. Please record the next prompt.`;
      } else {
        feedback.className = "calibration-feedback-banner";
        feedbackText.innerText = 'Click "Record Sample 1" and speak the prompt naturally. Each recording captures 3.5 seconds.';
      }
    }
  },

  recordVoiceStep: async function(stepNum) {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.record_calibration_sample) return;
    const btn = document.getElementById(`recStep${stepNum}Btn`);
    const pill = document.getElementById(`step${stepNum}Status`);
    const card = document.getElementById(`calibStep${stepNum}Card`);
    const feedback = document.getElementById("calibrationFeedback");
    const feedbackText = document.getElementById("calibrationFeedbackText");
    const btnText = btn?.querySelector(".rec-btn-text");

    if (btn) {
      btn.disabled = true;
      btn.classList.add("recording");
      if (btnText) btnText.innerText = "RECORDING (3.5s)...";
    }
    if (pill) {
      pill.className = "step-status-pill recording";
      pill.innerText = "RECORDING...";
    }
    if (feedbackText) {
      feedbackText.innerText = `🎙️ Listening... Please read Prompt ${stepNum} clearly now!`;
    }

    try {
      const res = await window.pywebview.api.record_calibration_sample(stepNum);
      if (btn) btn.classList.remove("recording");

      if (res && res.success) {
        this.log(`Voice sample #${stepNum} recorded successfully (SNR: ${res.snr_db || 0} dB, Energy: ${res.rms_energy || 0})`);
        if (pill) {
          pill.className = "step-status-pill completed";
          pill.innerText = "✓ RECORDED";
        }
        if (card) {
          card.className = "calibration-step-card completed";
        }
        if (btn) {
          btn.disabled = false;
          if (btnText) btnText.innerText = `RE-RECORD ${stepNum}`;
        }

        // Enable next step button if available
        if (stepNum < 3) {
          const nextBtn = document.getElementById(`recStep${stepNum + 1}Btn`);
          const nextCard = document.getElementById(`calibStep${stepNum + 1}Card`);
          const nextPill = document.getElementById(`step${stepNum + 1}Status`);
          if (nextBtn) nextBtn.disabled = false;
          if (nextCard) nextCard.className = "calibration-step-card active";
          if (nextPill) nextPill.innerText = "READY";
          if (feedbackText) feedbackText.innerText = `✓ Sample ${stepNum} captured. Proceed to Prompt ${stepNum + 1}.`;
        }

        // If 3 samples collected, finalize voiceprint!
        if (res.sample_count >= 3) {
          if (feedbackText) feedbackText.innerText = "Synthesizing centroid voiceprint and verifying...";
          const threshold = parseFloat(document.getElementById("bioThresholdSlider")?.value || "0.40");
          const finRes = await window.pywebview.api.finalize_voice_profile(threshold, true);
          if (finRes && finRes.success) {
            this.log("Voiceprint enrollment finalized and saved to profile/user_voiceprint.npy");
            this.updateVoiceProfileUI({ enrolled: true, enabled: true, threshold: threshold });
            this.appendBubble("system", "🎯 User Voice Calibration Complete! Soleneth is now locked to your voiceprint.", "SYSTEM");
          } else {
            if (feedbackText) feedbackText.innerText = `Finalization error: ${finRes.error || "Unknown"}`;
          }
        }
      } else {
        if (btn) {
          btn.disabled = false;
          if (btnText) btnText.innerText = `RETRY SAMPLE ${stepNum}`;
        }
        if (pill) {
          pill.className = "step-status-pill pending";
          pill.innerText = "FAILED";
        }
        if (feedbackText) feedbackText.innerText = `Recording failed: ${res?.error || "Low audio signal"}. Please try again.`;
        this.log(`[VOICE ERROR] ${res?.error || "Failed to capture sample"}`);
      }
    } catch (err) {
      if (btn) {
        btn.disabled = false;
        btn.classList.remove("recording");
        if (btnText) btnText.innerText = `RETRY SAMPLE ${stepNum}`;
      }
      if (pill) {
        pill.className = "step-status-pill pending";
        pill.innerText = "ERROR";
      }
      if (feedbackText) feedbackText.innerText = `Error: ${err}`;
      console.error("Calibration record error:", err);
    }
  },

  retrainVoiceProfile: async function() {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.delete_voice_profile) return;
    try {
      const res = await window.pywebview.api.delete_voice_profile();
      if (res && res.success) {
        this.log("Voiceprint profile reset.");
        this.updateVoiceProfileUI({ enrolled: false, enabled: false, staged_samples: 0 });
      }
    } catch (e) {
      console.error("Failed to reset voice profile:", e);
    }
  },

  // =========================================================================
  // User Preferences & Knowledge Store (Concept #3)
  // =========================================================================
  userFactsCache: [],

  setupPreferencesHandlers: function() {
    // Category Toggles
    const toggles = [
      { id: "prefDatesToggle", category: "dates" },
      { id: "prefInterestsToggle", category: "interests" },
      { id: "prefWorkToggle", category: "work" },
      { id: "prefGeneralToggle", category: "general" }
    ];

    toggles.forEach(({ id, category }) => {
      const el = document.getElementById(id);
      if (el) {
        el.addEventListener("change", async (e) => {
          const enabled = e.target.checked;
          const leadSelect = document.getElementById("prefDatesLeadTime");
          const leadTime = (category === "dates" && leadSelect) ? parseInt(leadSelect.value, 10) : null;
          await this.saveCategoryPreference(category, enabled, leadTime);
        });
      }
    });

    // Dates Lead Time Select
    const leadSelect = document.getElementById("prefDatesLeadTime");
    if (leadSelect) {
      leadSelect.addEventListener("change", async (e) => {
        const datesToggle = document.getElementById("prefDatesToggle");
        const enabled = datesToggle ? datesToggle.checked : true;
        const leadTime = parseInt(e.target.value, 10);
        await this.saveCategoryPreference("dates", enabled, leadTime);
      });
    }

    // Add Fact Button
    const addFactBtn = document.getElementById("addFactBtn");
    if (addFactBtn) {
      addFactBtn.addEventListener("click", () => this.handleAddFact());
    }

    // Search and Category Filter
    const searchInput = document.getElementById("factsSearchInput");
    if (searchInput) {
      searchInput.addEventListener("input", () => this.filterAndRenderFacts());
    }

    const catFilter = document.getElementById("factsCategoryFilter");
    if (catFilter) {
      catFilter.addEventListener("change", () => this.filterAndRenderFacts());
    }

    // User Name Save Button & Enter Key / Change
    const saveNameBtn = document.getElementById("saveUserNameBtn");
    const nameInput = document.getElementById("userNameInput");
    if (saveNameBtn) {
      saveNameBtn.addEventListener("click", () => this.handleSaveUserName());
    }
    if (nameInput) {
      nameInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          this.handleSaveUserName();
        }
      });
      nameInput.addEventListener("change", () => this.handleSaveUserName());
    }

    // Callsign Usage Frequency Slider
    const freqSlider = document.getElementById("callsignFrequencySlider");
    const freqVal = document.getElementById("callsignFrequencyVal");
    const freqLabels = ["Never", "Seldom", "Often", "Always"];
    const freqKeys = ["never", "seldom", "often", "always"];
    if (freqSlider) {
      freqSlider.addEventListener("input", (e) => {
        const val = parseInt(e.target.value, 10);
        if (freqVal) freqVal.innerText = freqLabels[val] || "Often";
      });
      freqSlider.addEventListener("change", (e) => {
        const val = parseInt(e.target.value, 10);
        const freqKey = freqKeys[val] || "often";
        this.handleSaveCallsignFrequency(freqKey);
      });
    }

    // Refresh Facts Button
    const refreshBtn = document.getElementById("refreshFactsBtn");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", () => this.loadUserFacts());
    }

    // Custom Dictionary Event Listeners
    const addDictBtn = document.getElementById("addDictBtn");
    if (addDictBtn) {
      addDictBtn.addEventListener("click", () => this.handleAddDictionaryTerm());
    }
    const dictTermInput = document.getElementById("newDictTerm");
    const dictPhoneticInput = document.getElementById("newDictPhonetic");
    [dictTermInput, dictPhoneticInput].forEach(inp => {
      if (inp) {
        inp.addEventListener("keydown", (e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            this.handleAddDictionaryTerm();
          }
        });
      }
    });

    const dictSearchInput = document.getElementById("dictSearchInput");
    if (dictSearchInput) {
      dictSearchInput.addEventListener("input", () => this.filterAndRenderDictionary());
    }
    const dictCatFilter = document.getElementById("dictCategoryFilter");
    if (dictCatFilter) {
      dictCatFilter.addEventListener("change", () => this.filterAndRenderDictionary());
    }

    const refreshDictBtn = document.getElementById("refreshDictBtn");
    if (refreshDictBtn) {
      refreshDictBtn.addEventListener("click", () => this.loadDictionaryTerms());
    }
  },

  loadUserName: async function() {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.get_user_name) return;
    try {
      const res = await window.pywebview.api.get_user_name();
      if (res && res.success && res.name) {
        const input = document.getElementById("userNameInput");
        if (input) input.value = res.name;
      }
      await this.loadCallsignFrequency();
    } catch (e) {
      console.error("Failed to load user name:", e);
    }
  },

  loadCallsignFrequency: async function() {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.get_callsign_frequency) return;
    try {
      const res = await window.pywebview.api.get_callsign_frequency();
      if (res && res.success) {
        const slider = document.getElementById("callsignFrequencySlider");
        const valEl = document.getElementById("callsignFrequencyVal");
        const freqLabels = ["Never", "Seldom", "Often", "Always"];
        const level = res.level !== undefined ? res.level : 2;
        if (slider) slider.value = level;
        if (valEl) valEl.innerText = freqLabels[level] || "Often";
      }
    } catch (e) {
      console.error("Failed to load callsign frequency:", e);
    }
  },

  handleSaveCallsignFrequency: async function(frequency) {
    const statusEl = document.getElementById("callsignFreqStatus");
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.set_callsign_frequency) return;
    try {
      const res = await window.pywebview.api.set_callsign_frequency(frequency);
      if (res && res.success) {
        if (statusEl) {
          const capitalized = frequency.charAt(0).toUpperCase() + frequency.slice(1);
          statusEl.innerText = `✓ Saved frequency: ${capitalized}`;
          statusEl.style.color = "var(--accent-emerald)";
          setTimeout(() => { if (statusEl) statusEl.innerText = ""; }, 2500);
        }
        this.log(`Callsign usage frequency updated: ${frequency}`);
      } else {
        if (statusEl) {
          statusEl.innerText = `Error: ${res?.error || 'Failed to save frequency'}`;
          statusEl.style.color = "var(--status-red)";
        }
      }
    } catch (e) {
      console.error("Failed to save callsign frequency:", e);
    }
  },

  handleSaveUserName: async function() {
    const input = document.getElementById("userNameInput");
    const statusEl = document.getElementById("userNameStatus");
    const name = input?.value?.trim() || "";
    if (!name) return;

    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.set_user_name) return;
    try {
      const res = await window.pywebview.api.set_user_name(name);
      if (res && res.success) {
        if (statusEl) {
          const names = name.split(";").map(n => n.trim()).filter(Boolean);
          const nameDisplay = names.length > 1 ? names.join(", ") : name;
          statusEl.innerText = `✓ Saved callsign(s): ${nameDisplay}`;
          statusEl.style.color = "var(--accent-emerald)";
          setTimeout(() => { if (statusEl) statusEl.innerText = ""; }, 3000);
        }
        this.log(`Preferred user callsigns updated: ${name}`);
      } else {
        if (statusEl) {
          statusEl.innerText = `Error: ${res?.error || 'Failed to save name'}`;
          statusEl.style.color = "var(--status-red)";
        }
      }
    } catch (e) {
      console.error("Failed to save user name:", e);
    }
  },

  saveCategoryPreference: async function(category, enabled, leadTimeDays) {
    const feedback = document.getElementById("prefSaveFeedback");
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.update_user_preference) return;
    try {
      const res = await window.pywebview.api.update_user_preference(category, enabled, leadTimeDays);
      if (res && res.success && feedback) {
        feedback.innerText = `✓ Updated preference for ${category}`;
        feedback.style.opacity = "1";
        setTimeout(() => { if (feedback) feedback.style.opacity = "0"; }, 2500);
      }
    } catch (e) {
      console.error(`Failed to update preference for ${category}:`, e);
      if (feedback) {
        feedback.innerText = `Error saving preference: ${e}`;
        feedback.style.opacity = "1";
      }
    }
  },

  loadUserPreferences: async function() {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.get_user_preferences) return;
    try {
      const res = await window.pywebview.api.get_user_preferences();
      if (res && res.success && res.preferences) {
        res.preferences.forEach(pref => {
          const cat = pref.category;
          const enabled = Boolean(pref.enabled);
          if (cat === "dates") {
            const toggle = document.getElementById("prefDatesToggle");
            if (toggle) toggle.checked = enabled;
            const lead = document.getElementById("prefDatesLeadTime");
            if (lead && pref.lead_time_days !== undefined && pref.lead_time_days !== null) {
              lead.value = String(pref.lead_time_days);
            }
          } else if (cat === "interests") {
            const toggle = document.getElementById("prefInterestsToggle");
            if (toggle) toggle.checked = enabled;
          } else if (cat === "work") {
            const toggle = document.getElementById("prefWorkToggle");
            if (toggle) toggle.checked = enabled;
          } else if (cat === "general") {
            const toggle = document.getElementById("prefGeneralToggle");
            if (toggle) toggle.checked = enabled;
          }
        });
      }
    } catch (e) {
      console.error("Failed to load user preferences:", e);
    }
  },

  loadUserFacts: async function() {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.get_user_facts) return;
    try {
      const res = await window.pywebview.api.get_user_facts();
      if (res && res.success) {
        this.userFactsCache = res.facts || [];
        this.filterAndRenderFacts();
      }
    } catch (e) {
      console.error("Failed to load user facts:", e);
    }
  },

  filterAndRenderFacts: function() {
    const searchVal = (document.getElementById("factsSearchInput")?.value || "").toLowerCase().trim();
    const catVal = document.getElementById("factsCategoryFilter")?.value || "all";

    const filtered = this.userFactsCache.filter(f => {
      const matchesCategory = (catVal === "all" || f.category === catVal);
      const matchesSearch = !searchVal || 
        (f.key && f.key.toLowerCase().includes(searchVal)) || 
        (f.value && f.value.toLowerCase().includes(searchVal)) ||
        (f.category && f.category.toLowerCase().includes(searchVal));
      return matchesCategory && matchesSearch;
    });

    this.renderFactsTable(filtered);
  },

  renderFactsTable: function(facts) {
    const tbody = document.getElementById("factsTableBody");
    const emptyState = document.getElementById("factsEmptyState");
    const countBadge = document.getElementById("factsCountBadge");

    if (countBadge) {
      countBadge.innerText = `${this.userFactsCache.length} FACT${this.userFactsCache.length === 1 ? '' : 'S'}`;
    }

    if (!tbody) return;
    tbody.innerHTML = "";

    if (!facts || facts.length === 0) {
      if (emptyState) emptyState.style.display = "block";
      return;
    }

    if (emptyState) emptyState.style.display = "none";

    facts.forEach(fact => {
      const tr = document.createElement("tr");

      let dateDisplay = "";
      const ts = fact.last_updated || fact.updated_at;
      if (ts) {
        try {
          const d = new Date(ts);
          dateDisplay = d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
        } catch (e) {
          dateDisplay = ts.split("T")[0] || ts;
        }
      }

      tr.innerHTML = `
        <td><span class="fact-badge ${this.escapeHtml(fact.category)}">${this.escapeHtml(fact.category)}</span></td>
        <td class="fact-key">${this.escapeHtml(fact.key)}</td>
        <td class="fact-value">${this.escapeHtml(fact.value)}</td>
        <td class="fact-type">${this.escapeHtml(fact.data_type || "string")}</td>
        <td class="fact-time">${this.escapeHtml(dateDisplay)}</td>
        <td style="text-align: center;">
          <button type="button" class="fact-delete-btn" data-id="${fact.id}" title="Forget / Delete this fact">🗑️ DELETE</button>
        </td>
      `;

      const delBtn = tr.querySelector(".fact-delete-btn");
      if (delBtn) {
        delBtn.addEventListener("click", () => this.handleDeleteFact(fact.id, fact.category, fact.key));
      }

      tbody.appendChild(tr);
    });
  },

  handleAddFact: async function() {
    const catEl = document.getElementById("newFactCategory");
    const keyEl = document.getElementById("newFactKey");
    const valEl = document.getElementById("newFactValue");
    const typeEl = document.getElementById("newFactType");
    const statusEl = document.getElementById("addFactStatus");

    const category = catEl?.value || "general";
    const key = keyEl?.value?.trim();
    const value = valEl?.value?.trim();
    const dataType = typeEl?.value || "string";

    if (!key || !value) {
      if (statusEl) {
        statusEl.innerText = "⚠️ Please provide both a key and a value.";
        statusEl.style.color = "var(--status-yellow)";
      }
      return;
    }

    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.add_user_fact) return;

    try {
      const res = await window.pywebview.api.add_user_fact(category, key, value, dataType);
      if (res && res.success) {
        if (keyEl) keyEl.value = "";
        if (valEl) valEl.value = "";
        if (statusEl) {
          statusEl.innerText = `✓ Remembered: [${category}] ${key}`;
          statusEl.style.color = "var(--accent-emerald)";
          setTimeout(() => { if (statusEl) statusEl.innerText = ""; }, 3000);
        }
        await this.loadUserFacts();
      } else {
        if (statusEl) {
          statusEl.innerText = `Error: ${res?.error || 'Failed to add fact'}`;
          statusEl.style.color = "var(--status-red)";
        }
      }
    } catch (e) {
      console.error("Failed to add user fact:", e);
      if (statusEl) {
        statusEl.innerText = `Error: ${e}`;
        statusEl.style.color = "var(--status-red)";
      }
    }
  },

  handleDeleteFact: async function(factId, category, key) {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.delete_user_fact) return;
    try {
      const res = await window.pywebview.api.delete_user_fact(factId);
      if (res && res.success) {
        this.log(`Deleted user fact: [${category}] ${key}`);
        await this.loadUserFacts();
      }
    } catch (e) {
      console.error("Failed to delete user fact:", e);
    }
  },

  // =========================================================================
  // Custom Lexicon & Phonetic Dictionary (STT/TTS Biasing)
  // =========================================================================
  dictionaryCache: [],

  loadDictionaryTerms: async function() {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.get_dictionary_terms) return;
    try {
      const res = await window.pywebview.api.get_dictionary_terms();
      if (res && res.success) {
        this.dictionaryCache = res.terms || [];
        this.filterAndRenderDictionary();
      }
    } catch (e) {
      console.error("Failed to load dictionary terms:", e);
    }
  },

  filterAndRenderDictionary: function() {
    const searchVal = (document.getElementById("dictSearchInput")?.value || "").toLowerCase().trim();
    const catVal = document.getElementById("dictCategoryFilter")?.value || "all";

    const filtered = this.dictionaryCache.filter(item => {
      const matchesCategory = (catVal === "all" || (item.category || "").toLowerCase() === catVal.toLowerCase());
      const matchesSearch = !searchVal ||
        (item.term && item.term.toLowerCase().includes(searchVal)) ||
        (item.phonetic_guide && item.phonetic_guide.toLowerCase().includes(searchVal)) ||
        (item.category && item.category.toLowerCase().includes(searchVal));
      return matchesCategory && matchesSearch;
    });

    this.renderDictionaryTable(filtered);
  },

  renderDictionaryTable: function(terms) {
    const tbody = document.getElementById("dictTableBody");
    const emptyState = document.getElementById("dictEmptyState");
    const countBadge = document.getElementById("dictCountBadge");

    if (countBadge) {
      countBadge.innerText = `${this.dictionaryCache.length} WORD${this.dictionaryCache.length === 1 ? '' : 'S'}`;
    }

    if (!tbody) return;
    tbody.innerHTML = "";

    if (!terms || terms.length === 0) {
      if (emptyState) emptyState.style.display = "block";
      return;
    }

    if (emptyState) emptyState.style.display = "none";

    terms.forEach(item => {
      const tr = document.createElement("tr");

      let dateDisplay = "";
      const ts = item.created_at;
      if (ts) {
        try {
          const d = new Date(ts);
          dateDisplay = d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
        } catch (e) {
          dateDisplay = ts.split("T")[0] || ts;
        }
      }

      tr.innerHTML = `
        <td><span class="fact-badge ${this.escapeHtml(item.category || 'name')}">${this.escapeHtml(item.category || 'name')}</span></td>
        <td class="fact-key" style="font-weight: 600; color: var(--text-main);">${this.escapeHtml(item.term)}</td>
        <td class="fact-value" style="font-style: italic; color: var(--win-accent);">${this.escapeHtml(item.phonetic_guide)}</td>
        <td class="fact-time">${this.escapeHtml(dateDisplay)}</td>
        <td style="text-align: center;">
          <button type="button" class="dict-delete-btn" data-term="${this.escapeHtml(item.term)}" title="Delete word from dictionary">✕</button>
        </td>
      `;

      const delBtn = tr.querySelector(".dict-delete-btn");
      if (delBtn) {
        delBtn.addEventListener("click", () => this.handleDeleteDictionaryTerm(item.term));
      }

      tbody.appendChild(tr);
    });
  },

  handleAddDictionaryTerm: async function() {
    const termEl = document.getElementById("newDictTerm");
    const phoneticEl = document.getElementById("newDictPhonetic");
    const catEl = document.getElementById("newDictCategory");
    const statusEl = document.getElementById("addDictStatus");

    const term = termEl?.value?.trim();
    const phonetic = phoneticEl?.value?.trim();
    const category = catEl?.value || "name";

    if (!term || !phonetic) {
      if (statusEl) {
        statusEl.innerText = "⚠️ Please provide both a term and a pronunciation hint.";
        statusEl.style.color = "var(--status-yellow)";
      }
      return;
    }

    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.add_dictionary_term) return;

    try {
      const res = await window.pywebview.api.add_dictionary_term(term, phonetic, category);
      if (res && res.success) {
        if (termEl) termEl.value = "";
        if (phoneticEl) phoneticEl.value = "";
        if (statusEl) {
          statusEl.innerText = `✓ Added word: '${term}' (${phonetic})`;
          statusEl.style.color = "var(--accent-emerald)";
          setTimeout(() => { if (statusEl) statusEl.innerText = ""; }, 3000);
        }
        this.log(`Added dictionary term: '${term}' -> '${phonetic}' (${category})`);
        await this.loadDictionaryTerms();
      } else {
        if (statusEl) {
          statusEl.innerText = `Error: ${res?.error || 'Failed to add word'}`;
          statusEl.style.color = "var(--status-red)";
        }
      }
    } catch (e) {
      console.error("Failed to add dictionary term:", e);
      if (statusEl) {
        statusEl.innerText = `Error: ${e}`;
        statusEl.style.color = "var(--status-red)";
      }
    }
  },

  handleDeleteDictionaryTerm: async function(term) {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.remove_dictionary_term) return;
    try {
      const res = await window.pywebview.api.remove_dictionary_term(term);
      if (res && res.success) {
        this.log(`Deleted dictionary term: '${term}'`);
        await this.loadDictionaryTerms();
      }
    } catch (e) {
      console.error("Failed to delete dictionary term:", e);
    }
  },

  // =========================================================================
  // Stored Chats & Manifest Browser Methods
  // =========================================================================
  setupStoredChatsHandlers: function() {
    const searchInput = document.getElementById("storedChatsSearch");
    if (searchInput) {
      let debounceTimer = null;
      searchInput.addEventListener("input", (e) => {
        clearTimeout(debounceTimer);
        debounceTimer = setTimeout(() => {
          this.loadStoredSessions(e.target.value.trim());
        }, 250);
      });
    }

    const refreshBtn = document.getElementById("refreshStoredChatsBtn");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", () => {
        const query = document.getElementById("storedChatsSearch")?.value?.trim() || "";
        this.loadStoredSessions(query);
      });
    }

    const clearAllBtn = document.getElementById("clearAllChatsBtn");
    if (clearAllBtn) {
      clearAllBtn.addEventListener("click", () => this.clearAllStoredSessions());
    }

    const deleteCurrentBtn = document.getElementById("deleteCurrentSessionBtn");
    if (deleteCurrentBtn) {
      deleteCurrentBtn.addEventListener("click", () => {
        if (this.selectedStoredSessionId) {
          this.deleteStoredSession(this.selectedStoredSessionId);
        }
      });
    }
  },

  loadStoredSessions: async function(query = "") {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.get_stored_sessions) {
      return;
    }

    try {
      const res = await window.pywebview.api.get_stored_sessions(query);
      if (res && res.success) {
        this.storedSessions = res.sessions || [];
        const countEl = document.getElementById("storedChatsCount");
        if (countEl) {
          countEl.innerText = `${this.storedSessions.length} SESSION${this.storedSessions.length === 1 ? '' : 'S'}`;
        }
        this.renderStoredSessionsList(this.storedSessions);
        
        if (this.selectedStoredSessionId) {
          const exists = this.storedSessions.some(s => s.session_id === this.selectedStoredSessionId);
          if (exists) {
            this.selectStoredSession(this.selectedStoredSessionId);
          } else {
            this.resetStoredSessionDetail();
          }
        }
      } else {
        console.error("Failed to load stored sessions:", res?.error);
      }
    } catch (e) {
      console.error("Error calling get_stored_sessions:", e);
    }
  },

  renderStoredSessionsList: function(sessions) {
    const listEl = document.getElementById("storedSessionsList");
    if (!listEl) return;

    if (!sessions || sessions.length === 0) {
      listEl.innerHTML = `<div class="stored-empty-state">No archived chat sessions found.</div>`;
      return;
    }

    listEl.innerHTML = sessions.map(s => {
      const isSelected = s.session_id === this.selectedStoredSessionId;
      const previewText = this.escapeHtml(s.preview || "No user input in this session.");
      const dateStr = s.date || "Unknown date";
      const timeStr = s.time || "";
      const turnCount = s.turn_count || 0;
      const durationSec = s.duration_seconds || 0;

      const topics = (s.topics || []).slice(0, 3);
      const topicChips = topics.map(t => `<span class="session-tag-chip">${this.escapeHtml(t)}</span>`).join("");

      return `
        <div class="session-card ${isSelected ? 'selected' : ''}" data-session-id="${this.escapeHtml(s.session_id)}">
          <div class="session-card-header">
            <span class="session-card-date">${this.escapeHtml(dateStr)} ${this.escapeHtml(timeStr)}</span>
            <button type="button" class="session-card-del-btn" title="Delete session transcript" data-del-id="${this.escapeHtml(s.session_id)}">✕</button>
          </div>
          <div class="session-card-preview">${previewText}</div>
          <div class="session-card-meta">
            <span>${turnCount} turn${turnCount === 1 ? '' : 's'}</span> · 
            <span>${durationSec}s</span>
          </div>
          ${topicChips ? `<div class="session-card-tags">${topicChips}</div>` : ''}
        </div>
      `;
    }).join("");

    listEl.querySelectorAll(".session-card").forEach(card => {
      const sid = card.dataset.sessionId;
      card.addEventListener("click", () => {
        this.selectStoredSession(sid);
      });
    });

    listEl.querySelectorAll(".session-card-del-btn").forEach(btn => {
      const sid = btn.dataset.delId;
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        this.deleteStoredSession(sid);
      });
    });
  },

  selectStoredSession: async function(sessionId) {
    if (!sessionId) return;
    this.selectedStoredSessionId = sessionId;

    const listEl = document.getElementById("storedSessionsList");
    if (listEl) {
      listEl.querySelectorAll(".session-card").forEach(card => {
        if (card.dataset.sessionId === sessionId) {
          card.classList.add("selected");
        } else {
          card.classList.remove("selected");
        }
      });
    }

    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.get_session_transcript) {
      return;
    }

    try {
      const res = await window.pywebview.api.get_session_transcript(sessionId);
      if (res && res.success && res.session) {
        this.renderStoredSessionDetail(res.session);
      } else {
        console.error("Failed to load session transcript:", res?.error);
      }
    } catch (e) {
      console.error("Error calling get_session_transcript:", e);
    }
  },

  renderStoredSessionDetail: function(session) {
    const placeholder = document.getElementById("storedDetailPlaceholder");
    const content = document.getElementById("storedDetailContent");
    if (placeholder) placeholder.style.display = "none";
    if (content) content.style.display = "flex";

    const sidEl = document.getElementById("detailSessionId");
    if (sidEl) sidEl.innerText = session.session_id || "";

    const dateEl = document.getElementById("detailSessionDate");
    if (dateEl) dateEl.innerText = session.date || "";

    const timeEl = document.getElementById("detailSessionTime");
    if (timeEl) timeEl.innerText = session.time || "";

    const turnsCountEl = document.getElementById("detailSessionTurns");
    if (turnsCountEl) {
      const tc = session.turn_count || 0;
      turnsCountEl.innerText = `${tc} turn${tc === 1 ? '' : 's'}`;
    }

    const durEl = document.getElementById("detailSessionDuration");
    if (durEl) durEl.innerText = `${session.duration_seconds || 0}s`;

    const fpathEl = document.getElementById("detailFilePath");
    if (fpathEl) fpathEl.innerText = `data/chats/${session.session_id}.json`;

    const manifest = session.manifest;
    const badgeEl = document.getElementById("manifestStatusBadge");
    if (badgeEl) {
      if (manifest) {
        badgeEl.className = "manifest-status-badge indexed";
        badgeEl.innerText = "INDEXED";
      } else {
        badgeEl.className = "manifest-status-badge pending";
        badgeEl.innerText = "NO CARD";
      }
    }

    const renderTagCloud = (containerId, items, pillClass) => {
      const container = document.getElementById(containerId);
      if (!container) return;
      if (!items || items.length === 0) {
        container.innerHTML = `<span class="empty-tag-placeholder">None recorded</span>`;
      } else {
        container.innerHTML = items.map(it => 
          `<span class="manifest-pill ${pillClass}">${this.escapeHtml(String(it))}</span>`
        ).join("");
      }
    };

    renderTagCloud("detailTopicsList", manifest?.topics, "topic");
    renderTagCloud("detailEntitiesList", manifest?.entities, "entity");
    renderTagCloud("detailActionsList", manifest?.actions, "action");
    renderTagCloud("detailUnresolvedList", manifest?.unresolved, "unresolved");

    const turnsContainer = document.getElementById("storedTranscriptTurns");
    if (turnsContainer) {
      const turns = session.turns || [];
      if (turns.length === 0) {
        turnsContainer.innerHTML = `<div class="stored-empty-state">No recorded dialogue turns for this session.</div>`;
      } else {
        turnsContainer.innerHTML = turns.map(t => {
          const role = (t.role || "user").toLowerCase();
          const roleLabel = role === "user" ? "USER" : (this.agentName || "SOLENETH").toUpperCase();
          const timeStr = t.timestamp ? new Date(t.timestamp * 1000).toLocaleTimeString() : "";
          const text = this.escapeHtml(t.text || "");
          const tools = t.tools_used || [];
          const toolsBadges = tools.map(tool => 
            `<span class="stored-tool-badge">🔧 ${this.escapeHtml(tool)}</span>`
          ).join("");

          return `
            <div class="stored-turn-bubble ${role}">
              <div class="stored-turn-meta">
                <span class="stored-turn-role">${this.escapeHtml(roleLabel)}</span>
                <span class="stored-turn-time">${this.escapeHtml(timeStr)}</span>
              </div>
              <div class="stored-turn-text">${text}</div>
              ${toolsBadges ? `<div class="stored-tools-badges">${toolsBadges}</div>` : ''}
            </div>
          `;
        }).join("");
      }
    }
  },

  resetStoredSessionDetail: function() {
    this.selectedStoredSessionId = null;
    const placeholder = document.getElementById("storedDetailPlaceholder");
    const content = document.getElementById("storedDetailContent");
    if (placeholder) placeholder.style.display = "flex";
    if (content) content.style.display = "none";
  },

  deleteStoredSession: async function(sessionId) {
    if (!sessionId) return;
    if (!confirm(`Are you sure you want to permanently delete session "${sessionId}"?\nThis removes both the transcript file and semantic index entry.`)) {
      return;
    }

    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.delete_stored_session) {
      return;
    }

    try {
      const res = await window.pywebview.api.delete_stored_session(sessionId);
      if (res && res.success) {
        this.log(`Deleted session "${sessionId}".`);
        if (this.selectedStoredSessionId === sessionId) {
          this.resetStoredSessionDetail();
        }
        const query = document.getElementById("storedChatsSearch")?.value?.trim() || "";
        await this.loadStoredSessions(query);
      } else {
        alert(`Failed to delete session: ${res?.error || 'Unknown error'}`);
      }
    } catch (e) {
      console.error("Error deleting session:", e);
      alert(`Error deleting session: ${e}`);
    }
  },

  clearAllStoredSessions: async function() {
    if (!confirm("Are you sure you want to permanently purge ALL archived sessions?\nThis action cannot be undone and deletes all transcript JSON files and SQLite indexes.")) {
      return;
    }

    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.clear_all_stored_sessions) {
      return;
    }

    try {
      const res = await window.pywebview.api.clear_all_stored_sessions();
      if (res && res.success) {
        this.log("Purged all stored session transcripts and SQLite index records.");
        this.resetStoredSessionDetail();
        await this.loadStoredSessions("");
      } else {
        alert(`Failed to purge sessions: ${res?.error || 'Unknown error'}`);
      }
    } catch (e) {
      console.error("Error clearing all sessions:", e);
      alert(`Error clearing all sessions: ${e}`);
    }
  },

  // =========================================================================
  // Unified Documents Hub (Dossiers / DOCX / PPTX / XLSX)
  // =========================================================================
  activeDocCategory: "dossiers",

  setupDossiersHandlers: function() {
    const catTabs = document.querySelectorAll("#docCategoryTabs .doc-cat-tab");
    catTabs.forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextCat = btn.dataset.docCat || "dossiers";
        this.switchDocumentCategory(nextCat);
      });
    });

    const openFolderBtn = document.getElementById("openDocFolderBtn");
    if (openFolderBtn) {
      openFolderBtn.addEventListener("click", async () => {
        if (window.pywebview?.api?.open_document_folder) {
          await window.pywebview.api.open_document_folder(this.activeDocCategory || "dossiers");
        }
      });
    }

    const searchInput = document.getElementById("dossiersSearch");
    if (searchInput) {
      let debounceTimer = null;
      searchInput.addEventListener("input", (e) => {
        clearTimeout(debounceTimer);
        debounceTimer = setTimeout(() => {
          this.loadDossiers(e.target.value.trim());
        }, 250);
      });
    }

    const refreshBtn = document.getElementById("refreshDossiersBtn");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", () => {
        const query = document.getElementById("dossiersSearch")?.value?.trim() || "";
        this.loadDossiers(query);
      });
    }

    const copyRichBtn = document.getElementById("copyDossierRichBtn");
    if (copyRichBtn) {
      copyRichBtn.addEventListener("click", () => this.copyDossierFormatted());
    }

    const copyMdBtn = document.getElementById("copyDossierMdBtn");
    if (copyMdBtn) {
      copyMdBtn.addEventListener("click", () => this.copyDossierMarkdown());
    }

    const toggleThemeBtn = document.getElementById("toggleDossierThemeBtn");
    if (toggleThemeBtn) {
      toggleThemeBtn.addEventListener("click", () => this.toggleDossierTheme());
    }

    const openBtn = document.getElementById("openDossierExternalBtn");
    if (openBtn) {
      openBtn.addEventListener("click", () => this.openDossierExternal());
    }

    const printBtn = document.getElementById("printDossierBtn");
    if (printBtn) {
      printBtn.addEventListener("click", () => this.printCurrentDossier());
    }

    const syncBtn = document.getElementById("syncDocToDriveBtn");
    if (syncBtn) {
      syncBtn.addEventListener("click", () => this.syncDocumentToDrive());
    }

    const openDriveBtn = document.getElementById("openDocInDriveBtn");
    if (openDriveBtn) {
      openDriveBtn.addEventListener("click", () => {
        if (this.selectedDocDriveUrl && window.pywebview?.api?.open_external_url) {
          window.pywebview.api.open_external_url(this.selectedDocDriveUrl).catch(() => {});
        }
      });
    }

    const removeDriveBtn = document.getElementById("removeDocFromDriveBtn");
    if (removeDriveBtn) {
      removeDriveBtn.addEventListener("click", () => this.removeDocumentFromDrive());
    }

    const renameBtn = document.getElementById("renameDocBtn");
    if (renameBtn) {
      renameBtn.addEventListener("click", () => this.startInlineDocRename());
    }
    const saveRenameBtn = document.getElementById("docTitleSaveBtn");
    if (saveRenameBtn) {
      saveRenameBtn.addEventListener("click", () => this.commitInlineDocRename());
    }
    const cancelRenameBtn = document.getElementById("docTitleCancelBtn");
    if (cancelRenameBtn) {
      cancelRenameBtn.addEventListener("click", () => this.cancelInlineDocRename());
    }
    const renameInput = document.getElementById("docTitleEditInput");
    if (renameInput) {
      renameInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          this.commitInlineDocRename();
        } else if (e.key === "Escape") {
          e.preventDefault();
          this.cancelInlineDocRename();
        }
      });
    }

    const delBtn = document.getElementById("deleteCurrentDossierBtn");
    if (delBtn) {
      delBtn.addEventListener("click", () => {
        if (this.selectedDossierFilename) {
          this.deleteDossier(this.selectedDossierFilename);
        }
      });
    }

    const zoomSel = document.getElementById("dossierZoomSelect");
    if (zoomSel) {
      zoomSel.addEventListener("change", (e) => this.setDossierZoom(e.target.value));
    }

    const zoomOutBtn = document.getElementById("dossierZoomOutBtn");
    if (zoomOutBtn) {
      zoomOutBtn.addEventListener("click", () => this.stepDossierZoom(-1));
    }

    const zoomInBtn = document.getElementById("dossierZoomInBtn");
    if (zoomInBtn) {
      zoomInBtn.addEventListener("click", () => this.stepDossierZoom(1));
    }
  },

  switchDocumentCategory: function(category) {
    const cleanCat = ["dossiers", "docx", "pptx", "xlsx", "pdf"].includes(category) ? category : "dossiers";
    this.activeDocCategory = cleanCat;
    document.querySelectorAll("#docCategoryTabs .doc-cat-tab").forEach((btn) => {
      const isAct = btn.dataset.docCat === cleanCat;
      btn.classList.toggle("active", isAct);
      btn.setAttribute("aria-selected", isAct ? "true" : "false");
    });
    this.resetDossierDetail();
    const query = document.getElementById("dossiersSearch")?.value?.trim() || "";
    this.loadDossiers(query);
  },

  loadDossiers: async function(query = "") {
    const cat = this.activeDocCategory || "dossiers";
    const api = window.pywebview?.api;
    if (!api) return;
    try {
      let res = null;
      if (api.get_documents) {
        res = await api.get_documents(cat, query);
      } else if (cat === "dossiers" && api.get_dossiers) {
        res = await api.get_dossiers(query);
      }
      if (res && res.success) {
        const docs = res.documents || res.dossiers || [];
        this.dossiers = docs;
        const countEl = document.getElementById("dossiersCount");
        if (countEl) {
          const labels = {
            dossiers: ["DOSSIER", "DOSSIERS"],
            docx: ["DOCX", "DOCX"],
            pptx: ["DECK", "DECKS"],
            xlsx: ["SHEET", "SHEETS"],
          };
          const [sing, plur] = labels[cat] || ["FILE", "FILES"];
          countEl.innerText = `${docs.length} ${docs.length === 1 ? sing : plur}`;
        }
        this.renderDossiersList(docs, cat);
        if (this.selectedDossierFilename) {
          const exists = docs.some(d => d.filename === this.selectedDossierFilename);
          if (exists) {
            this.selectDossier(this.selectedDossierFilename);
          } else {
            this.resetDossierDetail();
          }
        }
      }
    } catch (e) {
      console.error("Error loading documents:", e);
    }
  },

  renderDossiersList: function(dossiers, category = "dossiers") {
    const listEl = document.getElementById("dossiersList");
    if (!listEl) return;

    if (!dossiers || dossiers.length === 0) {
      const folderHint = `data/${category}/`;
      listEl.innerHTML = `<div class="stored-empty-state">No saved ${this.escapeHtml(category.toUpperCase())} files found in ${this.escapeHtml(folderHint)}.</div>`;
      return;
    }

    listEl.innerHTML = dossiers.map(d => {
      const isSelected = d.filename === this.selectedDossierFilename;
      const title = this.escapeHtml(d.title || d.filename);
      const preview = this.escapeHtml(d.preview || `${category.toUpperCase()} document`);
      const dateStr = this.escapeHtml(d.date || "");
      const timeStr = this.escapeHtml(d.time || "");
      const metaSummary = this.escapeHtml(
        d.meta_summary || `${d.word_count || 0} words · ${(d.category || "general").toUpperCase()}`
      );
      const driveState = d.drive_sync_state || (d.drive_synced ? "synced" : "unsynced");
      let driveBadgeHtml = "";
      if (driveState === "synced") {
        driveBadgeHtml = `<span class="doc-drive-badge synced" title="Synced to Google Drive">☁️ Synced</span>`;
      } else if (driveState === "outdated") {
        driveBadgeHtml = `<span class="doc-drive-badge outdated" title="Modified locally since last Drive sync">↻ Update</span>`;
      }

      return `
        <div class="session-card ${isSelected ? "selected" : ""}" data-dossier-file="${this.escapeHtml(d.filename)}">
          <div class="session-card-header">
            <span class="session-card-date">${dateStr} ${timeStr}</span>
            <button type="button" class="session-card-del-btn" title="Delete file" data-del-dossier="${this.escapeHtml(d.filename)}">✕</button>
          </div>
          <div class="session-card-preview" style="font-weight: 600; color: var(--text-main);">${title}</div>
          <div class="session-card-preview" style="opacity: 0.78; font-size: 11px;">${preview}</div>
          <div class="session-card-meta">
            <span>${metaSummary}</span>
            ${driveBadgeHtml}
          </div>
        </div>
      `;
    }).join("");

    listEl.querySelectorAll(".session-card").forEach(card => {
      const fname = card.dataset.dossierFile;
      card.addEventListener("click", () => this.selectDossier(fname));
    });

    listEl.querySelectorAll(".session-card-del-btn").forEach(btn => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        this.deleteDossier(btn.dataset.delDossier);
      });
    });
  },

  selectDossier: async function(filename) {
    const cat = this.activeDocCategory || "dossiers";
    const api = window.pywebview?.api;
    if (!filename || !api) return;
    this.selectedDossierFilename = filename;

    document.querySelectorAll("#dossiersList .session-card").forEach(c => {
      c.classList.toggle("selected", c.dataset.dossierFile === filename);
    });

    try {
      let res = null;
      if (api.get_document_content) {
        res = await api.get_document_content(cat, filename);
      } else if (cat === "dossiers" && api.get_dossier_content) {
        res = await api.get_dossier_content(filename);
      }
      const d = res && res.success ? (res.document || res.dossier) : null;
      if (!d) return;

      this.selectedDossierMarkdown = d.content_markdown || d.plain_text || "";

      const placeholder = document.getElementById("dossierDetailPlaceholder");
      const view = document.getElementById("dossierDetailView");
      if (placeholder) placeholder.style.display = "none";
      if (view) view.classList.remove("hidden");

      const titleEl = document.getElementById("dossierDetailTitle");
      if (titleEl) titleEl.innerText = d.title || d.filename;
      this.cancelInlineDocRename();

      const metaEl = document.getElementById("dossierDetailMeta");
      if (metaEl) {
        metaEl.innerText = d.meta_summary || `${d.date || ""} ${d.time || ""} · ${(d.category || cat).toUpperCase()}`;
      }
      this.updateDocDriveSyncUI(d);

      // Context-aware toolbar copy labels
      const copyRichBtn = document.getElementById("copyDossierRichBtn");
      const copyMdBtn = document.getElementById("copyDossierMdBtn");
      const zoomGroup = view ? view.querySelector(".dossier-zoom-group") : null;
      const themeBtn = document.getElementById("toggleDossierThemeBtn");
      const printBtn = document.getElementById("printDossierBtn");
      const isPdf = (cat === "pdf" || d.preview_kind === "pdf");

      if (zoomGroup) zoomGroup.style.display = isPdf ? "none" : "";
      if (themeBtn) themeBtn.style.display = isPdf ? "none" : "";
      if (printBtn) printBtn.style.display = isPdf ? "none" : "";
      if (copyRichBtn) {
        if (cat === "dossiers") copyRichBtn.innerText = "📋 COPY FOR WORD/DOCS";
        else if (cat === "xlsx") copyRichBtn.innerText = "📋 COPY TABLE";
        else copyRichBtn.innerText = "📋 COPY TEXT";
        copyRichBtn.style.display = (!isPdf || Boolean(d.plain_text)) ? "" : "none";
      }
      if (copyMdBtn) {
        copyMdBtn.style.display = cat === "dossiers" ? "" : "none";
      }

      const pageEl = document.getElementById("dossierPaperPage");
      if (pageEl) {
        pageEl.innerHTML = d.rendered_html || "";
        pageEl.classList.toggle("is-pdf-mode", isPdf);
        if (pageEl.parentElement) {
          pageEl.parentElement.classList.toggle("is-pdf-mode", isPdf);
        }
        if (isPdf) {
          pageEl.classList.remove("fixed-page", "dark-mode");
          pageEl.style.zoom = "1";
        } else {
          // Wrap plain tables so wide multi-column tables scroll cleanly inside the page bounds
          pageEl.querySelectorAll("table").forEach(tbl => {
            if (!tbl.parentElement || !tbl.parentElement.classList.contains("dossier-table-wrap")) {
              const wrap = document.createElement("div");
              wrap.className = "dossier-table-wrap";
              tbl.parentNode.insertBefore(wrap, tbl);
              wrap.appendChild(tbl);
            }
          });

          // Wire interactive XLSX sheet tabs if present
          pageEl.querySelectorAll(".doc-xlsx-tab-btn").forEach((tabBtn) => {
            tabBtn.addEventListener("click", () => {
              const idx = tabBtn.dataset.xlsxSheet;
              pageEl.querySelectorAll(".doc-xlsx-tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.xlsxSheet === idx));
              pageEl.querySelectorAll(".doc-xlsx-sheet").forEach((s) => s.classList.toggle("active", s.dataset.sheetIdx === idx));
              this.syncDossierPrintMount();
            });
          });

          // Wire PPTX Speaker Notes show/hide toggle if present
          const notesChk = pageEl.querySelector("#togglePptxNotesChk");
          if (notesChk) {
            notesChk.addEventListener("change", () => {
              const hide = !notesChk.checked;
              pageEl.querySelectorAll(".doc-pptx-notes").forEach((n) => n.classList.toggle("hidden-notes", hide));
              this.syncDossierPrintMount();
            });
          }

          pageEl.classList.toggle("dark-mode", Boolean(this.dossierDarkMode));
          this.applyDossierZoom();
        }
        this.syncDossierPrintMount();
        const canvas = pageEl.parentElement;
        if (canvas) {
          canvas.scrollTop = 0;
          canvas.scrollLeft = 0;
        }
      }
    } catch (e) {
      console.error("Error loading document content:", e);
    }
  },

  resetDossierDetail: function() {
    this.selectedDossierFilename = null;
    this.selectedDossierMarkdown = "";
    this.selectedDocDriveUrl = "";
    const openDriveBtn = document.getElementById("openDocInDriveBtn");
    if (openDriveBtn) openDriveBtn.classList.add("hidden");
    const removeDriveBtn = document.getElementById("removeDocFromDriveBtn");
    if (removeDriveBtn) removeDriveBtn.classList.add("hidden");
    const pageEl = document.getElementById("dossierPaperPage");
    if (pageEl) {
      pageEl.innerHTML = "";
      pageEl.classList.remove("is-pdf-mode");
      if (pageEl.parentElement) pageEl.parentElement.classList.remove("is-pdf-mode");
    }
    const placeholder = document.getElementById("dossierDetailPlaceholder");
    const view = document.getElementById("dossierDetailView");
    if (placeholder) placeholder.style.display = "flex";
    if (view) view.classList.add("hidden");
    if (window.pywebview?.api?.clear_active_viewer_document) {
      window.pywebview.api.clear_active_viewer_document().catch(() => {});
    }
  },

  deleteDossier: async function(filename) {
    if (!filename) return;
    const cat = this.activeDocCategory || "dossiers";
    if (!confirm(`Are you sure you want to permanently delete "${filename}" from data/${cat}/?`)) {
      return;
    }
    const api = window.pywebview?.api;
    if (!api) return;
    try {
      const res = api.delete_document
        ? await api.delete_document(cat, filename)
        : (api.delete_dossier ? await api.delete_dossier(filename) : null);
      if (res && res.success) {
        if (this.selectedDossierFilename === filename) {
          this.resetDossierDetail();
        }
        const query = document.getElementById("dossiersSearch")?.value?.trim() || "";
        await this.loadDossiers(query);
      } else {
        alert(`Failed to delete document: ${res?.error || "Unknown error"}`);
      }
    } catch (e) {
      console.error("Error deleting document:", e);
    }
  },

  copyDossierFormatted: async function() {
    const cat = this.activeDocCategory || "dossiers";
    const api = window.pywebview?.api;
    if (!this.selectedDossierFilename || !api) return;
    const btn = document.getElementById("copyDossierRichBtn");
    const orig = btn ? btn.innerText : "";
    try {
      const res = api.copy_document_rich_html
        ? await api.copy_document_rich_html(cat, this.selectedDossierFilename)
        : (api.copy_dossier_rich_html ? await api.copy_dossier_rich_html(this.selectedDossierFilename) : null);
      if (res && res.success && btn) {
        btn.innerText = "✓ COPIED!";
        setTimeout(() => { btn.innerText = orig; }, 1600);
      }
    } catch (e) {
      console.error("Copy document error:", e);
    }
  },

  copyDossierMarkdown: async function() {
    if (!this.selectedDossierMarkdown) return;
    const btn = document.getElementById("copyDossierMdBtn");
    const orig = btn ? btn.innerText : "MD";
    try {
      await navigator.clipboard.writeText(this.selectedDossierMarkdown);
      if (btn) {
        btn.innerText = "✓";
        setTimeout(() => { btn.innerText = orig; }, 1500);
      }
    } catch (e) {
      console.error("Copy Markdown error:", e);
    }
  },

  applyDossierThemeUI: function() {
    const pageEl = document.getElementById("dossierPaperPage");
    if (pageEl) pageEl.classList.toggle("dark-mode", Boolean(this.dossierDarkMode));
    const btn = document.getElementById("toggleDossierThemeBtn");
    if (btn) btn.innerText = this.dossierDarkMode ? "☀️ PAPER" : "🌙 DARK";
  },

  toggleDossierTheme: async function() {
    this.dossierDarkMode = !this.dossierDarkMode;
    this.applyDossierThemeUI();
    try {
      if (window.pywebview?.api?.save_dossier_theme) {
        await window.pywebview.api.save_dossier_theme(this.dossierDarkMode ? "dark" : "paper");
      }
    } catch (e) {
      console.warn("Could not save dossier theme preference:", e);
    }
  },

  openDossierExternal: async function() {
    const cat = this.activeDocCategory || "dossiers";
    const api = window.pywebview?.api;
    if (!this.selectedDossierFilename || !api) return;
    if (api.open_document_file) {
      await api.open_document_file(cat, this.selectedDossierFilename);
    } else if (api.open_dossier_file) {
      await api.open_dossier_file(this.selectedDossierFilename);
    }
  },

  updateDocDriveSyncUI: function(doc) {
    this.selectedDocDriveUrl = (doc && doc.drive_url) ? String(doc.drive_url) : "";
    const state = (doc && doc.drive_sync_state) || (doc && doc.drive_synced ? "synced" : "unsynced");
    const syncBtn = document.getElementById("syncDocToDriveBtn");
    if (syncBtn) {
      syncBtn.classList.remove("is-synced", "is-outdated");
      syncBtn.disabled = false;
      if (state === "synced") {
        syncBtn.innerText = "✓ SYNCED (RE-SYNC)";
        syncBtn.classList.add("is-synced");
        syncBtn.title = "Already synced to Google Drive — click to update in place";
      } else if (state === "outdated") {
        syncBtn.innerText = "↻ UPDATE IN DRIVE";
        syncBtn.classList.add("is-outdated");
        syncBtn.title = "Modified locally since last sync — click to update existing Google Drive file";
      } else {
        syncBtn.innerText = "☁️ SYNC TO DRIVE";
        syncBtn.title = "Upload and organize this file in Google Drive (/Soleneth/...)";
      }
    }
    const openDriveBtn = document.getElementById("openDocInDriveBtn");
    if (openDriveBtn) {
      openDriveBtn.classList.toggle("hidden", !this.selectedDocDriveUrl);
    }
    const isSynced = Boolean(
      doc && (doc.drive_synced || doc.drive_file_id || doc.drive_url || state === "synced" || state === "outdated")
    );
    const removeDriveBtn = document.getElementById("removeDocFromDriveBtn");
    if (removeDriveBtn) {
      removeDriveBtn.classList.toggle("hidden", !isSynced);
      removeDriveBtn.disabled = false;
      removeDriveBtn.innerText = "☁️ REMOVE FROM DRIVE";
    }
  },

  syncDocumentToDrive: async function() {
    const cat = this.activeDocCategory || "dossiers";
    const api = window.pywebview?.api;
    if (!this.selectedDossierFilename || !api || !api.sync_document_to_drive) return;
    const targetFile = this.selectedDossierFilename;
    const btn = document.getElementById("syncDocToDriveBtn");
    const orig = btn ? btn.innerText : "☁️ SYNC TO DRIVE";
    if (btn) {
      btn.disabled = true;
      btn.innerText = "☁️ SYNCING...";
    }
    try {
      const res = await api.sync_document_to_drive(cat, targetFile);
      if (res && res.success) {
        const syncedUrl = res.drive_url || res.url || "";
        if (Array.isArray(this.dossiers)) {
          const item = this.dossiers.find(d => d.filename === targetFile);
          if (item) {
            item.drive_synced = true;
            item.drive_sync_state = "synced";
            item.drive_url = syncedUrl;
            item.drive_file_id = res.file_id || item.drive_file_id || "";
            item.drive_folder = res.drive_folder || item.drive_folder || "";
          }
          this.renderDossiersList(this.dossiers, cat);
        }
        this.updateDocDriveSyncUI({
          drive_synced: true,
          drive_sync_state: "synced",
          drive_url: syncedUrl,
        });
        const verb = res.updated ? "Updated" : "Synced";
        this.log(`${verb} '${targetFile}' in Google Drive (${res.drive_folder || "Soleneth"}).`);
      } else {
        if (btn) {
          btn.innerText = orig;
          btn.disabled = false;
        }
        alert(`Google Drive Sync failed:\n${res?.error || "Unknown error"}`);
      }
    } catch (e) {
      console.error("Sync to Drive error:", e);
      if (btn) {
        btn.innerText = orig;
        btn.disabled = false;
      }
      alert(`Google Drive Sync error: ${e}`);
    }
  },

  removeDocumentFromDrive: async function() {
    const cat = this.activeDocCategory || "dossiers";
    const api = window.pywebview?.api;
    if (!this.selectedDossierFilename || !api || !api.remove_document_from_drive) return;
    const targetFile = this.selectedDossierFilename;
    if (!confirm(`Remove "${targetFile}" from Google Drive?\n\nYour local copy in Soleneth will be kept.`)) {
      return;
    }
    const btn = document.getElementById("removeDocFromDriveBtn");
    const orig = btn ? btn.innerText : "☁️ REMOVE FROM DRIVE";
    if (btn) {
      btn.disabled = true;
      btn.innerText = "☁️ REMOVING...";
    }
    try {
      const res = await api.remove_document_from_drive(cat, targetFile);
      if (res && res.success) {
        if (Array.isArray(this.dossiers)) {
          const item = this.dossiers.find(d => d.filename === targetFile);
          if (item) {
            item.drive_synced = false;
            item.drive_sync_state = "unsynced";
            item.drive_url = "";
            item.drive_file_id = "";
            item.drive_folder = "";
          }
          this.renderDossiersList(this.dossiers, cat);
        }
        this.updateDocDriveSyncUI({
          drive_synced: false,
          drive_sync_state: "unsynced",
          drive_url: "",
          drive_file_id: "",
        });
        this.log(`Removed '${targetFile}' from Google Drive (local copy kept).`);
      } else {
        if (btn) {
          btn.innerText = orig;
          btn.disabled = false;
        }
        alert(`Remove from Drive failed:\n${res?.error || "Unknown error"}`);
      }
    } catch (e) {
      console.error("Remove from Drive error:", e);
      if (btn) {
        btn.innerText = orig;
        btn.disabled = false;
      }
      alert(`Remove from Drive error: ${e}`);
    }
  },

  startInlineDocRename: function() {
    if (!this.selectedDossierFilename) return;
    const titleEl = document.getElementById("dossierDetailTitle");
    const editBtn = document.getElementById("renameDocBtn");
    const wrap = document.getElementById("docTitleEditWrap");
    const input = document.getElementById("docTitleEditInput");
    if (!titleEl || !wrap || !input) return;
    input.value = titleEl.innerText.trim();
    titleEl.style.display = "none";
    if (editBtn) editBtn.style.display = "none";
    wrap.classList.remove("hidden");
    input.focus();
    input.select();
  },

  cancelInlineDocRename: function() {
    const titleEl = document.getElementById("dossierDetailTitle");
    const editBtn = document.getElementById("renameDocBtn");
    const wrap = document.getElementById("docTitleEditWrap");
    if (titleEl) titleEl.style.display = "";
    if (editBtn) editBtn.style.display = "";
    if (wrap) wrap.classList.add("hidden");
  },

  commitInlineDocRename: async function() {
    const cat = this.activeDocCategory || "dossiers";
    const api = window.pywebview?.api;
    const input = document.getElementById("docTitleEditInput");
    const newTitle = (input?.value || "").trim();
    if (!this.selectedDossierFilename || !api?.rename_document) {
      this.cancelInlineDocRename();
      return;
    }
    if (!newTitle) {
      alert("Document title cannot be empty.");
      return;
    }
    try {
      const res = await api.rename_document(cat, this.selectedDossierFilename, newTitle);
      if (res && res.success) {
        this.selectedDossierFilename = res.new_filename || this.selectedDossierFilename;
        this.cancelInlineDocRename();
        const query = document.getElementById("dossiersSearch")?.value?.trim() || "";
        await this.loadDossiers(query);
      } else {
        alert(`Rename failed: ${res?.error || "Unknown error"}`);
      }
    } catch (e) {
      console.error("Rename document error:", e);
      alert(`Rename error: ${e}`);
    }
  },

  syncDossierPrintMount: function() {
    const pageEl = document.getElementById("dossierPaperPage");
    let mount = document.getElementById("dossierPrintMount");
    if (!mount) {
      mount = document.createElement("div");
      mount.id = "dossierPrintMount";
      mount.className = "dossier-print-mount";
      mount.setAttribute("aria-hidden", "true");
      document.body.appendChild(mount);
    }
    mount.innerHTML = pageEl ? pageEl.innerHTML : "";
  },

  printCurrentDossier: function() {
    this._isPrintingDossier = true;
    this.syncDossierPrintMount();
    // Wait one tick so any in-flight 150ms telemetry bridge call finishes before window.print() locks the JS thread
    setTimeout(() => {
      try {
        window.print();
      } finally {
        this._isPrintingDossier = false;
      }
    }, 80);
  },

  setDossierZoom: function(val) {
    this.dossierZoom = val || "fit";
    const sel = document.getElementById("dossierZoomSelect");
    if (sel && sel.value !== this.dossierZoom) {
      sel.value = this.dossierZoom;
    }
    this.applyDossierZoom();
  },

  stepDossierZoom: function(delta) {
    const levels = ["0.75", "0.9", "1", "1.25", "1.5", "1.75", "2"];
    const current = this.dossierZoom === "fit" ? "1" : String(this.dossierZoom);
    let idx = levels.indexOf(current);
    if (idx === -1) idx = 2;
    const nextIdx = Math.max(0, Math.min(levels.length - 1, idx + delta));
    this.setDossierZoom(levels[nextIdx]);
  },

  applyDossierZoom: function() {
    const pageEl = document.getElementById("dossierPaperPage");
    if (!pageEl) return;
    if (this.dossierZoom === "fit") {
      pageEl.classList.remove("fixed-page");
      pageEl.style.zoom = "1";
    } else {
      pageEl.classList.add("fixed-page");
      pageEl.style.zoom = String(this.dossierZoom);
    }
  }
};

// Bootstrap on pywebview ready or window load
function isPywebviewApiReady() {
  return Boolean(
    window.pywebview &&
    window.pywebview.api &&
    typeof window.pywebview.api.get_config === "function"
  );
}

let _hasInitializedUI = false;
function bootstrapSolenethUI() {
  if (_hasInitializedUI) return;
  if (isPywebviewApiReady()) {
    _hasInitializedUI = true;
    window.solenethUI.init();
  }
}

// Immediately wire tab navigation on DOM ready so panels are interactive instantly
if (typeof document !== "undefined") {
  const attachEarlyTabs = () => {
    if (typeof initWorkspaceSidebars === "function") {
      initWorkspaceSidebars();
    }
    if (window.solenethUI && typeof window.solenethUI.setupTabs === "function") {
      window.solenethUI.setupTabs();
    }
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", attachEarlyTabs);
  } else {
    attachEarlyTabs();
  }
}

if (isPywebviewApiReady()) {
  bootstrapSolenethUI();
} else {
  let _initPollCount = 0;
  const _initCheckInterval = setInterval(() => {
    _initPollCount++;
    if (_hasInitializedUI) {
      clearInterval(_initCheckInterval);
      return;
    }
    if (isPywebviewApiReady()) {
      clearInterval(_initCheckInterval);
      bootstrapSolenethUI();
    } else if (_initPollCount >= 150) {
      clearInterval(_initCheckInterval);
    }
  }, 100);
  window.addEventListener("pywebviewready", () => {
    if (isPywebviewApiReady()) {
      clearInterval(_initCheckInterval);
      bootstrapSolenethUI();
    }
  });
}

function updateSilenceDisplay(val) {
    const el = document.getElementById("vadSilenceValue");
    if (el) el.innerText = `${val} ms`;
}

async function persistSilenceSetting(val) {
    const silenceMs = parseInt(val, 10);
    try {
        if (window.pywebview && window.pywebview.api && window.pywebview.api.update_vad_silence) {
            await window.pywebview.api.update_vad_silence(silenceMs);
            window.solenethUI?.showSettingsToast?.("✓ Speech pause saved");
        }
    } catch (err) {
        console.error("Failed to persist VAD silence setting:", err);
        window.solenethUI?.showSettingsToast?.("⚠ Failed to save speech pause", true);
    }
}

async function loadSettings() {
    if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.get_config === "function") {
        try {
            const config = await window.pywebview.api.get_config();
            if (config && config.vad_trailing_silence_ms) {
                const slider = document.getElementById("vadSilenceSlider");
                if (slider) slider.value = config.vad_trailing_silence_ms;
                const valDisp = document.getElementById("vadSilenceValue");
                if (valDisp) valDisp.innerText = `${config.vad_trailing_silence_ms} ms`;
            }
        } catch (err) {
            console.error("Failed to load VAD silence settings:", err);
        }
    }
}

window.updateSilenceDisplay = updateSilenceDisplay;
window.persistSilenceSetting = persistSilenceSetting;
window.loadSettings = loadSettings;

window.onAssistantWoke = function() {
  if (window.solenethUI) {
    window.solenethUI.updateStatus("listening", "Wake phrase detected! Listening...");
  }
};

window.onAssistantSleep = function() {
  if (window.solenethUI) {
    window.solenethUI.updateStatus("standby", "Standby (Wake Word Active)");
  }
};

// Delegate collectSettingsPayload to settings.js (single source of truth) when loaded.
if (typeof window.collectSettingsPayload !== "function") {
  window.collectSettingsPayload = function collectSettingsPayloadFallback() {
    const bootEl = document.getElementById("toggle-boot-startup");
    const minEl = document.getElementById("toggle-start-minimized");
    const autoUpdEl = document.getElementById("toggle-auto-check-updates");
    const tierVals = typeof readTierEndpointsFromUI === "function"
      ? readTierEndpointsFromUI()
      : {
          primaryModelVal: "gemini-live-1",
          moderateModelVal: "gemini-helium:medium",
          modLevel: "medium",
          heavyModelVal: "gemini-4-neon:high",
          heavyLevel: "high",
          ttrpgModelVal: "gemini-helium:medium",
          ttrpgLevel: "medium"
        };
    const sttEl = document.getElementById("stt_endpoint") || document.querySelector('select[name="stt_endpoint"]') || document.getElementById("sttSelect") || document.getElementById("select-stt-model");
    return {
      boot_on_startup: bootEl ? bootEl.checked : false,
      start_minimized: minEl ? minEl.checked : false,
      auto_check_updates: autoUpdEl ? autoUpdEl.checked : true,
      primary_model_endpoint: tierVals.primaryModelVal,
      tier1_fast_model: tierVals.primaryModelVal,
      tier2_moderate_model: tierVals.moderateModelVal,
      tier2_moderate_level: tierVals.modLevel,
      tier3_heavy_model: tierVals.heavyModelVal,
      tier2_heavy_model: tierVals.heavyModelVal,
      tier3_thinking_level: tierVals.heavyLevel,
      tier2_thinking_level: tierVals.heavyLevel,
      ttrpg_model_endpoint: tierVals.ttrpgModelVal,
      ttrpg_thinking_level: tierVals.ttrpgLevel,
      stt_model_endpoint: sttEl ? sttEl.value : "gemini_live_audio",
      stt_endpoint: sttEl ? sttEl.value : "gemini_live_audio",
      tts_model_endpoint: "gemini_live",
      tts_endpoint: "gemini_live"
    };
  };
}

if (typeof populateModelDropdowns !== "undefined") {
  window.populateModelDropdowns = populateModelDropdowns;
}
if (typeof loadSettingsUI !== "undefined") {
  window.loadSettingsUI = loadSettingsUI;
}

window.app = window.solenethUI;

// =========================================================================
// Collapsible Workspace Sidebars (Games, Projects, TTRPG, Stored Chats)
// =========================================================================
const WORKSPACE_SIDEBAR_STORAGE_PREFIX = "soleneth.sidebarCollapsed.";
const WORKSPACE_SIDEBAR_CONFIG = {
  games: {
    sidebarSelector: "#tab-games .games-sidebar",
    layoutSelector: null,
    layoutCollapsedClass: null,
  },
  projects: {
    sidebarSelector: "#tab-projects .projects-sidebar",
    layoutSelector: null,
    layoutCollapsedClass: null,
  },
  roleplay: {
    sidebarSelector: "#tab-roleplay .rp-sidebar",
    layoutSelector: "#tab-roleplay .roleplay-layout",
    layoutCollapsedClass: "rp-sidebar-collapsed",
  },
  stored_chats: {
    sidebarSelector: "#tab-chats .stored-chats-sidebar",
    layoutSelector: null,
    layoutCollapsedClass: null,
  },
};

function _readSidebarCollapsedPref(tabId) {
  try {
    return localStorage.getItem(WORKSPACE_SIDEBAR_STORAGE_PREFIX + tabId) === "true";
  } catch (_) {
    return false;
  }
}

function _writeSidebarCollapsedPref(tabId, collapsed) {
  try {
    localStorage.setItem(WORKSPACE_SIDEBAR_STORAGE_PREFIX + tabId, collapsed ? "true" : "false");
  } catch (_) {
    // Ignore storage failures
  }
}

function _applyWorkspaceSidebarState(tabId, collapsed, persist = true) {
  const cfg = WORKSPACE_SIDEBAR_CONFIG[tabId];
  if (!cfg) return;
  const sidebar = document.querySelector(cfg.sidebarSelector);
  const reopenBtn = document.querySelector(`[data-sidebar-reopen="${tabId}"]`);
  const collapseBtn = document.querySelector(`[data-sidebar-collapse="${tabId}"]`);
  if (sidebar) {
    sidebar.classList.toggle("workspace-sidebar-collapsed", Boolean(collapsed));
  }
  if (cfg.layoutSelector && cfg.layoutCollapsedClass) {
    const layoutEl = document.querySelector(cfg.layoutSelector);
    if (layoutEl) {
      layoutEl.classList.toggle(cfg.layoutCollapsedClass, Boolean(collapsed));
    }
  }
  if (reopenBtn) {
    reopenBtn.classList.toggle("hidden", !collapsed);
  }
  if (collapseBtn) {
    collapseBtn.setAttribute("aria-expanded", collapsed ? "false" : "true");
  }
  if (persist) {
    _writeSidebarCollapsedPref(tabId, Boolean(collapsed));
  }
}

function initWorkspaceSidebars() {
  Object.keys(WORKSPACE_SIDEBAR_CONFIG).forEach((tabId) => {
    const saved = _readSidebarCollapsedPref(tabId);
    _applyWorkspaceSidebarState(tabId, saved, false);

    const collapseBtn = document.querySelector(`[data-sidebar-collapse="${tabId}"]`);
    if (collapseBtn && !collapseBtn.dataset.sidebarWired) {
      collapseBtn.dataset.sidebarWired = "1";
      collapseBtn.addEventListener("click", () => {
        _applyWorkspaceSidebarState(tabId, true, true);
      });
    }

    const reopenBtn = document.querySelector(`[data-sidebar-reopen="${tabId}"]`);
    if (reopenBtn && !reopenBtn.dataset.sidebarWired) {
      reopenBtn.dataset.sidebarWired = "1";
      reopenBtn.addEventListener("click", () => {
        _applyWorkspaceSidebarState(tabId, false, true);
      });
    }
  });
}

window.solenethSidebars = {
  getSavedCollapsed: _readSidebarCollapsedPref,
  setCollapsed: (tabId, collapsed, persist = true) => _applyWorkspaceSidebarState(tabId, collapsed, persist),
  setTemporaryCollapse: (tabId, collapsed) => _applyWorkspaceSidebarState(tabId, collapsed, false),
  restoreUserPreference: (tabId) => _applyWorkspaceSidebarState(tabId, _readSidebarCollapsedPref(tabId), false),
};
