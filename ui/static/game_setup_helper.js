/**
 * Soleneth - Generic Game Setup Helper (module.json driven)
 * Renders declarative multi-step setup wizards for ANY game module, with
 * live keybind checking, one-click sync checklist, EDDN preferences,
 * Chit-Chat / Ambient Radio, Callouts, and Crew / Carrier Voice pickers.
 */
(function () {
  "use strict";

  const DEFAULT_FIELD_HINTS = {
    telemetry: {
      text: "Same setting as the TELEMETRY ON/OFF toggle in the top banner. Reads live game telemetry for real-time awareness, callouts, and HUD updates.",
      recommended: "ON",
    },
    callsign: {
      text: "Optional name(s) or title(s) your co-pilot uses when addressing you. Separate multiple names with semicolons (e.g. Commander; Ace).",
    },
    navigation_mode: {
      text: "Controls how Soleneth operates the in-game map to plot routes and target bookmarks.",
    },
    guidance_level: {
      text: "Controls how directly Soleneth helps with quests, mechanics, and puzzles (Companion = hints only; Tactical = mechanics & clues; Walkthrough = direct step-by-step guide). Live intel lookups always answer directly.",
    },
    confirmation_level: {
      text: "Controls the brief spoken audio acknowledgement after fast voice commands. Silent = quietest/lowest cost; Succinct = short 1-line ack; Verbose = conversational ack. Does not affect Chit-Chat or answers to questions.",
    },
    response_length: {
      text: "Controls how detailed Soleneth's spoken replies are for questions, intel lookups, and advice. Concise = 1-2 short sentences; Balanced = natural 2-4 sentences; Detailed = full breakdown and context.",
    },
    chitchat_frequency: {
      text: "How often your co-pilot starts unprompted idle banter during quiet moments in-game. This applies to Crew Chit-Chat only—each enabled section (Chit-Chat, Ambient Radio, Ship Pet) runs its own timer with a ~75s breathing-room gap. Examples: 1 on Occasional (3–7m) ≈ ~5m avg; 2 on Occasional ≈ ~2.5–3m avg; all 3 on Occasional ≈ ~1.8–2.2m avg; all 3 on Rare (5–10m) ≈ ~2.5–3m avg.",
    },
    ambient_radio: {
      text: "Low-priority background radio chatter for stations, nearby NPCs, and carriers (automatically pauses when you speak or receive alerts). Timing applies to Ambient Radio only—each enabled section (Chit-Chat, Ambient Radio, Ship Pet) runs its own timer with a ~75s breathing-room gap. Examples: 1 on Occasional (3–7m) ≈ ~5m avg; 2 on Occasional ≈ ~2.5–3m avg; all 3 on Occasional ≈ ~1.8–2.2m avg; all 3 on Rare (5–10m) ≈ ~2.5–3m avg.",
    },
    web_discovery: {
      text: "Runs 1-2 cached low-cost web searches per session to bring fresh community news, game events, and trivia into banter.",
    },
    translate_english: {
      text: "Automatically translates foreign-language player messages from the in-game chat window into English before summarizing them aloud.",
    },
    radio_bandpass: {
      text: "Applies a 300Hz-3kHz radio filter and subtle squelch to external ambient radio traffic (stations, nearby NPCs, carriers) so it sounds like authentic comms. Never applied to your main Ship Crew / Co-Pilot.",
    },
  };

  let floatingPopoverEl = null;
  let popoverAnchorEl = null;
  let popoverPinned = false;
  let popoverHideTimer = null;

  function ensureFloatingPopover() {
    if (floatingPopoverEl && document.body.contains(floatingPopoverEl)) {
      return floatingPopoverEl;
    }
    const pop = document.createElement("div");
    pop.id = "gsh-floating-popover";
    pop.className = "gsh-floating-popover hidden";
    pop.setAttribute("role", "tooltip");
    pop.addEventListener("mouseenter", () => {
      if (popoverHideTimer) {
        clearTimeout(popoverHideTimer);
        popoverHideTimer = null;
      }
    });
    pop.addEventListener("mouseleave", () => {
      if (!popoverPinned) hideHelpPopover();
    });
    document.body.appendChild(pop);
    floatingPopoverEl = pop;
    return pop;
  }

  function resolveFieldHint(widget, key) {
    const base = DEFAULT_FIELD_HINTS[key] || null;
    const overrides = (widget && typeof widget.field_hints === "object" && widget.field_hints) ? widget.field_hints[key] : null;
    if (!base && !overrides) return null;
    return {
      text: (overrides && overrides.text) || (base && base.text) || "",
      recommended: (overrides && overrides.recommended) || (base && base.recommended) || "",
    };
  }

  function helpBtnHtml(widget, key, label) {
    const hint = resolveFieldHint(widget, key);
    if (!hint || (!hint.text && !hint.recommended)) return "";
    return `<button type="button" class="soleneth-help-btn gsh-help-btn" data-gsh-help-key="${esc(key)}" aria-label="${esc(label || key)} help">?</button>`;
  }

  function showHelpPopover(anchor, hint, pin = false) {
    if (!anchor || !hint) return;
    if (popoverHideTimer) {
      clearTimeout(popoverHideTimer);
      popoverHideTimer = null;
    }
    const pop = ensureFloatingPopover();
    popoverAnchorEl = anchor;
    if (pin) popoverPinned = true;

    pop.innerHTML = `${esc(hint.text)}${hint.recommended ? `<div class="gsh-help-rec">★ Recommended: ${esc(hint.recommended)}</div>` : ""}`;
    pop.classList.remove("hidden");

    const rect = anchor.getBoundingClientRect();
    const popRect = pop.getBoundingClientRect();
    const margin = 10;
    const vw = window.innerWidth || document.documentElement.clientWidth || 1024;
    const vh = window.innerHeight || document.documentElement.clientHeight || 768;

    let left = rect.left + rect.width / 2 - popRect.width / 2;
    left = Math.max(margin, Math.min(vw - popRect.width - margin, left));

    let top = rect.top - popRect.height - 8;
    if (top < margin) {
      top = Math.min(vh - popRect.height - margin, rect.bottom + 8);
    }

    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(top)}px`;
  }

  function hideHelpPopover() {
    popoverPinned = false;
    popoverAnchorEl = null;
    if (floatingPopoverEl) floatingPopoverEl.classList.add("hidden");
  }

  function wireHelpButtons(container, widget) {
    container.querySelectorAll(".gsh-help-btn[data-gsh-help-key]").forEach((btn) => {
      const key = btn.dataset.gshHelpKey;
      const hint = resolveFieldHint(widget, key);
      if (!hint) return;
      btn.addEventListener("mouseenter", () => showHelpPopover(btn, hint, false));
      btn.addEventListener("mouseleave", () => {
        if (!popoverPinned) {
          popoverHideTimer = setTimeout(() => {
            if (!popoverPinned) hideHelpPopover();
          }, 120);
        }
      });
      btn.addEventListener("focus", () => showHelpPopover(btn, hint, false));
      btn.addEventListener("blur", () => {
        if (!popoverPinned) hideHelpPopover();
      });
      btn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (popoverPinned && popoverAnchorEl === btn) {
          hideHelpPopover();
        } else {
          showHelpPopover(btn, hint, true);
        }
      });
    });
  }

  const state = {
    isOpen: false,
    mode: "manual",
    gameId: "",
    stepIndex: 0,
    setupData: null,
    profile: {},
    localSttStatus: {},
    eddnState: { enabled: false, delay_exobio: true },
    ambientState: {
      frequency: "off",
      station_enabled: true,
      npc_enabled: true,
      carrier_enabled: true,
      bandpass_filter: true,
    },
    calloutsSchema: [],
    calloutsState: {},
    charRoster: { enabled: false, crew_banter_enabled: false, roster: [] },
    carrierRosters: {},
    taskStatuses: {}, // task_id -> { kind: 'idle'|'loading'|'ok'|'warn'|'err'|'info', text: '' }
    sttPollTimer: null,
    autoOpenedIds: new Set(),
    eventsWired: false,
    playingVoiceId: "",
  };

  function el(id) {
    return document.getElementById(id);
  }

  function getApi() {
    return (window.pywebview && window.pywebview.api) ? window.pywebview.api : null;
  }

  function esc(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function updateBannerButton(gameId, displayName, needsSetup) {
    const btn = el("btn-game-setup-helper");
    if (!btn) return;
    if (!gameId) {
      btn.classList.add("hidden");
      return;
    }
    btn.classList.remove("hidden");
    const labelName = String(displayName || gameId).trim() || "Game";
    btn.textContent = `✨ Setup ${labelName}`;
    btn.title = `Open Setup Helper for ${labelName}`;
    btn.classList.toggle("needs-setup", Boolean(needsSetup));
  }

  function getSteps() {
    return Array.isArray(state.setupData?.helper?.steps) ? state.setupData.helper.steps : [];
  }

  function stopSttPoll() {
    if (state.sttPollTimer) {
      clearInterval(state.sttPollTimer);
      state.sttPollTimer = null;
    }
  }

  function startSttPoll() {
    stopSttPoll();
    const api = getApi();
    if (!api || typeof api.get_local_game_stt_status !== "function") return;
    state.sttPollTimer = setInterval(async () => {
      if (!state.isOpen) {
        stopSttPoll();
        return;
      }
      try {
        const res = await api.get_local_game_stt_status();
        state.localSttStatus = res || {};
        updateSttDom();
        if (!res?.downloading) {
          stopSttPoll();
        }
      } catch (_) {}
    }, 800);
  }

  function updateSttDom() {
    const badge = el("gsh-stt-status-badge");
    const btn = el("gsh-btn-download-stt");
    const progWrap = el("gsh-stt-progress-wrap");
    const progBar = el("gsh-stt-progress-bar");
    const st = state.localSttStatus || {};
    if (badge) {
      if (st.installed) {
        badge.className = "gsh-badge ok";
        badge.textContent = "✅ Parakeet Installed";
      } else if (st.downloading) {
        const pct = Math.max(0, Math.min(100, Math.round(Number(st.progress || 0))));
        badge.className = "gsh-badge info";
        badge.textContent = `⏳ Downloading (${pct}%)`;
      } else if (st.stage === "error") {
        badge.className = "gsh-badge error";
        badge.textContent = "⚠️ Download Error";
      } else {
        badge.className = "gsh-badge warning";
        badge.textContent = "Not Installed";
      }
    }
    if (btn) {
      btn.classList.toggle("hidden", Boolean(st.installed));
      btn.disabled = Boolean(st.downloading);
      btn.textContent = st.downloading ? "Downloading..." : "⬇ Download Local Game STT";
    }
    if (progWrap && progBar) {
      progWrap.style.display = st.downloading ? "block" : "none";
      const pct = Math.max(0, Math.min(100, Math.round(Number(st.progress || 0))));
      progBar.style.width = `${pct}%`;
    }
  }

  function renderStepsBar() {
    const bar = el("gameSetupStepsBar");
    if (!bar) return;
    const steps = getSteps();
    bar.innerHTML = "";
    steps.forEach((step, idx) => {
      if (idx > 0) {
        const conn = document.createElement("span");
        conn.className = "setup-step-connector";
        conn.setAttribute("aria-hidden", "true");
        conn.textContent = "→";
        bar.appendChild(conn);
      }
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `setup-step-pill${idx === state.stepIndex ? " active" : ""}${idx < state.stepIndex ? " done" : ""}`;
      btn.setAttribute("role", "tab");
      btn.setAttribute("aria-selected", idx === state.stepIndex ? "true" : "false");
      btn.innerHTML = `<span class="setup-step-num">${idx + 1}</span><span>${esc(step.short_label || step.title)}</span>`;
      btn.addEventListener("click", () => {
        state.stepIndex = idx;
        renderCurrentStep();
      });
      bar.appendChild(btn);
    });
  }

  function updateFooterButtons() {
    const steps = getSteps();
    const isFirst = state.stepIndex <= 0;
    const isLast = state.stepIndex >= steps.length - 1;
    el("gameSetupSkipBtn")?.classList.toggle("hidden", !isFirst);
    el("gameSetupBackBtn")?.classList.toggle("hidden", isFirst);
    el("gameSetupNextBtn")?.classList.toggle("hidden", isLast);
    el("gameSetupFinishBtn")?.classList.toggle("hidden", !isLast);
  }

  // ---------------------------------------------------------------------------
  // Widget Renderers
  // ---------------------------------------------------------------------------
  function buildPerformanceWidget(w) {
    const card = document.createElement("div");
    card.className = "setup-card";
    const econChecked = Boolean(state.profile.economy_mode);
    const sttChecked = state.profile.local_stt_enabled !== false;
    const telChecked = Boolean(state.setupData?.telemetry_enabled ?? state.profile.telemetry_enabled);

    card.innerHTML = `
      <div class="gsh-card-header-row">
        <div class="setup-card-title">⚡ Performance, Cost &amp; Voice Speed</div>
        ${w.include_telemetry ? `
          <span class="gsh-check-with-help">
            <label class="gsh-checkbox-item" style="font-weight: 600;">
              <input type="checkbox" id="gsh-chk-telemetry" ${telChecked ? "checked" : ""}>
              <span>📡 Live Telemetry Co-Pilot</span>
            </label>
            ${helpBtnHtml(w, "telemetry", "Live Telemetry Co-Pilot")}
          </span>
        ` : ""}
      </div>
      <div class="gsh-perf-grid">
        <div class="gsh-perf-item">
          <div class="gsh-card-header-row">
            <label class="gsh-checkbox-item" style="font-weight: 600; color: var(--text-main);">
              <input type="checkbox" id="gsh-chk-economy" ${econChecked ? "checked" : ""}>
              <span>Economy Mode</span>
            </label>
            ${w.recommend_economy ? `<span class="gsh-badge rec">Recommended</span>` : ""}
          </div>
          <div class="setup-hint">${esc(w.economy_note)}</div>
        </div>
        <div class="gsh-perf-item">
          <div class="gsh-card-header-row">
            <label class="gsh-checkbox-item" style="font-weight: 600; color: var(--text-main);">
              <input type="checkbox" id="gsh-chk-local-stt" ${sttChecked ? "checked" : ""}>
              <span>Local Fast-Path STT (Parakeet)</span>
            </label>
            <span id="gsh-stt-status-badge" class="gsh-badge warning">Checking...</span>
          </div>
          <div class="setup-hint">${esc(w.local_stt_note)}</div>
          <div id="gsh-stt-progress-wrap" style="display:none; width:100%; height:4px; background:rgba(255,255,255,0.1); border-radius:3px; overflow:hidden;">
            <div id="gsh-stt-progress-bar" style="width:0%; height:100%; background:#3b82f6; transition:width 0.25s ease;"></div>
          </div>
          <div>
            <button type="button" id="gsh-btn-download-stt" class="btn-primary-sm hidden" style="padding: 5px 10px; font-size: 0.76rem;">⬇ Download Local Game STT</button>
          </div>
        </div>
      </div>
    `;

    card.querySelector("#gsh-chk-economy")?.addEventListener("change", async (e) => {
      const api = getApi();
      const val = Boolean(e.target.checked);
      state.profile.economy_mode = val;
      if (api?.set_game_economy_mode) {
        try { await api.set_game_economy_mode(state.gameId, val); } catch (_) {}
      }
    });
    card.querySelector("#gsh-chk-local-stt")?.addEventListener("change", async (e) => {
      const api = getApi();
      const val = Boolean(e.target.checked);
      state.profile.local_stt_enabled = val;
      if (api?.set_game_local_stt) {
        try { await api.set_game_local_stt(state.gameId, val); } catch (_) {}
      }
    });
    card.querySelector("#gsh-chk-telemetry")?.addEventListener("change", async (e) => {
      const api = getApi();
      const val = Boolean(e.target.checked);
      state.profile.telemetry_enabled = val;
      if (state.setupData) state.setupData.telemetry_enabled = val;
      if (api?.toggle_game_telemetry) {
        try { await api.toggle_game_telemetry(state.gameId, val); } catch (_) {}
      }
    });
    card.querySelector("#gsh-btn-download-stt")?.addEventListener("click", async () => {
      const api = getApi();
      if (!api?.download_local_game_stt) return;
      try {
        const res = await api.download_local_game_stt();
        state.localSttStatus = res || state.localSttStatus;
        updateSttDom();
        startSttPoll();
      } catch (_) {}
    });

    setTimeout(() => {
      updateSttDom();
      if (state.localSttStatus?.downloading) startSttPoll();
    }, 0);
    wireHelpButtons(card, w);
    return card;
  }

  function renderExecutableCheckInner(container, w) {
    const check = state.setupData?.executable_check || { status: "missing", current_process: "", current_path: "", expected_executables: w.expected_executables || [] };
    const status = String(check.status || "missing");
    const expectedList = (Array.isArray(check.expected_executables) && check.expected_executables.length)
      ? check.expected_executables
      : (w.expected_executables || []);
    const expectedTxt = expectedList.join(", ") || "Game runtime .exe";

    let bannerClass = "neutral";
    let bannerIcon = "ℹ️";
    let bannerText = `No game executable linked yet. Click Auto-Detect to locate ${expectedTxt}.`;
    let badgeCls = "warning";
    let badgeTxt = check.current_process || "Not Set";

    if (status === "ok") {
      bannerClass = "success";
      bannerIcon = "✅";
      bannerText = `Linked to the live game client (${check.current_process}).`;
      badgeCls = "ok";
      badgeTxt = `✅ ${check.current_process}`;
    } else if (status === "launcher_conflict") {
      bannerClass = "error";
      bannerIcon = "⚠️";
      bannerText = `Currently linked to the launcher (${check.current_process}), NOT the game client! Click Auto-Detect to switch to ${expectedTxt}.`;
      badgeCls = "conflict";
      badgeTxt = `❌ ${check.current_process} (Launcher)`;
    } else if (status === "mismatch") {
      bannerClass = "warning";
      bannerIcon = "⚠️";
      bannerText = `Currently linked to ${check.current_process}. Expected: ${expectedTxt}.`;
      badgeCls = "warning";
      badgeTxt = `⚠️ ${check.current_process}`;
    }

    container.innerHTML = `
      <div class="setup-card-title" style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
        <span>🎯 ${esc(w.title || "Game Executable Check")}</span>
        <div style="display:inline-flex; gap:6px; flex-wrap:wrap;">
          <button type="button" class="btn-primary-sm" data-gsh-exe-detect style="padding:4px 10px; font-size:0.76rem;">🔍 Auto-Detect Executable</button>
          <button type="button" class="hud-btn-secondary sm" data-gsh-exe-browse style="padding:4px 10px; font-size:0.76rem;">Browse...</button>
        </div>
      </div>
      ${w.description ? `<p class="setup-card-desc">${esc(w.description)}</p>` : ""}
      <div class="gsh-status-banner ${bannerClass}">${bannerIcon} ${esc(bannerText)}</div>
      <div class="gsh-check-list">
        <div class="gsh-check-row">
          <div class="gsh-check-row-meta">
            <strong>Active Executable</strong>
            <small>${check.current_path ? esc(check.current_path) : `Expected: ${esc(expectedTxt)}`}</small>
          </div>
          <span class="gsh-badge ${badgeCls}">${esc(badgeTxt)}</span>
        </div>
      </div>
      <div class="gsh-exe-msg hidden" style="margin-top:6px; font-size:0.78rem; color:var(--text-dim);"></div>
    `;

    const msgEl = container.querySelector(".gsh-exe-msg");
    const showMsg = (txt, isErr = false) => {
      if (!msgEl) return;
      msgEl.textContent = txt || "";
      msgEl.style.color = isErr ? "var(--accent-rose, #fb7185)" : "var(--accent-emerald, #34d399)";
      msgEl.classList.toggle("hidden", !txt);
    };

    container.querySelector("[data-gsh-exe-detect]")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const api = getApi();
      if (!api?.auto_detect_game_executable) return;
      btn.disabled = true;
      const origTxt = btn.textContent;
      btn.textContent = "Scanning...";
      try {
        const res = await api.auto_detect_game_executable(state.gameId);
        if (res && res.executable_check) {
          state.setupData.executable_check = res.executable_check;
        }
        if (res && res.success && res.process_name) {
          state.profile.process_name = res.process_name;
          if (res.file_path) state.profile.executable_path = res.file_path;
          renderExecutableCheckInner(container, w);
          showMsg(`Updated to ${res.process_name}${res.file_path ? ` (${res.file_path})` : ""}`);
          return;
        }
        showMsg(res?.message || res?.error || "Could not auto-detect executable.", true);
      } catch (err) {
        showMsg(String(err), true);
      } finally {
        btn.disabled = false;
        btn.textContent = origTxt;
      }
    });

    container.querySelector("[data-gsh-exe-browse]")?.addEventListener("click", async () => {
      const api = getApi();
      if (!api?.browse_game_executable || !api?.set_game_executable) return;
      try {
        const pick = await api.browse_game_executable();
        if (!pick || !pick.success || !pick.file_path) return;
        const saved = await api.set_game_executable(state.gameId, pick.file_path);
        if (saved && saved.executable_check) {
          state.setupData.executable_check = saved.executable_check;
        }
        if (saved && saved.success) {
          state.profile.process_name = saved.process_name;
          state.profile.executable_path = saved.file_path;
          renderExecutableCheckInner(container, w);
          const note = saved.resolved_from_launcher
            ? `Resolved launcher ${saved.resolved_from_launcher} -> ${saved.process_name}`
            : `Updated to ${saved.process_name}`;
          showMsg(note);
        } else {
          showMsg(saved?.error || "Failed to save executable.", true);
        }
      } catch (err) {
        showMsg(String(err), true);
      }
    });
  }

  function buildExecutableCheckWidget(w) {
    const card = document.createElement("div");
    card.className = "setup-card";
    renderExecutableCheckInner(card, w);
    return card;
  }

  function renderKeybindCheckInner(container, w) {
    const check = (state.setupData?.keybind_checks || {})[w.id] || { overall_status: "no_binds_file", rules: [] };
    const status = String(check.overall_status || "no_binds_file");
    let bannerClass = "neutral";
    let bannerIcon = "ℹ️";
    let bannerText = "No active keybinds file detected yet. You can still configure bindings below and click Re-Check.";

    if (status === "ok") {
      bannerClass = "success";
      bannerIcon = "✅";
      bannerText = "All checked keybinds are set up correctly — zero conflicts detected!";
    } else if (status === "conflict") {
      bannerClass = "error";
      bannerIcon = "⚠️";
      bannerText = "Conflict detected! Update the flagged keybinds in-game, then click Re-Check Keybinds.";
    } else if (status === "incomplete") {
      bannerClass = "warning";
      bannerIcon = "⚠️";
      bannerText = "Some recommended keybinds are unbound or mapped differently than expected.";
    }

    const rulesHtml = (check.rules || []).map((r) => {
      let badgeCls = "warning";
      let badgeTxt = r.bound_display || "Unbound";
      if (r.status === "ok") {
        badgeCls = "ok";
        badgeTxt = `✅ ${r.bound_display}`;
      } else if (r.status === "conflict") {
        badgeCls = "conflict";
        badgeTxt = `❌ ${r.bound_display} (Conflict)`;
      } else if (r.status === "mismatch") {
        badgeCls = "warning";
        badgeTxt = `⚠️ ${r.bound_display}`;
      } else {
        badgeCls = "warning";
        badgeTxt = "Unbound";
      }
      return `
        <div class="gsh-check-row">
          <div class="gsh-check-row-meta">
            <strong>${esc(r.label)}</strong>
            <small>Expected: ${esc(r.expected_display || "Any")}</small>
          </div>
          <span class="gsh-badge ${badgeCls}">${esc(badgeTxt)}</span>
        </div>
      `;
    }).join("");

    const specText = String(state.setupData?.special_instructions || "").trim();
    let specHtml = "";
    if (w.show_special_instructions && specText) {
      if (status === "ok") {
        specHtml = `
          <details class="gsh-special-details">
            <summary>View Special Instructions</summary>
            <div class="gsh-special-box">${esc(specText)}</div>
          </details>
        `;
      } else {
        specHtml = `<div class="gsh-special-box">${esc(specText)}</div>`;
      }
    }

    container.innerHTML = `
      <div class="gsh-card-header-row">
        <div class="setup-card-title">🎮 ${esc(w.title)}</div>
        <button type="button" class="hud-btn-secondary sm gsh-btn-recheck-binds">🔄 Re-Check Keybinds</button>
      </div>
      ${w.description ? `<div class="setup-hint">${esc(w.description)}</div>` : ""}
      <div class="setup-key-status ${bannerClass}" style="margin-top: 2px;">
        <span>${bannerIcon}</span>
        <span>${esc(bannerText)}</span>
      </div>
      ${rulesHtml ? `<div class="gsh-check-grid">${rulesHtml}</div>` : ""}
      ${specHtml}
    `;

    container.querySelector(".gsh-btn-recheck-binds")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const api = getApi();
      if (!api?.check_game_setup_keybinds) return;
      btn.disabled = true;
      btn.textContent = "Checking...";
      try {
        const res = await api.check_game_setup_keybinds(state.gameId);
        if (res && res.success) {
          state.setupData.keybind_checks = res.keybind_checks || {};
          renderKeybindCheckInner(container, w);
        }
      } catch (_) {}
      btn.disabled = false;
      btn.textContent = "🔄 Re-Check Keybinds";
    });
  }

  function buildKeybindCheckWidget(w) {
    const card = document.createElement("div");
    card.className = "setup-card";
    renderKeybindCheckInner(card, w);
    return card;
  }

  function buildInfoNoteWidget(w) {
    const card = document.createElement("div");
    card.className = "setup-card";
    const toneClass = w.tone === "warning" ? "warning" : (w.tone === "tip" ? "success" : "neutral");
    card.innerHTML = `
      <div class="setup-card-title">${esc(w.title || "Setup Note")}</div>
      <div class="setup-key-status ${toneClass}" style="white-space: pre-wrap;">${esc(w.body)}</div>
    `;
    return card;
  }

  async function runSyncTask(task, cardEl, checklistWidget) {
    const api = getApi();
    if (!api) return;
    state.taskStatuses[task.id] = { kind: "info", text: "⏳ Syncing..." };
    updateSyncRowDom(cardEl, task.id);

    try {
      if (task.type === "sync_keybinds") {
        const res = await api.sync_game_bindings(state.gameId);
        if (res && res.success) {
          const count = res.synced_count ?? res.count ?? (res.keybinds ? Object.keys(res.keybinds).length : undefined);
          state.taskStatuses[task.id] = {
            kind: "ok",
            text: count !== undefined ? `✅ ${count} keybinds synced` : "✅ Keybinds synced",
          };
        } else {
          state.taskStatuses[task.id] = { kind: "err", text: `⚠️ ${res?.error || "Sync failed"}` };
        }
      } else if (task.type === "scan_pois") {
        const res = await api.scan_game_pois(state.gameId);
        if (res && res.success !== false) {
          const total = res.total_pois ?? res.count ?? (Array.isArray(res.pois) ? res.pois.length : undefined);
          state.taskStatuses[task.id] = {
            kind: "ok",
            text: total !== undefined ? `✅ ${total} POIs ready` : "✅ POIs scanned",
          };
        } else {
          state.taskStatuses[task.id] = { kind: "err", text: `⚠️ ${res?.error || "POI scan failed"}` };
        }
      } else if (task.type === "extension_action") {
        const res = await api.dispatch_game_extension_action(state.gameId, task.action, task.payload || {});
        if (res && res.success !== false) {
          const parts = [];
          if (res.commander_name || res.commander) parts.push(`CMDR ${res.commander_name || res.commander}`);
          if (res.journal_files_indexed !== undefined || res.files_indexed !== undefined) {
            parts.push(`${res.journal_files_indexed ?? res.files_indexed} journals`);
          }
          if (res.systems_visited !== undefined) parts.push(`${res.systems_visited} systems`);
          if (res.ships_count !== undefined) parts.push(`${res.ships_count} ships`);
          state.taskStatuses[task.id] = {
            kind: "ok",
            text: parts.length ? `✅ ${parts.join(" · ")}` : "✅ Synced",
          };
        } else {
          state.taskStatuses[task.id] = {
            kind: task.optional ? "info" : "warn",
            text: res?.error ? `ℹ️ ${res.error}` : "ℹ️ No data found",
          };
        }
      } else if (task.type === "detect_carrier") {
        const rk = task.roster_kind || "fleet_carrier";
        const res = await api.detect_game_carrier_identifier(state.gameId, rk);
        if (res && res.success && res.identifier) {
          state.carrierRosters[rk] = Object.assign({}, state.carrierRosters[rk] || {}, { identifier: res.identifier });
          state.taskStatuses[task.id] = {
            kind: "ok",
            text: `✅ ${res.identifier}`,
          };
        } else if (res && res.identifier) {
          state.carrierRosters[rk] = Object.assign({}, state.carrierRosters[rk] || {}, { identifier: res.identifier });
          state.taskStatuses[task.id] = { kind: "ok", text: `✅ ${res.identifier}` };
        } else {
          state.taskStatuses[task.id] = {
            kind: "info",
            text: task.optional ? "ℹ️ None detected (optional)" : "ℹ️ Not found in journals",
          };
        }
      }
    } catch (err) {
      state.taskStatuses[task.id] = { kind: "err", text: `⚠️ ${err}` };
    }
    updateSyncRowDom(cardEl, task.id);
    if (checklistWidget && task.type === "sync_keybinds" && api.check_game_setup_keybinds) {
      api.check_game_setup_keybinds(state.gameId).then((r) => {
        if (r && r.success) state.setupData.keybind_checks = r.keybind_checks || {};
      }).catch(() => {});
    }
  }

  function updateSyncRowDom(cardEl, taskId) {
    const statusEl = cardEl.querySelector(`[data-gsh-task-status="${taskId}"]`);
    const st = state.taskStatuses[taskId] || { kind: "", text: "Not run yet" };
    if (statusEl) {
      statusEl.className = `gsh-sync-status ${st.kind || ""}`;
      statusEl.textContent = st.text;
    }
  }

  function buildSyncChecklistWidget(w) {
    const card = document.createElement("div");
    card.className = "setup-card";
    const tasks = Array.isArray(w.tasks) ? w.tasks : [];

    card.innerHTML = `
      <div class="gsh-card-header-row">
        <div class="setup-card-title">🔄 ${esc(w.title)}</div>
        ${w.allow_sync_all ? `<button type="button" class="hud-btn-primary sm" id="gsh-btn-sync-all">🔄 Sync All</button>` : ""}
      </div>
      ${w.description ? `<div class="setup-hint">${esc(w.description)}</div>` : ""}
      <div class="gsh-sync-list">
        ${tasks.map((t) => {
          const st = state.taskStatuses[t.id] || { kind: "", text: "Not run yet" };
          return `
            <div class="gsh-sync-row">
              <div class="gsh-sync-info">
                <strong>${esc(t.label)} ${t.optional ? `<span class="gsh-badge info">Optional</span>` : ""}</strong>
                <small>${esc(t.description)}</small>
              </div>
              <div class="gsh-sync-actions">
                <span class="gsh-sync-status ${esc(st.kind)}" data-gsh-task-status="${esc(t.id)}">${esc(st.text)}</span>
                <button type="button" class="hud-btn-secondary sm" data-gsh-run-task="${esc(t.id)}">Sync</button>
              </div>
            </div>
          `;
        }).join("")}
      </div>
    `;

    tasks.forEach((task) => {
      card.querySelector(`[data-gsh-run-task="${task.id}"]`)?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        btn.disabled = true;
        await runSyncTask(task, card, w);
        btn.disabled = false;
      });
    });

    card.querySelector("#gsh-btn-sync-all")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      btn.textContent = "Syncing...";
      for (const task of tasks) {
        await runSyncTask(task, card, w);
      }
      btn.disabled = false;
      btn.textContent = "🔄 Sync All";
    });

    return card;
  }

  function buildEddnWidget(w) {
    const card = document.createElement("div");
    card.className = "setup-card";
    const eddnOn = Boolean(state.eddnState?.enabled);
    const delayExo = state.eddnState?.delay_exobio !== false;
    card.innerHTML = `
      <div class="setup-card-title">🌐 ${esc(w.title)}</div>
      <div class="setup-hint">${esc(w.description)}</div>
      <div style="display:flex; flex-wrap:wrap; gap:16px; margin-top:4px;">
        <label class="gsh-checkbox-item">
          <input type="checkbox" id="gsh-chk-eddn" ${eddnOn ? "checked" : ""}>
          <span><strong>Enable EDDN Sync</strong></span>
        </label>
        <label class="gsh-checkbox-item">
          <input type="checkbox" id="gsh-chk-eddn-delay" ${delayExo ? "checked" : ""}>
          <span>Delay Exobiology Sync Until Docked (Recommended)</span>
        </label>
      </div>
    `;
    card.querySelector("#gsh-chk-eddn")?.addEventListener("change", async (e) => {
      const val = Boolean(e.target.checked);
      state.eddnState.enabled = val;
      const api = getApi();
      if (api?.set_ed_eddn_sync) try { await api.set_ed_eddn_sync(state.gameId, val); } catch (_) {}
    });
    card.querySelector("#gsh-chk-eddn-delay")?.addEventListener("change", async (e) => {
      const val = Boolean(e.target.checked);
      state.eddnState.delay_exobio = val;
      const api = getApi();
      if (api?.set_ed_eddn_delay_exobio) try { await api.set_ed_eddn_delay_exobio(state.gameId, val); } catch (_) {}
    });
    return card;
  }

  function buildProfilePrefsWidget(w) {
    const card = document.createElement("div");
    card.className = "setup-card";
    const p = state.profile || {};
    const callsign = p.callsign || "";
    const navMode = p.navigation_mode || state.setupData?.default_navigation_mode || "mouse_keyboard";
    const guidance = p.guidance_level || "tactical";
    const confirmLvl = p.confirmation_level || "succinct";
    const respLen = p.response_length || "balanced";

    card.innerHTML = `
      <div class="setup-card-title">🧭 Co-Pilot Profile &amp; Communication Style</div>
      <div class="gsh-form-grid">
        ${w.include_callsign ? `
          <div class="setup-field-group">
            <label class="setup-field-label gsh-label-with-help" for="gsh-input-callsign">Callsign (optional, separate with ;) ${helpBtnHtml(w, "callsign", "Callsign")}</label>
            <input type="text" id="gsh-input-callsign" class="hud-input" value="${esc(callsign)}" placeholder="e.g. Commander; Ace" />
          </div>
        ` : ""}
        ${w.include_nav_mode ? `
          <div class="setup-field-group">
            <label class="setup-field-label gsh-label-with-help" for="gsh-select-nav">Map Navigation Input ${helpBtnHtml(w, "navigation_mode", "Map Navigation Input")}</label>
            <select id="gsh-select-nav" class="hud-select">
              <option value="mouse_keyboard" ${navMode === "mouse_keyboard" ? "selected" : ""}>Mouse &amp; Keyboard</option>
              <option value="search_bar" ${navMode === "search_bar" ? "selected" : ""}>Search Bar</option>
              <option value="controller" ${navMode === "controller" ? "selected" : ""}>Controller / Gamepad</option>
              <option value="co_pilot_spotter" ${navMode === "co_pilot_spotter" ? "selected" : ""}>Co-Pilot Spotter Only</option>
            </select>
          </div>
        ` : ""}
        ${w.include_guidance ? `
          <div class="setup-field-group">
            <label class="setup-field-label gsh-label-with-help" for="gsh-select-guidance">Guidance Style ${helpBtnHtml(w, "guidance_level", "Guidance Style")}</label>
            <select id="gsh-select-guidance" class="hud-select">
              <option value="companion" ${guidance === "companion" ? "selected" : ""}>Companion (Hints Only)</option>
              <option value="tactical" ${guidance === "tactical" ? "selected" : ""}>Tactical (Mechanics &amp; Clues)</option>
              <option value="walkthrough" ${guidance === "walkthrough" ? "selected" : ""}>Walkthrough (Full Guide)</option>
            </select>
          </div>
        ` : ""}
        ${w.include_confirmations ? `
          <div class="setup-field-group">
            <label class="setup-field-label gsh-label-with-help" for="gsh-select-confirm">Action Confirmations ${helpBtnHtml(w, "confirmation_level", "Action Confirmations")}</label>
            <select id="gsh-select-confirm" class="hud-select">
              <option value="silent" ${confirmLvl === "silent" ? "selected" : ""}>Silent</option>
              <option value="succinct" ${confirmLvl === "succinct" ? "selected" : ""}>Succinct</option>
              <option value="verbose" ${confirmLvl === "verbose" ? "selected" : ""}>Verbose</option>
            </select>
          </div>
        ` : ""}
        ${w.include_response_length ? `
          <div class="setup-field-group">
            <label class="setup-field-label gsh-label-with-help" for="gsh-select-resplen">Response Length ${helpBtnHtml(w, "response_length", "Response Length")}</label>
            <select id="gsh-select-resplen" class="hud-select">
              <option value="concise" ${respLen === "concise" ? "selected" : ""}>Concise</option>
              <option value="balanced" ${respLen === "balanced" ? "selected" : ""}>Balanced</option>
              <option value="detailed" ${respLen === "detailed" ? "selected" : ""}>Detailed</option>
            </select>
          </div>
        ` : ""}
      </div>
    `;
    wireHelpButtons(card, w);

    card.querySelector("#gsh-input-callsign")?.addEventListener("change", async (e) => {
      const api = getApi();
      state.profile.callsign = e.target.value;
      if (api?.set_game_callsign) try { await api.set_game_callsign(state.gameId, e.target.value); } catch (_) {}
    });
    card.querySelector("#gsh-select-nav")?.addEventListener("change", async (e) => {
      const api = getApi();
      state.profile.navigation_mode = e.target.value;
      if (api?.set_navigation_mode) try { await api.set_navigation_mode(state.gameId, e.target.value); } catch (_) {}
    });
    card.querySelector("#gsh-select-guidance")?.addEventListener("change", async (e) => {
      const api = getApi();
      state.profile.guidance_level = e.target.value;
      if (api?.set_guidance_level) try { await api.set_guidance_level(state.gameId, e.target.value); } catch (_) {}
    });
    card.querySelector("#gsh-select-confirm")?.addEventListener("change", async (e) => {
      const api = getApi();
      state.profile.confirmation_level = e.target.value;
      if (api?.set_game_confirmation_level) try { await api.set_game_confirmation_level(state.gameId, e.target.value); } catch (_) {}
    });
    card.querySelector("#gsh-select-resplen")?.addEventListener("change", async (e) => {
      const api = getApi();
      state.profile.response_length = e.target.value;
      if (api?.set_game_response_length) try { await api.set_game_response_length(state.gameId, e.target.value); } catch (_) {}
    });

    return card;
  }

  function saveChitchatFromCard(card) {
    const api = getApi();
    if (!api?.set_game_chitchat_settings) return;
    const freq = card.querySelector("#gsh-cc-freq")?.value || "off";
    const prof = Boolean(card.querySelector("#gsh-cc-profanity")?.checked);
    const emotive = Boolean(card.querySelector("#gsh-cc-emotive")?.checked);
    const jokes = Boolean(card.querySelector("#gsh-cc-jokes")?.checked);
    const facts = Boolean(card.querySelector("#gsh-cc-facts")?.checked);
    const relevant = Boolean(card.querySelector("#gsh-cc-relevant")?.checked);
    const local = Boolean(card.querySelector("#gsh-cc-local")?.checked);
    const sys = Boolean(card.querySelector("#gsh-cc-system")?.checked);
    const npc = Boolean(card.querySelector("#gsh-cc-npc")?.checked);
    const squad = Boolean(card.querySelector("#gsh-cc-squad")?.checked);
    const player = Boolean(card.querySelector("#gsh-cc-player")?.checked);
    const translate = Boolean(card.querySelector("#gsh-cc-translate")?.checked);
    const shipScan = Boolean(card.querySelector("#gsh-cc-scan")?.checked);
    const pop = Boolean(card.querySelector("#gsh-cc-pop")?.checked);
    const web = Boolean(card.querySelector("#gsh-cc-web")?.checked);

    Object.assign(state.profile, {
      chitchat_frequency: freq,
      chitchat_allow_profanity: prof,
      chitchat_emotive_voice: emotive,
      chitchat_topic_jokes: jokes,
      chitchat_topic_facts: facts,
      chitchat_topic_relevant: relevant,
      chitchat_chat_local: local,
      chitchat_chat_system: sys,
      chitchat_chat_npc: npc,
      chitchat_chat_squadron: squad,
      chitchat_chat_player: player,
      chitchat_chat_translate: translate,
      chitchat_ship_scan: shipScan,
      chitchat_topic_pop_culture: pop,
      chitchat_topic_web_discovery: web,
    });

    api.set_game_chitchat_settings(
      state.gameId, freq, prof, emotive, jokes, facts, relevant,
      local, sys, npc, squad, player, translate, shipScan, pop, web
    ).catch(() => {});
  }

  function saveAmbientFromCard(card) {
    const api = getApi();
    if (!api?.set_game_ambient_radio_settings) return;
    const freq = card.querySelector("#gsh-ar-freq")?.value || "off";
    const station = Boolean(card.querySelector("#gsh-ar-station")?.checked);
    const npc = Boolean(card.querySelector("#gsh-ar-npc")?.checked);
    const carrier = Boolean(card.querySelector("#gsh-ar-carrier")?.checked);
    const bp = Boolean(card.querySelector("#gsh-ar-bandpass")?.checked);
    state.ambientState = {
      frequency: freq,
      station_enabled: station,
      npc_enabled: npc,
      carrier_enabled: carrier,
      bandpass_filter: bp,
    };
    api.set_game_ambient_radio_settings(state.gameId, freq, station, npc, carrier, bp).catch(() => {});
  }

  function buildChitchatWidget(w) {
    const card = document.createElement("div");
    card.className = "setup-card";
    const p = state.profile || {};
    const ar = state.ambientState || {};
    const freq = p.chitchat_frequency || "off";
    const arFreq = ar.frequency || "off";

    card.innerHTML = `
      <div class="setup-card-title">💬 Chit-Chat &amp; Ambient Radio</div>
      <div class="gsh-form-grid">
        <div class="setup-field-group">
          <label class="setup-field-label gsh-label-with-help" for="gsh-cc-freq">Chit-Chat Frequency ${helpBtnHtml(w, "chitchat_frequency", "Chit-Chat Frequency")}</label>
          <select id="gsh-cc-freq" class="hud-select">
            <option value="off" ${freq === "off" ? "selected" : ""}>Off</option>
            <option value="rare" ${freq === "rare" ? "selected" : ""}>Rare (5–10m)</option>
            <option value="occasional" ${freq === "occasional" ? "selected" : ""}>Occasional (3–7m)</option>
            <option value="chatty" ${freq === "chatty" ? "selected" : ""}>Chatty (1–4m)</option>
          </select>
        </div>
        ${w.include_ambient_radio ? `
          <div class="setup-field-group">
            <label class="setup-field-label gsh-label-with-help" for="gsh-ar-freq">Ambient Radio Chatter ${helpBtnHtml(w, "ambient_radio", "Ambient Radio Chatter")}</label>
            <select id="gsh-ar-freq" class="hud-select">
              <option value="off" ${arFreq === "off" ? "selected" : ""}>Off</option>
              <option value="rare" ${arFreq === "rare" ? "selected" : ""}>Rare (5–10m)</option>
              <option value="moderate" ${arFreq === "moderate" ? "selected" : ""}>Occasional (3–7m)</option>
              <option value="lively" ${arFreq === "lively" ? "selected" : ""}>Chatty (1–4m)</option>
            </select>
          </div>
        ` : ""}
      </div>
      <div class="setup-field-label" style="margin-top:6px;">Banter Topics &amp; Style</div>
      <div class="gsh-checkbox-grid">
        <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-cc-profanity" ${p.chitchat_allow_profanity ? "checked" : ""}><span>Casual Profanity</span></label>
        <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-cc-emotive" ${p.chitchat_emotive_voice ? "checked" : ""}><span>Emotive Voice</span></label>
        <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-cc-jokes" ${p.chitchat_topic_jokes ? "checked" : ""}><span>Jokes</span></label>
        <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-cc-facts" ${p.chitchat_topic_facts !== false ? "checked" : ""}><span>Facts &amp; Trivia</span></label>
        <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-cc-relevant" ${p.chitchat_topic_relevant !== false ? "checked" : ""}><span>Relevant Info</span></label>
        <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-cc-pop" ${p.chitchat_topic_pop_culture ? "checked" : ""}><span>Pop Culture</span></label>
        <span class="gsh-check-with-help"><label class="gsh-checkbox-item"><input type="checkbox" id="gsh-cc-web" ${p.chitchat_topic_web_discovery !== false ? "checked" : ""}><span>Web Discovery</span></label>${helpBtnHtml(w, "web_discovery", "Web Discovery")}</span>
      </div>
      <div class="setup-field-label" style="margin-top:6px;">Chat Window Reactions</div>
      <div class="gsh-checkbox-grid">
        <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-cc-player" ${p.chitchat_chat_player !== false ? "checked" : ""}><span>Player</span></label>
        <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-cc-squad" ${p.chitchat_chat_squadron !== false ? "checked" : ""}><span>Squadron / Guild</span></label>
        <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-cc-local" ${p.chitchat_chat_local ? "checked" : ""}><span>Local</span></label>
        <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-cc-system" ${p.chitchat_chat_system ? "checked" : ""}><span>System / Zone</span></label>
        <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-cc-npc" ${p.chitchat_chat_npc ? "checked" : ""}><span>NPC</span></label>
        <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-cc-scan" ${p.chitchat_ship_scan ? "checked" : ""}><span>Ship Scan</span></label>
        <span class="gsh-check-with-help"><label class="gsh-checkbox-item"><input type="checkbox" id="gsh-cc-translate" ${p.chitchat_chat_translate !== false ? "checked" : ""}><span>Translate to English</span></label>${helpBtnHtml(w, "translate_english", "Translate to English")}</span>
      </div>
      ${w.include_ambient_radio ? `
        <div class="setup-field-label" style="margin-top:6px;">Ambient Radio Sources</div>
        <div class="gsh-checkbox-grid">
          <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-ar-station" ${ar.station_enabled !== false ? "checked" : ""}><span>Station / Settlement</span></label>
          <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-ar-npc" ${ar.npc_enabled !== false ? "checked" : ""}><span>Nearby NPC Traffic</span></label>
          <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-ar-carrier" ${ar.carrier_enabled !== false ? "checked" : ""}><span>Fleet / Squadron Carrier</span></label>
          <span class="gsh-check-with-help"><label class="gsh-checkbox-item"><input type="checkbox" id="gsh-ar-bandpass" ${ar.bandpass_filter !== false ? "checked" : ""}><span>Radio Bandpass Filter</span></label>${helpBtnHtml(w, "radio_bandpass", "Radio Bandpass Filter")}</span>
        </div>
      ` : ""}
    `;
    wireHelpButtons(card, w);

    card.querySelectorAll("[id^='gsh-cc-']").forEach((inp) => {
      inp.addEventListener("change", () => saveChitchatFromCard(card));
    });
    card.querySelectorAll("[id^='gsh-ar-']").forEach((inp) => {
      inp.addEventListener("change", () => saveAmbientFromCard(card));
    });

    return card;
  }

  function buildCalloutsWidget(w) {
    const card = document.createElement("div");
    card.className = "setup-card";
    const schema = Array.isArray(state.calloutsSchema) ? state.calloutsSchema : [];
    if (schema.length === 0) {
      card.innerHTML = `
        <div class="setup-card-title">📣 ${esc(w.title)}</div>
        <div class="setup-hint">No module-specific callout toggles are registered for this game.</div>
      `;
      return card;
    }

    card.innerHTML = `
      <div class="gsh-card-header-row">
        <div class="setup-card-title">📣 ${esc(w.title)}</div>
        <div style="display:inline-flex; gap:6px;">
          <button type="button" class="hud-btn-ghost sm" id="gsh-callouts-all">Select All</button>
          <button type="button" class="hud-btn-ghost sm" id="gsh-callouts-none">Clear All</button>
        </div>
      </div>
      ${w.description ? `<div class="setup-hint">${esc(w.description)}</div>` : ""}
      <div class="gsh-checkbox-grid gsh-callouts-grid">
        ${schema.map((item) => {
          const key = item.id || item.key;
          const checked = Boolean(state.calloutsState[key] ?? item.default ?? true);
          return `
            <label class="gsh-checkbox-item" title="${esc(item.description || "")}">
              <input type="checkbox" data-gsh-callout="${esc(key)}" ${checked ? "checked" : ""}>
              <span>${esc(item.label || key)}</span>
            </label>
          `;
        }).join("")}
      </div>
    `;

    const persistCallouts = () => {
      const api = getApi();
      const map = {};
      card.querySelectorAll("[data-gsh-callout]").forEach((cb) => {
        map[cb.dataset.gshCallout] = Boolean(cb.checked);
      });
      state.calloutsState = map;
      if (api?.set_game_callout_toggles) {
        api.set_game_callout_toggles(state.gameId, map).catch(() => {});
      }
    };

    card.querySelectorAll("[data-gsh-callout]").forEach((cb) => {
      cb.addEventListener("change", persistCallouts);
    });
    card.querySelector("#gsh-callouts-all")?.addEventListener("click", () => {
      card.querySelectorAll("[data-gsh-callout]").forEach((cb) => { cb.checked = true; });
      persistCallouts();
    });
    card.querySelector("#gsh-callouts-none")?.addEventListener("click", () => {
      card.querySelectorAll("[data-gsh-callout]").forEach((cb) => { cb.checked = false; });
      persistCallouts();
    });

    return card;
  }

  function previewMemberVoice(voiceId, accent) {
    const api = getApi();
    if (!api || !voiceId) return;
    if (state.playingVoiceId && state.playingVoiceId.toLowerCase() === voiceId.toLowerCase()) {
      api.stop_voice_preview?.().catch(() => {});
      return;
    }
    if (typeof api.preview_voice === "function") {
      api.preview_voice(voiceId, accent || "default", "natural").catch(() => {});
    } else if (typeof api.preview_tts_voice === "function") {
      api.preview_tts_voice(voiceId, accent || "default", null, null, "natural").catch(() => {});
    }
  }

  function buildRostersWidget(w) {
    const card = document.createElement("div");
    card.className = "setup-card";
    const api = getApi();

    card.innerHTML = `<div class="setup-card-title">🎙️ Crew &amp; Carrier Voices</div>`;

    if (w.include_character_roster) {
      const cr = state.charRoster || { enabled: false, crew_banter_enabled: false, roster: [] };
      const sec = document.createElement("div");
      sec.className = "gsh-roster-section";
      sec.innerHTML = `
        <div class="gsh-card-header-row">
          <strong style="font-size:0.84rem; color:var(--text-main);">Ship Crew / Character Roster</strong>
          <div style="display:inline-flex; gap:12px; flex-wrap:wrap;">
            <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-cr-enabled" ${cr.enabled ? "checked" : ""}><span>Enabled</span></label>
            <label class="gsh-checkbox-item"><input type="checkbox" id="gsh-cr-banter" ${cr.crew_banter_enabled ? "checked" : ""}><span>Crew Banter</span></label>
          </div>
        </div>
        <div class="gsh-roster-list" id="gsh-cr-list"></div>
      `;
      sec.querySelector("#gsh-cr-enabled")?.addEventListener("change", (e) => {
        state.charRoster.enabled = Boolean(e.target.checked);
        api?.set_game_character_roster_enabled?.(state.gameId, Boolean(e.target.checked)).catch(() => {});
      });
      sec.querySelector("#gsh-cr-banter")?.addEventListener("change", (e) => {
        state.charRoster.crew_banter_enabled = Boolean(e.target.checked);
        api?.set_game_crew_banter_enabled?.(state.gameId, Boolean(e.target.checked)).catch(() => {});
      });
      const listEl = sec.querySelector("#gsh-cr-list");
      (cr.roster || []).forEach((m) => {
        const row = document.createElement("div");
        row.className = "gsh-roster-member-row";
        row.innerHTML = `
          <div class="gsh-roster-member-info">
            <strong>${esc(m.name || m.position || "Crew")} <small style="font-weight:400;">(${esc(m.position || "")})</small></strong>
            <small>Voice: <span data-gsh-voice-name>${esc(m.voice || "Achernar")}</span>${m.accent && m.accent !== "default" ? ` · ${esc(m.accent)}` : ""}</small>
          </div>
          <div class="gsh-roster-member-actions">
            <button type="button" class="vl-play-btn gsh-voice-play-btn" data-voice-id="${esc(m.voice || "Achernar")}" title="Preview voice">▶</button>
            <button type="button" class="btn-secondary-sm" style="padding:4px 8px; font-size:0.74rem;">Change Voice</button>
          </div>
        `;
        row.querySelector(".gsh-voice-play-btn")?.addEventListener("click", () => {
          previewMemberVoice(m.voice || "Achernar", m.accent || "default");
        });
        row.querySelector(".btn-secondary-sm")?.addEventListener("click", () => {
          if (!window.VoiceLibraryModal) return;
          window.VoiceLibraryModal.open({
            title: `Voice for ${m.name || m.position || "Crew"}`,
            currentVoiceId: m.voice || "Achernar",
            accent: m.accent || "default",
            onSelect: async (vObj) => {
              m.voice = vObj.id;
              const nameEl = row.querySelector("[data-gsh-voice-name]");
              if (nameEl) nameEl.textContent = vObj.id;
              const playBtn = row.querySelector(".gsh-voice-play-btn");
              if (playBtn) playBtn.dataset.voiceId = vObj.id;
              await api?.save_game_character_roster_member?.(state.gameId, m).catch(() => {});
            },
          });
        });
        listEl.appendChild(row);
      });
      card.appendChild(sec);
    }

    (w.carrier_kinds || []).forEach((rk) => {
      const label = rk === "squadron_carrier" ? "Squadron Carrier Roster" : "Fleet Carrier Roster";
      const cr = state.carrierRosters[rk] || { enabled: false, random_voices: false, identifier: "", roster: [] };
      const sec = document.createElement("div");
      sec.className = "gsh-roster-section";
      sec.innerHTML = `
        <div class="gsh-card-header-row">
          <div>
            <strong style="font-size:0.84rem; color:var(--text-main);">${esc(label)}</strong>
            ${cr.identifier ? `<span class="gsh-badge info" style="margin-left:6px;">${esc(cr.identifier)}</span>` : ""}
          </div>
          <div style="display:inline-flex; gap:10px; align-items:center; flex-wrap:wrap;">
            <label class="gsh-checkbox-item"><input type="checkbox" data-gsh-car-en="${esc(rk)}" ${cr.enabled ? "checked" : ""}><span>Enabled</span></label>
            <label class="gsh-checkbox-item"><input type="checkbox" data-gsh-car-rnd="${esc(rk)}" ${cr.random_voices ? "checked" : ""}><span>Random Voices</span></label>
            <button type="button" class="hud-btn-secondary sm" data-gsh-car-shuffle="${esc(rk)}" style="padding:3px 8px; font-size:0.74rem;">🎲 Randomize</button>
          </div>
        </div>
        <div class="gsh-roster-list" data-gsh-car-list="${esc(rk)}"></div>
      `;

      const saveCarrierFlags = () => {
        api?.set_game_carrier_roster_settings?.(
          state.gameId, rk, Boolean(cr.enabled), Boolean(cr.random_voices), cr.identifier || ""
        ).catch(() => {});
      };

      sec.querySelector(`[data-gsh-car-en="${rk}"]`)?.addEventListener("change", (e) => {
        cr.enabled = Boolean(e.target.checked);
        saveCarrierFlags();
      });
      sec.querySelector(`[data-gsh-car-rnd="${rk}"]`)?.addEventListener("change", (e) => {
        cr.random_voices = Boolean(e.target.checked);
        saveCarrierFlags();
      });

      const listEl = sec.querySelector(`[data-gsh-car-list="${rk}"]`);
      const renderCarrierMembers = () => {
        listEl.innerHTML = "";
        (cr.roster || []).forEach((m) => {
          const row = document.createElement("div");
          row.className = "gsh-roster-member-row";
          row.innerHTML = `
            <div class="gsh-roster-member-info">
              <strong>${esc(m.name || m.role || "Officer")} <small style="font-weight:400;">(${esc(m.role || m.position || "")})</small></strong>
              <small>Voice: <span data-gsh-voice-name>${esc(m.voice || "Achernar")}</span></small>
            </div>
            <div class="gsh-roster-member-actions">
              <button type="button" class="vl-play-btn gsh-voice-play-btn" data-voice-id="${esc(m.voice || "Achernar")}" title="Preview voice">▶</button>
              <button type="button" class="btn-secondary-sm" style="padding:4px 8px; font-size:0.74rem;">Change Voice</button>
            </div>
          `;
          row.querySelector(".gsh-voice-play-btn")?.addEventListener("click", () => {
            previewMemberVoice(m.voice || "Achernar", m.accent || "default");
          });
          row.querySelector(".btn-secondary-sm")?.addEventListener("click", () => {
            if (!window.VoiceLibraryModal) return;
            window.VoiceLibraryModal.open({
              title: `Voice for ${m.name || m.role || "Carrier Crew"}`,
              currentVoiceId: m.voice || "Achernar",
              accent: m.accent || "default",
              onSelect: async (vObj) => {
                m.voice = vObj.id;
                const nameEl = row.querySelector("[data-gsh-voice-name]");
                if (nameEl) nameEl.textContent = vObj.id;
                const playBtn = row.querySelector(".gsh-voice-play-btn");
                if (playBtn) playBtn.dataset.voiceId = vObj.id;
                await api?.save_game_carrier_roster_member?.(state.gameId, rk, m).catch(() => {});
              },
            });
          });
          listEl.appendChild(row);
        });
      };
      renderCarrierMembers();

      sec.querySelector(`[data-gsh-car-shuffle="${rk}"]`)?.addEventListener("click", async () => {
        if (!api?.randomize_game_carrier_roster_voices) return;
        const res = await api.randomize_game_carrier_roster_voices(state.gameId, rk);
        if (res && res.roster) {
          cr.roster = res.roster;
          renderCarrierMembers();
        }
      });

      card.appendChild(sec);
    });

    return card;
  }

  function renderCurrentStep() {
    renderStepsBar();
    updateFooterButtons();
    const body = el("gameSetupBody");
    if (!body) return;
    body.innerHTML = "";
    const steps = getSteps();
    const step = steps[state.stepIndex];
    if (!step) return;

    const head = document.createElement("div");
    head.className = "gsh-step-heading";
    head.innerHTML = `<h4>${esc(step.title)}</h4>${step.description ? `<p>${esc(step.description)}</p>` : ""}`;
    body.appendChild(head);

    (step.widgets || []).forEach((w) => {
      if (w.type === "performance_mode") body.appendChild(buildPerformanceWidget(w));
      else if (w.type === "executable_check") body.appendChild(buildExecutableCheckWidget(w));
      else if (w.type === "keybind_check") body.appendChild(buildKeybindCheckWidget(w));
      else if (w.type === "sync_checklist") body.appendChild(buildSyncChecklistWidget(w));
      else if (w.type === "eddn_prefs") body.appendChild(buildEddnWidget(w));
      else if (w.type === "profile_prefs") body.appendChild(buildProfilePrefsWidget(w));
      else if (w.type === "chitchat") body.appendChild(buildChitchatWidget(w));
      else if (w.type === "callouts") body.appendChild(buildCalloutsWidget(w));
      else if (w.type === "rosters") body.appendChild(buildRostersWidget(w));
      else if (w.type === "info_note") body.appendChild(buildInfoNoteWidget(w));
    });
  }

  async function loadSupportingState(gameId, setupData) {
    const api = getApi();
    if (!api) return;

    const steps = setupData?.helper?.steps || [];
    const widgetTypes = new Set();
    const carrierKinds = new Set();
    steps.forEach((s) => (s.widgets || []).forEach((w) => {
      widgetTypes.add(w.type);
      if (w.type === "rosters" && Array.isArray(w.carrier_kinds)) {
        w.carrier_kinds.forEach((k) => carrierKinds.add(k));
      }
      if (w.type === "sync_checklist" && Array.isArray(w.tasks)) {
        w.tasks.forEach((t) => {
          if (t.type === "detect_carrier" && t.roster_kind) carrierKinds.add(t.roster_kind);
        });
      }
    }));

    const promises = [];

    if (api.get_game_profiles) {
      promises.push(api.get_game_profiles().then((r) => {
        const p = r?.profiles?.[gameId];
        if (p) state.profile = Object.assign({}, p);
      }).catch(() => {}));
    }
    if (widgetTypes.has("eddn_prefs") && api.get_ed_eddn_status) {
      promises.push(api.get_ed_eddn_status(gameId).then((r) => {
        if (r) state.eddnState = Object.assign({}, r);
      }).catch(() => {}));
    }
    if (widgetTypes.has("chitchat") && api.get_game_ambient_radio_settings) {
      promises.push(api.get_game_ambient_radio_settings(gameId).then((r) => {
        if (r) state.ambientState = Object.assign({}, state.ambientState, r);
      }).catch(() => {}));
    }
    if (widgetTypes.has("callouts") && api.get_game_callout_toggles) {
      promises.push(api.get_game_callout_toggles(gameId).then((r) => {
        state.calloutsSchema = Array.isArray(r?.toggles) ? r.toggles : [];
        state.calloutsState = (r && typeof r.settings === "object" && r.settings) ? Object.assign({}, r.settings) : {};
      }).catch(() => {}));
    }
    if (widgetTypes.has("rosters") && api.get_game_character_roster) {
      promises.push(api.get_game_character_roster(gameId).then((r) => {
        if (r) state.charRoster = Object.assign({ enabled: false, crew_banter_enabled: false, roster: [] }, r);
      }).catch(() => {}));
    }
    carrierKinds.forEach((rk) => {
      if (api.get_game_carrier_roster) {
        promises.push(api.get_game_carrier_roster(gameId, rk).then((r) => {
          if (r) state.carrierRosters[rk] = Object.assign({ enabled: false, random_voices: false, identifier: "", roster: [] }, r);
        }).catch(() => {}));
      }
    });

    await Promise.all(promises);
  }

  function wireEvents() {
    if (state.eventsWired) return;
    state.eventsWired = true;
    el("btnCloseGameSetupHelper")?.addEventListener("click", close);
    el("gameSetupSkipBtn")?.addEventListener("click", close);
    el("gameSetupBackBtn")?.addEventListener("click", () => {
      if (state.stepIndex > 0) {
        state.stepIndex -= 1;
        renderCurrentStep();
      }
    });
    el("gameSetupNextBtn")?.addEventListener("click", () => {
      const steps = getSteps();
      if (state.stepIndex < steps.length - 1) {
        state.stepIndex += 1;
        renderCurrentStep();
      }
    });
    el("gameSetupFinishBtn")?.addEventListener("click", finish);
    el("gameSetupBody")?.addEventListener("scroll", hideHelpPopover);
    document.addEventListener("click", (e) => {
      if (!popoverPinned) return;
      if (floatingPopoverEl && floatingPopoverEl.contains(e.target)) return;
      if (popoverAnchorEl && popoverAnchorEl.contains(e.target)) return;
      hideHelpPopover();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && floatingPopoverEl && !floatingPopoverEl.classList.contains("hidden")) {
        hideHelpPopover();
      }
    });
  }

  async function open(gameId, opts = {}) {
    wireEvents();
    const api = getApi();
    if (!api || typeof api.get_game_setup_helper !== "function" || !gameId) return;

    const modal = el("modal-game-setup-helper");
    if (!modal) return;

    state.gameId = gameId;
    state.mode = opts.mode === "auto" ? "auto" : "manual";
    state.stepIndex = 0;
    state.taskStatuses = {};

    const data = await api.get_game_setup_helper(gameId);
    if (!data || !data.success) return;

    state.setupData = data;
    state.localSttStatus = data.local_stt_status || {};
    await loadSupportingState(gameId, data);

    const titleEl = el("gameSetupTitle");
    const subEl = el("gameSetupSubtitle");
    if (titleEl) titleEl.textContent = `✨ ${data.helper?.title || `${data.display_name} Setup Helper`}`;
    if (subEl) subEl.textContent = data.helper?.subtitle || `Configure ${data.display_name} on this PC`;

    updateBannerButton(gameId, data.display_name, !data.setup_completed && data.has_custom_helper);
    renderCurrentStep();

    state.isOpen = true;
    modal.classList.remove("hidden");
  }

  async function finish() {
    const api = getApi();
    if (api?.set_game_setup_completed && state.gameId) {
      try {
        await api.set_game_setup_completed(state.gameId, true);
      } catch (_) {}
    }
    updateBannerButton(state.gameId, state.setupData?.display_name || state.gameId, false);
    close();
    if (typeof window.loadGamesUI === "function") {
      try { await window.loadGamesUI(); } catch (_) {}
    }
  }

  function close() {
    stopSttPoll();
    hideHelpPopover();
    const modal = el("modal-game-setup-helper");
    if (modal) modal.classList.add("hidden");
    state.isOpen = false;
    const api = getApi();
    if (api?.stop_voice_preview && state.playingVoiceId) {
      api.stop_voice_preview().catch(() => {});
    }
  }

  async function checkAutoOpen(gameId) {
    if (!gameId) {
      updateBannerButton("", "", false);
      return;
    }
    const api = getApi();
    if (!api || typeof api.get_game_setup_helper !== "function") return;
    try {
      const data = await api.get_game_setup_helper(gameId);
      if (!data || !data.success) return;
      updateBannerButton(gameId, data.display_name, !data.setup_completed && data.has_custom_helper);

      const mainSetupOpen = !el("modal-setup-helper")?.classList.contains("hidden");
      if (mainSetupOpen || state.isOpen) return;
      if (data.auto_open_eligible && !state.autoOpenedIds.has(gameId)) {
        state.autoOpenedIds.add(gameId);
        open(gameId, { mode: "auto" });
      }
    } catch (_) {}
  }

  function onVoicePreviewState(data) {
    const playing = Boolean(data && data.playing);
    state.playingVoiceId = playing ? String(data.voice_id || "") : "";
    document.querySelectorAll(".gsh-voice-play-btn").forEach((btn) => {
      const vid = String(btn.dataset.voiceId || "").toLowerCase();
      const match = playing && vid && vid === state.playingVoiceId.toLowerCase();
      btn.dataset.playing = match ? "true" : "false";
      btn.textContent = match ? "⏹" : "▶";
    });
  }

  window.SolenethGameSetupHelper = {
    open,
    close,
    checkAutoOpen,
    onVoicePreviewState,
    updateBannerButton,
  };
})();
