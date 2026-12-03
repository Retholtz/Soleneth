/**
 * Soleneth — Modular AI Studio-Style Voice Library Drawer
 * Backed by GET /v1beta/voices (2,000+ voices) via pywebview.api.get_voice_catalog.
 * Shared across Settings, Character Roster, and TTRPG DM/NPC voice pickers.
 */
(function () {
  "use strict";

  const CHUNK_SIZE = 60;
  const PITCH_ORDER = ["Deep", "Low", "Medium-low", "Medium", "Medium-high", "High", "Very high"];
  const GENDER_ORDER = ["Feminine", "Masculine", "Neutral"];

  const state = {
    isOpen: false,
    title: "Voice Library",
    currentVoiceId: "Achernar",
    accent: "default",
    voicePace: "natural",
    onSelect: null,

    voices: [],
    favorites: new Set(),
    loaded: false,
    loading: false,

    searchQuery: "",
    filters: {
      language: "",
      gender: "",
      pitch: "",
      style: "",
      useCase: "",
      favoritesOnly: false,
      studioClassicsOnly: false,
      namedOnly: false,
    },

    openDropdown: "",
    playingVoiceId: "",
    loadingPreviewVoiceId: "",
    renderedCount: 0,
    filteredVoices: [],
    observer: null,
  };

  let domInitialized = false;
  let els = {};
  let searchTimer = null;

  function escapeHtml(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function normId(val) {
    return String(val || "").trim().toLowerCase();
  }

  function compareNamesNatural(a, b) {
    return String(a || "").localeCompare(String(b || ""), undefined, {
      numeric: true,
      sensitivity: "base",
    });
  }

  function isNamedVoice(voice) {
    if (!voice || voice.is_studio_classic) return false;
    return !/\d/.test(String(voice.display_name || voice.id || ""));
  }

  function findVoice(voiceId) {
    const target = normId(voiceId);
    if (!target) return null;
    for (let i = 0; i < state.voices.length; i++) {
      const v = state.voices[i];
      if (
        normId(v.id) === target ||
        normId(v.api_id) === target ||
        normId(v.display_name) === target
      ) {
        return v;
      }
    }
    return null;
  }

  function formatSubtitle(voice) {
    if (!voice) return "Gemini 4 Live voice";
    const desc = String(voice.description || voice.trait || "").trim();
    const pitch = voice.pitch ? `${voice.pitch} pitch` : "";
    const lang = voice.language_label && !voice.is_studio_classic ? voice.language_label : "";
    return [desc, pitch, lang].filter(Boolean).join(" · ") || "Gemini 4 Live voice";
  }

  function ensureDom() {
    if (domInitialized) return;
    domInitialized = true;

    const backdrop = document.createElement("div");
    backdrop.id = "vl-backdrop";
    backdrop.className = "vl-backdrop hidden";

    const drawer = document.createElement("aside");
    drawer.id = "vl-drawer";
    drawer.className = "vl-drawer hidden";
    drawer.setAttribute("role", "dialog");
    drawer.setAttribute("aria-modal", "true");
    drawer.setAttribute("aria-labelledby", "vl-title");

    drawer.innerHTML = `
      <div class="vl-header">
        <div class="vl-header-left">
          <h3 id="vl-title" class="vl-title">Voice Library</h3>
          <span id="vl-count-badge" class="vl-count-badge"></span>
        </div>
        <div class="vl-header-actions">
          <button type="button" id="vl-refresh-btn" class="vl-icon-btn" title="Refresh voice catalog from Gemini API">↻</button>
          <button type="button" id="vl-close-btn" class="vl-icon-btn" title="Close">×</button>
        </div>
      </div>

      <div class="vl-current-card" id="vl-current-card">
        <div class="vl-current-meta">
          <div class="vl-current-label">Current voice</div>
          <div class="vl-current-name" id="vl-current-name">Achernar</div>
          <div class="vl-current-sub" id="vl-current-sub">Soft studio voice.</div>
        </div>
        <button type="button" id="vl-current-play-btn" class="vl-play-btn vl-play-btn-lg" title="Preview current voice">▶</button>
      </div>

      <div class="vl-controls">
        <div class="vl-search-wrap">
          <span class="vl-search-icon">🔍</span>
          <input type="text" id="vl-search-input" class="vl-search-input" placeholder="Search 2,000+ voices..." autocomplete="off" />
          <button type="button" id="vl-search-clear" class="vl-search-clear hidden" title="Clear search">×</button>
        </div>

        <div class="vl-pills-row" id="vl-pills-row">
          <div class="vl-pill-wrap">
            <button type="button" class="vl-pill" data-pill="language">Language <span class="vl-pill-caret">▾</span></button>
            <div class="vl-popover hidden" data-popover="language"></div>
          </div>
          <div class="vl-pill-wrap">
            <button type="button" class="vl-pill" data-pill="gender">Gender <span class="vl-pill-caret">▾</span></button>
            <div class="vl-popover hidden" data-popover="gender"></div>
          </div>
          <div class="vl-pill-wrap">
            <button type="button" class="vl-pill" data-pill="pitch">Pitch <span class="vl-pill-caret">▾</span></button>
            <div class="vl-popover hidden" data-popover="pitch"></div>
          </div>
          <div class="vl-pill-wrap">
            <button type="button" class="vl-pill" data-pill="style">Style <span class="vl-pill-caret">▾</span></button>
            <div class="vl-popover hidden" data-popover="style"></div>
          </div>
          <div class="vl-pill-wrap">
            <button type="button" class="vl-pill" data-pill="useCase">Use case <span class="vl-pill-caret">▾</span></button>
            <div class="vl-popover hidden" data-popover="useCase"></div>
          </div>
          <button type="button" class="vl-pill" id="vl-fav-pill">♥ Favorites</button>
          <button type="button" class="vl-clear-btn hidden" id="vl-clear-filters">Clear</button>
        </div>
      </div>

      <div class="vl-body" id="vl-body">
        <div class="vl-loading" id="vl-loading">Loading voices...</div>
        <div id="vl-list-container"></div>
      </div>
    `;

    document.body.appendChild(backdrop);
    document.body.appendChild(drawer);

    els = {
      backdrop,
      drawer,
      title: drawer.querySelector("#vl-title"),
      countBadge: drawer.querySelector("#vl-count-badge"),
      refreshBtn: drawer.querySelector("#vl-refresh-btn"),
      closeBtn: drawer.querySelector("#vl-close-btn"),
      currentName: drawer.querySelector("#vl-current-name"),
      currentSub: drawer.querySelector("#vl-current-sub"),
      currentPlayBtn: drawer.querySelector("#vl-current-play-btn"),
      searchInput: drawer.querySelector("#vl-search-input"),
      searchClear: drawer.querySelector("#vl-search-clear"),
      pillsRow: drawer.querySelector("#vl-pills-row"),
      favPill: drawer.querySelector("#vl-fav-pill"),
      clearBtn: drawer.querySelector("#vl-clear-filters"),
      body: drawer.querySelector("#vl-body"),
      loading: drawer.querySelector("#vl-loading"),
      listContainer: drawer.querySelector("#vl-list-container"),
    };

    backdrop.addEventListener("click", close);
    els.closeBtn.addEventListener("click", close);
    els.refreshBtn.addEventListener("click", async () => {
      els.refreshBtn.classList.add("spinning");
      await getCatalog(true);
      els.refreshBtn.classList.remove("spinning");
      renderCurrentCard();
      renderPills();
      renderBody();
    });

    els.currentPlayBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      togglePreview(state.currentVoiceId);
    });

    els.searchInput.addEventListener("input", () => {
      const val = els.searchInput.value;
      els.searchClear.classList.toggle("hidden", !val);
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        state.searchQuery = val.trim().toLowerCase();
        renderPills();
        renderBody();
      }, 120);
    });

    els.searchClear.addEventListener("click", () => {
      els.searchInput.value = "";
      els.searchClear.classList.add("hidden");
      state.searchQuery = "";
      renderPills();
      renderBody();
      els.searchInput.focus();
    });

    els.pillsRow.querySelectorAll(".vl-pill[data-pill]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const key = btn.dataset.pill;
        state.openDropdown = state.openDropdown === key ? "" : key;
        renderPopovers();
      });
    });

    els.favPill.addEventListener("click", () => {
      state.filters.favoritesOnly = !state.filters.favoritesOnly;
      state.openDropdown = "";
      renderPopovers();
      renderPills();
      renderBody();
    });

    els.clearBtn.addEventListener("click", () => {
      clearAllFilters();
    });

    drawer.addEventListener("click", (e) => {
      if (!e.target.closest(".vl-pill-wrap")) {
        if (state.openDropdown) {
          state.openDropdown = "";
          renderPopovers();
        }
      }
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && state.isOpen) {
        if (state.openDropdown) {
          state.openDropdown = "";
          renderPopovers();
        } else {
          close();
        }
      }
    });
  }

  function clearAllFilters() {
    state.searchQuery = "";
    state.filters = {
      language: "",
      gender: "",
      pitch: "",
      style: "",
      useCase: "",
      favoritesOnly: false,
      studioClassicsOnly: false,
      namedOnly: false,
    };
    state.openDropdown = "";
    if (els.searchInput) {
      els.searchInput.value = "";
      els.searchClear.classList.add("hidden");
    }
    renderPopovers();
    renderPills();
    renderBody();
  }

  function hasActiveFilter() {
    const f = state.filters;
    return Boolean(
      state.searchQuery ||
        f.language ||
        f.gender ||
        f.pitch ||
        f.style ||
        f.useCase ||
        f.favoritesOnly ||
        f.studioClassicsOnly ||
        f.namedOnly
    );
  }

  function isFavorited(voiceId) {
    return state.favorites.has(normId(voiceId));
  }

  async function getCatalog(forceRefresh = false) {
    if (state.loaded && !forceRefresh && state.voices.length > 0) {
      return { voices: state.voices, favorites: Array.from(state.favorites) };
    }
    if (!window.pywebview?.api?.get_voice_catalog) {
      return { voices: state.voices, favorites: Array.from(state.favorites) };
    }
    state.loading = true;
    try {
      const res = await window.pywebview.api.get_voice_catalog(Boolean(forceRefresh));
      if (res && Array.isArray(res.voices)) {
        state.voices = res.voices;
        state.favorites = new Set((res.favorites || []).map(normId));
        state.loaded = true;
      }
    } catch (err) {
      console.error("[VoiceLibraryModal] get_voice_catalog error:", err);
    } finally {
      state.loading = false;
    }
    return { voices: state.voices, favorites: Array.from(state.favorites) };
  }

  function renderCurrentCard() {
    if (!els.currentName) return;
    const v = findVoice(state.currentVoiceId);
    els.currentName.textContent = v ? v.display_name : (state.currentVoiceId || "Achernar");
    els.currentSub.textContent = v ? formatSubtitle(v) : "Gemini 4 Live voice";
    const isPlaying = normId(state.playingVoiceId) === normId(state.currentVoiceId);
    const isLoading = normId(state.loadingPreviewVoiceId) === normId(state.currentVoiceId);
    els.currentPlayBtn.textContent = isLoading ? "⏳" : (isPlaying ? "⏹" : "▶");
    els.currentPlayBtn.classList.toggle("playing", isPlaying);
  }

  function getFacetOptions(kind) {
    const counts = new Map();
    state.voices.forEach((v) => {
      if (kind === "language") {
        const lbl = v.language_label || v.language_code;
        if (lbl) counts.set(lbl, (counts.get(lbl) || 0) + 1);
      } else if (kind === "gender") {
        if (v.gender) counts.set(v.gender, (counts.get(v.gender) || 0) + 1);
      } else if (kind === "pitch") {
        if (v.pitch) counts.set(v.pitch, (counts.get(v.pitch) || 0) + 1);
      } else if (kind === "style") {
        (v.styles || []).forEach((s) => {
          if (s) counts.set(s, (counts.get(s) || 0) + 1);
        });
      } else if (kind === "useCase") {
        (v.contexts || []).forEach((c) => {
          if (c) counts.set(c, (counts.get(c) || 0) + 1);
        });
      }
    });

    const keys = Array.from(counts.keys());
    if (kind === "gender") {
      keys.sort((a, b) => {
        const ia = GENDER_ORDER.indexOf(a);
        const ib = GENDER_ORDER.indexOf(b);
        if (ia !== -1 || ib !== -1) return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
        return a.localeCompare(b);
      });
    } else if (kind === "pitch") {
      keys.sort((a, b) => {
        const ia = PITCH_ORDER.indexOf(a);
        const ib = PITCH_ORDER.indexOf(b);
        if (ia !== -1 || ib !== -1) return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
        return a.localeCompare(b);
      });
    } else if (kind === "language") {
      const priority = ["English (US)", "English (GB)", "English (AU)", "English (CA)"];
      keys.sort((a, b) => {
        const ia = priority.indexOf(a);
        const ib = priority.indexOf(b);
        if (ia !== -1 || ib !== -1) return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
        return a.localeCompare(b);
      });
    } else {
      keys.sort((a, b) => a.localeCompare(b));
    }
    return keys.map((k) => ({ value: k, count: counts.get(k) }));
  }

  function renderPills() {
    if (!els.pillsRow) return;
    const labels = {
      language: state.filters.language || "Language",
      gender: state.filters.gender || "Gender",
      pitch: state.filters.pitch || "Pitch",
      style: state.filters.style || "Style",
      useCase:
        state.filters.useCase ||
        (state.filters.studioClassicsOnly
          ? "Studio Classics"
          : state.filters.namedOnly
          ? "Named Voices"
          : "Use case"),
    };
    els.pillsRow.querySelectorAll(".vl-pill[data-pill]").forEach((btn) => {
      const k = btn.dataset.pill;
      const active =
        Boolean(state.filters[k]) ||
        (k === "useCase" && (state.filters.studioClassicsOnly || state.filters.namedOnly));
      btn.classList.toggle("active", active);
      btn.innerHTML = `${escapeHtml(labels[k])} <span class="vl-pill-caret">▾</span>`;
    });
    els.favPill.classList.toggle("active", state.filters.favoritesOnly);
    els.clearBtn.classList.toggle("hidden", !hasActiveFilter());
  }

  function renderPopovers() {
    if (!els.pillsRow) return;
    els.pillsRow.querySelectorAll(".vl-popover[data-popover]").forEach((pop) => {
      const key = pop.dataset.popover;
      if (state.openDropdown !== key) {
        pop.classList.add("hidden");
        return;
      }
      const opts = getFacetOptions(key);
      const currentVal = state.filters[key];
      let html = `<button type="button" class="vl-pop-item ${!currentVal ? "selected" : ""}" data-val="">All</button>`;
      opts.forEach((o) => {
        const sel = currentVal === o.value;
        html += `<button type="button" class="vl-pop-item ${sel ? "selected" : ""}" data-val="${escapeHtml(o.value)}">
          <span>${escapeHtml(o.value)}</span>
          <span class="vl-pop-count">${o.count}</span>
        </button>`;
      });
      pop.innerHTML = html;
      pop.classList.remove("hidden");
      pop.querySelectorAll(".vl-pop-item").forEach((itemBtn) => {
        itemBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          state.filters[key] = itemBtn.dataset.val || "";
          if (key === "useCase") {
            state.filters.studioClassicsOnly = false;
            state.filters.namedOnly = false;
          }
          state.openDropdown = "";
          renderPopovers();
          renderPills();
          renderBody();
        });
      });
    });
  }

  function matchesFilters(v) {
    const f = state.filters;
    if (f.favoritesOnly && !isFavorited(v.id)) return false;
    if (f.studioClassicsOnly && !v.is_studio_classic) return false;
    if (f.namedOnly && !isNamedVoice(v)) return false;
    if (f.language && (v.language_label || v.language_code) !== f.language) return false;
    if (f.gender && v.gender !== f.gender) return false;
    if (f.pitch && v.pitch !== f.pitch) return false;
    if (f.style && !(v.styles || []).includes(f.style)) return false;
    if (f.useCase && !(v.contexts || []).includes(f.useCase)) return false;
    if (state.searchQuery) {
      const q = state.searchQuery;
      const hay = [
        v.display_name,
        v.id,
        v.description,
        v.accent,
        v.language_label,
        v.language_code,
        v.pitch,
        ...(v.styles || []),
        ...(v.contexts || []),
      ]
        .join(" ")
        .toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  }

  function createRowElement(voice) {
    const row = document.createElement("div");
    const isSel = normId(voice.id) === normId(state.currentVoiceId);
    const fav = isFavorited(voice.id);
    const isPlaying = normId(state.playingVoiceId) === normId(voice.id);
    const isLoading = normId(state.loadingPreviewVoiceId) === normId(voice.id);

    row.className = `vl-row${isSel ? " selected" : ""}`;
    row.dataset.voiceId = voice.id;
    row.innerHTML = `
      <span class="vl-row-check" aria-hidden="true">${isSel ? "✓" : ""}</span>
      <div class="vl-row-main">
        <div class="vl-row-title">
          <span>${escapeHtml(voice.display_name)}</span>
          ${voice.is_studio_classic ? '<span class="vl-classic-tag">Classic</span>' : ""}
        </div>
        <div class="vl-row-sub">${escapeHtml(formatSubtitle(voice))}</div>
      </div>
      <div class="vl-row-actions">
        <button type="button" class="vl-fav-btn ${fav ? "favorited" : ""}" title="${fav ? "Remove favorite" : "Add favorite"}">${fav ? "♥" : "♡"}</button>
        <button type="button" class="vl-play-btn ${isPlaying ? "playing" : ""}" title="${isPlaying ? "Stop preview" : "Preview voice"}">${isLoading ? "⏳" : (isPlaying ? "⏹" : "▶")}</button>
      </div>
    `;

    row.addEventListener("click", () => {
      selectVoice(voice);
    });

    const favBtn = row.querySelector(".vl-fav-btn");
    favBtn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await toggleFavorite(voice.id);
    });

    const playBtn = row.querySelector(".vl-play-btn");
    playBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      togglePreview(voice.id);
    });

    return row;
  }

  function selectVoice(voice) {
    state.currentVoiceId = voice.id;
    renderCurrentCard();
    els.listContainer.querySelectorAll(".vl-row").forEach((el) => {
      const match = normId(el.dataset.voiceId) === normId(voice.id);
      el.classList.toggle("selected", match);
      const chk = el.querySelector(".vl-row-check");
      if (chk) chk.textContent = match ? "✓" : "";
    });
    if (typeof state.onSelect === "function") {
      try {
        state.onSelect(voice);
      } catch (err) {
        console.error("[VoiceLibraryModal] onSelect error:", err);
      }
    }
  }

  async function toggleFavorite(voiceId) {
    if (!window.pywebview?.api?.toggle_favorite_voice) return;
    try {
      const res = await window.pywebview.api.toggle_favorite_voice(voiceId);
      if (res && res.success) {
        state.favorites = new Set((res.favorites || []).map(normId));
        if (!hasActiveFilter()) {
          renderBody();
        } else {
          els.listContainer.querySelectorAll(".vl-row").forEach((el) => {
            if (normId(el.dataset.voiceId) === normId(voiceId)) {
              const btn = el.querySelector(".vl-fav-btn");
              const isFav = isFavorited(voiceId);
              if (btn) {
                btn.classList.toggle("favorited", isFav);
                btn.textContent = isFav ? "♥" : "♡";
              }
            }
          });
        }
      }
    } catch (err) {
      console.error("[VoiceLibraryModal] toggle_favorite_voice error:", err);
    }
  }

  async function togglePreview(voiceId) {
    const vid = String(voiceId || "").trim();
    if (!vid) return;
    if (normId(state.playingVoiceId) === normId(vid)) {
      state.playingVoiceId = "";
      state.loadingPreviewVoiceId = "";
      updatePlayButtons();
      if (window.pywebview?.api?.stop_voice_preview) {
        await window.pywebview.api.stop_voice_preview();
      }
      return;
    }

    state.loadingPreviewVoiceId = vid;
    state.playingVoiceId = vid;
    updatePlayButtons();
    try {
      if (window.pywebview?.api?.preview_voice) {
        await window.pywebview.api.preview_voice(vid, state.accent || "default", state.voicePace || "natural");
      } else if (window.pywebview?.api?.preview_tts_voice) {
        await window.pywebview.api.preview_tts_voice(vid, state.accent || "default", null, null, state.voicePace || "natural");
      }
    } catch (err) {
      console.error("[VoiceLibraryModal] preview_voice error:", err);
      state.playingVoiceId = "";
    } finally {
      state.loadingPreviewVoiceId = "";
      updatePlayButtons();
    }
  }

  function updatePlayButtons() {
    renderCurrentCard();
    if (!els.listContainer) return;
    els.listContainer.querySelectorAll(".vl-row").forEach((el) => {
      const btn = el.querySelector(".vl-play-btn");
      if (!btn) return;
      const vid = el.dataset.voiceId;
      const isPlaying = normId(state.playingVoiceId) === normId(vid);
      const isLoading = normId(state.loadingPreviewVoiceId) === normId(vid);
      btn.textContent = isLoading ? "⏳" : (isPlaying ? "⏹" : "▶");
      btn.classList.toggle("playing", isPlaying);
    });
  }

  function disconnectObserver() {
    if (state.observer) {
      state.observer.disconnect();
      state.observer = null;
    }
  }

  function appendNextChunk() {
    const list = state.filteredVoices;
    const start = state.renderedCount;
    if (start >= list.length) return;
    const end = Math.min(list.length, start + CHUNK_SIZE);
    const frag = document.createDocumentFragment();
    for (let i = start; i < end; i++) {
      frag.appendChild(createRowElement(list[i]));
    }
    const sentinel = els.listContainer.querySelector("#vl-scroll-sentinel");
    if (sentinel) {
      els.listContainer.insertBefore(frag, sentinel);
    } else {
      els.listContainer.appendChild(frag);
    }
    state.renderedCount = end;

    if (state.renderedCount >= list.length && sentinel) {
      sentinel.remove();
      disconnectObserver();
    }
  }

  function renderSection(titleText, voices, onViewAll) {
    if (!voices || voices.length === 0) return null;
    const section = document.createElement("div");
    section.className = "vl-section";

    const header = document.createElement("div");
    header.className = "vl-section-header";
    const hTitle = document.createElement("span");
    hTitle.className = "vl-section-title";
    hTitle.textContent = titleText;
    header.appendChild(hTitle);

    if (typeof onViewAll === "function" && voices.length > 3) {
      const link = document.createElement("button");
      link.type = "button";
      link.className = "vl-view-all";
      link.textContent = `View all ${voices.length}`;
      link.addEventListener("click", onViewAll);
      header.appendChild(link);
    }
    section.appendChild(header);

    const preview = voices.slice(0, 3);
    preview.forEach((v) => section.appendChild(createRowElement(v)));
    return section;
  }

  function renderBody() {
    if (!els.listContainer) return;
    disconnectObserver();
    els.listContainer.innerHTML = "";
    els.loading.classList.toggle("hidden", !state.loading || state.voices.length > 0);
    els.countBadge.textContent = state.voices.length ? `${state.voices.length.toLocaleString()} voices` : "";

    if (!state.voices.length && !state.loading) {
      els.listContainer.innerHTML = `<div class="vl-empty">No voices available.</div>`;
      return;
    }

    if (!hasActiveFilter()) {
      // Grouped Browse View: Favorites -> Studio Classics -> Use cases
      const favVoices = state.voices.filter((v) => isFavorited(v.id));
      if (favVoices.length > 0) {
        const favSec = renderSection("Favorites", favVoices, () => {
          state.filters.favoritesOnly = true;
          renderPills();
          renderBody();
        });
        if (favSec) els.listContainer.appendChild(favSec);
      }

      const classics = state.voices
        .filter((v) => v.is_studio_classic)
        .sort((a, b) => compareNamesNatural(a.display_name, b.display_name));
      if (classics.length > 0) {
        const clSec = renderSection("Studio Classics", classics, () => {
          state.filters.studioClassicsOnly = true;
          state.filters.namedOnly = false;
          renderPills();
          renderBody();
        });
        if (clSec) els.listContainer.appendChild(clSec);
      }

      const namedVoices = state.voices
        .filter((v) => isNamedVoice(v))
        .sort((a, b) => compareNamesNatural(a.display_name, b.display_name));
      if (namedVoices.length > 0) {
        const namedSec = renderSection("Named Voices", namedVoices, () => {
          state.filters.namedOnly = true;
          state.filters.studioClassicsOnly = false;
          renderPills();
          renderBody();
        });
        if (namedSec) els.listContainer.appendChild(namedSec);
      }

      const byUseCase = new Map();
      state.voices.forEach((v) => {
        const ctxs = v.contexts && v.contexts.length ? v.contexts : [];
        ctxs.forEach((c) => {
          if (!byUseCase.has(c)) byUseCase.set(c, []);
          byUseCase.get(c).push(v);
        });
      });

      Array.from(byUseCase.keys())
        .sort((a, b) => a.localeCompare(b))
        .forEach((useCase) => {
          const list = byUseCase.get(useCase).slice().sort((a, b) => compareNamesNatural(a.display_name, b.display_name));
          const sec = renderSection(useCase, list, () => {
            state.filters.useCase = useCase;
            renderPills();
            renderBody();
          });
          if (sec) els.listContainer.appendChild(sec);
        });
      return;
    }

    // Filtered / Search Flat Alphabetical View (Chunked / IntersectionObserver)
    const filtered = state.voices
      .filter(matchesFilters)
      .sort((a, b) => {
        const cmp = compareNamesNatural(a.display_name, b.display_name);
        return cmp !== 0 ? cmp : compareNamesNatural(a.id, b.id);
      });

    state.filteredVoices = filtered;
    state.renderedCount = 0;

    if (filtered.length === 0) {
      els.listContainer.innerHTML = `<div class="vl-empty">No voices match your filters. <button type="button" class="vl-view-all" id="vl-empty-clear">Reset filters</button></div>`;
      els.listContainer.querySelector("#vl-empty-clear")?.addEventListener("click", clearAllFilters);
      return;
    }

    const summary = document.createElement("div");
    summary.className = "vl-results-summary";
    summary.textContent = `${filtered.length.toLocaleString()} matching voice${filtered.length === 1 ? "" : "s"}`;
    els.listContainer.appendChild(summary);

    if (filtered.length > CHUNK_SIZE) {
      const sentinel = document.createElement("div");
      sentinel.id = "vl-scroll-sentinel";
      sentinel.className = "vl-scroll-sentinel";
      sentinel.innerHTML = `<button type="button" class="vl-load-more-btn">Load more voices...</button>`;
      sentinel.querySelector("button").addEventListener("click", appendNextChunk);
      els.listContainer.appendChild(sentinel);

      if (typeof IntersectionObserver !== "undefined") {
        state.observer = new IntersectionObserver(
          (entries) => {
            if (entries.some((entry) => entry.isIntersecting)) {
              appendNextChunk();
            }
          },
          { root: els.body, rootMargin: "200px" }
        );
        state.observer.observe(sentinel);
      }
    }

    appendNextChunk();
  }

  async function open(opts = {}) {
    ensureDom();
    state.title = opts.title || "Voice Library";
    state.currentVoiceId = opts.currentVoiceId || "Achernar";
    state.accent = opts.accent || "default";
    const rawPace = opts.voicePace !== undefined ? opts.voicePace : opts.speed;
    state.voicePace = (typeof window.normalizeVoicePace === "function")
      ? window.normalizeVoicePace(rawPace, "natural")
      : (["relaxed", "natural", "brisk", "rapid"].includes(String(rawPace || "").trim().toLowerCase())
          ? String(rawPace).trim().toLowerCase()
          : "natural");
    state.onSelect = typeof opts.onSelect === "function" ? opts.onSelect : null;

    els.title.textContent = state.title;
    state.isOpen = true;
    els.backdrop.classList.remove("hidden");
    els.drawer.classList.remove("hidden");

    renderCurrentCard();
    renderPills();
    renderBody();

    await getCatalog(false);
    if (state.isOpen) {
      renderCurrentCard();
      renderPills();
      renderBody();
      els.searchInput.focus();
    }
  }

  function close() {
    if (!domInitialized) return;
    state.isOpen = false;
    state.openDropdown = "";
    disconnectObserver();
    if (state.playingVoiceId && window.pywebview?.api?.stop_voice_preview) {
      window.pywebview.api.stop_voice_preview().catch(() => {});
    }
    state.playingVoiceId = "";
    state.loadingPreviewVoiceId = "";
    els.backdrop.classList.add("hidden");
    els.drawer.classList.add("hidden");
  }

  function onPreviewState(evt) {
    if (!evt || typeof evt !== "object") return;
    if (evt.playing) {
      state.playingVoiceId = evt.voice_id || "";
    } else {
      state.playingVoiceId = "";
      state.loadingPreviewVoiceId = "";
    }
    updatePlayButtons();
  }

  window.VoiceLibraryModal = {
    open,
    close,
    getCatalog,
    findVoice,
    onPreviewState,
    formatSubtitle,
  };
})();
