/**
 * Soleneth - First-Run / Initial Setup Helper (2-Step Wizard)
 * Reuses existing GuiBridge, VoiceLibraryModal, ThemeManager, and Gemini Key Guide modal.
 */
(function () {
  "use strict";

  const FOLLOW_DEFAULT_VAL = "__windows_default__";
  const FOLLOW_DEFAULT_NAME = "Follow Windows Default";
  const BILLING_URL = "https://aistudio.google.com/billing";

  const state = {
    isOpen: false,
    mode: "auto", // "auto" | "manual"
    step: 1,
    hasKey: false,
    keyVerified: false,
    setupCompletedBefore: false,
    selectedVoiceId: "Achernar",
    selectedVoiceMeta: null,
    originalThemePref: "system",
    themeChangedDuringSetup: false,
    savedOnFinish: false,
    micPollTimer: null,
    playingVoiceId: "",
    eventsWired: false,
    recordingTarget: null, // null | "hud_mode" | "hud_tab_cycle"
    hudModeHotkey: {
      hotkey: "Ctrl+Space",
      display: "Ctrl+Space",
      vk: 32,
      modifiers: ["Control"],
    },
    hudTabCycleHotkey: {
      hotkey: "",
      display: "",
      vk: null,
      modifiers: [],
    },
  };

  function el(id) {
    return document.getElementById(id);
  }

  function getApp() {
    return window.solenethUI || null;
  }

  function getApi() {
    return (window.pywebview && window.pywebview.api) ? window.pywebview.api : null;
  }

  function cleanApiKeyInput(raw) {
    let s = String(raw || "").trim();
    if ((s.startsWith('"') && s.endsWith('"')) || (s.startsWith("'") && s.endsWith("'"))) {
      s = s.slice(1, -1).trim();
    }
    return s;
  }

  function isMaskedKey(val) {
    const s = String(val || "").trim();
    return !s || s.startsWith("*") || s.startsWith("•");
  }

  function openExternalUrl(url) {
    if (!url) return;
    const api = getApi();
    if (api && typeof api.open_external_url === "function") {
      api.open_external_url(url);
    } else {
      window.open(url, "_blank", "noopener,noreferrer");
    }
  }

  function setKeyStatus(kind, icon, htmlOrText, isHtml = false, actions = []) {
    const box = el("setupKeyStatusBox");
    const iconEl = el("setupKeyStatusIcon");
    const textEl = el("setupKeyStatusText");
    const actionsEl = el("setupKeyStatusActions");
    if (!box || !textEl) return;

    box.className = `setup-key-status ${kind || "neutral"}`;
    if (iconEl) iconEl.textContent = icon || "ℹ️";
    if (isHtml) {
      textEl.innerHTML = htmlOrText || "";
    } else {
      textEl.textContent = htmlOrText || "";
    }

    if (actionsEl) {
      actionsEl.innerHTML = "";
      if (Array.isArray(actions) && actions.length > 0) {
        actionsEl.classList.remove("hidden");
        actions.forEach((act) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = act.className || "hud-btn-secondary sm";
          btn.textContent = act.label;
          btn.addEventListener("click", act.onClick);
          actionsEl.appendChild(btn);
        });
      } else {
        actionsEl.classList.add("hidden");
      }
    }
  }

  function updateTrayLockUI(hasKey) {
    const startMinChk = el("setupStartMinimizedCheck");
    const minTrayChk = el("setupMinimizeToTrayCheck");
    const startMinLbl = el("setupStartMinimizedLabel");
    const minTrayLbl = el("setupMinimizeToTrayLabel");
    const lockHint = el("setupTrayLockHint");

    if (startMinChk) startMinChk.disabled = !hasKey;
    if (minTrayChk) minTrayChk.disabled = !hasKey;
    if (startMinLbl) startMinLbl.classList.toggle("setup-toggle-locked", !hasKey);
    if (minTrayLbl) minTrayLbl.classList.toggle("setup-toggle-locked", !hasKey);
    if (lockHint) lockHint.classList.toggle("hidden", hasKey);

    const app = getApp();
    if (app && typeof app.syncTrayLockForApiKey === "function") {
      app.syncTrayLockForApiKey(hasKey);
    }
  }

  function updateVoiceControlsForKeyState(hasKey) {
    const testBtn = el("setupTestVoiceBtn");
    const browseBtn = el("setupBrowseVoiceBtn");
    const hint = el("setupVoiceHint");
    if (testBtn) testBtn.disabled = !hasKey;
    if (browseBtn) browseBtn.disabled = !hasKey;
    if (hint) {
      hint.textContent = hasKey
        ? "Click ▶ to audition your chosen voice or Browse to explore 2,000+ Gemini voices."
        : "Add an API key in Step 1 to audition live voices.";
    }
  }

  function updateFinishButtonLabel() {
    const finishBtn = el("setupFinishBtn");
    if (!finishBtn) return;
    finishBtn.textContent = state.hasKey ? "Finish & Start Soleneth" : "Finish Setup";
  }

  function syncVoiceCardUI(voiceId, meta) {
    const vid = String(voiceId || "Achernar").trim() || "Achernar";
    state.selectedVoiceId = vid;
    state.selectedVoiceMeta = meta || (window.VoiceLibraryModal?.findVoice?.(vid) || state.selectedVoiceMeta);

    const nameEl = el("setupVoiceDisplayName");
    const subEl = el("setupVoiceSubtitle");
    if (nameEl) nameEl.textContent = state.selectedVoiceMeta?.display_name || vid;
    if (subEl) {
      if (window.VoiceLibraryModal?.formatSubtitle && state.selectedVoiceMeta) {
        subEl.textContent = window.VoiceLibraryModal.formatSubtitle(state.selectedVoiceMeta);
      } else {
        const settingsSub = el("settings-voice-subtitle");
        subEl.textContent = (settingsSub && settingsSub.textContent) || "Gemini Live 1 voice";
      }
    }
  }

  function syncActivationVisibility() {
    const mode = document.querySelector("input[name='setupAudioMode']:checked")?.value || "always_on";
    const alwaysBox = el("setupAlwaysOnOptions");
    const pttBox = el("setupPttOptions");
    if (alwaysBox) alwaysBox.classList.toggle("hidden", mode !== "always_on");
    if (pttBox) pttBox.classList.toggle("hidden", mode !== "ptt");

    const alwaysMode = el("setupAlwaysOnModeSelect")?.value || "wake_word";
    const wakeRow = el("setupWakePhraseRow");
    if (wakeRow) wakeRow.classList.toggle("hidden", alwaysMode === "always_on");
  }

  function syncHudDotVisibility() {
    const hudMode = el("setupHudModeSelect")?.value || "normal";
    const dotGroup = el("setupDotPositionGroup");
    if (dotGroup) dotGroup.classList.toggle("hidden", hudMode !== "dot");
  }

  function renderHudHotkeys() {
    const modeDisp = el("setupHudModeKeybindDisplay");
    if (modeDisp) {
      modeDisp.textContent = state.hudModeHotkey.display || state.hudModeHotkey.hotkey || "Ctrl+Space";
    }
    const tabDisp = el("setupHudTabCycleKeybindDisplay");
    if (tabDisp) {
      tabDisp.textContent = state.hudTabCycleHotkey.display || state.hudTabCycleHotkey.hotkey || "Not Set";
    }
  }

  function stopHotkeyRecording() {
    state.recordingTarget = null;
    const modeBtn = el("setupHudModeKeybindBtn");
    const tabBtn = el("setupHudTabCycleKeybindBtn");
    if (modeBtn) modeBtn.classList.remove("recording");
    if (tabBtn) tabBtn.classList.remove("recording");
    renderHudHotkeys();
  }

  function startHotkeyRecording(target) {
    stopHotkeyRecording();
    const app = getApp();
    if (app) {
      if (typeof app.stopKeybindRecording === "function") app.stopKeybindRecording();
      if (typeof app.stopHudModeKeybindRecording === "function") app.stopHudModeKeybindRecording();
      if (typeof app.stopHudTabCycleKeybindRecording === "function") app.stopHudTabCycleKeybindRecording();
    }
    state.recordingTarget = target;
    const btnId = target === "hud_mode" ? "setupHudModeKeybindBtn" : "setupHudTabCycleKeybindBtn";
    const dispId = target === "hud_mode" ? "setupHudModeKeybindDisplay" : "setupHudTabCycleKeybindDisplay";
    const btn = el(btnId);
    const disp = el(dispId);
    if (btn) btn.classList.add("recording");
    if (disp) disp.textContent = "PRESS ANY KEY COMBO...";
  }

  function handleSetupHotkeyKeydown(e) {
    if (!state.isOpen || !state.recordingTarget) return;
    e.preventDefault();
    e.stopPropagation();
    e.stopImmediatePropagation();

    if (["Control", "Shift", "Alt", "Meta"].includes(e.key)) {
      return;
    }

    if (e.key === "Escape") {
      stopHotkeyRecording();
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
    const target = state.recordingTarget;
    if (target === "hud_mode") {
      state.hudModeHotkey = {
        hotkey: hotkeyStr,
        display: hotkeyStr,
        vk: e.keyCode || 32,
        modifiers: mods,
      };
      el("setupHudModeKeybindBtn")?.blur();
    } else if (target === "hud_tab_cycle") {
      state.hudTabCycleHotkey = {
        hotkey: hotkeyStr,
        display: hotkeyStr,
        vk: e.keyCode || null,
        modifiers: mods,
      };
      el("setupHudTabCycleKeybindBtn")?.blur();
    }

    stopHotkeyRecording();
  }

  function populateThemeOptions(currentThemePref) {
    const setupSel = el("setupThemeSelect");
    const srcSel = el("select-ui-theme");
    if (!setupSel) return;

    setupSel.innerHTML = "";
    if (srcSel && srcSel.children && srcSel.children.length > 0) {
      Array.from(srcSel.children).forEach((child) => {
        setupSel.appendChild(child.cloneNode(true));
      });
    } else {
      [
        { value: "system", label: "System (Follow Windows)" },
        { value: "dark", label: "Dark Theme" },
        { value: "light", label: "Light Theme" },
      ].forEach((optData) => {
        const opt = document.createElement("option");
        opt.value = optData.value;
        opt.textContent = optData.label;
        setupSel.appendChild(opt);
      });
    }

    const pref = String(currentThemePref || (srcSel && srcSel.value) || "system");
    if (Array.from(setupSel.options).some((o) => o.value === pref)) {
      setupSel.value = pref;
    } else {
      setupSel.value = "system";
    }
  }

  function readDeviceSelection(sel) {
    if (!sel || !sel.selectedOptions || !sel.selectedOptions.length) {
      return { idx: FOLLOW_DEFAULT_VAL, name: FOLLOW_DEFAULT_NAME };
    }
    const opt = sel.selectedOptions[0];
    if (sel.value === FOLLOW_DEFAULT_VAL) {
      return { idx: FOLLOW_DEFAULT_VAL, name: FOLLOW_DEFAULT_NAME };
    }
    const parsed = parseInt(sel.value, 10);
    return {
      idx: Number.isFinite(parsed) ? parsed : FOLLOW_DEFAULT_VAL,
      name: opt.dataset.deviceName || opt.textContent || "",
    };
  }

  function applySelectAudioOption(sel, targetIdx, targetName) {
    const app = getApp();
    if (app && typeof app.selectAudioDeviceOption === "function") {
      app.selectAudioDeviceOption(sel, targetIdx, targetName);
      return;
    }
    if (!sel) return;
    const isDef = !targetName || String(targetIdx) === FOLLOW_DEFAULT_VAL;
    if (isDef && Array.from(sel.options).some((o) => o.value === FOLLOW_DEFAULT_VAL)) {
      sel.value = FOLLOW_DEFAULT_VAL;
    }
  }

  async function populateAudioDevices(cfg) {
    const inSel = el("setupInputDeviceSelect");
    const outSel = el("setupOutputDeviceSelect");
    const noMicWarn = el("setupNoMicWarning");
    if (!inSel || !outSel) return;

    const api = getApi();
    if (!api || typeof api.get_audio_devices !== "function") return;

    try {
      const data = await api.get_audio_devices(false);
      inSel.innerHTML = "";
      outSel.innerHTML = "";

      const inputs = Array.isArray(data?.inputs) ? data.inputs : [];
      const outputs = Array.isArray(data?.outputs) ? data.outputs : [];

      if (inputs.length > 0) {
        const defIn = inputs.find((d) => d.is_default) || inputs[0];
        const fOpt = document.createElement("option");
        fOpt.value = FOLLOW_DEFAULT_VAL;
        fOpt.textContent = defIn?.name
          ? `${FOLLOW_DEFAULT_NAME} (Currently: ${defIn.name})`
          : FOLLOW_DEFAULT_NAME;
        fOpt.dataset.deviceName = FOLLOW_DEFAULT_NAME;
        inSel.appendChild(fOpt);

        inputs.forEach((dev) => {
          const opt = document.createElement("option");
          opt.value = dev.index;
          opt.textContent = dev.label || dev.name;
          opt.dataset.deviceName = dev.name || "";
          inSel.appendChild(opt);
        });
        if (noMicWarn) noMicWarn.classList.add("hidden");
      } else {
        const opt = document.createElement("option");
        opt.value = "-1";
        opt.textContent = "No available microphones detected";
        inSel.appendChild(opt);
        if (noMicWarn) noMicWarn.classList.remove("hidden");
      }

      if (outputs.length > 0) {
        const defOut = outputs.find((d) => d.is_default) || outputs[0];
        const fOpt = document.createElement("option");
        fOpt.value = FOLLOW_DEFAULT_VAL;
        fOpt.textContent = defOut?.name
          ? `${FOLLOW_DEFAULT_NAME} (Currently: ${defOut.name})`
          : FOLLOW_DEFAULT_NAME;
        fOpt.dataset.deviceName = FOLLOW_DEFAULT_NAME;
        outSel.appendChild(fOpt);

        outputs.forEach((dev) => {
          const opt = document.createElement("option");
          opt.value = dev.index;
          opt.textContent = dev.label || dev.name;
          opt.dataset.deviceName = dev.name || "";
          outSel.appendChild(opt);
        });
      } else {
        const opt = document.createElement("option");
        opt.value = "-1";
        opt.textContent = "No available speakers detected";
        outSel.appendChild(opt);
      }

      const audioCfg = cfg?.audio || {};
      const selInIdx = data?.selected_input_index !== undefined ? data.selected_input_index : audioCfg.input_device_index;
      const selInName = data?.selected_input_name !== undefined ? data.selected_input_name : audioCfg.input_device_name;
      const selOutIdx = data?.selected_output_index !== undefined ? data.selected_output_index : audioCfg.output_device_index;
      const selOutName = data?.selected_output_name !== undefined ? data.selected_output_name : audioCfg.output_device_name;

      applySelectAudioOption(inSel, selInIdx, selInName);
      applySelectAudioOption(outSel, selOutIdx, selOutName);
    } catch (err) {
      console.warn("[SetupHelper] Failed to load audio devices:", err);
    }
  }

  function startMicMonitor() {
    stopMicMonitor();
    const api = getApi();
    if (!api) return;
    const micFill = el("setupMicMeterFill");
    const inSel = el("setupInputDeviceSelect");
    const sel = readDeviceSelection(inSel);

    if (typeof api.start_setup_mic_monitor === "function") {
      api.start_setup_mic_monitor(sel.idx, sel.name).catch(() => {});
    }

    state.micPollTimer = setInterval(async () => {
      if (!state.isOpen || state.step !== 2) return;
      try {
        if (typeof api.get_setup_mic_level === "function") {
          const res = await api.get_setup_mic_level();
          const lvl = Math.max(0, Math.min(1, Number(res?.level || 0)));
          if (micFill) {
            micFill.style.width = `${Math.round(lvl * 100)}%`;
          }
        }
      } catch (_) {}
    }, 80);
  }

  function stopMicMonitor() {
    if (state.micPollTimer) {
      clearInterval(state.micPollTimer);
      state.micPollTimer = null;
    }
    const micFill = el("setupMicMeterFill");
    if (micFill) micFill.style.width = "0%";
    const api = getApi();
    if (api && typeof api.stop_setup_mic_monitor === "function") {
      api.stop_setup_mic_monitor().catch(() => {});
    }
  }

  function stopVoicePreview() {
    const api = getApi();
    if (api && typeof api.stop_voice_preview === "function") {
      api.stop_voice_preview().catch(() => {});
    }
  }

  function setStep(stepNum) {
    stopHotkeyRecording();
    const target = stepNum === 2 ? 2 : 1;
    state.step = target;

    const p1 = el("setupStep1Pane");
    const p2 = el("setupStep2Pane");
    const pill1 = el("setupStepPill1");
    const pill2 = el("setupStepPill2");
    const skipBtn = el("setupSkipBtn");
    const backBtn = el("setupBackBtn");
    const nextBtn = el("setupNextBtn");
    const finishBtn = el("setupFinishBtn");
    const quickFinishBtn = el("setupQuickFinishBtn");

    const modalCard = el("setupHelperModalCard");
    if (modalCard) modalCard.classList.toggle("setup-step2-wide", target === 2);

    if (p1) p1.classList.toggle("hidden", target !== 1);
    if (p2) p2.classList.toggle("hidden", target !== 2);

    if (pill1) {
      pill1.classList.toggle("active", target === 1);
      pill1.classList.toggle("done", target === 2 && state.hasKey);
      pill1.setAttribute("aria-selected", target === 1 ? "true" : "false");
    }
    if (pill2) {
      pill2.classList.toggle("active", target === 2);
      pill2.setAttribute("aria-selected", target === 2 ? "true" : "false");
    }

    if (skipBtn) skipBtn.classList.toggle("hidden", target !== 1);
    if (backBtn) backBtn.classList.toggle("hidden", target !== 2);
    if (nextBtn) nextBtn.classList.toggle("hidden", target !== 1);
    if (finishBtn) finishBtn.classList.toggle("hidden", target !== 2);
    if (quickFinishBtn) {
      quickFinishBtn.classList.toggle("hidden", !(target === 1 && state.setupCompletedBefore && !state.hasKey));
    }

    updateTrayLockUI(state.hasKey);
    updateVoiceControlsForKeyState(state.hasKey);
    updateFinishButtonLabel();

    if (target === 2) {
      startMicMonitor();
    } else {
      stopMicMonitor();
      stopVoicePreview();
    }
  }

  async function saveRawKeyIfNeeded() {
    const keyInput = el("setupApiKeyInput");
    const rawVal = cleanApiKeyInput(keyInput ? keyInput.value : "");
    if (isMaskedKey(rawVal)) {
      return state.hasKey;
    }

    const api = getApi();
    if (!api || typeof api.save_setup_api_key !== "function") return false;

    const res = await api.save_setup_api_key(rawVal);
    if (res && res.success) {
      state.hasKey = true;
      const app = getApp();
      if (app) {
        app.currentConfig = app.currentConfig || {};
        app.currentConfig.api = Object.assign({}, app.currentConfig.api || {}, {
          has_key: true,
          api_key_display: res.api_key_display || "",
        });
      }
      if (keyInput) {
        keyInput.value = "********************************";
        keyInput.dataset.stored = "true";
      }
      updateTrayLockUI(true);
      updateVoiceControlsForKeyState(true);
      updateFinishButtonLabel();

      // Pre-warm Voice Library catalog in the background once key is saved
      if (window.VoiceLibraryModal && typeof window.VoiceLibraryModal.getCatalog === "function") {
        window.VoiceLibraryModal.getCatalog(true).then(() => {
          syncVoiceCardUI(state.selectedVoiceId);
        }).catch(() => {});
      }
      return true;
    }

    setKeyStatus("error", "❌", (res && res.error) || "Could not save API key.");
    return false;
  }

  async function handleTestKey() {
    const keyInput = el("setupApiKeyInput");
    const testBtn = el("setupTestKeyBtn");
    const api = getApi();
    if (!api || typeof api.test_gemini_api_key !== "function") return;

    const rawVal = cleanApiKeyInput(keyInput ? keyInput.value : "");
    const keyToSend = isMaskedKey(rawVal) ? "" : rawVal;

    if (!keyToSend && !state.hasKey) {
      setKeyStatus("warning", "⚠️", "Enter your Gemini API key first.");
      if (keyInput) keyInput.focus();
      return;
    }

    if (testBtn) {
      testBtn.disabled = true;
      testBtn.textContent = "TESTING...";
    }
    setKeyStatus("loading", "⏳", "Testing key and billing tier with Google Gemini...");

    try {
      const res = await api.test_gemini_api_key(keyToSend);
      if (res && res.success) {
        state.keyVerified = true;
        // Persist verified key immediately so DPAPI storage & Voice Library are ready
        if (keyToSend) {
          await saveRawKeyIfNeeded();
        }
        setKeyStatus("success", "✅", res.message || "API key verified and ready!");
      } else {
        state.keyVerified = false;
        const cat = String(res?.category || "error");
        if (cat === "billing_or_quota") {
          const actions = [
            {
              label: "↗ Open Google AI Studio Billing",
              className: "hud-btn-secondary sm",
              onClick: () => openExternalUrl(res.billing_url || BILLING_URL),
            },
          ];
          setKeyStatus("warning", "⚠️", res.message || "Billing or quota error.", false, actions);
        } else if (cat === "invalid_key") {
          const actions = [
            {
              label: "↗ Open API Keys Page",
              className: "hud-btn-secondary sm",
              onClick: () => openExternalUrl("https://aistudio.google.com/api-keys"),
            },
          ];
          setKeyStatus("error", "❌", res.message || "Invalid API key.", false, actions);
        } else if (cat === "network") {
          setKeyStatus("warning", "⚠️", res.message || "Network error reaching Google AI.");
        } else {
          setKeyStatus("error", "❌", res?.message || "Key test failed.");
        }
      }
    } catch (err) {
      setKeyStatus("error", "❌", `Key test failed: ${err}`);
    } finally {
      if (testBtn) {
        testBtn.disabled = false;
        testBtn.textContent = "TEST KEY";
      }
    }
  }

  async function handleNextStep() {
    const keyInput = el("setupApiKeyInput");
    const rawVal = cleanApiKeyInput(keyInput ? keyInput.value : "");
    if (!isMaskedKey(rawVal)) {
      const saved = await saveRawKeyIfNeeded();
      if (!saved) return;
    }
    setStep(2);
  }

  async function handleQuickFinish() {
    const keyInput = el("setupApiKeyInput");
    const rawVal = cleanApiKeyInput(keyInput ? keyInput.value : "");
    if (!isMaskedKey(rawVal)) {
      const saved = await saveRawKeyIfNeeded();
      if (!saved) return;
    }
    if (!state.hasKey) {
      setKeyStatus("warning", "⚠️", "Enter your Gemini API key first.");
      return;
    }
    const api = getApi();
    const app = getApp();
    if (api && typeof api.save_config === "function") {
      await api.save_config({ setup_completed: true });
    }
    state.savedOnFinish = true;
    if (app && typeof app.loadConfig === "function") {
      await app.loadConfig();
    }
    close({ runDeferred: true });
    if (app && state.hasKey && !app.isAssistantRunning && typeof app.toggleAssistant === "function") {
      app.toggleAssistant();
    }
  }

  async function handleAudioDeviceChange() {
    const api = getApi();
    const app = getApp();
    const inSel = el("setupInputDeviceSelect");
    const outSel = el("setupOutputDeviceSelect");
    const inChoice = readDeviceSelection(inSel);
    const outChoice = readDeviceSelection(outSel);

    if (api && typeof api.set_audio_devices === "function") {
      try {
        await api.set_audio_devices(inChoice.idx, outChoice.idx, inChoice.name, outChoice.name);
      } catch (_) {}
    }
    if (app && typeof app.loadAudioDevices === "function") {
      app.loadAudioDevices(false).catch(() => {});
    }
    if (state.isOpen && state.step === 2) {
      startMicMonitor();
    }
  }

  async function handleTestSpeaker() {
    const api = getApi();
    const btn = el("setupTestSpeakerBtn");
    const outSel = el("setupOutputDeviceSelect");
    if (!api || typeof api.test_speaker_output !== "function") return;
    const outChoice = readDeviceSelection(outSel);
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Playing...";
    }
    try {
      await api.test_speaker_output(outChoice.idx, outChoice.name);
    } catch (_) {}
    setTimeout(() => {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "🔊 Test";
      }
    }, 650);
  }

  async function handleTestVoice() {
    const testBtn = el("setupTestVoiceBtn");
    const api = getApi();
    if (!api || !state.hasKey) return;
    if (testBtn && testBtn.dataset.playing === "true") {
      if (api.stop_voice_preview) await api.stop_voice_preview();
      return;
    }
    const app = getApp();
    const accent = app?.getSelectedVoiceAccent?.() || app?.currentConfig?.voice_accent || "default";
    const pace = (typeof window.getVoicePaceFromUI === "function" ? window.getVoicePaceFromUI(app?.currentConfig) : null)
      || app?.currentConfig?.voice_pace
      || "natural";
    try {
      if (typeof api.preview_voice === "function") {
        await api.preview_voice(state.selectedVoiceId, accent, pace);
      } else if (typeof api.preview_tts_voice === "function") {
        await api.preview_tts_voice(state.selectedVoiceId, accent, null, null, pace);
      }
    } catch (err) {
      console.warn("[SetupHelper] Voice preview failed:", err);
    }
  }

  function handleBrowseVoice() {
    if (!window.VoiceLibraryModal || !state.hasKey) return;
    const app = getApp();
    const accent = app?.getSelectedVoiceAccent?.() || app?.currentConfig?.voice_accent || "default";
    const pace = (typeof window.getVoicePaceFromUI === "function" ? window.getVoicePaceFromUI(app?.currentConfig) : null)
      || app?.currentConfig?.voice_pace
      || "natural";

    window.VoiceLibraryModal.open({
      title: "Voice Library",
      currentVoiceId: state.selectedVoiceId,
      accent,
      voicePace: pace,
      onSelect: (voiceObj) => {
        syncVoiceCardUI(voiceObj.id, voiceObj);
        if (app && typeof app.setSelectedOutputVoice === "function") {
          app.setSelectedOutputVoice(voiceObj.id, voiceObj);
        }
      },
    });
  }

  async function handleFinish() {
    const finishBtn = el("setupFinishBtn");
    const api = getApi();
    const app = getApp();
    if (!api) {
      close({ runDeferred: true });
      return;
    }

    if (finishBtn) {
      finishBtn.disabled = true;
      finishBtn.textContent = "Saving...";
    }

    try {
      stopHotkeyRecording();
      const cfg = app?.currentConfig || {};
      const inChoice = readDeviceSelection(el("setupInputDeviceSelect"));
      const outChoice = readDeviceSelection(el("setupOutputDeviceSelect"));
      const audioMode = document.querySelector("input[name='setupAudioMode']:checked")?.value || "always_on";
      const alwaysOnMode = el("setupAlwaysOnModeSelect")?.value || "wake_word";
      const wakePhrase = (el("setupWakePhraseInput")?.value || "").trim() || cfg.wake_phrase || "Hey Soleneth";
      const pttType = el("setupPttTypeSelect")?.value || cfg.ptt_type || "hold";
      const softwareGate = Boolean(el("setupSoftwareGateCheck")?.checked);
      const themePref = el("setupThemeSelect")?.value || cfg.ui?.theme || "system";
      const floatingOverlay = el("setupFloatingOverlayMode")?.value || cfg.ui?.floating_overlay || "on_minimize";
      const hudMode = el("setupHudModeSelect")?.value || cfg.ui?.hud_mode || "normal";
      const dotPosition = el("setupDotPositionSelect")?.value || cfg.ui?.dot_position || "top_right";
      const bootStartup = Boolean(el("setupBootStartupCheck")?.checked);
      const startMinimized = state.hasKey ? Boolean(el("setupStartMinimizedCheck")?.checked) : false;
      const minimizeToTray = state.hasKey ? Boolean(el("setupMinimizeToTrayCheck")?.checked) : (cfg.ui?.minimize_to_tray ?? true);

      // Build clean atomic config update payload (no overlapping auto-save timers)
      const payload = {
        tts_voice: state.selectedVoiceId,
        wake_phrase: wakePhrase,
        mode: audioMode,
        always_on_mode: alwaysOnMode,
        wake_word_enabled: alwaysOnMode !== "always_on",
        ptt_type: pttType,
        software_gate: softwareGate,
        hud_mode: hudMode,
        boot_on_startup: bootStartup,
        start_minimized: startMinimized,
        setup_completed: Boolean(state.hasKey),
        api: {
          voice_name: state.selectedVoiceId,
          wake_phrase: wakePhrase,
        },
        audio: {
          mode: audioMode,
          always_on_mode: alwaysOnMode,
          wake_phrase: wakePhrase,
          wake_word_enabled: alwaysOnMode !== "always_on",
          ptt_type: pttType,
          software_gate: softwareGate,
          input_device_index: inChoice.idx,
          input_device_name: inChoice.name,
          output_device_index: outChoice.idx,
          output_device_name: outChoice.name,
        },
        ui: {
          theme: themePref,
          floating_overlay: floatingOverlay,
          hud_mode: hudMode,
          dot_position: dotPosition,
          minimize_to_tray: minimizeToTray,
          hud_mode_hotkey: state.hudModeHotkey.hotkey || "Ctrl+Space",
          hud_mode_key_display: state.hudModeHotkey.display || state.hudModeHotkey.hotkey || "Ctrl+Space",
          hud_mode_vk: state.hudModeHotkey.vk ?? 32,
          hud_mode_modifiers: Array.isArray(state.hudModeHotkey.modifiers) ? [...state.hudModeHotkey.modifiers] : ["Control"],
          hud_tab_cycle_hotkey: state.hudTabCycleHotkey.hotkey || "",
          hud_tab_cycle_key_display: state.hudTabCycleHotkey.display || state.hudTabCycleHotkey.hotkey || "",
          hud_tab_cycle_vk: state.hudTabCycleHotkey.hotkey ? (state.hudTabCycleHotkey.vk ?? null) : null,
          hud_tab_cycle_modifiers: state.hudTabCycleHotkey.hotkey && Array.isArray(state.hudTabCycleHotkey.modifiers) ? [...state.hudTabCycleHotkey.modifiers] : [],
        },
      };

      if (typeof api.set_audio_devices === "function") {
        try {
          await api.set_audio_devices(inChoice.idx, outChoice.idx, inChoice.name, outChoice.name);
        } catch (_) {}
      }

      if (typeof api.save_config === "function") {
        await api.save_config(payload);
      }

      state.savedOnFinish = true;

      if (app) {
        if (typeof app.loadConfig === "function") {
          await app.loadConfig();
        }
        if (typeof window.refreshGameHudTabSettings === "function") {
          try { await window.refreshGameHudTabSettings(); } catch (_) {}
        }
        if (typeof app.loadAudioDevices === "function") {
          await app.loadAudioDevices(false);
        }
        if (typeof app.applyTheme === "function") {
          app.applyTheme(themePref);
        }
      }

      close({ runDeferred: true });

      if (app && state.hasKey && !app.isAssistantRunning && typeof app.toggleAssistant === "function") {
        app.toggleAssistant();
      }
    } catch (err) {
      console.error("[SetupHelper] Failed to save setup:", err);
      if (finishBtn) {
        finishBtn.disabled = false;
        updateFinishButtonLabel();
      }
    }
  }

  function wireEvents() {
    if (state.eventsWired) return;
    state.eventsWired = true;

    el("btnCloseSetupHelper")?.addEventListener("click", () => close({ runDeferred: true }));
    el("setupSkipBtn")?.addEventListener("click", () => close({ runDeferred: true }));
    el("setupBackBtn")?.addEventListener("click", () => setStep(1));
    el("setupNextBtn")?.addEventListener("click", handleNextStep);
    el("setupQuickFinishBtn")?.addEventListener("click", handleQuickFinish);
    el("setupFinishBtn")?.addEventListener("click", handleFinish);
    el("setupTestKeyBtn")?.addEventListener("click", handleTestKey);

    el("setupStepPill1")?.addEventListener("click", () => setStep(1));
    el("setupStepPill2")?.addEventListener("click", () => {
      if (state.hasKey || state.mode === "manual") {
        handleNextStep();
      } else {
        setStep(2);
      }
    });

    el("setupToggleKeyBtn")?.addEventListener("click", () => {
      const inp = el("setupApiKeyInput");
      const btn = el("setupToggleKeyBtn");
      if (!inp || !btn) return;
      if (inp.type === "password") {
        inp.type = "text";
        btn.textContent = "HIDE";
      } else {
        inp.type = "password";
        btn.textContent = "SHOW";
      }
    });

    el("setupApiKeyInput")?.addEventListener("paste", () => {
      setTimeout(() => {
        const inp = el("setupApiKeyInput");
        if (!inp) return;
        const cleaned = cleanApiKeyInput(inp.value);
        if (cleaned !== inp.value) inp.value = cleaned;
      }, 0);
    });

    el("setupApiKeyInput")?.addEventListener("input", () => {
      const inp = el("setupApiKeyInput");
      if (inp && inp.dataset.stored === "true" && !isMaskedKey(inp.value)) {
        inp.dataset.stored = "false";
        state.keyVerified = false;
      }
    });

    el("setupAiStudioLink")?.addEventListener("click", (e) => {
      e.preventDefault();
      openExternalUrl("https://aistudio.google.com/api-keys");
    });

    el("setupOpenKeyGuideBtn")?.addEventListener("click", () => {
      el("modal-gemini-key-guide")?.classList.remove("hidden");
    });

    el("setupTestVoiceBtn")?.addEventListener("click", handleTestVoice);
    el("setupBrowseVoiceBtn")?.addEventListener("click", handleBrowseVoice);

    el("setupInputDeviceSelect")?.addEventListener("change", handleAudioDeviceChange);
    el("setupOutputDeviceSelect")?.addEventListener("change", handleAudioDeviceChange);
    el("setupTestSpeakerBtn")?.addEventListener("click", handleTestSpeaker);

    document.querySelectorAll("input[name='setupAudioMode']").forEach((radio) => {
      radio.addEventListener("change", syncActivationVisibility);
    });
    el("setupAlwaysOnModeSelect")?.addEventListener("change", syncActivationVisibility);

    el("setupThemeSelect")?.addEventListener("change", (e) => {
      state.themeChangedDuringSetup = true;
      const app = getApp();
      if (app && typeof app.applyTheme === "function") {
        app.applyTheme(e.target.value);
      }
    });

    el("setupHudModeSelect")?.addEventListener("change", syncHudDotVisibility);

    el("setupHudModeKeybindBtn")?.addEventListener("click", () => {
      if (state.recordingTarget === "hud_mode") {
        stopHotkeyRecording();
      } else {
        startHotkeyRecording("hud_mode");
      }
    });

    el("setupHudModeKeybindResetBtn")?.addEventListener("click", () => {
      stopHotkeyRecording();
      state.hudModeHotkey = {
        hotkey: "Ctrl+Space",
        display: "Ctrl+Space",
        vk: 32,
        modifiers: ["Control"],
      };
      renderHudHotkeys();
    });

    el("setupHudTabCycleKeybindBtn")?.addEventListener("click", () => {
      if (state.recordingTarget === "hud_tab_cycle") {
        stopHotkeyRecording();
      } else {
        startHotkeyRecording("hud_tab_cycle");
      }
    });

    el("setupHudTabCycleKeybindResetBtn")?.addEventListener("click", () => {
      stopHotkeyRecording();
      state.hudTabCycleHotkey = {
        hotkey: "",
        display: "",
        vk: null,
        modifiers: [],
      };
      renderHudHotkeys();
    });

    window.addEventListener("keydown", handleSetupHotkeyKeydown, true);
  }

  async function open(opts = {}) {
    wireEvents();
    const modal = el("modal-setup-helper");
    if (!modal) return;

    const app = getApp();
    const cfg = app?.currentConfig || {};
    const apiCfg = cfg.api || {};
    const audioCfg = cfg.audio || {};
    const uiCfg = cfg.ui || {};

    state.mode = opts.mode === "manual" ? "manual" : "auto";
    state.hasKey = Boolean(apiCfg.has_key);
    state.keyVerified = false;
    state.setupCompletedBefore = Boolean(cfg.setup_completed);
    state.originalThemePref = String(uiCfg.theme || "system");
    state.themeChangedDuringSetup = false;
    state.savedOnFinish = false;

    // Step 1 fields
    const missingBanner = el("setupMissingKeyBanner");
    if (missingBanner) {
      missingBanner.classList.toggle("hidden", !(state.setupCompletedBefore && !state.hasKey));
    }

    const keyInput = el("setupApiKeyInput");
    const toggleBtn = el("setupToggleKeyBtn");
    if (toggleBtn) toggleBtn.textContent = "SHOW";
    if (keyInput) {
      keyInput.type = "password";
      if (state.hasKey) {
        keyInput.value = "********************************";
        keyInput.dataset.stored = "true";
        setKeyStatus("success", "✅", `API key already saved (${apiCfg.api_key_display || "DPAPI Encrypted"}). Click <strong>Test Key</strong> to re-verify or paste a new key.`, true);
      } else {
        keyInput.value = "";
        keyInput.dataset.stored = "false";
        setKeyStatus("neutral", "ℹ️", "Paste your key above and click <strong>Test Key</strong> to verify both your key and billing tier.", true);
      }
    }

    // Step 2 fields
    const curVoice = cfg.tts_voice || apiCfg.voice_name || el("select-output-voice")?.value || "Achernar";
    syncVoiceCardUI(curVoice);

    const audioMode = audioCfg.mode || cfg.mode || "always_on";
    const alwaysRadio = el("setupAudioModeAlwaysOn");
    const pttRadio = el("setupAudioModePtt");
    if (alwaysRadio) alwaysRadio.checked = audioMode !== "ptt";
    if (pttRadio) pttRadio.checked = audioMode === "ptt";

    const alwaysSel = el("setupAlwaysOnModeSelect");
    if (alwaysSel) alwaysSel.value = audioCfg.always_on_mode || cfg.always_on_mode || "wake_word";

    const wakeInp = el("setupWakePhraseInput");
    if (wakeInp) wakeInp.value = cfg.wake_phrase || apiCfg.wake_phrase || audioCfg.wake_phrase || `Hey ${cfg.agent_name || "Soleneth"}`;

    const pttTypeSel = el("setupPttTypeSelect");
    if (pttTypeSel) pttTypeSel.value = audioCfg.ptt_type || cfg.ptt_type || "hold";

    const pttBadge = el("setupPttKeyBadge");
    if (pttBadge) pttBadge.textContent = app?.pttKeyDisplay || cfg.ptt_key_display || cfg.ptt_key || "Space";

    const gateChk = el("setupSoftwareGateCheck");
    if (gateChk) gateChk.checked = Boolean(audioCfg.software_gate ?? cfg.software_gate ?? false);

    populateThemeOptions(uiCfg.theme || "system");

    const overlaySel = el("setupFloatingOverlayMode");
    if (overlaySel) overlaySel.value = uiCfg.floating_overlay || "on_minimize";

    const hudSel = el("setupHudModeSelect");
    if (hudSel) hudSel.value = uiCfg.hud_mode || cfg.hud_mode || "normal";

    const dotPosSel = el("setupDotPositionSelect");
    if (dotPosSel) dotPosSel.value = uiCfg.dot_position || "top_right";

    const bootChk = el("setupBootStartupCheck");
    if (bootChk) bootChk.checked = Boolean(cfg.boot_on_startup);

    const startMinChk = el("setupStartMinimizedCheck");
    if (startMinChk) startMinChk.checked = Boolean(cfg.start_minimized);

    const minTrayChk = el("setupMinimizeToTrayCheck");
    if (minTrayChk) minTrayChk.checked = uiCfg.minimize_to_tray !== false;

    syncActivationVisibility();
    syncHudDotVisibility();

    stopHotkeyRecording();
    const resolvedHudHotkey = uiCfg.hud_mode_hotkey || cfg.hud_mode_hotkey || app?.hudModeKey || "Ctrl+Space";
    const resolvedHudDisplay = uiCfg.hud_mode_key_display || cfg.hud_mode_key_display || app?.hudModeKeyDisplay || resolvedHudHotkey;
    const resolvedHudVk = uiCfg.hud_mode_vk !== undefined
      ? uiCfg.hud_mode_vk
      : (cfg.hud_mode_vk !== undefined ? cfg.hud_mode_vk : (app?.hudModeVk !== undefined ? app.hudModeVk : 32));
    const resolvedHudMods = Array.isArray(uiCfg.hud_mode_modifiers)
      ? [...uiCfg.hud_mode_modifiers]
      : (Array.isArray(cfg.hud_mode_modifiers)
        ? [...cfg.hud_mode_modifiers]
        : (Array.isArray(app?.hudModeModifiers) ? [...app.hudModeModifiers] : ["Control"]));
    state.hudModeHotkey = {
      hotkey: resolvedHudHotkey,
      display: resolvedHudDisplay,
      vk: resolvedHudVk,
      modifiers: resolvedHudMods,
    };

    const resolvedTabHotkey = String(uiCfg.hud_tab_cycle_hotkey || "").trim();
    const resolvedTabDisplay = String(uiCfg.hud_tab_cycle_key_display || resolvedTabHotkey).trim();
    const resolvedTabVk = resolvedTabHotkey && uiCfg.hud_tab_cycle_vk !== undefined ? uiCfg.hud_tab_cycle_vk : null;
    const resolvedTabMods = resolvedTabHotkey && Array.isArray(uiCfg.hud_tab_cycle_modifiers)
      ? [...uiCfg.hud_tab_cycle_modifiers]
      : [];
    state.hudTabCycleHotkey = {
      hotkey: resolvedTabHotkey,
      display: resolvedTabDisplay,
      vk: resolvedTabVk,
      modifiers: resolvedTabMods,
    };
    renderHudHotkeys();

    const finishBtn = el("setupFinishBtn");
    if (finishBtn) finishBtn.disabled = false;

    state.isOpen = true;
    modal.classList.remove("hidden");

    const startStep = opts.startStep === 2 ? 2 : 1;
    setStep(startStep);

    await populateAudioDevices(cfg);
    if (state.isOpen && state.step === 2) {
      startMicMonitor();
    }
    if (state.isOpen && state.step === 1 && !state.hasKey && keyInput) {
      keyInput.focus();
    }
  }

  function close(opts = {}) {
    const modal = el("modal-setup-helper");
    if (modal) modal.classList.add("hidden");
    const wasOpen = state.isOpen;
    state.isOpen = false;
    stopHotkeyRecording();
    stopMicMonitor();
    stopVoicePreview();

    // Revert live theme preview only if user closed without saving
    if (wasOpen && !state.savedOnFinish && state.themeChangedDuringSetup) {
      const app = getApp();
      if (app && typeof app.applyTheme === "function") {
        app.applyTheme(state.originalThemePref);
      }
    }

    if (opts.runDeferred !== false) {
      const app = getApp();
      if (app && typeof app.runDeferredStartupChecks === "function") {
        app.runDeferredStartupChecks();
      }
    }
  }

  function onVoicePreviewState(data) {
    const playing = Boolean(data && data.playing);
    state.playingVoiceId = playing ? (data.voice_id || "") : "";
    const btn = el("setupTestVoiceBtn");
    if (!btn) return;
    const match = playing && state.selectedVoiceId && String(data.voice_id || "").toLowerCase() === state.selectedVoiceId.toLowerCase();
    btn.dataset.playing = match ? "true" : "false";
    btn.textContent = match ? "⏹" : "▶";
  }

  window.SolenethSetupHelper = {
    open,
    close,
    onVoicePreviewState,
    updateTrayLockUI,
  };
})();
