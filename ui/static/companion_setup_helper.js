/**
 * Soleneth - Phone / Tablet Companion Deck Setup Wizard (3 Steps)
 * Covers Access Mode selection (with LAN VPN guidance), Firewall/Tunnel diagnostics
 * (including Cloudflare Static Named Tunnel helper), PIN/2FA security, and QR pairing.
 */
(function () {
  "use strict";

  const HELP_CONTENT = {
    lan_only: {
      text: "Direct local Wi-Fi connection (http://192.168.x.x:port). Lowest latency with zero external servers, but your phone and PC must be on the same network, Windows Firewall must allow Soleneth, and any VPN on this PC must exclude Soleneth (Split Tunneling) or be turned off.",
    },
    cloudflare_quick: {
      text: "Creates an instant encrypted HTTPS link via Cloudflare (trycloudflare.com). Works from anywhere (even cellular or behind a VPN) with no firewall rules or custom domain needed. The URL changes each time Soleneth restarts.",
      recommended: "Easiest zero-config setup & VPN-friendly",
    },
    cloudflare_named: {
      text: "Uses your own domain on Cloudflare DNS to give Soleneth a permanent HTTPS address (e.g. https://deck.yourdomain.com). Survives restarts so you can pin it to your phone Home Screen and stay signed in for up to 30 days.",
      recommended: "Best for permanent Home Screen PWA bookmark",
    },
    headless_mode: {
      text: "When your PC monitor is turned off, Headless Mode suppresses desktop overlay popups, PC speakers/HDMI audio, and desktop focus/key input so only your physical mouse or keyboard wakes the screen.",
      recommended: "ON",
    },
    port: {
      text: "Local TCP port Soleneth listens on (default 8765). If you change this port, update your Cloudflare route origin (http://localhost:<port>) to match.",
    },
    session_ttl: {
      text: "How long a paired phone stays signed in before needing to re-scan the QR code or enter your PIN (6 hours up to 30 days).",
    },
    handedness: {
      text: "Places the floating Hold-to-Talk microphone button on the bottom-right or bottom-left corner of your phone screen.",
    },
    vpn_lan: {
      text: "VPN apps often block local Wi-Fi-to-PC traffic. To use LAN mode with a VPN, either add Soleneth to your VPN's Split Tunneling exclusion list, temporarily pause the VPN, or switch to Cloudflare Quick/Named Tunnel.",
    },
    firewall: {
      text: "Windows Defender Firewall blocks inbound LAN requests by default. Clicking 'Allow in Windows Firewall' triggers a standard one-click Windows prompt adding a Private-network rule for Soleneth's Companion port only.",
    },
    cf_origin: {
      text: "In Cloudflare Zero Trust → Tunnels → Routes → Published Application, your Service URL MUST use http://localhost:<port> — never https://! Cloudflare terminates HTTPS externally and forwards locally over HTTP. Using https:// causes a 502 Bad Gateway error.",
    },
    cf_token: {
      text: "Paste the long eyJh... tunnel token from Cloudflare's Windows setup page. Soleneth automatically strips 'cloudflared.exe service install' if copied by mistake. Do NOT run that install command yourself — Soleneth manages the tunnel lifecycle automatically.",
    },
    pin: {
      text: "6-digit manual login fallback in case you type the URL instead of scanning the QR code.",
    },
    totp_2fa: {
      text: "Requires a rotating 6-digit code from Google Authenticator, Authy, or 1Password when signing in from a new phone session.",
      recommended: "Strongly recommended for Cloudflare Quick or Named Tunnels",
    },
  };

  const STEPS = [
    { id: "mode", label: "Access Mode" },
    { id: "network", label: "Network & Tunnel" },
    { id: "pair", label: "Security & Pair" },
  ];

  const state = {
    isOpen: false,
    step: 0,
    status: {},
    diag: null,
    qrVisible: false,
    qrHideTimer: null,
    pollTimer: null,
    totpSetup: null,
    eventsWired: false,
    namedUrlDraft: "",
    tokenFeedback: null,
  };

  let floatingPop = null;
  let popAnchor = null;
  let popPinned = false;
  let popHideTimer = null;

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

  function openExternalUrl(url) {
    if (!url) return;
    const api = getApi();
    if (api && typeof api.open_external_url === "function") {
      api.open_external_url(url);
    } else {
      window.open(url, "_blank", "noopener,noreferrer");
    }
  }

  // ---------------------------------------------------------------------------
  // Viewport-Safe Floating ? Help Popover
  // ---------------------------------------------------------------------------
  function ensurePopover() {
    if (floatingPop && document.body.contains(floatingPop)) return floatingPop;
    const pop = document.createElement("div");
    pop.id = "csh-floating-popover";
    pop.className = "gsh-floating-popover csh-floating-popover hidden";
    pop.setAttribute("role", "tooltip");
    pop.addEventListener("mouseenter", () => {
      if (popHideTimer) { clearTimeout(popHideTimer); popHideTimer = null; }
    });
    pop.addEventListener("mouseleave", () => {
      if (!popPinned) hidePopover();
    });
    document.body.appendChild(pop);
    floatingPop = pop;
    return pop;
  }

  function showPopover(anchor, key, pin = false) {
    const info = HELP_CONTENT[key];
    if (!anchor || !info) return;
    if (popHideTimer) { clearTimeout(popHideTimer); popHideTimer = null; }
    const pop = ensurePopover();
    popAnchor = anchor;
    if (pin) popPinned = true;
    pop.innerHTML = `${esc(info.text)}${info.recommended ? `<div class="gsh-help-rec">★ Recommended: ${esc(info.recommended)}</div>` : ""}`;
    pop.classList.remove("hidden");

    const rect = anchor.getBoundingClientRect();
    const pr = pop.getBoundingClientRect();
    const margin = 10;
    const vw = window.innerWidth || 1024;
    const vh = window.innerHeight || 768;

    let left = Math.max(margin, Math.min(vw - pr.width - margin, rect.left + rect.width / 2 - pr.width / 2));
    let top = rect.top - pr.height - 8;
    if (top < margin) top = Math.min(vh - pr.height - margin, rect.bottom + 8);
    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(top)}px`;
  }

  function hidePopover() {
    popPinned = false;
    popAnchor = null;
    if (floatingPop) floatingPop.classList.add("hidden");
  }

  function helpBtn(key, label) {
    if (!HELP_CONTENT[key]) return "";
    return `<button type="button" class="soleneth-help-btn gsh-help-btn csh-help-btn" data-csh-help="${esc(key)}" aria-label="${esc(label || key)} help">?</button>`;
  }

  function wireHelpButtons(container) {
    container.querySelectorAll("[data-csh-help]").forEach((btn) => {
      const key = btn.dataset.cshHelp;
      btn.addEventListener("mouseenter", () => showPopover(btn, key, false));
      btn.addEventListener("mouseleave", () => {
        if (!popPinned) {
          popHideTimer = setTimeout(() => { if (!popPinned) hidePopover(); }, 120);
        }
      });
      btn.addEventListener("focus", () => showPopover(btn, key, false));
      btn.addEventListener("blur", () => { if (!popPinned) hidePopover(); });
      btn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (popPinned && popAnchor === btn) hidePopover();
        else showPopover(btn, key, true);
      });
    });
  }

  // ---------------------------------------------------------------------------
  // Polling & QR Privacy
  // ---------------------------------------------------------------------------
  function stopPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function setQrVisible(visible) {
    state.qrVisible = Boolean(visible);
    if (state.qrHideTimer) { clearTimeout(state.qrHideTimer); state.qrHideTimer = null; }
    const imgWrap = el("csh-qr-revealed");
    const ph = el("csh-qr-masked");
    const btn = el("csh-btn-toggle-qr");
    if (imgWrap) imgWrap.style.display = state.qrVisible ? "flex" : "none";
    if (ph) ph.style.display = state.qrVisible ? "none" : "flex";
    if (btn) btn.textContent = state.qrVisible ? "🙈 Hide QR Code" : "👁️ Show QR Code";
    if (state.qrVisible) {
      state.qrHideTimer = setTimeout(() => setQrVisible(false), 60000);
    }
  }

  async function refreshStatus() {
    const api = getApi();
    if (!api?.get_companion_deck_status) return null;
    try {
      const st = await api.get_companion_deck_status();
      if (st) state.status = st;
      return st;
    } catch (_) {
      return null;
    }
  }

  async function runDiagnostics(container) {
    const api = getApi();
    if (!api?.test_companion_connection) return;
    const btn = container?.querySelector("#csh-btn-run-diag");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Checking...";
    }
    try {
      const res = await api.test_companion_connection();
      if (res) {
        if (res.status) state.status = res.status;
        state.diag = res;
      }
    } catch (err) {
      state.diag = {
        overall: "error",
        summary: `Diagnostic check failed: ${err}`,
        checks: [],
      };
    }
    if (state.isOpen && state.step === 1) {
      renderCurrentStep();
    }
  }

  function startStepPolling() {
    stopPolling();
    if (!state.isOpen) return;
    if (state.step === 1) {
      const mode = state.status?.connection_mode || "lan_only";
      const tStatus = state.status?.tunnel?.status || "";
      if (mode !== "lan_only" && (tStatus === "starting" || tStatus === "downloading")) {
        state.pollTimer = setInterval(async () => {
          if (!state.isOpen || state.step !== 1) { stopPolling(); return; }
          const st = await refreshStatus();
          const curT = st?.tunnel?.status || "";
          if (curT !== "starting" && curT !== "downloading") {
            stopPolling();
            await runDiagnostics(el("companionSetupBody"));
          } else {
            renderCurrentStep();
          }
        }, 1500);
      }
    } else if (state.step === 2) {
      state.pollTimer = setInterval(async () => {
        if (!state.isOpen || state.step !== 2) { stopPolling(); return; }
        const prevCount = Number(state.status?.connected_count || 0);
        const st = await refreshStatus();
        if (!st) return;
        const badge = el("csh-connected-badge");
        const count = Number(st.connected_count || 0);
        if (badge) {
          badge.className = `gsh-badge ${count > 0 ? "ok" : "info"}`;
          badge.textContent = count > 0 ? `✅ ${count} device${count === 1 ? "" : "s"} connected` : "Waiting for phone...";
        }
        if (count !== prevCount && count > 0) {
          renderCurrentStep();
        }
      }, 2500);
    }
  }

  // ---------------------------------------------------------------------------
  // Step Renderers
  // ---------------------------------------------------------------------------
  function renderStepsBar() {
    const bar = el("companionSetupStepsBar");
    if (!bar) return;
    bar.innerHTML = "";
    STEPS.forEach((s, idx) => {
      if (idx > 0) {
        const conn = document.createElement("span");
        conn.className = "setup-step-connector";
        conn.setAttribute("aria-hidden", "true");
        conn.textContent = "→";
        bar.appendChild(conn);
      }
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `setup-step-pill${idx === state.step ? " active" : ""}${idx < state.step ? " done" : ""}`;
      btn.innerHTML = `<span class="setup-step-num">${idx + 1}</span><span>${esc(s.label)}</span>`;
      btn.addEventListener("click", () => {
        state.step = idx;
        renderCurrentStep();
      });
      bar.appendChild(btn);
    });
  }

  function updateFooter() {
    el("companionSetupCloseBtn")?.classList.toggle("hidden", state.step !== 0);
    el("companionSetupBackBtn")?.classList.toggle("hidden", state.step === 0);
    el("companionSetupNextBtn")?.classList.toggle("hidden", state.step >= STEPS.length - 1);
    el("companionSetupDoneBtn")?.classList.toggle("hidden", state.step < STEPS.length - 1);
  }

  function renderStep1(body) {
    const st = state.status || {};
    const mode = st.connection_mode || "lan_only";
    const enabled = Boolean(st.enabled);
    const keepAsleep = st.keep_screen_asleep !== false;
    const port = Number(st.port || 8765);
    const ttl = Number(st.session_ttl_hours || 168);
    const hand = st.mic_handedness || "right";

    const card = document.createElement("div");
    card.className = "setup-card";
    card.innerHTML = `
      <div class="gsh-card-header-row">
        <div class="setup-card-title">📱 Companion Server &amp; Access Mode</div>
        <label class="gsh-checkbox-item" style="font-weight:600; color:var(--text-main);">
          <input type="checkbox" id="csh-chk-enabled" ${enabled ? "checked" : ""}>
          <span>Enable Companion Deck Server</span>
        </label>
      </div>
      <div class="setup-hint">Choose how your phone or tablet connects to Soleneth. No app store install required — opens right in your mobile browser.</div>

      <div class="csh-mode-grid" style="margin-top:4px;">
        <div class="csh-mode-card${mode === "lan_only" ? " active" : ""}" data-csh-mode="lan_only" role="button" tabindex="0">
          <div class="csh-mode-head">
            <span class="csh-mode-title">🏠 LAN Only</span>
            ${helpBtn("lan_only", "LAN Only")}
          </div>
          <span class="csh-mode-desc">Direct local Wi-Fi IP. Fastest local latency, zero external tunnels. Requires Firewall rule &amp; VPN exclusion.</span>
        </div>

        <div class="csh-mode-card${mode === "cloudflare_quick" ? " active" : ""}" data-csh-mode="cloudflare_quick" role="button" tabindex="0">
          <div class="csh-mode-head">
            <span class="csh-mode-title">⚡ Quick Tunnel</span>
            <span style="display:inline-flex; gap:4px; align-items:center;"><span class="gsh-badge rec">Easiest</span>${helpBtn("cloudflare_quick", "Cloudflare Quick Tunnel")}</span>
          </div>
          <span class="csh-mode-desc">Zero-config HTTPS via Cloudflare. Works anywhere (even over cellular or VPN). Dynamic URL on restart.</span>
        </div>

        <div class="csh-mode-card${mode === "cloudflare_named" ? " active" : ""}" data-csh-mode="cloudflare_named" role="button" tabindex="0">
          <div class="csh-mode-head">
            <span class="csh-mode-title">🌐 Static Tunnel</span>
            <span style="display:inline-flex; gap:4px; align-items:center;"><span class="gsh-badge info">Custom Domain</span>${helpBtn("cloudflare_named", "Cloudflare Named Tunnel")}</span>
          </div>
          <span class="csh-mode-desc">Permanent HTTPS URL on your Cloudflare domain. Best for Home Screen PWA bookmarks &amp; 30-day logins.</span>
        </div>
      </div>

      ${mode === "lan_only" ? `
        <div class="csh-vpn-callout" style="margin-top:6px;">
          <div><strong>⚠️ Using a VPN?</strong> For LAN mode to work, you <strong>must either exclude Soleneth in your VPN's Split Tunneling settings or turn off the VPN</strong> while connecting. (Or choose <strong>Quick Tunnel</strong> / <strong>Static Tunnel</strong> above to keep your VPN on!)</div>
        </div>
      ` : ""}
    `;

    card.querySelector("#csh-chk-enabled")?.addEventListener("change", async (e) => {
      const api = getApi();
      if (!api?.set_companion_deck_enabled) return;
      const stNew = await api.set_companion_deck_enabled(Boolean(e.target.checked), port, mode);
      if (stNew) state.status = stNew;
    });

    card.querySelectorAll("[data-csh-mode]").forEach((mCard) => {
      const pick = async () => {
        const nextMode = mCard.dataset.cshMode;
        if (!nextMode) return;
        const api = getApi();
        state.status.connection_mode = nextMode;
        state.diag = null;
        if (api?.set_companion_connection_mode) {
          const res = await api.set_companion_connection_mode(nextMode, null);
          if (res?.status) state.status = res.status;
        }
        renderCurrentStep();
      };
      mCard.addEventListener("click", (e) => {
        if (e.target.closest(".csh-help-btn")) return;
        pick();
      });
      mCard.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); }
      });
    });

    wireHelpButtons(card);
    body.appendChild(card);

    // Preferences card
    const prefsCard = document.createElement("div");
    prefsCard.className = "setup-card";
    prefsCard.innerHTML = `
      <div class="setup-card-title">⚙️ Phone Companion Preferences</div>
      <div class="gsh-form-grid">
        <div class="setup-field-group">
          <label class="setup-field-label gsh-label-with-help" for="csh-port">Server Port ${helpBtn("port", "Server Port")}</label>
          <input type="number" id="csh-port" class="hud-input" min="1024" max="65535" value="${esc(port)}" />
        </div>
        <div class="setup-field-group">
          <label class="setup-field-label gsh-label-with-help" for="csh-ttl">Session Expiration ${helpBtn("session_ttl", "Session Expiration")}</label>
          <select id="csh-ttl" class="hud-select">
            <option value="6" ${ttl === 6 ? "selected" : ""}>6 Hours</option>
            <option value="12" ${ttl === 12 ? "selected" : ""}>12 Hours</option>
            <option value="24" ${ttl === 24 ? "selected" : ""}>24 Hours</option>
            <option value="168" ${ttl === 168 ? "selected" : ""}>7 Days (Default)</option>
            <option value="720" ${ttl === 720 ? "selected" : ""}>30 Days</option>
          </select>
        </div>
        <div class="setup-field-group">
          <label class="setup-field-label gsh-label-with-help" for="csh-hand">Phone Mic Button Position ${helpBtn("handedness", "Phone Mic Button Position")}</label>
          <select id="csh-hand" class="hud-select">
            <option value="right" ${hand === "right" ? "selected" : ""}>Right-Handed (Bottom Right)</option>
            <option value="left" ${hand === "left" ? "selected" : ""}>Left-Handed (Bottom Left)</option>
          </select>
        </div>
        <div class="setup-field-group" style="justify-content:center;">
          <span class="gsh-check-with-help">
            <label class="gsh-checkbox-item">
              <input type="checkbox" id="csh-keep-asleep" ${keepAsleep ? "checked" : ""}>
              <span>Keep PC Screen Asleep (Headless)</span>
            </label>
            ${helpBtn("headless_mode", "Headless Mode")}
          </span>
        </div>
      </div>
    `;

    prefsCard.querySelector("#csh-port")?.addEventListener("change", async (e) => {
      const api = getApi();
      const val = parseInt(e.target.value, 10);
      if (Number.isFinite(val) && val >= 1024 && val <= 65535 && api?.set_companion_deck_enabled) {
        const stNew = await api.set_companion_deck_enabled(Boolean(state.status.enabled), val, state.status.connection_mode);
        if (stNew) state.status = stNew;
      }
    });
    prefsCard.querySelector("#csh-ttl")?.addEventListener("change", async (e) => {
      const api = getApi();
      const val = parseInt(e.target.value, 10);
      if (api?.set_companion_session_ttl) {
        const res = await api.set_companion_session_ttl(val);
        if (res?.status) state.status = res.status;
      }
    });
    prefsCard.querySelector("#csh-hand")?.addEventListener("change", async (e) => {
      const api = getApi();
      if (api?.set_companion_mic_handedness) {
        const res = await api.set_companion_mic_handedness(e.target.value);
        if (res?.status) state.status = res.status;
      }
    });
    prefsCard.querySelector("#csh-keep-asleep")?.addEventListener("change", async (e) => {
      const api = getApi();
      if (api?.set_companion_keep_screen_asleep) {
        const res = await api.set_companion_keep_screen_asleep(Boolean(e.target.checked));
        if (res?.status) state.status = res.status;
      }
    });

    wireHelpButtons(prefsCard);
    body.appendChild(prefsCard);
  }

  function renderDiagnosticsListHtml() {
    const d = state.diag;
    if (!d) {
      return `<div class="setup-hint">Click the check button above to test your connection end-to-end.</div>`;
    }
    const overallCls = d.overall === "ok" ? "success" : (d.overall === "warning" ? "warning" : "error");
    const overallIcon = d.overall === "ok" ? "✅" : (d.overall === "warning" ? "⚠️" : "❌");
    const rows = (d.checks || []).map((c) => {
      const bCls = c.status === "ok" ? "ok" : (c.status === "warning" ? "warning" : (c.status === "info" ? "info" : "error"));
      const bLbl = c.status === "ok" ? "✅ OK" : (c.status === "warning" ? "⚠️ Warning" : (c.status === "info" ? "⏳ Info" : "❌ Issue"));
      return `
        <div class="csh-diag-row">
          <div class="csh-diag-meta">
            <strong>${esc(c.label)}</strong>
            <small>${esc(c.detail)}</small>
          </div>
          <span class="gsh-badge ${bCls}">${bLbl}</span>
        </div>
      `;
    }).join("");
    return `
      <div class="setup-key-status ${overallCls}" style="margin-top:4px;">
        <span>${overallIcon}</span>
        <span>${esc(d.summary || "")}</span>
      </div>
      <div class="csh-diag-list">${rows}</div>
    `;
  }

  function renderStep2(body) {
    const st = state.status || {};
    const mode = st.connection_mode || "lan_only";
    const port = Number(st.port || 8765);

    if (mode === "lan_only") {
      const fw = st.firewall || {};
      const fwBadgeCls = fw.blocked ? "error" : (fw.allowed ? "ok" : "warning");
      const fwLabel = fw.blocked ? "❌ Blocked" : (fw.allowed ? "✅ Allowed" : "⚠️ No Rule Yet");
      const card = document.createElement("div");
      card.className = "setup-card";
      card.innerHTML = `
        <div class="gsh-card-header-row">
          <div class="setup-card-title">🏠 LAN Setup, Firewall &amp; VPN Check</div>
          <button type="button" id="csh-btn-run-diag" class="hud-btn-primary sm">🔍 Test LAN Connection</button>
        </div>
        <div class="setup-hint">LAN address: <code>http://${esc(st.lan_ip || "127.0.0.1")}:${esc(port)}/companion</code></div>

        <div class="csh-diag-row">
          <div class="csh-diag-meta">
            <strong class="gsh-label-with-help">Windows Defender Firewall ${helpBtn("firewall", "Windows Firewall")}</strong>
            <small>${esc(fw.message || "Allow inbound TCP on Private networks so your phone can reach Soleneth.")}</small>
          </div>
          <div style="display:inline-flex; align-items:center; gap:8px;">
            <span class="gsh-badge ${fwBadgeCls}">${fwLabel}</span>
            <button type="button" id="csh-btn-allow-fw" class="hud-btn-secondary sm">🛡️ Allow</button>
          </div>
        </div>

        <div class="csh-vpn-callout">
          <div class="gsh-label-with-help" style="color:var(--accent-amber); font-weight:700;">⚠️ VPN Split Tunneling Required for LAN ${helpBtn("vpn_lan", "VPN & LAN")}</div>
          <div>If you run a VPN (NordVPN, Mullvad, WireGuard, Proton, Tailscale, etc.), you must <strong>exclude Soleneth in Split Tunneling</strong> or <strong>turn off the VPN</strong> for local Wi-Fi connections to work.</div>
          <div>
            <button type="button" id="csh-btn-switch-quick" class="hud-btn-secondary sm">⚡ Switch to Cloudflare Quick Tunnel Instead</button>
          </div>
        </div>

        ${renderDiagnosticsListHtml()}
      `;

      card.querySelector("#csh-btn-run-diag")?.addEventListener("click", () => runDiagnostics(card));
      card.querySelector("#csh-btn-allow-fw")?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        const api = getApi();
        if (!api?.allow_companion_firewall_port) return;
        btn.disabled = true;
        btn.textContent = "Opening UAC...";
        try { await api.allow_companion_firewall_port(port); } catch (_) {}
        await refreshStatus();
        await runDiagnostics(card);
      });
      card.querySelector("#csh-btn-switch-quick")?.addEventListener("click", async () => {
        const api = getApi();
        if (!api?.set_companion_connection_mode) return;
        const res = await api.set_companion_connection_mode("cloudflare_quick", null);
        if (res?.status) state.status = res.status;
        state.diag = null;
        renderCurrentStep();
      });

      wireHelpButtons(card);
      body.appendChild(card);
      return;
    }

    if (mode === "cloudflare_quick") {
      const tun = st.tunnel || {};
      const tStatus = String(tun.status || "stopped").toLowerCase();
      const pubUrl = tun.public_url || "";
      const card = document.createElement("div");
      card.className = "setup-card";
      card.innerHTML = `
        <div class="gsh-card-header-row">
          <div class="setup-card-title">⚡ Cloudflare Quick Tunnel</div>
          <div style="display:inline-flex; gap:8px;">
            <button type="button" id="csh-btn-refresh-tun" class="hud-btn-secondary sm">🔄 Refresh Tunnel</button>
            <button type="button" id="csh-btn-run-diag" class="hud-btn-primary sm">🔍 Test Tunnel</button>
          </div>
        </div>
        <div class="setup-key-status ${tStatus === "running" ? "success" : (tStatus === "error" ? "error" : "loading")}">
          <span>${tStatus === "running" ? "✅" : (tStatus === "error" ? "❌" : "⏳")}</span>
          <span>${tStatus === "running" && pubUrl ? `Live URL: <code>${esc(pubUrl)}</code>` : `Status: ${esc(tStatus)}${tun.message ? ` — ${esc(tun.message)}` : ""}`}</span>
        </div>
        ${renderDiagnosticsListHtml()}
      `;

      card.querySelector("#csh-btn-run-diag")?.addEventListener("click", () => runDiagnostics(card));
      card.querySelector("#csh-btn-refresh-tun")?.addEventListener("click", async () => {
        const api = getApi();
        if (!api?.refresh_companion_tunnel) return;
        const res = await api.refresh_companion_tunnel();
        if (res?.status) state.status = res.status;
        state.diag = null;
        renderCurrentStep();
      });
      body.appendChild(card);
      startStepPolling();
      return;
    }

    // Cloudflare Named (Static) Tunnel
    const savedUrl = st.named_tunnel_url || state.namedUrlDraft || "";
    const hasTok = Boolean(st.has_tunnel_token);
    const originUrl = `http://localhost:${port}`;
    const card = document.createElement("div");
    card.className = "setup-card";
    card.innerHTML = `
      <div class="gsh-card-header-row">
        <div class="setup-card-title">🌐 Cloudflare Static Named Tunnel Setup</div>
        <div style="display:inline-flex; gap:8px; flex-wrap:wrap;">
          <button type="button" id="csh-btn-cf-dash" class="hud-btn-secondary sm">↗ Cloudflare Dashboard</button>
          <button type="button" id="csh-btn-cf-guide" class="hud-btn-secondary sm">📘 Full Guide</button>
        </div>
      </div>

      <div class="setup-field-group">
        <label class="setup-field-label" for="csh-named-url">1. Static Public URL (without <code>/companion</code>)</label>
        <div style="display:flex; gap:8px; align-items:center;">
          <input type="url" id="csh-named-url" class="hud-input" value="${esc(savedUrl)}" placeholder="https://deck.yourdomain.com" style="flex:1; font-family:var(--font-mono); font-size:0.8rem;" />
          <button type="button" id="csh-btn-save-url" class="hud-btn-secondary sm">Save URL</button>
        </div>
      </div>

      <div class="setup-field-group" style="margin-top:4px;">
        <div class="gsh-card-header-row">
          <label class="setup-field-label gsh-label-with-help" for="csh-cf-token">2. Cloudflare Tunnel Token ${helpBtn("cf_token", "Tunnel Token")}</label>
          <span class="gsh-badge ${hasTok ? "ok" : "warning"}">${hasTok ? "✅ Token Saved (Encrypted)" : "Not Set"}</span>
        </div>
        <div style="display:flex; gap:8px; align-items:center;">
          <input type="password" id="csh-cf-token" class="hud-input" placeholder="Paste eyJh... token (install prefix auto-stripped)" autocomplete="off" style="flex:1; font-family:var(--font-mono); font-size:0.8rem;" />
          <button type="button" id="csh-btn-toggle-tok" class="hud-btn-ghost sm">SHOW</button>
          <button type="button" id="csh-btn-save-tok" class="hud-btn-secondary sm">Save Token</button>
        </div>
        ${state.tokenFeedback ? `<div class="setup-hint" style="color:${state.tokenFeedback.ok ? "var(--accent-emerald)" : "var(--accent-rose)"};">${esc(state.tokenFeedback.msg)}</div>` : ""}
      </div>

      <div class="setup-field-group" style="margin-top:4px;">
        <label class="setup-field-label gsh-label-with-help">3. Cloudflare Published Application Service URL ${helpBtn("cf_origin", "Service URL Origin")}</label>
        <div style="display:flex; gap:8px; align-items:center;">
          <input type="text" class="hud-input" readonly value="${esc(originUrl)}" style="flex:1; font-family:var(--font-mono); font-size:0.8rem;" />
          <button type="button" id="csh-btn-copy-origin" class="hud-btn-secondary sm">Copy Origin</button>
        </div>
        <div class="setup-hint">Must use <strong>http://</strong> (never https://) to avoid a 502 Bad Gateway error.</div>
      </div>

      <div style="display:flex; gap:8px; flex-wrap:wrap; margin-top:6px;">
        <button type="button" id="csh-btn-run-diag" class="hud-btn-primary sm">🔍 Check Static Tunnel</button>
        <button type="button" id="csh-btn-refresh-tun" class="hud-btn-secondary sm">🔄 Restart Tunnel</button>
      </div>

      ${renderDiagnosticsListHtml()}
    `;

    card.querySelector("#csh-btn-cf-dash")?.addEventListener("click", () => openExternalUrl("https://dash.cloudflare.com"));
    card.querySelector("#csh-btn-cf-guide")?.addEventListener("click", () => el("modal-cf-named-guide")?.classList.remove("hidden"));
    card.querySelector("#csh-btn-save-url")?.addEventListener("click", async () => {
      const inp = card.querySelector("#csh-named-url");
      const raw = inp ? inp.value.trim() : "";
      state.namedUrlDraft = raw;
      const api = getApi();
      if (!api?.set_companion_connection_mode) return;
      const res = await api.set_companion_connection_mode("cloudflare_named", raw);
      if (res?.success && res?.status) {
        state.status = res.status;
        state.namedUrlDraft = res.status.named_tunnel_url || "";
        state.tokenFeedback = { ok: true, msg: `URL saved: ${state.namedUrlDraft || "(cleared)"}` };
      } else {
        state.tokenFeedback = { ok: false, msg: res?.error || "Invalid URL" };
      }
      renderCurrentStep();
    });
    card.querySelector("#csh-btn-toggle-tok")?.addEventListener("click", (e) => {
      const inp = card.querySelector("#csh-cf-token");
      if (!inp) return;
      if (inp.type === "password") { inp.type = "text"; e.currentTarget.textContent = "HIDE"; }
      else { inp.type = "password"; e.currentTarget.textContent = "SHOW"; }
    });
    card.querySelector("#csh-btn-save-tok")?.addEventListener("click", async () => {
      const inp = card.querySelector("#csh-cf-token");
      const raw = inp ? inp.value : "";
      const api = getApi();
      if (!api?.save_companion_tunnel_token) return;
      const res = await api.save_companion_tunnel_token(raw);
      if (res?.success && res?.status) {
        state.status = res.status;
        state.tokenFeedback = { ok: true, msg: "Tunnel token encrypted & saved." };
      } else {
        state.tokenFeedback = { ok: false, msg: res?.error || "Failed saving token." };
      }
      renderCurrentStep();
    });
    card.querySelector("#csh-btn-copy-origin")?.addEventListener("click", async (e) => {
      try { await navigator.clipboard.writeText(originUrl); e.currentTarget.textContent = "Copied!"; } catch (_) {}
      setTimeout(() => { if (e.currentTarget) e.currentTarget.textContent = "Copy Origin"; }, 1200);
    });
    card.querySelector("#csh-btn-run-diag")?.addEventListener("click", () => runDiagnostics(card));
    card.querySelector("#csh-btn-refresh-tun")?.addEventListener("click", async () => {
      const api = getApi();
      if (!api?.refresh_companion_tunnel) return;
      const res = await api.refresh_companion_tunnel();
      if (res?.status) state.status = res.status;
      state.diag = null;
      renderCurrentStep();
    });

    wireHelpButtons(card);
    body.appendChild(card);
    startStepPolling();
  }

  function renderStep3(body) {
    const st = state.status || {};
    const isTunnel = st.connection_mode === "cloudflare_quick" || st.connection_mode === "cloudflare_named";
    const count = Number(st.connected_count || 0);
    const totpOn = Boolean(st.totp_enabled);

    // 1. Security card (PIN + 2FA)
    const secCard = document.createElement("div");
    secCard.className = "setup-card";
    secCard.innerHTML = `
      <div class="setup-card-title">🔒 Security (PIN &amp; 2FA)</div>
      <div class="gsh-form-grid">
        <div class="setup-field-group">
          <label class="setup-field-label gsh-label-with-help">6-Digit Manual PIN ${helpBtn("pin", "6-Digit PIN")}</label>
          <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
            <code style="font-family:var(--font-mono); font-size:1.1rem; font-weight:700; letter-spacing:0.2em; padding:4px 10px; background:var(--bg-input); border:1px solid var(--border-subtle); border-radius:6px;">${esc(st.pin || "------")}</code>
            <button type="button" id="csh-btn-regen-pin" class="hud-btn-ghost sm">Regenerate PIN / Token</button>
          </div>
          <div style="display:flex; gap:6px; align-items:center; margin-top:4px;">
            <input type="text" id="csh-custom-pin" class="hud-input" maxlength="6" inputmode="numeric" placeholder="Custom 6-digit PIN" style="width:155px; font-family:var(--font-mono);" />
            <button type="button" id="csh-btn-save-pin" class="hud-btn-secondary sm">Save PIN</button>
          </div>
        </div>
        <div class="setup-field-group">
          <div class="gsh-card-header-row">
            <label class="setup-field-label gsh-label-with-help">Google Authenticator (2FA) ${helpBtn("totp_2fa", "2FA")}</label>
            <span class="gsh-badge ${totpOn ? "ok" : (isTunnel ? "warning" : "info")}">${totpOn ? "✅ Enabled" : (isTunnel ? "Recommended" : "Disabled")}</span>
          </div>
          <div style="display:flex; gap:8px; flex-wrap:wrap;">
            ${!totpOn
              ? `<button type="button" id="csh-btn-totp-start" class="hud-btn-secondary sm">Enable 2FA</button>`
              : `<button type="button" id="csh-btn-totp-disable" class="hud-btn-ghost sm" style="color:var(--accent-rose);">Disable 2FA</button>`}
          </div>
        </div>
      </div>
      ${state.totpSetup ? `
        <div style="margin-top:8px; padding-top:8px; border-top:1px solid var(--border-subtle); display:flex; flex-wrap:wrap; gap:14px; align-items:center;">
          <div class="csh-qr-box revealed" style="width:160px; height:160px;">${state.totpSetup.qr_svg || ""}</div>
          <div style="flex:1; min-width:200px; display:flex; flex-direction:column; gap:6px;">
            <div class="setup-hint">Scan in Google Authenticator / Authy / 1Password, or enter key manually: <code style="user-select:all;">${esc(state.totpSetup.secret || "")}</code></div>
            <div style="display:flex; gap:8px; align-items:center;">
              <input type="text" id="csh-totp-code" class="hud-input" maxlength="6" inputmode="numeric" placeholder="6-digit code" style="width:130px; font-family:var(--font-mono);" />
              <button type="button" id="csh-btn-totp-confirm" class="hud-btn-primary sm">Verify &amp; Enable</button>
              <button type="button" id="csh-btn-totp-cancel" class="hud-btn-ghost sm">Cancel</button>
            </div>
            ${state.totpSetup.error ? `<div class="setup-hint" style="color:var(--accent-rose);">${esc(state.totpSetup.error)}</div>` : ""}
          </div>
        </div>
      ` : ""}
    `;

    secCard.querySelector("#csh-btn-regen-pin")?.addEventListener("click", async () => {
      const api = getApi();
      if (api?.regenerate_companion_deck_auth) {
        const stNew = await api.regenerate_companion_deck_auth();
        if (stNew) state.status = stNew;
        renderCurrentStep();
      }
    });
    secCard.querySelector("#csh-btn-save-pin")?.addEventListener("click", async () => {
      const val = secCard.querySelector("#csh-custom-pin")?.value.trim() || "";
      const api = getApi();
      if (api?.set_companion_pin) {
        const res = await api.set_companion_pin(val);
        if (res?.status) state.status = res.status;
        renderCurrentStep();
      }
    });
    secCard.querySelector("#csh-btn-totp-start")?.addEventListener("click", async () => {
      const api = getApi();
      if (!api?.init_companion_totp_setup) return;
      const res = await api.init_companion_totp_setup();
      if (res?.success) {
        state.totpSetup = res;
        renderCurrentStep();
      }
    });
    secCard.querySelector("#csh-btn-totp-confirm")?.addEventListener("click", async () => {
      const code = secCard.querySelector("#csh-totp-code")?.value.trim() || "";
      const api = getApi();
      if (!api?.confirm_companion_totp_setup) return;
      const res = await api.confirm_companion_totp_setup(code);
      if (res?.success && res?.status) {
        state.status = res.status;
        state.totpSetup = null;
      } else {
        state.totpSetup.error = res?.error || "Invalid code.";
      }
      renderCurrentStep();
    });
    secCard.querySelector("#csh-btn-totp-cancel")?.addEventListener("click", () => {
      state.totpSetup = null;
      renderCurrentStep();
    });
    secCard.querySelector("#csh-btn-totp-disable")?.addEventListener("click", async () => {
      const api = getApi();
      if (!api?.disable_companion_totp) return;
      const res = await api.disable_companion_totp();
      if (res?.status) state.status = res.status;
      renderCurrentStep();
    });

    wireHelpButtons(secCard);
    body.appendChild(secCard);

    // 2. Pair QR Card
    const pairCard = document.createElement("div");
    pairCard.className = "setup-card";
    pairCard.innerHTML = `
      <div class="gsh-card-header-row">
        <div class="setup-card-title">📲 Pair Your Phone or Tablet</div>
        <span id="csh-connected-badge" class="gsh-badge ${count > 0 ? "ok" : "info"}">${count > 0 ? `✅ ${count} device${count === 1 ? "" : "s"} connected` : "Waiting for phone..."}</span>
      </div>
      <div class="csh-qr-layout">
        <div style="display:flex; flex-direction:column; gap:8px; align-items:center;">
          <div id="csh-qr-revealed" class="csh-qr-box revealed" style="display:${state.qrVisible ? "flex" : "none"};">${st.qr_svg || "<span style='color:#334155;font-size:0.75rem;'>URL not ready yet</span>"}</div>
          <div id="csh-qr-masked" class="csh-qr-box masked" style="display:${state.qrVisible ? "none" : "flex"};">
            <span style="font-size:1.3rem;">🔒</span>
            <span>QR Code Hidden</span>
            <span style="font-size:0.7rem; opacity:0.8;">Protects against stream exposure</span>
          </div>
          <button type="button" id="csh-btn-toggle-qr" class="hud-btn-secondary sm" style="width:184px;">${state.qrVisible ? "🙈 Hide QR Code" : "👁️ Show QR Code"}</button>
        </div>
        <div style="flex:1; min-width:220px; display:flex; flex-direction:column; gap:8px;">
          <div class="setup-field-group">
            <label class="setup-field-label">Pairing URL</label>
            <div style="display:flex; gap:8px; align-items:center;">
              <input type="text" class="hud-input" readonly value="${esc(st.url || "")}" placeholder="Complete Step 2 to generate URL" style="flex:1; font-family:var(--font-mono); font-size:0.78rem;" />
              <button type="button" id="csh-btn-copy-url" class="hud-btn-secondary sm">Copy</button>
            </div>
          </div>
          <div class="setup-hint">
            1. Click <strong>Show QR Code</strong> and scan with your phone camera.<br />
            2. On <strong>iPhone Safari</strong>: tap Share → <em>Add to Home Screen</em>.<br />
            3. On <strong>Android Chrome</strong>: tap Menu → <em>Install / Add to Home Screen</em>.
          </div>
        </div>
      </div>
    `;

    pairCard.querySelector("#csh-btn-toggle-qr")?.addEventListener("click", () => setQrVisible(!state.qrVisible));
    pairCard.querySelector("#csh-btn-copy-url")?.addEventListener("click", async (e) => {
      if (!st.url) return;
      try { await navigator.clipboard.writeText(st.url); e.currentTarget.textContent = "Copied!"; } catch (_) {}
      setTimeout(() => { if (e.currentTarget) e.currentTarget.textContent = "Copy"; }, 1200);
    });

    body.appendChild(pairCard);
    startStepPolling();
  }

  function renderCurrentStep() {
    stopPolling();
    renderStepsBar();
    updateFooter();
    const body = el("companionSetupBody");
    if (!body) return;
    body.innerHTML = "";
    if (state.step === 0) renderStep1(body);
    else if (state.step === 1) renderStep2(body);
    else renderStep3(body);
  }

  function wireEvents() {
    if (state.eventsWired) return;
    state.eventsWired = true;
    el("btnCloseCompanionSetupHelper")?.addEventListener("click", close);
    el("companionSetupCloseBtn")?.addEventListener("click", close);
    el("companionSetupDoneBtn")?.addEventListener("click", close);
    el("companionSetupBackBtn")?.addEventListener("click", () => {
      if (state.step > 0) { state.step -= 1; renderCurrentStep(); }
    });
    el("companionSetupNextBtn")?.addEventListener("click", async () => {
      if (state.step === 0 && !state.status?.enabled) {
        const api = getApi();
        if (api?.set_companion_deck_enabled) {
          const stNew = await api.set_companion_deck_enabled(true, state.status?.port || 8765, state.status?.connection_mode || "lan_only");
          if (stNew) state.status = stNew;
        }
      }
      if (state.step < STEPS.length - 1) {
        state.step += 1;
        renderCurrentStep();
        if (state.step === 1) {
          await runDiagnostics(el("companionSetupBody"));
        }
      }
    });
    el("companionSetupBody")?.addEventListener("scroll", hidePopover);
    document.addEventListener("click", (e) => {
      if (!popPinned) return;
      if (floatingPop && floatingPop.contains(e.target)) return;
      if (popAnchor && popAnchor.contains(e.target)) return;
      hidePopover();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && floatingPop && !floatingPop.classList.contains("hidden")) {
        hidePopover();
      }
    });
  }

  async function open() {
    wireEvents();
    const modal = el("modal-companion-setup-helper");
    if (!modal) return;
    state.step = 0;
    state.diag = null;
    state.totpSetup = null;
    state.tokenFeedback = null;
    setQrVisible(false);
    await refreshStatus();
    state.namedUrlDraft = state.status?.named_tunnel_url || "";
    renderCurrentStep();
    state.isOpen = true;
    modal.classList.remove("hidden");
  }

  function close() {
    stopPolling();
    hidePopover();
    setQrVisible(false);
    state.isOpen = false;
    el("modal-companion-setup-helper")?.classList.add("hidden");
    if (typeof window.loadCompanionDeckSettings === "function") {
      window.loadCompanionDeckSettings().catch(() => {});
    }
  }

  window.SolenethCompanionSetupHelper = { open, close };
})();
