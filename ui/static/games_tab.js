/**
 * Soleneth - Games Subsystem Frontend Controller
 * Manages game profile selection, dynamic add/delete of games, voice macros,
 * DirectInput scancode injection testing, binds synchronization, and scratchpad autosave.
 */

let currentGamesData = null;
let activeGameId = null;
let activeGameSubtab = 'settings';
let currentGamePoisList = [];
let currentGameTriggersList = [];
let currentGameTriggerEvents = [];
let currentGameRoster = [];
let currentGameRosterEnabled = false;
let currentGameCrewBanterEnabled = false;
let currentModalRosterKind = 'ship_crew';
const carrierRosterState = {
    fleet_carrier: { enabled: false, random_voices: false, identifier: '', roster: [] },
    squadron_carrier: { enabled: false, random_voices: false, identifier: '', roster: [] },
};
let carrierIdDebounceTimers = { fleet_carrier: null, squadron_carrier: null };
let cachedTtsVoices = [];
let cachedTtsAccents = [];
let scratchpadDebounceTimer = null;
let callsignDebounceTimer = null;
let suppressAlertsDebounceTimer = null;

function isEliteDangerousProfile(gameId, profile = null, uiCaps = null) {
    const gid = String(gameId || '').trim().toLowerCase();
    if (gid === 'elite_dangerous' || gid === 'elite_dangerous_64') return true;
    const caps = uiCaps || (currentGamesData?.ui_capabilities || {})[gameId] || {};
    if (caps.plotter_tab === true || caps.eddn_sync === true) return true;
    const prof = profile || (currentGamesData?.profiles || {})[gameId] || {};
    if (String(prof.module_id || '').trim().toLowerCase() === 'elite_dangerous') return true;
    const exe = String(prof.process_name || prof.executable || '').trim().toLowerCase();
    return exe.endsWith('elitedangerous64.exe');
}
window.isEliteDangerousProfile = isEliteDangerousProfile;

function switchGameSubtab(tabKey) {
    const valid = ['settings', 'intel', 'plotter', 'controls', 'memory', 'lexicon', 'vr', 'third_party'];
    const isED = activeGameId ? isEliteDangerousProfile(activeGameId) : false;
    let target = valid.includes(tabKey) ? tabKey : 'settings';
    if (target === 'plotter' && !isED) {
        target = 'settings';
    }
    activeGameSubtab = target;
    document.querySelectorAll('.game-subtab-btn').forEach(btn => {
        const isAct = btn.dataset.gameSubtab === target;
        btn.classList.toggle('active', isAct);
        btn.setAttribute('aria-selected', isAct ? 'true' : 'false');
    });
    valid.forEach(k => {
        const pane = document.getElementById(`game-subtab-${k}`);
        if (pane) pane.classList.toggle('hidden', k !== target);
    });
    if (target === 'plotter' && activeGameId && isED) {
        refreshEdPlotterState();
    }
    if (target === 'memory' && activeGameId) {
        refreshGameMemories(activeGameId);
    }
    if (target === 'lexicon' && activeGameId) {
        refreshGameSttLexicon(activeGameId);
    }
    if (target === 'vr' && activeGameId) {
        refreshGameVrTab(activeGameId);
        refreshGameHudTabSettings(activeGameId);
    }
    if (target === 'third_party' && activeGameId) {
        const prof = currentGamesData?.profiles?.[activeGameId];
        if (prof) {
            renderCompanionAppsList(Array.isArray(prof.companion_apps) ? prof.companion_apps : []);
            renderThirdPartyKeybindsTable(prof);
        }
        refreshCompanionAppsStatus(activeGameId);
    }
    updateGamesAccordionToolbarVisibility(target);
}
window.switchGameSubtab = switchGameSubtab;

let _sttLexiconControlsWired = false;

async function refreshGameSttLexicon(gameId) {
    if (!gameId || !window.pywebview?.api?.get_game_stt_lexicon) return;
    const tbody = document.getElementById('tbody-stt-lexicon');
    const countEl = document.getElementById('stt-lexicon-count');
    const errEl = document.getElementById('stt-lexicon-error');
    if (errEl) { errEl.style.display = 'none'; errEl.textContent = ''; }
    try {
        const res = await window.pywebview.api.get_game_stt_lexicon(gameId);
        if (res && res.success) {
            renderGameSttLexiconTable(res.entries || []);
            if (countEl) countEl.textContent = `${(res.entries || []).length} entries`;
        }
    } catch (e) {
        console.error("get_game_stt_lexicon error:", e);
    }
    if (!_sttLexiconControlsWired) {
        _sttLexiconControlsWired = true;
        const heardEl = document.getElementById('input-stt-lexicon-heard');
        const corrEl = document.getElementById('input-stt-lexicon-corrected');
        const addBtn = document.getElementById('btn-add-stt-lexicon');
        const doAdd = async () => {
            if (!activeGameId) return;
            const h = (heardEl?.value || '').trim();
            const c = (corrEl?.value || '').trim();
            if (!h || !c) {
                if (errEl) { errEl.textContent = 'Enter both a misheard phrase and its correction.'; errEl.style.display = 'block'; }
                return;
            }
            try {
                const r = await window.pywebview.api.add_game_stt_lexicon_entry(activeGameId, h, c);
                if (r && r.success) {
                    if (heardEl) heardEl.value = '';
                    if (corrEl) corrEl.value = '';
                    if (errEl) { errEl.style.display = 'none'; errEl.textContent = ''; }
                    renderGameSttLexiconTable(r.entries || []);
                    if (countEl) countEl.textContent = `${(r.entries || []).length} entries`;
                } else if (errEl) {
                    errEl.textContent = (r && r.error) || 'Failed to add entry.';
                    errEl.style.display = 'block';
                }
            } catch (err) {
                console.error("add_game_stt_lexicon_entry error:", err);
            }
        };
        if (addBtn) addBtn.addEventListener('click', doAdd);
        if (corrEl) corrEl.addEventListener('keydown', (e) => { if (e.key === 'Enter') doAdd(); });
    }
}

function renderGameSttLexiconTable(entries) {
    const tbody = document.getElementById('tbody-stt-lexicon');
    if (!tbody) return;
    const list = Array.isArray(entries) ? entries : [];
    tbody.innerHTML = '';
    if (list.length === 0) {
        tbody.innerHTML = `<tr><td colspan="4" style="text-align: center; color: var(--text-muted); padding: 20px;">No STT Lexicon corrections yet. Add one above, or let Soleneth auto-learn as you play.</td></tr>`;
        return;
    }
    list.forEach((entry) => {
        const tr = document.createElement('tr');
        const src = (entry.source || 'manual').toLowerCase();
        const badge = src === 'auto'
            ? `<span class="badge-status badge-online" style="font-size: 0.64rem;">AUTO</span>`
            : (src === 'module'
                ? `<span class="badge-status badge-offline" style="font-size: 0.64rem;">MODULE</span>`
                : `<span class="badge-status badge-info" style="font-size: 0.64rem;">MANUAL</span>`);
        tr.innerHTML = `
            <td><code>${escapeGameHtml(entry.heard || '')}</code></td>
            <td><strong>${escapeGameHtml(entry.corrected || '')}</strong></td>
            <td>${badge}</td>
            <td class="lex-actions-cell"></td>
        `;
        const actionsCell = tr.querySelector('.lex-actions-cell');
        if (actionsCell) {
            const delBtn = document.createElement('button');
            delBtn.type = 'button';
            delBtn.className = 'btn-danger-sm';
            delBtn.textContent = 'Delete';
            delBtn.onclick = async () => {
                if (!activeGameId) return;
                const r = await window.pywebview.api.delete_game_stt_lexicon_entry(activeGameId, entry.heard);
                if (r && r.success) {
                    renderGameSttLexiconTable(r.entries || []);
                    const countEl = document.getElementById('stt-lexicon-count');
                    if (countEl) countEl.textContent = `${(r.entries || []).length} entries`;
                }
            };
            actionsCell.appendChild(delBtn);
        }
        tbody.appendChild(tr);
    });
}

let _gameMemoryControlsWired = false;

async function refreshModuleProfileToggles(gameId) {
    const card = document.getElementById('card-game-module-toggles');
    const container = document.getElementById('game-module-profile-toggles');
    const voiceRow = document.getElementById('game-module-voice-toggles-row');
    const voiceContainer = document.getElementById('game-module-voice-toggles');
    const voiceStatusEl = document.getElementById('module-voice-toggles-save-status');
    if (!container && !voiceContainer) return;
    if (!gameId || !window.pywebview?.api?.get_game_profile_toggles) {
        if (card) card.classList.add('hidden');
        if (container) container.innerHTML = '';
        if (voiceRow) voiceRow.classList.add('hidden');
        if (voiceContainer) voiceContainer.innerHTML = '';
        if (voiceStatusEl) voiceStatusEl.textContent = '';
        return;
    }
    try {
        const res = await window.pywebview.api.get_game_profile_toggles(gameId);
        const toggles = (res && res.success && Array.isArray(res.toggles)) ? res.toggles : [];
        if (activeGameId !== gameId) return;

        const voiceToggles = toggles.filter(t => String(t?.section || 'controls').toLowerCase() === 'voice');
        const controlToggles = toggles.filter(t => String(t?.section || 'controls').toLowerCase() !== 'voice');

        const buildToggleLabel = (t, statusEl) => {
            const lbl = document.createElement('label');
            lbl.className = 'game-multi-char-label';
            lbl.title = t.tooltip || '';
            const chk = document.createElement('input');
            chk.type = 'checkbox';
            chk.checked = Boolean(t.enabled);
            chk.addEventListener('change', async () => {
                if (!window.pywebview?.api?.set_game_profile_flag) return;
                const r = await window.pywebview.api.set_game_profile_flag(gameId, t.key, Boolean(chk.checked));
                if (r && r.success) {
                    if (currentGamesData?.profiles?.[gameId]) {
                        currentGamesData.profiles[gameId][t.key] = Boolean(chk.checked);
                    }
                    if (statusEl) {
                        statusEl.textContent = 'Saved';
                        setTimeout(() => { if (statusEl && statusEl.textContent === 'Saved') statusEl.textContent = ''; }, 1800);
                    }
                }
            });
            const span = document.createElement('span');
            span.textContent = t.icon ? `${t.icon} ${t.label || t.key}` : (t.label || t.key);
            lbl.appendChild(chk);
            lbl.appendChild(span);
            return lbl;
        };

        if (voiceContainer) {
            voiceContainer.innerHTML = '';
            if (voiceStatusEl) voiceStatusEl.textContent = '';
            voiceToggles.forEach(t => voiceContainer.appendChild(buildToggleLabel(t, voiceStatusEl)));
        }
        if (voiceRow) voiceRow.classList.toggle('hidden', voiceToggles.length === 0);

        if (container) {
            container.innerHTML = '';
            controlToggles.forEach(t => container.appendChild(buildToggleLabel(t, null)));
        }
        if (card) card.classList.toggle('hidden', controlToggles.length === 0);
    } catch (e) {
        console.error('Failed loading module profile toggles:', e);
    }
}

async function refreshGameMemories(gameId) {
    if (!gameId || !window.pywebview?.api?.get_game_memories) return;
    try {
        const res = await window.pywebview.api.get_game_memories(gameId);
        if (res && res.success) {
            const mems = Array.isArray(res.memories) ? res.memories : [];
            const enabled = res.game_memory_enabled !== false;
            if (currentGamesData?.profiles?.[gameId]) {
                currentGamesData.profiles[gameId].game_memories = mems;
                currentGamesData.profiles[gameId].game_memory_enabled = enabled;
            }
            if (activeGameId === gameId) {
                const chk = document.getElementById('chk-game-memory-enabled');
                if (chk) chk.checked = enabled;
                renderGameMemoriesList(mems);
            }
        }
    } catch (e) {
        console.error('Failed loading game memories:', e);
    }
}

const GAME_MEMORY_CATEGORIES = [
    { key: 'allegiance', label: 'Allegiance', icon: '🏴' },
    { key: 'npc', label: 'NPC / Crew', icon: '👤' },
    { key: 'preference', label: 'Preference', icon: '⭐' },
    { key: 'playstyle', label: 'Playstyle', icon: '🎮' },
    { key: 'rivalry', label: 'Rivalry', icon: '⚔️' },
    { key: 'lore', label: 'Lore / Stance', icon: '📜' },
    { key: 'asset', label: 'Ship / Asset', icon: '🚀' },
    { key: 'poi', label: 'POI / Temp Location', icon: '📍' },
    { key: 'general', label: 'General', icon: '📝' },
];
const GAME_MEMORY_CAT_ACCORDION_KEY = 'soleneth_memory_cat_accordion_v1';

function _readMemoryCatAccordionState() {
    try {
        const raw = localStorage.getItem(GAME_MEMORY_CAT_ACCORDION_KEY);
        const parsed = raw ? JSON.parse(raw) : {};
        return (parsed && typeof parsed === 'object') ? parsed : {};
    } catch (_) {
        return {};
    }
}

function _writeMemoryCatAccordionState(state) {
    try {
        localStorage.setItem(GAME_MEMORY_CAT_ACCORDION_KEY, JSON.stringify(state || {}));
    } catch (_) {
        // Ignore storage errors
    }
}

function renderGameMemoriesList(memories) {
    const listEl = document.getElementById('game-memories-list');
    const countPill = document.getElementById('game-memory-count-pill');
    const filterInput = document.getElementById('input-filter-game-memories');
    if (!listEl) return;
    const items = Array.isArray(memories) ? memories : [];
    if (countPill) {
        countPill.textContent = `${items.length} / 500`;
    }
    if (!items.length) {
        listEl.innerHTML = `<div style="color: var(--text-muted); font-size: 0.84rem; padding: 12px; border: 1px dashed rgba(255,255,255,0.12); border-radius: 6px; text-align: center;">No game-specific memories saved yet. Add allegiances or preferences above, or let Soleneth archive them automatically at the end of game sessions.</div>`;
        return;
    }

    const q = (filterInput?.value || '').trim().toLowerCase();
    const filtered = q
        ? items.filter((m) => {
            const cat = String(m.category || 'general').toLowerCase();
            const fact = String(m.fact || '').toLowerCase();
            return fact.includes(q) || cat.includes(q);
        })
        : items;

    if (!filtered.length) {
        listEl.innerHTML = `<div style="color: var(--text-muted); font-size: 0.84rem; padding: 12px; border: 1px dashed rgba(255,255,255,0.12); border-radius: 6px; text-align: center;">No memories match your filter.</div>`;
        return;
    }

    const byCat = {};
    filtered.slice().reverse().forEach((m) => {
        const rawCat = String(m.category || 'general').trim().toLowerCase();
        const cat = GAME_MEMORY_CATEGORIES.some((c) => c.key === rawCat) ? rawCat : 'general';
        if (!byCat[cat]) byCat[cat] = [];
        byCat[cat].push(m);
    });

    const catState = _readMemoryCatAccordionState();
    listEl.innerHTML = '';

    GAME_MEMORY_CATEGORIES.forEach((catMeta) => {
        const catItems = byCat[catMeta.key];
        if (!catItems || !catItems.length) return;

        // Sort pinned first within each category
        catItems.sort((a, b) => (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0));

        const sec = document.createElement('div');
        const isOpen = q
            ? true
            : (Object.prototype.hasOwnProperty.call(catState, catMeta.key) ? Boolean(catState[catMeta.key]) : true);
        sec.className = `memory-category-accordion${isOpen ? '' : ' collapsed'}`;
        sec.dataset.memoryCategory = catMeta.key;

        const header = document.createElement('div');
        header.className = 'memory-category-header';
        header.setAttribute('role', 'button');
        header.setAttribute('tabindex', '0');
        header.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
        header.innerHTML = `
            <div style="display: flex; align-items: center; gap: 8px;">
                <span class="memory-category-chevron" aria-hidden="true">▾</span>
                <span style="font-size: 0.82rem; font-weight: 700; letter-spacing: 0.04em; color: var(--text-secondary); text-transform: uppercase;">${catMeta.icon} ${escapeGameHtml(catMeta.label)}</span>
                <span class="badge-count">${catItems.length}</span>
            </div>
        `;

        const body = document.createElement('div');
        body.className = 'memory-category-body';

        const toggleCat = () => {
            const nextOpen = sec.classList.contains('collapsed');
            sec.classList.toggle('collapsed', !nextOpen);
            header.setAttribute('aria-expanded', nextOpen ? 'true' : 'false');
            const st = _readMemoryCatAccordionState();
            st[catMeta.key] = nextOpen;
            _writeMemoryCatAccordionState(st);
        };
        header.addEventListener('click', toggleCat);
        header.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                toggleCat();
            }
        });

        catItems.forEach((m) => {
            const row = document.createElement('div');
            row.style.cssText = 'display:flex; align-items:center; justify-content:space-between; gap:10px; padding:7px 10px; background:rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.08); border-radius:6px;';
            const srcBadge = m.source === 'reflexion' ? 'AUTO' : 'MANUAL';
            const ephBadge = m.ephemeral
                ? `<span style="font-size:0.64rem; padding:1px 5px; border-radius:4px; background:rgba(245,158,11,0.16); color:var(--accent-amber);">TEMP</span>`
                : '';

            const left = document.createElement('div');
            left.style.cssText = 'display:flex; align-items:center; gap:8px; flex:1; min-width:0; flex-wrap:wrap;';
            left.innerHTML = `
                <span style="font-size:0.66rem; opacity:0.65; letter-spacing:0.04em;">${srcBadge}</span>
                ${ephBadge}
                <span style="font-size:0.84rem; color:var(--text-primary); word-break:break-word;">${escapeGameHtml(m.fact || '')}</span>
            `;

            const actions = document.createElement('div');
            actions.style.cssText = 'display:flex; align-items:center; gap:6px; flex-shrink:0;';

            const pinBtn = document.createElement('button');
            pinBtn.type = 'button';
            pinBtn.className = `btn-pin-memory${m.pinned ? ' pinned' : ''}`;
            pinBtn.textContent = '📌';
            pinBtn.title = m.pinned ? 'Unpin (pinned memories are always loaded & protected from pruning)' : 'Pin memory (always load at session start & protect from pruning)';
            pinBtn.onclick = async () => {
                if (!activeGameId || !window.pywebview?.api?.toggle_game_memory_pin) return;
                await window.pywebview.api.toggle_game_memory_pin(activeGameId, m.id);
                await refreshGameMemories(activeGameId);
            };

            const delBtn = document.createElement('button');
            delBtn.type = 'button';
            delBtn.className = 'btn-danger-sm';
            delBtn.style.cssText = 'padding:2px 8px; font-size:0.74rem; flex-shrink:0;';
            delBtn.textContent = '✕';
            delBtn.title = 'Delete memory';
            delBtn.onclick = async () => {
                if (!activeGameId || !window.pywebview?.api?.delete_game_memory) return;
                await window.pywebview.api.delete_game_memory(activeGameId, m.id);
                await refreshGameMemories(activeGameId);
            };

            actions.appendChild(pinBtn);
            actions.appendChild(delBtn);
            row.appendChild(left);
            row.appendChild(actions);
            body.appendChild(row);
        });

        sec.appendChild(header);
        sec.appendChild(body);
        listEl.appendChild(sec);
    });
}

function wireGameMemoriesControls() {
    if (_gameMemoryControlsWired) return;
    _gameMemoryControlsWired = true;
    const addBtn = document.getElementById('btn-add-game-memory');
    const factInput = document.getElementById('input-game-memory-fact');
    const catSelect = document.getElementById('select-game-memory-category');
    const filterInput = document.getElementById('input-filter-game-memories');
    const consolidateBtn = document.getElementById('btn-consolidate-game-memories');
    const clearBtn = document.getElementById('btn-clear-game-memories');
    const enabledChk = document.getElementById('chk-game-memory-enabled');

    if (filterInput) {
        filterInput.addEventListener('input', () => {
            const mems = currentGamesData?.profiles?.[activeGameId]?.game_memories || [];
            renderGameMemoriesList(mems);
        });
    }

    if (consolidateBtn) {
        consolidateBtn.addEventListener('click', async () => {
            if (!activeGameId || !window.pywebview?.api?.consolidate_game_memories) return;
            const origText = consolidateBtn.textContent;
            consolidateBtn.disabled = true;
            consolidateBtn.textContent = 'Cleaning…';
            try {
                const res = await window.pywebview.api.consolidate_game_memories(activeGameId);
                await refreshGameMemories(activeGameId);
                if (res && res.success && window.solenethUI?.showToast) {
                    const removed = Number(res.removed || 0);
                    window.solenethUI.showToast(
                        removed > 0
                            ? `Consolidated memories: ${res.before} → ${res.after} (${removed} merged/pruned)`
                            : `Memories already clean (${res.after} entries)`
                    );
                }
            } catch (err) {
                console.error('consolidate_game_memories error:', err);
            } finally {
                consolidateBtn.disabled = false;
                consolidateBtn.textContent = origText;
            }
        });
    }

    // Wire explicit Edit & Save buttons on Player Goals & Checklists
    const spEditBtn = document.getElementById('btn-edit-game-scratchpad');
    const spSaveBtn = document.getElementById('btn-save-game-scratchpad');
    const spInput = document.getElementById('game-scratchpad-input');
    const spStatus = document.getElementById('scratchpad-save-status');
    if (spEditBtn && spInput) {
        spEditBtn.addEventListener('click', () => {
            spInput.readOnly = false;
            spInput.focus();
            spInput.setSelectionRange(spInput.value.length, spInput.value.length);
            if (spStatus) spStatus.textContent = 'Editing...';
        });
    }
    if (spSaveBtn && spInput) {
        spSaveBtn.addEventListener('click', async () => {
            if (!activeGameId || !window.pywebview?.api?.save_game_scratchpad) return;
            try {
                if (spStatus) spStatus.textContent = 'Saving...';
                const res = await window.pywebview.api.save_game_scratchpad(activeGameId, spInput.value);
                if (res && res.success) {
                    if (currentGamesData?.profiles?.[activeGameId]) {
                        currentGamesData.profiles[activeGameId].scratchpad_raw = spInput.value;
                    }
                    if (spStatus) spStatus.textContent = 'Saved ✓';
                }
            } catch (err) {
                console.error('Failed saving scratchpad:', err);
                if (spStatus) spStatus.textContent = 'Save failed';
            }
        });
    }

    if (enabledChk) {
        enabledChk.addEventListener('change', async () => {
            if (!activeGameId || !window.pywebview?.api?.set_game_memory_enabled) return;
            const enabled = Boolean(enabledChk.checked);
            const res = await window.pywebview.api.set_game_memory_enabled(activeGameId, enabled);
            if (res && res.success && currentGamesData?.profiles?.[activeGameId]) {
                currentGamesData.profiles[activeGameId].game_memory_enabled = enabled;
            }
        });
    }

    const doAdd = async () => {
        if (!activeGameId || !factInput || !window.pywebview?.api?.add_game_memory) return;
        const fact = (factInput.value || '').trim();
        if (!fact) return;
        const cat = catSelect ? catSelect.value : 'preference';
        const res = await window.pywebview.api.add_game_memory(activeGameId, fact, cat);
        if (res && res.success) {
            factInput.value = '';
            await refreshGameMemories(activeGameId);
        }
    };
    if (addBtn) addBtn.addEventListener('click', doAdd);
    if (factInput) {
        factInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                doAdd();
            }
        });
    }
    if (clearBtn) {
        clearBtn.addEventListener('click', async () => {
            if (!activeGameId || !window.pywebview?.api?.clear_game_memories) return;
            await window.pywebview.api.clear_game_memories(activeGameId);
            await refreshGameMemories(activeGameId);
        });
    }
}

function openRenameGameInline() {
    if (!activeGameId || !currentGamesData?.profiles?.[activeGameId]) return;
    const titleEl = document.getElementById('game-active-title');
    const editBtn = document.getElementById('btn-rename-game');
    const inlineWrap = document.getElementById('game-rename-inline');
    const inputEl = document.getElementById('input-rename-game');
    if (!inlineWrap || !inputEl) return;
    const currentName = currentGamesData.profiles[activeGameId].display_name || activeGameId;
    inputEl.value = currentName;
    if (titleEl) titleEl.classList.add('hidden');
    if (editBtn) editBtn.classList.add('hidden');
    inlineWrap.classList.remove('hidden');
    inputEl.focus();
    inputEl.select();
}

function closeRenameGameInline() {
    const titleEl = document.getElementById('game-active-title');
    const editBtn = document.getElementById('btn-rename-game');
    const inlineWrap = document.getElementById('game-rename-inline');
    if (inlineWrap) inlineWrap.classList.add('hidden');
    if (titleEl) titleEl.classList.remove('hidden');
    if (editBtn) editBtn.classList.remove('hidden');
}

async function confirmRenameGame() {
    if (!activeGameId) return;
    const inputEl = document.getElementById('input-rename-game');
    const newName = (inputEl?.value || '').trim();
    if (!newName) {
        if (inputEl) { inputEl.style.borderColor = 'var(--accent-rose)'; inputEl.focus(); }
        return;
    }
    try {
        if (window.pywebview?.api?.rename_game_profile) {
            const res = await window.pywebview.api.rename_game_profile(activeGameId, newName);
            if (res && res.success) {
                if (currentGamesData?.profiles?.[activeGameId]) {
                    currentGamesData.profiles[activeGameId].display_name = res.display_name || newName;
                }
                const titleEl = document.getElementById('game-active-title');
                if (titleEl) titleEl.textContent = res.display_name || newName;
                closeRenameGameInline();
                renderGamesSidebar();
                if (window.solenethUI?.showToast) {
                    window.solenethUI.showToast(`Renamed game to "${res.display_name || newName}".`);
                }
            } else {
                alert((res && res.error) || 'Failed to rename game.');
            }
        }
    } catch (err) {
        console.error("rename_game_profile error:", err);
    }
}

function updateFpsPillUI(isEnabled) {
    const btn = document.getElementById('fps-toggle-btn');
    if (!btn) return;
    if (isEnabled) {
        btn.classList.add('active');
        btn.classList.remove('inactive');
        btn.innerHTML = '<span class="pill-icon">⚡</span><span class="pill-text">FPS: ON</span>';
        btn.setAttribute('aria-pressed', 'true');
    } else {
        btn.classList.add('inactive');
        btn.classList.remove('active');
        btn.innerHTML = '<span class="pill-icon">⚡</span><span class="pill-text">FPS: OFF</span>';
        btn.setAttribute('aria-pressed', 'false');
    }
}
window.updateFpsPillUI = updateFpsPillUI;

function getCurrentlySelectedGameId() {
    if (activeGameId) return activeGameId;
    if (window.activeGameId) return window.activeGameId;
    if (currentGamesData && currentGamesData.active_profile) return currentGamesData.active_profile;
    const activeItem = document.querySelector('.game-item.active') || document.querySelector('.game-list-item.active');
    if (activeItem && activeItem.dataset.gameId) return activeItem.dataset.gameId;
    if (currentGamesData && currentGamesData.profiles) {
        const keys = Object.keys(currentGamesData.profiles);
        if (keys.length > 0) return keys[0];
    }
    return null;
}
window.getCurrentlySelectedGameId = getCurrentlySelectedGameId;

async function handleToggleFpsMonitoring(e) {
    if (e) {
        try { if (typeof e.preventDefault === 'function') e.preventDefault(); } catch (_) {}
        try { if (typeof e.stopPropagation === 'function') e.stopPropagation(); } catch (_) {}
    }

    const fpsBtn = document.getElementById('fps-toggle-btn');
    if (!fpsBtn) return;
    const targetGameId = getCurrentlySelectedGameId();
    if (!targetGameId) return;

    // Detect current visual active state
    const isCurrentlyActive = fpsBtn.classList.contains('active');
    const newState = !isCurrentlyActive;

    // Instant optimistic visual feedback
    updateFpsPillUI(newState);
    if (currentGamesData && currentGamesData.profiles && currentGamesData.profiles[targetGameId]) {
        currentGamesData.profiles[targetGameId].fps_monitoring = newState;
    }

    // Persist via PyWebView bridge
    try {
        if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.toggle_game_fps_monitoring === 'function') {
            const res = await window.pywebview.api.toggle_game_fps_monitoring(targetGameId, newState);
            if (res && res.fps_monitoring !== undefined) {
                const confirmedState = Boolean(res.fps_monitoring);
                if (currentGamesData && currentGamesData.profiles && currentGamesData.profiles[targetGameId]) {
                    currentGamesData.profiles[targetGameId].fps_monitoring = confirmedState;
                }
                updateFpsPillUI(confirmedState);
            }
        }
    } catch (err) {
        console.error("[FPS TOGGLE] Error toggling FPS tracking:", err);
    }
}
window.handleToggleFpsMonitoring = handleToggleFpsMonitoring;

function updateTelemetryPillUI(isEnabled) {
    const btn = document.getElementById('btn-toggle-telemetry');
    if (!btn) return;
    if (isEnabled) {
        btn.classList.add('active');
        btn.classList.remove('inactive');
        btn.innerHTML = '<span class="pill-icon">📡</span><span class="pill-text">TELEMETRY: ON</span>';
        btn.setAttribute('aria-pressed', 'true');
    } else {
        btn.classList.add('inactive');
        btn.classList.remove('active');
        btn.innerHTML = '<span class="pill-icon">📡</span><span class="pill-text">TELEMETRY: OFF</span>';
        btn.setAttribute('aria-pressed', 'false');
    }
}
window.updateTelemetryPillUI = updateTelemetryPillUI;

async function handleToggleTelemetry(e) {
    if (e) {
        try { if (typeof e.preventDefault === 'function') e.preventDefault(); } catch (_) {}
        try { if (typeof e.stopPropagation === 'function') e.stopPropagation(); } catch (_) {}
    }

    const telBtn = document.getElementById('btn-toggle-telemetry');
    if (!telBtn) return;
    const targetGameId = getCurrentlySelectedGameId();
    if (!targetGameId) return;

    const isCurrentlyActive = telBtn.classList.contains('active');
    const newState = !isCurrentlyActive;

    updateTelemetryPillUI(newState);
    if (currentGamesData && currentGamesData.profiles && currentGamesData.profiles[targetGameId]) {
        currentGamesData.profiles[targetGameId].telemetry_enabled = newState;
    }

    try {
        if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.toggle_game_telemetry === 'function') {
            const res = await window.pywebview.api.toggle_game_telemetry(targetGameId, newState);
            if (res && res.telemetry_enabled !== undefined) {
                const confirmedState = Boolean(res.telemetry_enabled);
                if (currentGamesData && currentGamesData.profiles && currentGamesData.profiles[targetGameId]) {
                    currentGamesData.profiles[targetGameId].telemetry_enabled = confirmedState;
                }
                updateTelemetryPillUI(confirmedState);
            }
        }
    } catch (err) {
        console.error("[TELEMETRY TOGGLE] Error toggling game telemetry:", err);
    }
}
window.handleToggleTelemetry = handleToggleTelemetry;

function escapeGameHtml(str) {
    return String(str == null ? '' : str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

async function loadGamesUI() {
    try {
        if (!window.pywebview || !window.pywebview.api) {
            console.warn("pywebview API not available yet");
            return;
        }
        currentGamesData = await window.pywebview.api.get_game_profiles();
        activeGameId = currentGamesData.active_profile; window.activeGameId = activeGameId;
        renderGamesSidebar();
        renderActiveGameDetail();
        startTelemetryPolling();
        refreshRepoUpdateBadge(false);
    } catch (err) {
        console.error("Failed loading games subsystem:", err);
    }
}

function renderGamesSidebar() {
    const listEl = document.getElementById('games-list');
    if (!listEl) return;
    listEl.innerHTML = '';

    const profiles = currentGamesData ? (currentGamesData.profiles || {}) : {};
    const running = currentGamesData ? (currentGamesData.running_status || {}) : {};
    const gameIds = Object.keys(profiles).sort((a, b) => {
        const nameA = (profiles[a]?.display_name || a).toLowerCase();
        const nameB = (profiles[b]?.display_name || b).toLowerCase();
        return nameA.localeCompare(nameB, undefined, { numeric: true });
    });

    if (gameIds.length === 0) {
        listEl.innerHTML = `
            <div style="padding: 16px; color: var(--text-muted); font-size: 0.82rem; text-align: center;">
                No games linked.<br>Click <strong>+ Add</strong> above.
            </div>
        `;
        return;
    }

    // Ensure activeGameId is valid if games exist
    if (!activeGameId || !profiles[activeGameId]) {
        activeGameId = gameIds[0];
    }

    gameIds.forEach(gid => {
        const p = profiles[gid];
        const isOnline = running[gid] || false;

        const item = document.createElement('div');
        item.className = `game-item ${gid === activeGameId ? 'active' : ''}`;
        item.dataset.gameId = gid;
        item.onclick = () => switchActiveGame(gid);

        item.innerHTML = `
            <span class="game-item-name">${escapeGameHtml(p.display_name || gid)}</span>
            <span class="badge-status ${isOnline ? 'badge-online' : 'badge-offline'}">
                ${isOnline ? 'RUNNING' : 'IDLE'}
            </span>
        `;
        listEl.appendChild(item);
    });
}

async function switchActiveGame(gid) {
    if (activeGameId === gid) return;
    activeGameId = gid; window.activeGameId = gid;
    try {
        await window.pywebview.api.set_active_game_profile(gid);
    } catch (e) {
        console.error("Failed switching active game:", e);
    }
    renderGamesSidebar();
    renderActiveGameDetail();
}

function renderActiveGameDetail() {
    const emptyView = document.getElementById('games-empty-view');
    const detailsContent = document.getElementById('game-details-content');
    const banner = document.getElementById('game-active-banner');

    const profiles = currentGamesData ? (currentGamesData.profiles || {}) : {};
    const hasGames = Object.keys(profiles).length > 0 && activeGameId && profiles[activeGameId];

    if (!hasGames) {
        if (emptyView) emptyView.classList.remove('hidden');
        if (detailsContent) detailsContent.classList.add('hidden');
        if (banner) banner.classList.add('hidden');
        return;
    }

    if (emptyView) emptyView.classList.add('hidden');
    if (detailsContent) detailsContent.classList.remove('hidden');
    if (banner) banner.classList.remove('hidden');

    const profile = profiles[activeGameId];
    const isOnline = (currentGamesData.running_status || {})[activeGameId];

    // Banner
    closeRenameGameInline();
    const titleEl = document.getElementById('game-active-title');
    if (titleEl) titleEl.textContent = profile.display_name || activeGameId;
    const setupHelperBtn = document.getElementById('btn-game-setup-helper');
    if (setupHelperBtn) {
        const displayName = profile.display_name || activeGameId;
        setupHelperBtn.classList.remove('hidden');
        setupHelperBtn.textContent = `✨ Setup ${displayName}`;
        setupHelperBtn.title = `Open Setup Helper for ${displayName}`;
        setupHelperBtn.onclick = () => {
            if (window.SolenethGameSetupHelper && typeof window.SolenethGameSetupHelper.open === 'function') {
                window.SolenethGameSetupHelper.open(activeGameId, { mode: 'manual' });
            }
        };
    }
    if (window.SolenethGameSetupHelper && typeof window.SolenethGameSetupHelper.checkAutoOpen === 'function') {
        window.SolenethGameSetupHelper.checkAutoOpen(activeGameId);
    }
    refreshCustomPanelForActiveGame(activeGameId);

    const uiCapsEarly = (currentGamesData?.ui_capabilities || {})[activeGameId] || {};
    const isEDEarly = isEliteDangerousProfile(activeGameId, profile, uiCapsEarly);
    const plotterTabBtn = document.getElementById('btn-game-subtab-plotter');
    if (plotterTabBtn) {
        plotterTabBtn.classList.toggle('hidden', !isEDEarly);
    }
    const eddnSection = document.getElementById('game-eddn-sync-section');
    if (eddnSection) {
        eddnSection.classList.toggle('hidden', !isEDEarly);
    }
    if (!isEDEarly && activeGameSubtab === 'plotter') {
        activeGameSubtab = 'settings';
    }
    switchGameSubtab(activeGameSubtab);

    // Per-Game HUD Preference Selector
    const hudPrefSelect = document.getElementById('select-game-hud-pref');
    if (hudPrefSelect) {
        hudPrefSelect.value = profile.hud_preference || 'default';
        hudPrefSelect.onchange = async (e) => {
            const newPref = e.target.value;
            try {
                if (window.pywebview?.api?.set_game_hud_preference) {
                    const res = await window.pywebview.api.set_game_hud_preference(activeGameId, newPref);
                    if (res && res.success) {
                        profile.hud_preference = res.hud_preference || newPref;
                    }
                }
            } catch (err) {
                console.error("Failed setting game HUD preference:", err);
            }
        };
    }

    const multiCharChk = document.getElementById('chk-game-multiple-characters');
    if (multiCharChk) {
        multiCharChk.checked = Boolean(profile.multiple_main_characters);
    }

    const econChk = document.getElementById('chk-game-economy-mode');
    if (econChk) {
        econChk.checked = Boolean(profile.economy_mode);
        econChk.onchange = async () => {
            if (!activeGameId || !window.pywebview?.api?.set_game_economy_mode) return;
            const enabled = Boolean(econChk.checked);
            try {
                const res = await window.pywebview.api.set_game_economy_mode(activeGameId, enabled);
                if (res && res.success) {
                    const effEcon = res.economy_mode !== undefined ? Boolean(res.economy_mode) : enabled;
                    profile.economy_mode = effEcon;
                    econChk.checked = effEcon;
                }
            } catch (err) {
                console.error("Failed setting game Economy Mode:", err);
            }
        };
    }

    const updateLocalSttNotice = (enabled, nonEnglishBypass) => {
        const noticeEl = document.getElementById('game-local-stt-notice');
        if (!noticeEl) return;
        if (nonEnglishBypass) {
            noticeEl.textContent = '⚠️ Auto-bypassed for non-English language.';
            noticeEl.style.display = 'block';
        } else if (!enabled) {
            noticeEl.textContent = '☁️ Cloud audio active — keybinds route through cloud STT/LLM (higher latency & token cost).';
            noticeEl.style.display = 'block';
        } else {
            noticeEl.textContent = '';
            noticeEl.style.display = 'none';
        }
    };

    const localSttChk = document.getElementById('chk-game-local-stt');
    if (localSttChk) {
        const initialEnabled = (profile.local_stt_enabled !== false);
        localSttChk.checked = initialEnabled;
        updateLocalSttNotice(initialEnabled, Boolean(currentGamesData?.non_english_bypass));
        localSttChk.onchange = async () => {
            if (!activeGameId || !window.pywebview?.api?.set_game_local_stt) return;
            const enabled = Boolean(localSttChk.checked);
            try {
                const res = await window.pywebview.api.set_game_local_stt(activeGameId, enabled);
                if (res && res.success) {
                    profile.local_stt_enabled = enabled;
                    if (currentGamesData) currentGamesData.non_english_bypass = Boolean(res.non_english_bypass);
                    updateLocalSttNotice(enabled, Boolean(res.non_english_bypass));
                }
            } catch (err) {
                console.error("Failed setting game Local Fast-Path STT:", err);
            }
        };
    }

    const callsignInput = document.getElementById('input-game-callsign');
    if (callsignInput) {
        const defaultCallsign = (profile.callsign !== undefined && profile.callsign !== null)
            ? String(profile.callsign)
            : '';
        callsignInput.value = defaultCallsign;
    }

    const indicator = document.getElementById('game-process-indicator');
    if (indicator) {
        indicator.textContent = isOnline ? 'Process Detected' : 'Process Inactive';
        indicator.className = `badge-status ${isOnline ? 'badge-online' : 'badge-offline'}`;
    }

    const gmIndicator = document.getElementById('game-mode-indicator');
    if (gmIndicator) {
        const gmEnabled = Boolean(currentGamesData && currentGamesData.game_mode_enabled);
        gmIndicator.textContent = gmEnabled ? '🎮 Game Mode: ON (Universe Focused)' : '🌐 Open Chat (Macros Standby)';
        gmIndicator.className = `badge-status ${gmEnabled ? 'badge-info' : 'badge-warning'}`;
        gmIndicator.onclick = async () => {
            try {
                const res = await window.pywebview.api.toggle_game_mode();
                if (currentGamesData) {
                    currentGamesData.game_mode_enabled = res.game_mode_enabled;
                }
                renderActiveGameDetail();
            } catch (e) {
                console.error("Failed toggling game mode:", e);
            }
        };
    }

    // Guidance Level Selector
    const guidanceSelect = document.getElementById('select-guidance-level');
    if (guidanceSelect) {
        guidanceSelect.value = profile.guidance_level || 'tactical';
        guidanceSelect.onchange = async (e) => {
            const newLevel = e.target.value;
            try {
                const res = await window.pywebview.api.set_guidance_level(activeGameId, newLevel);
                if (res && res.success) {
                    profile.guidance_level = newLevel;
                }
            } catch (err) {
                console.error("Failed setting guidance level:", err);
            }
        };
    }

    // Navigation Mode Selector
    const navSelect = document.getElementById('select-navigation-mode');

    // FPS Monitoring Pill UI Sync & Click Handler
    const fpsBtn = document.getElementById('fps-toggle-btn');
    if (fpsBtn) {
        const isFpsEnabled = profile.fps_monitoring !== false;
        updateFpsPillUI(isFpsEnabled);
        fpsBtn.onclick = handleToggleFpsMonitoring;
    }

    // Telemetry Co-Pilot Pill UI Sync & Click Handler
    const telBtn = document.getElementById('btn-toggle-telemetry');
    if (telBtn) {
        const isTelemetryEnabled = Boolean(profile.telemetry_enabled);
        updateTelemetryPillUI(isTelemetryEnabled);
        telBtn.onclick = handleToggleTelemetry;
    }
    if (navSelect) {
        navSelect.value = profile.navigation_mode || profile.default_navigation_mode || 'controller';
        if (!profile.navigation_mode && window.pywebview?.api?.get_navigation_mode && activeGameId) {
            window.pywebview.api.get_navigation_mode(activeGameId).then((r) => {
                if (r && r.success && r.navigation_mode) navSelect.value = r.navigation_mode;
            }).catch(() => {});
        }
        navSelect.onchange = async (e) => {
            const newMode = e.target.value;
            try {
                const res = await window.pywebview.api.set_navigation_mode(activeGameId, newMode);
                if (res && res.success) {
                    profile.navigation_mode = newMode;
                }
            } catch (err) {
                console.error("Failed setting navigation mode:", err);
            }
        };
    }

    // Input Safety Mode (Autonomous vs Spotter-Only Anti-Cheat Safe)
    const inputModeSelect = document.getElementById('select-game-input-mode');
    if (inputModeSelect) {
        inputModeSelect.value = profile.input_mode || 'autonomous';
        inputModeSelect.onchange = async (e) => {
            const newMode = e.target.value;
            try {
                if (window.pywebview?.api?.set_game_input_mode) {
                    const res = await window.pywebview.api.set_game_input_mode(activeGameId, newMode);
                    if (res && res.success) {
                        profile.input_mode = newMode;
                        if (newMode === 'spotter_only' && navSelect) {
                            profile.navigation_mode = 'co_pilot_spotter';
                            navSelect.value = 'co_pilot_spotter';
                        }
                    }
                }
            } catch (err) {
                console.error("Failed setting input safety mode:", err);
            }
        };
    }

    // 3rd-Party Co-Pilot Quiet / Alert Suppression List
    const suppressInput = document.getElementById('input-game-suppress-alerts');
    if (suppressInput) {
        const list = Array.isArray(profile.suppress_alerts_when_running)
            ? profile.suppress_alerts_when_running
            : [];
        suppressInput.value = list.join(', ');
    }

    // Check Admin / UIPI elevation status for the selected game
    refreshGameElevationWarning(activeGameId);

    // 3rd-Party Companion Apps List (render cached first, then refresh live running status)
    renderCompanionAppsList(Array.isArray(profile.companion_apps) ? profile.companion_apps : []);
    refreshCompanionAppsStatus(activeGameId);

    // Tier 2 Community Python Extensions (SHA-256 Opt-In)
    refreshGameExtensions();

    // Per-Game Cross-Session Memory (Sub-Tab 4)
    const memEnabledChk = document.getElementById('chk-game-memory-enabled');
    if (memEnabledChk) {
        memEnabledChk.checked = profile.game_memory_enabled !== false;
    }
    renderGameMemoriesList(Array.isArray(profile.game_memories) ? profile.game_memories : []);
    wireGameMemoriesControls();
    refreshModuleProfileToggles(activeGameId);

    // Keybinds Tables (with live filter + count badge)
    renderKeybindsTable(profile);
    renderThirdPartyKeybindsTable(profile);

    // Co-Pilot Vibe & Custom Free-Text Personality
    const vibeSelect = document.getElementById('select-game-copilot-vibe');
    const personaArea = document.getElementById('textarea-game-copilot-personality');
    const vibeStatus = document.getElementById('copilot-vibe-save-status');
    if (vibeSelect) vibeSelect.value = profile.copilot_vibe || 'witty';
    if (personaArea) personaArea.value = profile.copilot_personality || '';
    if (vibeStatus) vibeStatus.textContent = '';

    // Character Roster (mutually exclusive override of single Co-Pilot Vibe)
    loadCharacterRoster(activeGameId);

    // Per-Game Action Confirmations
    const confLvl = (profile.confirmation_level || 'verbose').toLowerCase();
    const confRadio = document.querySelector(`input[name="gameConfirmationLevel"][value="${confLvl}"]`) || document.getElementById('radio-game-conf-verbose');
    if (confRadio) confRadio.checked = true;
    const confStatus = document.getElementById('confirmation-level-save-status');
    if (confStatus) confStatus.textContent = '';

    // Per-Game Response Length (Concise / Balanced / Detailed)
    const respLen = (profile.response_length || 'balanced').toLowerCase();
    const respRadio = document.querySelector(`input[name="gameResponseLength"][value="${respLen}"]`) || document.getElementById('radio-game-resplen-balanced');
    if (respRadio) respRadio.checked = true;
    const respStatus = document.getElementById('response-length-save-status');
    if (respStatus) respStatus.textContent = '';

    // Refresh STT Lexicon & Per-Game VR HUD / HUD Settings if currently viewing those sub-tabs
    refreshGameSttLexicon(activeGameId);
    refreshGameVrTab(activeGameId);
    refreshGameHudTabSettings(activeGameId);

    // Companion Chit-Chat Controls
    const ccFreq = document.getElementById('select-game-chitchat-freq');
    const ccProfanity = document.getElementById('chk-game-chitchat-profanity');
    const ccEmotive = document.getElementById('chk-game-chitchat-emotive');
    const ccJokes = document.getElementById('chk-game-chitchat-jokes');
    const ccFacts = document.getElementById('chk-game-chitchat-facts');
    const ccRelevant = document.getElementById('chk-game-chitchat-relevant');
    const ccPopCulture = document.getElementById('chk-game-chitchat-pop-culture');
    const ccWebDisc = document.getElementById('chk-game-chitchat-web-discovery');
    const ccChatLocal = document.getElementById('chk-game-chat-local');
    const ccChatSystem = document.getElementById('chk-game-chat-system');
    const ccChatNpc = document.getElementById('chk-game-chat-npc');
    const ccShipScan = document.getElementById('chk-game-ship-scan');
    const ccChatSquad = document.getElementById('chk-game-chat-squadron');
    const ccChatPlayer = document.getElementById('chk-game-chat-player');
    const ccChatTranslate = document.getElementById('chk-game-chat-translate');
    const ccStatus = document.getElementById('chitchat-save-status');
    if (ccFreq) ccFreq.value = profile.chitchat_frequency || 'off';
    if (ccProfanity) ccProfanity.checked = Boolean(profile.chitchat_allow_profanity);
    if (ccEmotive) ccEmotive.checked = Boolean(profile.chitchat_emotive_voice);
    if (ccJokes) ccJokes.checked = Boolean(profile.chitchat_topic_jokes);
    if (ccFacts) ccFacts.checked = profile.chitchat_topic_facts !== false;
    if (ccRelevant) ccRelevant.checked = profile.chitchat_topic_relevant !== false;
    if (ccPopCulture) ccPopCulture.checked = Boolean(profile.chitchat_topic_pop_culture);
    if (ccWebDisc) ccWebDisc.checked = profile.chitchat_topic_web_discovery !== false;
    if (ccChatLocal) ccChatLocal.checked = Boolean(profile.chitchat_chat_local);
    if (ccChatSystem) ccChatSystem.checked = Boolean(profile.chitchat_chat_system);
    if (ccChatNpc) ccChatNpc.checked = Boolean(profile.chitchat_chat_npc);
    if (ccShipScan) ccShipScan.checked = Boolean(profile.chitchat_ship_scan);
    if (ccChatSquad) ccChatSquad.checked = profile.chitchat_chat_squadron !== false;
    if (ccChatPlayer) ccChatPlayer.checked = profile.chitchat_chat_player !== false;
    if (ccChatTranslate) ccChatTranslate.checked = profile.chitchat_chat_translate !== false;
    if (ccStatus) ccStatus.textContent = '';

    // Apply per-game module UI capabilities so game-specific controls (e.g. Chat Window / Ship Scan)
    // never bleed into unrelated games like Crimson Desert, and mount any custom game panel.html.
    const uiCaps = (currentGamesData?.ui_capabilities || {})[activeGameId] || {};
    const chatChannels = Array.isArray(uiCaps.chat_window) ? uiCaps.chat_window : [];
    const targetScanCap = uiCaps.target_scan && typeof uiCaps.target_scan === 'object' ? uiCaps.target_scan : { enabled: false };
    const chatRow = document.getElementById('game-chat-window-row');
    if (chatRow) {
        const showAnyChat = chatChannels.length > 0 || Boolean(targetScanCap.enabled);
        chatRow.style.display = showAnyChat ? 'flex' : 'none';
        chatRow.querySelectorAll('[data-chat-channel]').forEach((lbl) => {
            const ch = lbl.getAttribute('data-chat-channel') || '';
            lbl.style.display = chatChannels.includes(ch) ? '' : 'none';
        });
        const scanLbl = document.getElementById('lbl-game-ship-scan');
        const scanText = document.getElementById('lbl-game-ship-scan-text');
        if (scanLbl) {
            scanLbl.style.display = targetScanCap.enabled ? '' : 'none';
            if (targetScanCap.tooltip) scanLbl.title = targetScanCap.tooltip;
        }
        if (scanText && targetScanCap.enabled) {
            scanText.textContent = `${targetScanCap.icon || '🎯'} ${targetScanCap.label || 'Target Scan'}`;
        }
    }
    // Custom panel is rendered exclusively inside the sandboxed <iframe> host (#game-sandboxed-panel-container)

    // Event Triggers (When / If -> Then) Table
    refreshGameTriggersTable(activeGameId);

    // Special Instructions (game-specific setup notes from profile or module default)
    refreshGameSpecialInstructions(activeGameId);

    // Custom Visual & Multi-Step Macros Table
    refreshGameMacrosTable(activeGameId, profile);

    // Points of Interest & Saved Locations Table + Game Bookmarks + Module POI Extension Slot
    refreshGamePoisTable(activeGameId);
    refreshGameBookmarksSection(activeGameId);
    refreshModulePoiExtraSection(activeGameId);

    // Declarative Module Callouts Row (populated dynamically from active extension)
    loadModuleCalloutToggles(activeGameId);

    // Scratchpad
    const pad = document.getElementById('game-scratchpad-input');
    if (pad) {
        pad.value = profile.scratchpad_raw || '';
    }

    // Co-Pilot Intel & Log
    renderCopilotLog(profile.copilot_log || []);

    // Elite Dangerous EDDN Sync, Ambient Radio, Carrier Rosters & Plotter (strictly isolated to Elite Dangerous)
    const isEDProfile = isEliteDangerousProfile(activeGameId, profile, uiCaps);
    const ambientRow = document.getElementById('game-ambient-radio-row');
    if (ambientRow) ambientRow.classList.toggle('hidden', !isEDProfile);
    const carrierRostersSec = document.getElementById('ed-carrier-rosters-section');
    if (carrierRostersSec) carrierRostersSec.classList.toggle('hidden', !isEDProfile);
    const shipRosterTitle = document.getElementById('roster-title-characters');
    if (shipRosterTitle) {
        shipRosterTitle.textContent = isEDProfile ? '🎙️ SHIP CREW ROSTER' : '🎙️ CHARACTER ROSTER';
    }
    if (isEDProfile) {
        loadAmbientRadioSettings(activeGameId);
        loadCarrierRoster(activeGameId, 'fleet_carrier');
        loadCarrierRoster(activeGameId, 'squadron_carrier');
        refreshEdEddnStatus(activeGameId);
        if (activeGameSubtab === 'plotter') {
            refreshEdPlotterState();
        }
    }
    loadShipPetSettings(activeGameId);
}

let currentGameMacrosMap = {};

function renderKeybindsTable(profile) {
    const tbody = document.getElementById('tbody-game-binds');
    const countBadge = document.getElementById('badge-keybinds-count');
    const filterInput = document.getElementById('input-filter-keybinds');
    if (!tbody) return;

    tbody.innerHTML = '';
    const keybinds = (profile && profile.keybinds) ? profile.keybinds : {};
    const allPhrases = Object.keys(keybinds);
    if (countBadge) countBadge.textContent = String(allPhrases.length);

    const q = (filterInput && filterInput.value ? filterInput.value : '').trim().toLowerCase();
    const phrases = q
        ? allPhrases.filter(ph => {
            const b = keybinds[ph] || {};
            return ph.toLowerCase().includes(q)
                || String(b.key || '').toLowerCase().includes(q)
                || String(b.description || '').toLowerCase().includes(q);
        })
        : allPhrases;

    if (phrases.length === 0) {
        tbody.innerHTML = `<tr><td colspan="5" style="text-align: center; color: var(--text-muted); padding: 20px;">${allPhrases.length === 0 ? 'No keybinds configured yet. Click <strong>+ Add Keybind</strong> or <strong>Scan / Sync</strong>.' : 'No keybinds match your filter.'}</td></tr>`;
        return;
    }

    phrases.forEach(phrase => {
        const bind = keybinds[phrase];
        const tr = document.createElement('tr');

        const modsText = (bind.modifiers && bind.modifiers.length > 0) ? bind.modifiers.join(' + ').toUpperCase() : 'None';
        const keyText = (bind.key || '').toUpperCase();

        tr.innerHTML = `
            <td><strong>"${escapeGameHtml(phrase)}"</strong></td>
            <td><code>${escapeGameHtml(modsText)}</code></td>
            <td><code>${escapeGameHtml(keyText)}</code></td>
            <td>${escapeGameHtml(bind.description || '')}</td>
            <td class="macro-actions-cell"></td>
        `;
        const actionsCell = tr.querySelector('.macro-actions-cell');
        if (actionsCell) {
            const testBtn = document.createElement('button');
            testBtn.type = 'button';
            testBtn.className = 'btn-secondary-sm';
            testBtn.textContent = 'Test';
            testBtn.onclick = () => testMacro(phrase);

            const delBtn = document.createElement('button');
            delBtn.type = 'button';
            delBtn.className = 'btn-danger-sm';
            delBtn.style.marginLeft = '4px';
            delBtn.textContent = 'Delete';
            delBtn.onclick = () => deleteMacro(phrase);

            actionsCell.appendChild(testBtn);
            actionsCell.appendChild(delBtn);
        }
        tbody.appendChild(tr);
    });
}

function renderThirdPartyKeybindsTable(profile) {
    const tbody = document.getElementById('tbody-third-party-binds');
    const countBadge = document.getElementById('badge-third-party-keybinds-count');
    const filterInput = document.getElementById('input-filter-third-party-keybinds');
    if (!tbody) return;

    tbody.innerHTML = '';
    const tpBinds = (profile && profile.third_party_keybinds) ? profile.third_party_keybinds : {};
    const allPhrases = Object.keys(tpBinds);
    if (countBadge) countBadge.textContent = String(allPhrases.length);

    const q = (filterInput && filterInput.value ? filterInput.value : '').trim().toLowerCase();
    const phrases = q
        ? allPhrases.filter(ph => {
            const b = tpBinds[ph] || {};
            return ph.toLowerCase().includes(q)
                || String(b.app || 'Global').toLowerCase().includes(q)
                || String(b.key || '').toLowerCase().includes(q)
                || String(b.description || '').toLowerCase().includes(q);
        })
        : allPhrases;

    if (phrases.length === 0) {
        tbody.innerHTML = `<tr><td colspan="6" style="text-align: center; color: var(--text-muted); padding: 20px;">${allPhrases.length === 0 ? 'No 3rd-party keybinds configured yet. Click <strong>📸 Screen Capture Keybinds</strong> or <strong>+ Add Keybind</strong>.' : 'No 3rd-party keybinds match your filter.'}</td></tr>`;
        return;
    }

    phrases.forEach(phrase => {
        const bind = tpBinds[phrase] || {};
        const tr = document.createElement('tr');

        const appLabel = String(bind.app || 'Global').trim() || 'Global';
        const modsText = (bind.modifiers && bind.modifiers.length > 0) ? bind.modifiers.join(' + ').toUpperCase() : 'None';
        const keyText = (bind.key || '').toUpperCase();

        tr.innerHTML = `
            <td><strong>"${escapeGameHtml(phrase)}"</strong></td>
            <td><span class="badge-status" style="font-size: 0.7rem; padding: 2px 7px;">${escapeGameHtml(appLabel)}</span></td>
            <td><code>${escapeGameHtml(modsText)}</code></td>
            <td><code>${escapeGameHtml(keyText)}</code></td>
            <td>${escapeGameHtml(bind.description || '')}</td>
            <td class="macro-actions-cell"></td>
        `;
        const actionsCell = tr.querySelector('.macro-actions-cell');
        if (actionsCell) {
            const testBtn = document.createElement('button');
            testBtn.type = 'button';
            testBtn.className = 'btn-secondary-sm';
            testBtn.textContent = 'Test';
            testBtn.onclick = () => testMacro(phrase);

            const delBtn = document.createElement('button');
            delBtn.type = 'button';
            delBtn.className = 'btn-danger-sm';
            delBtn.style.marginLeft = '4px';
            delBtn.textContent = 'Delete';
            delBtn.onclick = () => deleteThirdPartyKeybind(phrase);

            actionsCell.appendChild(testBtn);
            actionsCell.appendChild(delBtn);
        }
        tbody.appendChild(tr);
    });
}

function summarizeMacroSteps(steps) {
    if (!Array.isArray(steps) || steps.length === 0) return '0 steps';
    const labels = steps.slice(0, 3).map(s => {
        if (!s || typeof s !== 'object') return 'step';
        const act = String(s.action || 'press').toLowerCase();
        if (act === 'vision_click') return `👁 Click "${s.target || 'UI'}"`;
        if (act === 'press') return `⌨ ${String(s.key || '').toUpperCase()}${(s.repeat && s.repeat > 1) ? ` ×${s.repeat}` : ''}`;
        if (act === 'trigger_bind') return `🔗 ${s.phrase || s.bind || 'bind'}${(s.repeat && s.repeat > 1) ? ` ×${s.repeat}` : ''}`;
        if (act === 'wait') return `⏱ ${s.delay_ms || 0}ms`;
        if (act === 'paste' || act === 'type') return `📝 ${act}`;
        return act;
    });
    const extra = steps.length > 3 ? ` +${steps.length - 3} more` : '';
    return `${steps.length} step${steps.length === 1 ? '' : 's'}: ${labels.join(' → ')}${extra}`;
}

async function refreshGameMacrosTable(gameId, profile) {
    let macros = (profile && profile.sequences) ? { ...profile.sequences } : {};
    try {
        if (window.pywebview?.api?.get_game_macros && gameId) {
            const res = await window.pywebview.api.get_game_macros(gameId);
            if (res && res.success && res.macros) {
                macros = res.macros;
            }
        }
    } catch (e) {
        console.error("get_game_macros error:", e);
    }
    currentGameMacrosMap = macros;
    renderGameMacrosTable(macros);
}

function renderGameMacrosTable(macros) {
    const tbody = document.getElementById('tbody-game-macros');
    const badge = document.getElementById('badge-macros-count');
    if (!tbody) return;

    tbody.innerHTML = '';
    const names = Object.keys(macros || {});
    if (badge) badge.textContent = String(names.length);

    if (names.length === 0) {
        tbody.innerHTML = `<tr><td colspan="4" style="text-align: center; color: var(--text-muted); padding: 20px;">No custom macros yet. Click <strong>+ Add Macro</strong> or ask Soleneth by voice to create one.</td></tr>`;
        return;
    }

    names.forEach(name => {
        const m = macros[name] || {};
        const tr = document.createElement('tr');
        const aliases = Array.isArray(m.aliases) && m.aliases.length > 0
            ? `<div style="font-size: 0.72rem; color: var(--text-dim); margin-top: 2px;">Aliases: ${m.aliases.map(a => `"${escapeGameHtml(a)}"`).join(', ')}</div>`
            : '';
        const cond = m.condition
            ? `<span class="badge-status badge-info" style="font-size: 0.65rem; margin-left: 6px;">${escapeGameHtml(m.condition)}</span>`
            : '';
        const srcTag = m.source === 'module_default'
            ? `<span style="font-size: 0.65rem; color: var(--text-dim); margin-left: 6px;">(Module)</span>`
            : '';

        tr.innerHTML = `
            <td><strong>"${escapeGameHtml(name)}"</strong>${srcTag}${cond}</td>
            <td>
                <div>${escapeGameHtml(m.description || '')}</div>
                ${aliases}
            </td>
            <td style="font-size: 0.78rem; color: var(--text-muted);">${escapeGameHtml(summarizeMacroSteps(m.steps))}</td>
            <td class="custom-macro-actions-cell"></td>
        `;
        const actionsCell = tr.querySelector('.custom-macro-actions-cell');
        if (actionsCell) {
            const testBtn = document.createElement('button');
            testBtn.type = 'button';
            testBtn.className = 'btn-secondary-sm';
            testBtn.textContent = 'Test';
            testBtn.onclick = () => testMacro(name);

            const editBtn = document.createElement('button');
            editBtn.type = 'button';
            editBtn.className = 'btn-secondary-sm';
            editBtn.style.marginLeft = '4px';
            editBtn.textContent = 'Edit';
            editBtn.onclick = () => openMacroModal(name, m);

            const delBtn = document.createElement('button');
            delBtn.type = 'button';
            delBtn.className = 'btn-danger-sm';
            delBtn.style.marginLeft = '4px';
            delBtn.textContent = 'Delete';
            delBtn.onclick = () => deleteGameMacro(name);

            actionsCell.appendChild(testBtn);
            actionsCell.appendChild(editBtn);
            actionsCell.appendChild(delBtn);
        }
        tbody.appendChild(tr);
    });
}

function openMacroModal(existingName = '', existingDef = null) {
    if (!activeGameId) {
        alert("Please select a game profile first.");
        return;
    }
    const modal = document.getElementById('modal-edit-macro');
    if (!modal) return;

    const titleEl = document.getElementById('modal-edit-macro-title');
    const oldEl = document.getElementById('input-macro-old-name');
    const nameEl = document.getElementById('input-macro-name');
    const aliasEl = document.getElementById('input-macro-aliases');
    const descEl = document.getElementById('input-macro-desc');
    const condEl = document.getElementById('input-macro-condition');
    const ackEl = document.getElementById('input-macro-ack');
    const stepsEl = document.getElementById('textarea-macro-steps');
    const aiEl = document.getElementById('input-macro-ai-prompt');
    const shotChk = document.getElementById('chk-macro-ai-screenshot');
    const errEl = document.getElementById('macro-steps-error');

    if (errEl) { errEl.style.display = 'none'; errEl.textContent = ''; }
    if (aiEl) aiEl.value = '';
    if (shotChk) {
        const isRunning = Boolean(currentGamesData?.running_status?.[activeGameId]);
        shotChk.checked = isRunning;
    }

    const isEdit = Boolean(existingName && existingDef);
    if (titleEl) titleEl.textContent = isEdit ? `Edit Macro: ${existingName}` : 'Add Custom Macro';
    if (oldEl) oldEl.value = isEdit ? existingName : '';
    if (nameEl) { nameEl.value = isEdit ? existingName : ''; nameEl.style.borderColor = ''; }
    if (aliasEl) aliasEl.value = isEdit && Array.isArray(existingDef.aliases) ? existingDef.aliases.join(', ') : '';
    if (descEl) descEl.value = isEdit ? (existingDef.description || '') : '';
    if (condEl) condEl.value = isEdit ? (existingDef.condition || '') : '';
    if (ackEl) ackEl.value = isEdit ? (existingDef.ack || '') : '';
    if (stepsEl) {
        const defaultSteps = isEdit && Array.isArray(existingDef.steps)
            ? existingDef.steps
            : [{ action: "vision_click", target: "Target button label", button: "left", hold_ms: 100, abort_if_not_found: true, delay_ms: 200 }];
        stepsEl.value = JSON.stringify(defaultSteps, null, 2);
    }

    modal.classList.remove('hidden');
    if (nameEl) nameEl.focus();
}

function closeMacroModal() {
    const modal = document.getElementById('modal-edit-macro');
    if (modal) modal.classList.add('hidden');
}

function insertMacroStepSnippet(kind) {
    const stepsEl = document.getElementById('textarea-macro-steps');
    if (!stepsEl) return;
    const snippets = {
        vision_click: { action: "vision_click", target: "Button label on screen", button: "left", hold_ms: 100, abort_if_not_found: true, delay_ms: 200 },
        press: { action: "press", key: "x", modifiers: [], hold_ms: 80, repeat: 5, interval_ms: 20, delay_ms: 100 },
        trigger_bind: { action: "trigger_bind", phrase: "divert power to engines", repeat: 1, interval_ms: 50, delay_ms: 100 },
        wait: { action: "wait", delay_ms: 500 },
        paste: { action: "paste", text: "Text to paste", delay_ms: 150 },
    };
    const snippet = snippets[kind];
    if (!snippet) return;
    let arr = [];
    try {
        const parsed = JSON.parse(stepsEl.value || '[]');
        if (Array.isArray(parsed)) arr = parsed;
    } catch (_) {
        arr = [];
    }
    arr.push(snippet);
    stepsEl.value = JSON.stringify(arr, null, 2);
}

async function handleGenerateMacroSteps() {
    const aiInput = document.getElementById('input-macro-ai-prompt');
    const shotChk = document.getElementById('chk-macro-ai-screenshot');
    const btn = document.getElementById('btn-generate-macro-steps');
    const statusEl = document.getElementById('macro-ai-status');
    const instruction = (aiInput?.value || '').trim();
    const includeScreenshot = Boolean(shotChk && shotChk.checked);
    if (!instruction) {
        if (aiInput) aiInput.focus();
        return;
    }
    if (btn) { btn.disabled = true; btn.textContent = 'Generating...'; }
    if (statusEl) {
        statusEl.textContent = includeScreenshot
            ? 'Capturing live game screen & drafting macro steps...'
            : 'Soleneth is drafting your macro steps...';
    }

    try {
        const res = await window.pywebview.api.generate_game_macro_from_text(activeGameId, instruction, includeScreenshot);
        if (res && res.success && res.macro) {
            const m = res.macro;
            const nameEl = document.getElementById('input-macro-name');
            const aliasEl = document.getElementById('input-macro-aliases');
            const descEl = document.getElementById('input-macro-desc');
            const condEl = document.getElementById('input-macro-condition');
            const ackEl = document.getElementById('input-macro-ack');
            const stepsEl = document.getElementById('textarea-macro-steps');

            if (nameEl && m.name && !nameEl.value.trim()) nameEl.value = m.name;
            if (aliasEl && Array.isArray(m.aliases)) aliasEl.value = m.aliases.join(', ');
            if (descEl && m.description) descEl.value = m.description;
            if (condEl && m.condition !== undefined) condEl.value = m.condition || '';
            if (ackEl && m.ack) ackEl.value = m.ack;
            if (stepsEl && Array.isArray(m.steps)) stepsEl.value = JSON.stringify(m.steps, null, 2);
            if (statusEl) {
                statusEl.textContent = res.used_screenshot
                    ? 'Draft ready (analyzed live game screenshot)! Review or tweak below, then click Save Macro.'
                    : 'Draft ready! Review or edit the steps below, then click Save Macro.';
            }
        } else {
            if (statusEl) statusEl.textContent = (res && res.error) || 'Could not generate macro steps.';
        }
    } catch (e) {
        console.error("generate_game_macro_from_text error:", e);
        if (statusEl) statusEl.textContent = 'Error generating macro steps.';
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = '✨ Generate'; }
    }
}

async function handleConfirmSaveMacro() {
    const oldName = (document.getElementById('input-macro-old-name')?.value || '').trim();
    const nameEl = document.getElementById('input-macro-name');
    const aliasEl = document.getElementById('input-macro-aliases');
    const descEl = document.getElementById('input-macro-desc');
    const condEl = document.getElementById('input-macro-condition');
    const ackEl = document.getElementById('input-macro-ack');
    const stepsEl = document.getElementById('textarea-macro-steps');
    const errEl = document.getElementById('macro-steps-error');

    const name = (nameEl?.value || '').trim();
    if (!name) {
        if (nameEl) { nameEl.style.borderColor = 'var(--accent-rose)'; nameEl.focus(); }
        return;
    }

    let parsedSteps = null;
    try {
        parsedSteps = JSON.parse(stepsEl?.value || '[]');
        if (!Array.isArray(parsedSteps) || parsedSteps.length === 0) {
            throw new Error('Steps must be a non-empty JSON array.');
        }
        if (errEl) errEl.style.display = 'none';
    } catch (parseErr) {
        if (errEl) {
            errEl.textContent = `Invalid steps JSON: ${parseErr.message}`;
            errEl.style.display = 'block';
        }
        return;
    }

    const aliases = (aliasEl?.value || '').split(',').map(s => s.trim().toLowerCase()).filter(Boolean);
    const desc = (descEl?.value || '').trim() || name;
    const condition = (condEl?.value || '').trim();
    const ack = (ackEl?.value || '').trim();

    try {
        const res = await window.pywebview.api.save_game_macro(
            activeGameId, name, parsedSteps, desc, condition, ack, aliases, oldName
        );
        if (res && res.success) {
            currentGameMacrosMap = res.macros || {};
            if (currentGamesData?.profiles?.[activeGameId]) {
                currentGamesData.profiles[activeGameId].sequences = res.macros || {};
            }
            closeMacroModal();
            renderGameMacrosTable(currentGameMacrosMap);
        } else if (errEl) {
            errEl.textContent = (res && res.error) || 'Failed to save macro.';
            errEl.style.display = 'block';
        }
    } catch (e) {
        console.error("save_game_macro error:", e);
    }
}

async function deleteGameMacro(name) {
    if (!activeGameId || !name) return;
    if (!confirm(`Delete custom macro "${name}"?`)) return;
    try {
        const res = await window.pywebview.api.delete_game_macro(activeGameId, name);
        if (res && res.success) {
            currentGameMacrosMap = res.macros || {};
            renderGameMacrosTable(currentGameMacrosMap);
        }
    } catch (e) {
        console.error("delete_game_macro error:", e);
    }
}

async function refreshGamePoisTable(gameId) {
    if (!gameId || !window.pywebview?.api?.get_game_pois) return;
    try {
        const res = await window.pywebview.api.get_game_pois(gameId);
        if (res && res.success && Array.isArray(res.pois)) {
            currentGamePoisList = res.pois;
            renderGamePoisTable(res.pois);
        }
    } catch (e) {
        console.error("get_game_pois error:", e);
    }
}

function renderGamePoisTable(pois) {
    const tbody = document.getElementById('tbody-game-pois');
    if (!tbody) return;

    const list = Array.isArray(pois) ? pois : [];
    currentGamePoisList = list;

    tbody.innerHTML = '';
    if (list.length === 0) {
        tbody.innerHTML = `<tr><td colspan="4" style="text-align: center; color: var(--text-muted); padding: 20px;">No POIs or mobile assets tracked yet. Click <strong>+ Add POI</strong> or say <em>"Soleneth, remember that [Name] is in [System]"</em>.</td></tr>`;
        return;
    }

    list.forEach(poi => {
        const tr = document.createElement('tr');
        const callsignTag = poi.callsign
            ? ` <span style="font-size: 0.72rem; color: var(--text-dim);">(${escapeGameHtml(poi.callsign)})</span>`
            : '';
        const srcBadge = poi.is_live && poi.source === 'telemetry'
            ? `<span class="badge-status badge-online" style="font-size: 0.62rem; margin-left: 6px;">LIVE</span>`
            : (poi.source === 'voice'
                ? `<span class="badge-status badge-info" style="font-size: 0.62rem; margin-left: 6px;">VOICE</span>`
                : `<span class="badge-status badge-offline" style="font-size: 0.62rem; margin-left: 6px;">SAVED</span>`);
        const aliasesText = Array.isArray(poi.aliases) && poi.aliases.length > 0
            ? poi.aliases.map(a => `<code>${escapeGameHtml(a)}</code>`).join(' ')
            : '<span style="color: var(--text-dim); font-size: 0.76rem;">—</span>';
        const notesLine = poi.notes
            ? `<div style="font-size: 0.72rem; color: var(--text-muted); margin-top: 2px;">${escapeGameHtml(poi.notes)}</div>`
            : '';

        tr.innerHTML = `
            <td><strong>${escapeGameHtml(poi.name || poi.id || '')}</strong>${callsignTag}${srcBadge}${notesLine}</td>
            <td><code>${escapeGameHtml(poi.system || '')}</code></td>
            <td>${aliasesText}</td>
            <td class="poi-actions-cell"></td>
        `;
        const actionsCell = tr.querySelector('.poi-actions-cell');
        if (actionsCell) {
            const editBtn = document.createElement('button');
            editBtn.type = 'button';
            editBtn.className = 'btn-secondary-sm';
            editBtn.textContent = 'Edit';
            editBtn.onclick = () => openPoiModal(poi);
            actionsCell.appendChild(editBtn);

            if (poi.saved_id || !poi.is_live) {
                const delBtn = document.createElement('button');
                delBtn.type = 'button';
                delBtn.className = 'btn-danger-sm';
                delBtn.style.marginLeft = '4px';
                delBtn.textContent = 'Delete';
                delBtn.onclick = () => deleteGamePoi(poi.saved_id || poi.id, poi.name || poi.id);
                actionsCell.appendChild(delBtn);
            }
        }
        tbody.appendChild(tr);
    });
}

function openPoiModal(existingPoi = null) {
    if (!activeGameId) {
        alert("Please select a game profile first.");
        return;
    }
    const modal = document.getElementById('modal-edit-poi');
    if (!modal) return;
    const titleEl = document.getElementById('modal-edit-poi-title');
    const idEl = document.getElementById('input-poi-id');
    const nameEl = document.getElementById('input-poi-name');
    const callsignEl = document.getElementById('input-poi-callsign');
    const locEl = document.getElementById('input-poi-location');
    const aliasesEl = document.getElementById('input-poi-aliases');
    const notesEl = document.getElementById('input-poi-notes');
    const errEl = document.getElementById('poi-modal-error');

    if (errEl) { errEl.style.display = 'none'; errEl.textContent = ''; }
    const isEdit = Boolean(existingPoi);
    if (titleEl) titleEl.textContent = isEdit ? `Edit POI: ${existingPoi.name || existingPoi.id}` : 'Add Point of Interest';
    if (idEl) idEl.value = isEdit ? (existingPoi.saved_id || existingPoi.id || '') : '';
    if (nameEl) { nameEl.value = isEdit ? (existingPoi.name || '') : ''; nameEl.style.borderColor = ''; }
    if (callsignEl) callsignEl.value = isEdit ? (existingPoi.callsign || '') : '';
    if (locEl) { locEl.value = isEdit ? (existingPoi.system || '') : ''; locEl.style.borderColor = ''; }
    if (aliasesEl) aliasesEl.value = isEdit && Array.isArray(existingPoi.aliases) ? existingPoi.aliases.join(', ') : '';
    if (notesEl) notesEl.value = isEdit ? (existingPoi.notes || '') : '';

    modal.classList.remove('hidden');
    if (nameEl) nameEl.focus();
}

function closePoiModal() {
    const modal = document.getElementById('modal-edit-poi');
    if (modal) modal.classList.add('hidden');
}

async function handleConfirmSavePoi() {
    if (!activeGameId) return;
    const idEl = document.getElementById('input-poi-id');
    const nameEl = document.getElementById('input-poi-name');
    const callsignEl = document.getElementById('input-poi-callsign');
    const locEl = document.getElementById('input-poi-location');
    const aliasesEl = document.getElementById('input-poi-aliases');
    const notesEl = document.getElementById('input-poi-notes');
    const errEl = document.getElementById('poi-modal-error');

    const poiId = (idEl?.value || '').trim();
    const name = (nameEl?.value || '').trim();
    const callsign = (callsignEl?.value || '').trim();
    const location = (locEl?.value || '').trim();
    const aliases = (aliasesEl?.value || '').split(',').map(s => s.trim()).filter(Boolean);
    const notes = (notesEl?.value || '').trim();

    if (!name) {
        if (nameEl) { nameEl.style.borderColor = 'var(--accent-rose)'; nameEl.focus(); }
        return;
    }
    if (!location) {
        if (locEl) { locEl.style.borderColor = 'var(--accent-rose)'; locEl.focus(); }
        return;
    }

    try {
        const res = await window.pywebview.api.save_game_poi(activeGameId, name, location, aliases, poiId, callsign, notes);
        if (res && res.success) {
            closePoiModal();
            renderGamePoisTable(res.pois || []);
        } else if (errEl) {
            errEl.textContent = (res && res.error) || 'Failed to save POI.';
            errEl.style.display = 'block';
        }
    } catch (e) {
        console.error("save_game_poi error:", e);
    }
}

async function deleteGamePoi(poiId, poiName) {
    if (!activeGameId || !poiId) return;
    if (!confirm(`Delete saved POI "${poiName || poiId}"?`)) return;
    try {
        const res = await window.pywebview.api.delete_game_poi(activeGameId, poiId);
        if (res && res.success) {
            renderGamePoisTable(res.pois || []);
        }
    } catch (e) {
        console.error("delete_game_poi error:", e);
    }
}

// =========================================================================
// Game Bookmarks (In-Game Map Slot Mapping — Pure Keyboard, Linked w/ Bridge)
// =========================================================================

let gameBookmarksState = {
    bookmarks: [],
    categories: [],
    keyboardEnabled: false,
    activeCategory: 'all',
    search: '',
    collapsed: false,
    editingId: '',
};

function _pushGameBookmarksToPanel() {
    if (!mountedPanelIframe || !mountedPanelIframe.contentWindow) return;
    try {
        mountedPanelIframe.contentWindow.postMessage({
            type: 'soleneth:game_bookmarks_sync',
            bookmarks: gameBookmarksState.bookmarks,
            categories: gameBookmarksState.categories,
            keyboard_enabled: gameBookmarksState.keyboardEnabled,
        }, '*');
    } catch (_) {}
}

async function refreshGameBookmarksSection(gameId) {
    const slot = document.getElementById('game-bookmarks-section');
    if (!slot) return;
    if (!gameId || !window.pywebview?.api?.get_game_bookmarks) {
        slot.classList.add('hidden');
        slot.innerHTML = '';
        return;
    }
    try {
        const res = await window.pywebview.api.get_game_bookmarks(gameId);
        if (gameId !== activeGameId) return;
        if (!res || !res.success) {
            slot.classList.add('hidden');
            return;
        }
        gameBookmarksState.bookmarks = Array.isArray(res.bookmarks) ? res.bookmarks : [];
        gameBookmarksState.categories = Array.isArray(res.categories) ? res.categories : [];
        gameBookmarksState.keyboardEnabled = Boolean(res.keyboard_enabled);
        slot.classList.remove('hidden');
        _ensureGameBookmarksCardMounted(slot);
        _renderGameBookmarksCard();
        _pushGameBookmarksToPanel();
    } catch (err) {
        console.error('refreshGameBookmarksSection error:', err);
        slot.classList.add('hidden');
    }
}

function _ensureGameBookmarksCardMounted(slot) {
    if (document.getElementById('card-game-bookmarks')) return;
    slot.innerHTML = `
      <section class="game-card plotter-accordion" id="card-game-bookmarks" data-game-section="intel_game_bookmarks">
        <div class="plotter-accordion-header" id="header-game-bookmarks" role="button" tabindex="0" aria-expanded="true">
          <div class="plotter-header-left">
            <span class="plotter-accordion-chevron" id="chevron-game-bookmarks">▾</span>
            <div>
              <div class="plotter-title-row">
                <h3 style="margin: 0;">⭐ GAME BOOKMARKS</h3>
                <span class="plotter-subtitle" id="game-bookmarks-count-pill">0 saved</span>
              </div>
              <div class="plotter-summary-pill" style="margin-top: 2px;">Map your in-game bookmark slots (Category + Slot #) to a Preferred Name for pure-keyboard VR-safe voice routing (e.g. "plot course to my home system").</div>
            </div>
          </div>
          <div class="plotter-header-actions" style="display: flex; align-items: center; gap: 8px;" onclick="event.stopPropagation();">
            <button type="button" id="btn-add-game-bookmark" class="btn-primary-sm btn-primary-blue">+ Add Game Bookmark</button>
          </div>
        </div>
        <div class="plotter-accordion-body" id="body-game-bookmarks">
          <div style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 12px;">
            <div id="game-bookmark-cat-pills" style="display: flex; flex-wrap: wrap; align-items: center; gap: 6px;"></div>
            <input type="text" id="input-gbm-search" class="modal-input" style="width: 220px; padding: 5px 10px; font-size: 0.8rem;" placeholder="Search game bookmarks..." autocomplete="off" />
          </div>

          <div id="gbm-editor-panel" class="hidden" style="margin-bottom: 14px; padding: 12px; border-radius: 8px; background: var(--bg-panel); border: 1px solid rgba(56, 189, 248, 0.25);">
            <input type="hidden" id="input-gbm-id" value="" />
            <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 10px;">
              <div>
                <label class="modal-label" for="input-gbm-preferred" style="font-size: 0.74rem;">Preferred Name *</label>
                <input type="text" id="input-gbm-preferred" class="modal-input" placeholder="e.g. Home System" autocomplete="off" />
              </div>
              <div>
                <label class="modal-label" for="select-gbm-category" style="font-size: 0.74rem;">Category *</label>
                <select id="select-gbm-category" class="hud-select" style="width: 100%;"></select>
              </div>
              <div>
                <label class="modal-label" for="input-gbm-slot" style="font-size: 0.74rem;">Slot # (1-indexed) *</label>
                <input type="number" id="input-gbm-slot" class="modal-input" min="1" step="1" value="1" />
              </div>
              <div>
                <label class="modal-label" for="input-gbm-ingamename" style="font-size: 0.74rem;">In-Game Name (Optional)</label>
                <input type="text" id="input-gbm-ingamename" class="modal-input" placeholder="e.g. Boewnst KS-S C20-959" autocomplete="off" />
              </div>
            </div>
            <div style="margin-top: 8px; display: flex; flex-wrap: wrap; align-items: center; gap: 10px;">
              <input type="text" id="input-gbm-notes" class="modal-input" style="flex: 1; min-width: 200px;" placeholder="Notes (optional)..." autocomplete="off" />
              <button type="button" id="btn-gbm-save" class="btn-primary-sm">Save Game Bookmark</button>
              <button type="button" id="btn-gbm-cancel" class="btn-secondary-sm">Cancel</button>
            </div>
            <div id="gbm-editor-error" class="field-hint hidden" style="color: var(--accent-rose); margin-top: 6px;"></div>
          </div>

          <table class="game-table" id="table-game-bookmarks">
            <thead>
              <tr>
                <th>PREFERRED NAME</th>
                <th>CATEGORY</th>
                <th style="width: 80px;">SLOT #</th>
                <th>IN-GAME NAME</th>
                <th style="width: 185px;">ACTIONS</th>
              </tr>
            </thead>
            <tbody id="tbody-game-bookmarks"></tbody>
          </table>
        </div>
      </section>
    `;

    const card = document.getElementById('card-game-bookmarks');
    const header = document.getElementById('header-game-bookmarks');
    const chevron = document.getElementById('chevron-game-bookmarks');
    const toggleCollapse = () => {
        gameBookmarksState.collapsed = !gameBookmarksState.collapsed;
        card?.classList.toggle('collapsed', gameBookmarksState.collapsed);
        if (header) header.setAttribute('aria-expanded', gameBookmarksState.collapsed ? 'false' : 'true');
        if (chevron) chevron.textContent = gameBookmarksState.collapsed ? '▸' : '▾';
    };
    header?.addEventListener('click', toggleCollapse);
    header?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            toggleCollapse();
        }
    });

    document.getElementById('btn-add-game-bookmark')?.addEventListener('click', () => {
        if (gameBookmarksState.collapsed) toggleCollapse();
        _openGameBookmarkEditor(null);
    });
    document.getElementById('btn-gbm-cancel')?.addEventListener('click', () => {
        document.getElementById('gbm-editor-panel')?.classList.add('hidden');
        gameBookmarksState.editingId = '';
    });
    document.getElementById('btn-gbm-save')?.addEventListener('click', _saveGameBookmarkFromSettings);
    document.getElementById('input-gbm-search')?.addEventListener('input', (e) => {
        gameBookmarksState.search = e.target.value || '';
        _renderGameBookmarksCard();
    });
}

function _openGameBookmarkEditor(bm) {
    const panel = document.getElementById('gbm-editor-panel');
    const errEl = document.getElementById('gbm-editor-error');
    const catSel = document.getElementById('select-gbm-category');
    if (errEl) errEl.classList.add('hidden');
    if (catSel) {
        catSel.innerHTML = (gameBookmarksState.categories || [])
            .map((c) => `<option value="${escapeGameHtml(c.id)}">${escapeGameHtml(c.label)}</option>`)
            .join('');
    }
    const idEl = document.getElementById('input-gbm-id');
    const prefEl = document.getElementById('input-gbm-preferred');
    const slotEl = document.getElementById('input-gbm-slot');
    const ignEl = document.getElementById('input-gbm-ingamename');
    const notesEl = document.getElementById('input-gbm-notes');
    if (bm) {
        gameBookmarksState.editingId = bm.id || '';
        if (idEl) idEl.value = bm.id || '';
        if (prefEl) prefEl.value = bm.preferred_name || '';
        if (catSel) catSel.value = bm.category || (gameBookmarksState.categories[0]?.id || 'favorites');
        if (slotEl) slotEl.value = String(bm.slot || 1);
        if (ignEl) ignEl.value = bm.in_game_name || '';
        if (notesEl) notesEl.value = bm.notes || '';
    } else {
        gameBookmarksState.editingId = '';
        if (idEl) idEl.value = '';
        if (prefEl) prefEl.value = '';
        if (catSel) catSel.value = (gameBookmarksState.activeCategory !== 'all' ? gameBookmarksState.activeCategory : (gameBookmarksState.categories[0]?.id || 'favorites'));
        if (slotEl) slotEl.value = '1';
        if (ignEl) ignEl.value = '';
        if (notesEl) notesEl.value = '';
    }
    panel?.classList.remove('hidden');
    prefEl?.focus();
}

async function _saveGameBookmarkFromSettings() {
    const errEl = document.getElementById('gbm-editor-error');
    const preferredName = String(document.getElementById('input-gbm-preferred')?.value || '').trim();
    const category = String(document.getElementById('select-gbm-category')?.value || '').trim();
    const slot = Number(document.getElementById('input-gbm-slot')?.value || 1);
    const inGameName = String(document.getElementById('input-gbm-ingamename')?.value || '').trim();
    const notes = String(document.getElementById('input-gbm-notes')?.value || '').trim();
    const bookmarkId = String(document.getElementById('input-gbm-id')?.value || '').trim();

    if (!preferredName) {
        if (errEl) { errEl.textContent = 'Preferred Name is required.'; errEl.classList.remove('hidden'); }
        return;
    }
    if (!Number.isInteger(slot) || slot < 1) {
        if (errEl) { errEl.textContent = 'Slot # must be a whole number >= 1.'; errEl.classList.remove('hidden'); }
        return;
    }
    if (!activeGameId || !window.pywebview?.api?.save_game_bookmark) return;
    try {
        const res = await window.pywebview.api.save_game_bookmark(activeGameId, preferredName, category, slot, inGameName, notes, bookmarkId);
        if (!res || !res.success) {
            if (errEl) { errEl.textContent = res?.error || 'Failed to save game bookmark.'; errEl.classList.remove('hidden'); }
            return;
        }
        gameBookmarksState.bookmarks = Array.isArray(res.bookmarks) ? res.bookmarks : [];
        if (Array.isArray(res.categories)) gameBookmarksState.categories = res.categories;
        document.getElementById('gbm-editor-panel')?.classList.add('hidden');
        _renderGameBookmarksCard();
        _pushGameBookmarksToPanel();
        window.solenethUI?.showToast?.(`Saved Game Bookmark "${preferredName}"`);
    } catch (err) {
        if (errEl) { errEl.textContent = String(err); errEl.classList.remove('hidden'); }
    }
}

function _renderGameBookmarksCard() {
    const pill = document.getElementById('game-bookmarks-count-pill');
    const pillsWrap = document.getElementById('game-bookmark-cat-pills');
    const tbody = document.getElementById('tbody-game-bookmarks');
    if (!tbody) return;
    const all = gameBookmarksState.bookmarks || [];
    if (pill) pill.textContent = `${all.length} saved`;

    if (pillsWrap) {
        const usedIds = new Set(all.map((b) => b.category));
        const catPills = [{ id: 'all', label: 'All' }].concat(
            (gameBookmarksState.categories || []).filter((c) => usedIds.has(c.id) || c.index < 5)
        );
        pillsWrap.innerHTML = catPills.map((c) => {
            const active = gameBookmarksState.activeCategory === c.id;
            return `<button type="button" class="btn-secondary-sm ${active ? 'active' : ''}" style="padding: 3px 9px; font-size: 0.74rem; ${active ? 'border-color: var(--accent-blue, #38bdf8); color: #fff;' : ''}" data-gbm-cat-pill="${escapeGameHtml(c.id)}">${escapeGameHtml(c.label)}</button>`;
        }).join('');
        pillsWrap.querySelectorAll('[data-gbm-cat-pill]').forEach((btn) => {
            btn.addEventListener('click', () => {
                gameBookmarksState.activeCategory = btn.getAttribute('data-gbm-cat-pill') || 'all';
                _renderGameBookmarksCard();
            });
        });
    }

    const q = (gameBookmarksState.search || '').trim().toLowerCase();
    const rows = all.filter((bm) => {
        if (gameBookmarksState.activeCategory !== 'all' && bm.category !== gameBookmarksState.activeCategory) return false;
        if (!q) return true;
        return `${bm.preferred_name || ''} ${bm.in_game_name || ''} ${bm.category_label || ''} ${bm.notes || ''}`.toLowerCase().includes(q);
    });

    if (!rows.length) {
        tbody.innerHTML = `<tr><td colspan="5" style="text-align: center; color: var(--text-dim); padding: 14px;">No Game Bookmarks saved yet. Click <strong>+ Add Game Bookmark</strong> to map a Preferred Name (like "Home System") to an in-game slot.</td></tr>`;
        return;
    }

    tbody.innerHTML = rows.map((bm) => `
      <tr>
        <td><strong>${escapeGameHtml(bm.preferred_name)}</strong>${bm.notes ? `<div style="font-size:0.72rem;color:var(--text-dim);">${escapeGameHtml(bm.notes)}</div>` : ''}</td>
        <td><span class="badge-pill">${escapeGameHtml(bm.category_label || bm.category)}</span></td>
        <td>#${Number(bm.slot || 1)}</td>
        <td style="color: var(--text-dim);">${escapeGameHtml(bm.in_game_name || '—')}</td>
        <td>
          <div style="display:flex;gap:5px;flex-wrap:nowrap;">
            <button type="button" class="btn-secondary-sm" style="padding:3px 7px;font-size:0.72rem;" data-gbm-plot="${escapeGameHtml(bm.id)}">Plot</button>
            <button type="button" class="btn-secondary-sm" style="padding:3px 7px;font-size:0.72rem;" data-gbm-edit="${escapeGameHtml(bm.id)}">Edit</button>
            <button type="button" class="btn-secondary-sm" style="padding:3px 7px;font-size:0.72rem;color:var(--accent-rose,#fb7185);" data-gbm-del="${escapeGameHtml(bm.id)}">✕</button>
          </div>
        </td>
      </tr>
    `).join('');

    tbody.querySelectorAll('[data-gbm-plot]').forEach((btn) => {
        btn.addEventListener('click', async () => {
            const bid = btn.getAttribute('data-gbm-plot') || '';
            if (!activeGameId || !window.pywebview?.api?.plot_game_bookmark) return;
            const res = await window.pywebview.api.plot_game_bookmark(activeGameId, bid);
            window.solenethUI?.showToast?.(res?.message || res?.error || 'Plotting bookmark...');
        });
    });
    tbody.querySelectorAll('[data-gbm-edit]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const bid = btn.getAttribute('data-gbm-edit') || '';
            const found = all.find((x) => x.id === bid);
            if (found) _openGameBookmarkEditor(found);
        });
    });
    tbody.querySelectorAll('[data-gbm-del]').forEach((btn) => {
        btn.addEventListener('click', async () => {
            const bid = btn.getAttribute('data-gbm-del') || '';
            if (!activeGameId || !window.pywebview?.api?.delete_game_bookmark) return;
            const res = await window.pywebview.api.delete_game_bookmark(activeGameId, bid);
            if (res && res.success) {
                gameBookmarksState.bookmarks = Array.isArray(res.bookmarks) ? res.bookmarks : [];
                _renderGameBookmarksCard();
                _pushGameBookmarksToPanel();
            }
        });
    });
}

// =========================================================================
// Game-Agnostic POI Extension Slot & Custom Bookmarks Card
// =========================================================================

let poiExtraSectionSpec = null;
let poiBookmarksState = {
    bookmarks: [],
    folders: [],
    defaultFolders: ['Mining', 'Exobiology', 'Farming', 'Trade', 'Scenic', 'Settlements', 'Stations', 'General'],
    activeFolder: 'All',
    search: '',
    collapsed: false,
    currentSystem: '',
    currentBodyOrStation: '',
};

async function refreshModulePoiExtraSection(gameId) {
    const slot = document.getElementById('module-poi-extra-section');
    if (!slot) return;
    if (!gameId || !window.pywebview?.api?.get_game_poi_extra_section) {
        poiExtraSectionSpec = null;
        slot.classList.add('hidden');
        slot.innerHTML = '';
        return;
    }

    try {
        const res = await window.pywebview.api.get_game_poi_extra_section(gameId);
        if (gameId !== activeGameId) return;
        const spec = (res && res.success) ? res.section : null;
        poiExtraSectionSpec = spec || null;

        if (!spec || spec.type !== 'bookmarks') {
            slot.classList.add('hidden');
            slot.innerHTML = '';
            return;
        }

        if (Array.isArray(spec.default_folders) && spec.default_folders.length > 0) {
            poiBookmarksState.defaultFolders = spec.default_folders;
        }
        slot.classList.remove('hidden');
        _ensureCustomBookmarksCardMounted(slot, spec);
        await loadModuleBookmarks(gameId);
    } catch (err) {
        console.error("refreshModulePoiExtraSection error:", err);
        slot.classList.add('hidden');
    }
}

function _ensureCustomBookmarksCardMounted(slot, spec) {
    if (document.getElementById('card-module-custom-bookmarks')) return;
    const title = escapeGameHtml(spec.title || 'CUSTOM BOOKMARKS');
    const icon = escapeGameHtml(spec.icon || '🔖');
    const subtitle = escapeGameHtml(spec.subtitle || 'Categorized bookmarks stored in module history.');

    slot.innerHTML = `
      <section class="game-card plotter-accordion" id="card-module-custom-bookmarks" data-game-section="intel_custom_bookmarks">
        <div class="plotter-accordion-header" id="header-module-bookmarks" role="button" tabindex="0" aria-expanded="true">
          <div class="plotter-header-left">
            <span class="plotter-accordion-chevron" id="chevron-module-bookmarks">▾</span>
            <div>
              <div class="plotter-title-row">
                <h3 style="margin: 0;">${icon} ${title}</h3>
                <span class="plotter-subtitle" id="bookmarks-count-pill">0 saved</span>
              </div>
              <div class="plotter-summary-pill" style="margin-top: 2px;">${subtitle}</div>
            </div>
          </div>
          <div class="plotter-header-actions" style="display: flex; align-items: center; gap: 8px;" onclick="event.stopPropagation();">
            <button type="button" id="btn-bookmark-current" class="btn-secondary-sm" title="Bookmark your current live star system and body/station">📍 Bookmark Current</button>
            <button type="button" id="btn-add-bookmark" class="btn-primary-sm btn-primary-blue">+ Add Bookmark</button>
          </div>
        </div>
        <div class="plotter-accordion-body" id="body-module-bookmarks">
          <div style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 12px;">
            <div id="bookmark-folder-pills" style="display: flex; flex-wrap: wrap; align-items: center; gap: 6px;"></div>
            <input type="text" id="input-bookmark-search" class="modal-input" style="width: 220px; padding: 5px 10px; font-size: 0.8rem;" placeholder="Search bookmarks..." autocomplete="off" />
          </div>

          <div id="bookmark-editor-panel" class="hidden" style="margin-bottom: 14px; padding: 12px; border-radius: 8px; background: var(--bg-panel); border: 1px solid rgba(56, 189, 248, 0.25);">
            <input type="hidden" id="input-bm-id" value="" />
            <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 10px;">
              <div>
                <label class="modal-label" for="input-bm-name" style="font-size: 0.74rem;">Bookmark Name *</label>
                <input type="text" id="input-bm-name" class="modal-input" placeholder="e.g. Platinum Hotspot" autocomplete="off" />
              </div>
              <div>
                <label class="modal-label" for="select-bm-folder" style="font-size: 0.74rem;">Folder</label>
                <select id="select-bm-folder" class="hud-select" style="width: 100%;"></select>
                <input type="text" id="input-bm-custom-folder" class="modal-input hidden" style="margin-top: 6px;" placeholder="Enter custom folder name..." autocomplete="off" />
              </div>
              <div>
                <label class="modal-label" for="input-bm-system" style="font-size: 0.74rem;">Star System *</label>
                <input type="text" id="input-bm-system" class="modal-input" placeholder="e.g. Omicron Capricorni B" autocomplete="off" />
              </div>
              <div>
                <label class="modal-label" for="input-bm-body" style="font-size: 0.74rem;">Body / Station (Optional)</label>
                <input type="text" id="input-bm-body" class="modal-input" placeholder="e.g. B 1 A Ring" autocomplete="off" />
              </div>
            </div>
            <div style="margin-top: 8px; display: flex; flex-wrap: wrap; align-items: center; gap: 10px;">
              <input type="text" id="input-bm-notes" class="modal-input" style="flex: 1; min-width: 200px;" placeholder="Notes (e.g. Double Platinum overlap, Stratum Tectonicas site...)" autocomplete="off" />
              <button type="button" id="btn-bm-save" class="btn-primary-sm">Save Bookmark</button>
              <button type="button" id="btn-bm-cancel" class="btn-secondary-sm">Cancel</button>
            </div>
            <div id="bm-editor-error" class="field-hint hidden" style="color: var(--accent-rose); margin-top: 6px;"></div>
          </div>

          <table class="game-table" id="table-module-bookmarks">
            <thead>
              <tr>
                <th>NAME</th>
                <th>FOLDER</th>
                <th>SYSTEM / BODY</th>
                <th>NOTES</th>
                <th style="width: 175px;">ACTIONS</th>
              </tr>
            </thead>
            <tbody id="tbody-module-bookmarks"></tbody>
          </table>
        </div>
      </section>
    `;

    const card = document.getElementById('card-module-custom-bookmarks');
    const header = document.getElementById('header-module-bookmarks');
    const chevron = document.getElementById('chevron-module-bookmarks');
    const toggleCollapse = () => {
        poiBookmarksState.collapsed = !poiBookmarksState.collapsed;
        card?.classList.toggle('collapsed', poiBookmarksState.collapsed);
        if (header) header.setAttribute('aria-expanded', poiBookmarksState.collapsed ? 'false' : 'true');
        if (chevron) chevron.textContent = poiBookmarksState.collapsed ? '▸' : '▾';
    };
    header?.addEventListener('click', toggleCollapse);
    header?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            toggleCollapse();
        }
    });

    document.getElementById('btn-bookmark-current')?.addEventListener('click', () => {
        if (poiBookmarksState.collapsed) toggleCollapse();
        openModuleBookmarkEditor(null, true);
    });
    document.getElementById('btn-add-bookmark')?.addEventListener('click', () => {
        if (poiBookmarksState.collapsed) toggleCollapse();
        openModuleBookmarkEditor(null, false);
    });
    document.getElementById('btn-bm-cancel')?.addEventListener('click', closeModuleBookmarkEditor);
    document.getElementById('btn-bm-save')?.addEventListener('click', saveModuleBookmarkFromEditor);
    document.getElementById('select-bm-folder')?.addEventListener('change', (e) => {
        const customInput = document.getElementById('input-bm-custom-folder');
        if (!customInput) return;
        const isCustom = (e.target?.value === '__custom__');
        customInput.classList.toggle('hidden', !isCustom);
        if (isCustom) customInput.focus();
    });
    document.getElementById('input-bookmark-search')?.addEventListener('input', (e) => {
        poiBookmarksState.search = (e.target?.value || '').trim();
        renderModuleBookmarksTable();
    });
}

async function loadModuleBookmarks(gameId) {
    if (!gameId || !window.pywebview?.api?.dispatch_game_extension_action) return;
    try {
        const res = await window.pywebview.api.dispatch_game_extension_action(gameId, 'list_bookmarks', {});
        if (gameId !== activeGameId) return;
        if (res && res.success) {
            poiBookmarksState.bookmarks = Array.isArray(res.bookmarks) ? res.bookmarks : [];
            poiBookmarksState.folders = Array.isArray(res.folders) ? res.folders : [];
            if (Array.isArray(res.default_folders) && res.default_folders.length > 0) {
                poiBookmarksState.defaultFolders = res.default_folders;
            }
            poiBookmarksState.currentSystem = res.current_system || '';
            poiBookmarksState.currentBodyOrStation = res.current_body_or_station || '';
            renderModuleBookmarkFolders();
            renderModuleBookmarksTable();
        }
    } catch (err) {
        console.error("loadModuleBookmarks error:", err);
    }
}

function _getMergedBookmarkFolders() {
    const merged = [];
    const seen = new Set();
    [...poiBookmarksState.defaultFolders, ...poiBookmarksState.folders].forEach((f) => {
        const clean = String(f || '').trim();
        if (!clean || seen.has(clean.toLowerCase())) return;
        seen.add(clean.toLowerCase());
        merged.push(clean);
    });
    return { merged, seen };
}

function renderModuleBookmarkFolders() {
    const pillsWrap = document.getElementById('bookmark-folder-pills');
    const folderSelect = document.getElementById('select-bm-folder');
    const { merged, seen } = _getMergedBookmarkFolders();

    if (folderSelect) {
        const prevVal = folderSelect.value;
        folderSelect.innerHTML = merged
            .map((f) => `<option value="${escapeGameHtml(f)}">${escapeGameHtml(f)}</option>`)
            .join('') + `<option value="__custom__">+ Custom folder…</option>`;
        if (prevVal && (prevVal === '__custom__' || merged.some((f) => f === prevVal))) {
            folderSelect.value = prevVal;
        }
    }
    if (!pillsWrap) return;

    const pillNames = ['All', ...merged];
    if (poiBookmarksState.activeFolder !== 'All' && !seen.has(poiBookmarksState.activeFolder.toLowerCase())) {
        poiBookmarksState.activeFolder = 'All';
    }
    pillsWrap.innerHTML = '';
    pillNames.forEach((folderName) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'repo-filter-pill' + (poiBookmarksState.activeFolder.toLowerCase() === folderName.toLowerCase() ? ' active' : '');
        btn.textContent = folderName;
        btn.addEventListener('click', () => {
            poiBookmarksState.activeFolder = folderName;
            renderModuleBookmarkFolders();
            renderModuleBookmarksTable();
        });
        pillsWrap.appendChild(btn);
    });
}

function renderModuleBookmarksTable() {
    const tbody = document.getElementById('tbody-module-bookmarks');
    const countPill = document.getElementById('bookmarks-count-pill');
    if (!tbody) return;

    const all = Array.isArray(poiBookmarksState.bookmarks) ? poiBookmarksState.bookmarks : [];
    if (countPill) countPill.textContent = `${all.length} saved`;

    const folderFilter = (poiBookmarksState.activeFolder || 'All').toLowerCase();
    const q = (poiBookmarksState.search || '').toLowerCase();

    const filtered = all.filter((bm) => {
        if (folderFilter !== 'all' && String(bm.folder || 'General').toLowerCase() !== folderFilter) {
            return false;
        }
        if (q) {
            const hay = `${bm.name || ''} ${bm.folder || ''} ${bm.system_name || ''} ${bm.body_or_station || ''} ${bm.notes || ''}`.toLowerCase();
            if (!hay.includes(q)) return false;
        }
        return true;
    });

    tbody.innerHTML = '';
    if (filtered.length === 0) {
        tbody.innerHTML = `<tr><td colspan="5" style="text-align: center; color: var(--text-muted); padding: 18px;">No bookmarks match this view. Click <strong>📍 Bookmark Current</strong> or <strong>+ Add Bookmark</strong>, or tell Soleneth to bookmark a system.</td></tr>`;
        return;
    }

    filtered.forEach((bm) => {
        const tr = document.createElement('tr');
        const locHtml = bm.body_or_station
            ? `<code>${escapeGameHtml(bm.system_name || '')}</code><div style="font-size: 0.74rem; color: var(--text-muted); margin-top: 2px;">${escapeGameHtml(bm.body_or_station)}</div>`
            : `<code>${escapeGameHtml(bm.system_name || '')}</code>`;
        const notesHtml = bm.notes
            ? `<span style="font-size: 0.8rem; color: var(--text-main);">${escapeGameHtml(bm.notes)}</span>`
            : `<span style="color: var(--text-dim);">—</span>`;

        tr.innerHTML = `
          <td><strong>${escapeGameHtml(bm.name || '')}</strong></td>
          <td><span class="badge-status badge-info" style="font-size: 0.68rem;">${escapeGameHtml(bm.folder || 'General')}</span></td>
          <td>${locHtml}</td>
          <td>${notesHtml}</td>
          <td class="bm-actions-cell" style="white-space: nowrap;"></td>
        `;

        const cell = tr.querySelector('.bm-actions-cell');
        if (cell) {
            const plotBtn = document.createElement('button');
            plotBtn.type = 'button';
            plotBtn.className = 'btn-primary-sm';
            plotBtn.textContent = 'Plot';
            plotBtn.title = `Copy ${bm.system_name} to clipboard for Galaxy Map plotting`;
            plotBtn.onclick = () => plotModuleBookmark(bm);
            cell.appendChild(plotBtn);

            const editBtn = document.createElement('button');
            editBtn.type = 'button';
            editBtn.className = 'btn-secondary-sm';
            editBtn.style.marginLeft = '4px';
            editBtn.textContent = 'Edit';
            editBtn.onclick = () => openModuleBookmarkEditor(bm, false);
            cell.appendChild(editBtn);

            const delBtn = document.createElement('button');
            delBtn.type = 'button';
            delBtn.className = 'btn-danger-sm';
            delBtn.style.marginLeft = '4px';
            delBtn.textContent = 'Delete';
            delBtn.onclick = () => deleteModuleBookmark(bm);
            cell.appendChild(delBtn);
        }
        tbody.appendChild(tr);
    });
}

function _setBookmarkEditorFolder(targetFolder) {
    const folderSelect = document.getElementById('select-bm-folder');
    const customInput = document.getElementById('input-bm-custom-folder');
    const clean = String(targetFolder || '').trim() || 'General';
    if (!folderSelect) return;

    const { merged } = _getMergedBookmarkFolders();
    const matched = merged.find((f) => f.toLowerCase() === clean.toLowerCase());
    if (matched) {
        folderSelect.value = matched;
        if (customInput) {
            customInput.value = '';
            customInput.classList.add('hidden');
        }
    } else {
        folderSelect.value = '__custom__';
        if (customInput) {
            customInput.value = clean;
            customInput.classList.remove('hidden');
        }
    }
}

function openModuleBookmarkEditor(bm = null, useCurrentLocation = false) {
    const panel = document.getElementById('bookmark-editor-panel');
    const idEl = document.getElementById('input-bm-id');
    const nameEl = document.getElementById('input-bm-name');
    const sysEl = document.getElementById('input-bm-system');
    const bodyEl = document.getElementById('input-bm-body');
    const notesEl = document.getElementById('input-bm-notes');
    const errEl = document.getElementById('bm-editor-error');
    if (!panel) return;

    renderModuleBookmarkFolders();
    if (errEl) { errEl.classList.add('hidden'); errEl.textContent = ''; }
    if (bm) {
        if (idEl) idEl.value = String(bm.id || '');
        if (nameEl) nameEl.value = bm.name || '';
        _setBookmarkEditorFolder(bm.folder || 'General');
        if (sysEl) sysEl.value = bm.system_name || '';
        if (bodyEl) bodyEl.value = bm.body_or_station || '';
        if (notesEl) notesEl.value = bm.notes || '';
    } else {
        if (idEl) idEl.value = '';
        _setBookmarkEditorFolder(poiBookmarksState.activeFolder !== 'All' ? poiBookmarksState.activeFolder : 'General');
        const curSys = useCurrentLocation ? (poiBookmarksState.currentSystem || '') : '';
        const curBody = useCurrentLocation ? (poiBookmarksState.currentBodyOrStation || '') : '';
        if (sysEl) sysEl.value = curSys;
        if (bodyEl) bodyEl.value = curBody;
        if (nameEl) nameEl.value = curSys ? (curBody ? `${curSys} — ${curBody}` : curSys) : '';
        if (notesEl) notesEl.value = '';
    }

    panel.classList.remove('hidden');
    if (nameEl) nameEl.focus();
}

function closeModuleBookmarkEditor() {
    const panel = document.getElementById('bookmark-editor-panel');
    if (panel) panel.classList.add('hidden');
}

async function saveModuleBookmarkFromEditor() {
    if (!activeGameId || !window.pywebview?.api?.dispatch_game_extension_action) return;
    const idVal = (document.getElementById('input-bm-id')?.value || '').trim();
    const name = (document.getElementById('input-bm-name')?.value || '').trim();
    const folderSelVal = (document.getElementById('select-bm-folder')?.value || '').trim();
    const customFolderVal = (document.getElementById('input-bm-custom-folder')?.value || '').trim();
    const folder = (folderSelVal === '__custom__' ? customFolderVal : folderSelVal) || 'General';
    const systemName = (document.getElementById('input-bm-system')?.value || '').trim();
    const bodyOrStation = (document.getElementById('input-bm-body')?.value || '').trim();
    const notes = (document.getElementById('input-bm-notes')?.value || '').trim();
    const errEl = document.getElementById('bm-editor-error');

    if (!name || !systemName) {
        if (errEl) {
            errEl.textContent = 'Bookmark Name and Star System are required.';
            errEl.classList.remove('hidden');
        }
        return;
    }

    try {
        const res = await window.pywebview.api.dispatch_game_extension_action(activeGameId, 'save_bookmark', {
            bookmark_id: idVal ? Number(idVal) : null,
            name,
            folder,
            system_name: systemName,
            body_or_station: bodyOrStation,
            notes,
        });
        if (res && res.success) {
            closeModuleBookmarkEditor();
            await loadModuleBookmarks(activeGameId);
        } else if (errEl) {
            errEl.textContent = (res && res.error) || 'Failed saving bookmark.';
            errEl.classList.remove('hidden');
        }
    } catch (err) {
        console.error("save_bookmark error:", err);
    }
}

async function deleteModuleBookmark(bm) {
    if (!activeGameId || !bm?.id || !window.pywebview?.api?.dispatch_game_extension_action) return;
    if (!confirm(`Delete bookmark "${bm.name || bm.system_name}"?`)) return;
    try {
        const res = await window.pywebview.api.dispatch_game_extension_action(activeGameId, 'delete_bookmark', {
            bookmark_id: bm.id,
        });
        if (res && res.success) {
            await loadModuleBookmarks(activeGameId);
        }
    } catch (err) {
        console.error("delete_bookmark error:", err);
    }
}

async function plotModuleBookmark(bm) {
    if (!activeGameId || !window.pywebview?.api?.dispatch_game_extension_action) return;
    try {
        const res = await window.pywebview.api.dispatch_game_extension_action(activeGameId, 'plot_bookmark', {
            bookmark_id: bm.id,
            system_name: bm.system_name,
        });
        if (res && res.success && window.solenethUI?.showToast) {
            window.solenethUI.showToast(res.message || `Copied ${bm.system_name} to clipboard.`);
        }
    } catch (err) {
        console.error("plot_bookmark error:", err);
    }
}

let specialInstructionsDebounceTimer = null;

async function refreshGameSpecialInstructions(gameId) {
    const area = document.getElementById('textarea-game-special-instructions');
    const resetBtn = document.getElementById('btn-reset-special-instructions');
    const statusEl = document.getElementById('special-instructions-save-status');
    if (!area || !gameId || !window.pywebview?.api?.get_game_special_instructions) return;
    if (statusEl) statusEl.textContent = '';
    try {
        const res = await window.pywebview.api.get_game_special_instructions(gameId);
        if (res && res.success) {
            area.value = res.text || '';
            if (resetBtn) {
                resetBtn.classList.toggle('hidden', !(res.module_default && res.is_custom));
            }
        }
    } catch (e) {
        console.error("get_game_special_instructions error:", e);
    }
}

async function refreshGameTriggersTable(gameId) {
    if (!gameId || !window.pywebview?.api?.get_game_triggers) return;
    try {
        const res = await window.pywebview.api.get_game_triggers(gameId);
        if (res && res.success) {
            currentGameTriggersList = Array.isArray(res.triggers) ? res.triggers : [];
            currentGameTriggerEvents = Array.isArray(res.trigger_events) ? res.trigger_events : [];
            renderGameTriggersTable(currentGameTriggersList);
        }
    } catch (e) {
        console.error("get_game_triggers error:", e);
    }
}

function summarizeTriggerAction(tr) {
    if (tr.action_label) return tr.action_label;
    const t = String(tr.action_type || 'keybind').toLowerCase();
    if (t === 'keybind') return `Keybind: "${tr.phrase || ''}"${tr.hold_ms ? ` (hold ${tr.hold_ms}ms)` : ''}`;
    if (t === 'macro') return `Macro: "${tr.macro_name || ''}"`;
    if (t === 'ui_task') return `UI Task: ${tr.goal || ''}`;
    if (t === 'speak') return `Speak: "${tr.speak_text || ''}"`;
    if (t === 'key_sequence') return summarizeMacroSteps(tr.steps || []);
    return t;
}

function renderGameTriggersTable(triggers) {
    const tbody = document.getElementById('tbody-game-triggers');
    if (!tbody) return;
    const list = Array.isArray(triggers) ? triggers : [];
    tbody.innerHTML = '';

    if (list.length === 0) {
        tbody.innerHTML = `<tr><td colspan="5" style="text-align: center; color: var(--text-muted); padding: 20px;">No event triggers configured yet. Click <strong>+ Add Trigger</strong> to automate actions on live game events.</td></tr>`;
        return;
    }

    list.forEach(tr => {
        const row = document.createElement('tr');
        const whenText = tr.event_label || tr.event || '';
        const condBadge = tr.condition
            ? `<div style="font-size: 0.72rem; color: var(--accent-cyan); margin-top: 2px;">IF <code>${escapeGameHtml(tr.condition)}</code></div>`
            : '';
        const delayNote = tr.delay_ms
            ? `<span style="font-size: 0.7rem; color: var(--text-dim); margin-left: 6px;">(${(tr.delay_ms / 1000).toFixed(1)}s delay)</span>`
            : '';

        row.innerHTML = `
            <td class="trigger-toggle-cell" style="text-align: center;"></td>
            <td>
                <strong>${escapeGameHtml(tr.name || tr.id || '')}</strong>
                ${tr.description ? `<div style="font-size: 0.72rem; color: var(--text-dim); margin-top: 2px;">${escapeGameHtml(tr.description)}</div>` : ''}
            </td>
            <td>
                <span>WHEN <strong>${escapeGameHtml(whenText)}</strong></span>
                ${condBadge}
            </td>
            <td>${escapeGameHtml(summarizeTriggerAction(tr))}${delayNote}</td>
            <td class="trigger-actions-cell"></td>
        `;

        const toggleCell = row.querySelector('.trigger-toggle-cell');
        if (toggleCell) {
            const chk = document.createElement('input');
            chk.type = 'checkbox';
            chk.checked = Boolean(tr.enabled);
            chk.title = tr.enabled ? 'Trigger is ON (click to disable)' : 'Trigger is OFF (click to enable)';
            chk.onchange = () => toggleGameTrigger(tr.id, chk.checked);
            toggleCell.appendChild(chk);
        }

        const actionsCell = row.querySelector('.trigger-actions-cell');
        if (actionsCell) {
            const testBtn = document.createElement('button');
            testBtn.type = 'button';
            testBtn.className = 'btn-secondary-sm';
            testBtn.textContent = 'Test';
            testBtn.onclick = () => testGameTrigger(tr.id, tr.name || tr.id);

            const editBtn = document.createElement('button');
            editBtn.type = 'button';
            editBtn.className = 'btn-secondary-sm';
            editBtn.style.marginLeft = '4px';
            editBtn.textContent = 'Edit';
            editBtn.onclick = () => openTriggerModal(tr);

            const delBtn = document.createElement('button');
            delBtn.type = 'button';
            delBtn.className = 'btn-danger-sm';
            delBtn.style.marginLeft = '4px';
            delBtn.textContent = 'Delete';
            delBtn.onclick = () => deleteGameTrigger(tr.id, tr.name || tr.id);

            actionsCell.appendChild(testBtn);
            actionsCell.appendChild(editBtn);
            actionsCell.appendChild(delBtn);
        }
        tbody.appendChild(row);
    });
}

async function toggleGameTrigger(triggerId, enabled) {
    if (!activeGameId || !triggerId || !window.pywebview?.api?.toggle_game_trigger) return;
    try {
        const res = await window.pywebview.api.toggle_game_trigger(activeGameId, triggerId, enabled);
        if (res && res.success && Array.isArray(res.triggers)) {
            currentGameTriggersList = res.triggers;
            renderGameTriggersTable(res.triggers);
        }
    } catch (e) {
        console.error("toggle_game_trigger error:", e);
    }
}

async function testGameTrigger(triggerId, name) {
    if (!activeGameId || !triggerId || !window.pywebview?.api?.test_game_trigger) return;
    try {
        const res = await window.pywebview.api.test_game_trigger(activeGameId, triggerId);
        const msg = (res && res.message) || `Tested trigger "${name}".`;
        if (window.solenethUI?.showToast) {
            window.solenethUI.showToast(msg);
        } else {
            alert(msg);
        }
    } catch (e) {
        console.error("test_game_trigger error:", e);
    }
}

async function deleteGameTrigger(triggerId, name) {
    if (!activeGameId || !triggerId) return;
    if (!confirm(`Delete event trigger "${name}"?`)) return;
    try {
        const res = await window.pywebview.api.delete_game_trigger(activeGameId, triggerId);
        if (res && res.success) {
            currentGameTriggersList = res.triggers || [];
            renderGameTriggersTable(currentGameTriggersList);
        }
    } catch (e) {
        console.error("delete_game_trigger error:", e);
    }
}

function syncTriggerActionFields() {
    const typeEl = document.getElementById('select-trigger-action-type');
    const act = typeEl ? typeEl.value : 'keybind';
    const map = {
        keybind: 'field-trigger-keybind',
        macro: 'field-trigger-macro',
        key_sequence: 'field-trigger-sequence',
        ui_task: 'field-trigger-ui-task',
        speak: 'field-trigger-speak',
    };
    Object.entries(map).forEach(([k, id]) => {
        const el = document.getElementById(id);
        if (el) el.classList.toggle('hidden', k !== act);
    });
}

function openTriggerModal(existingRule = null) {
    if (!activeGameId) {
        alert("Please select a game profile first.");
        return;
    }
    const modal = document.getElementById('modal-edit-trigger');
    if (!modal) return;

    const titleEl = document.getElementById('modal-edit-trigger-title');
    const idEl = document.getElementById('input-trigger-id');
    const nameEl = document.getElementById('input-trigger-name');
    const evSel = document.getElementById('select-trigger-event');
    const customEv = document.getElementById('input-trigger-custom-event');
    const condEl = document.getElementById('input-trigger-condition');
    const typeEl = document.getElementById('select-trigger-action-type');
    const delayEl = document.getElementById('input-trigger-delay-ms');
    const cdEl = document.getElementById('input-trigger-cooldown-sec');
    const phraseEl = document.getElementById('input-trigger-phrase');
    const holdEl = document.getElementById('input-trigger-hold-ms');
    const macroEl = document.getElementById('input-trigger-macro-name');
    const stepsEl = document.getElementById('textarea-trigger-steps');
    const goalEl = document.getElementById('input-trigger-goal');
    const speakEl = document.getElementById('input-trigger-speak-text');
    const labelEl = document.getElementById('input-trigger-action-label');
    const enChk = document.getElementById('chk-trigger-enabled');
    const aiEl = document.getElementById('input-trigger-ai-prompt');
    const aiStatus = document.getElementById('trigger-ai-status');
    const errEl = document.getElementById('trigger-modal-error');

    if (errEl) { errEl.style.display = 'none'; errEl.textContent = ''; }
    if (aiEl) aiEl.value = '';
    if (aiStatus) aiStatus.textContent = 'Soleneth will draft the When/If condition and Then action below for you to review or tweak.';

    // Populate event dropdown from active module's declarative trigger_events (grouped by category if present)
    if (evSel) {
        evSel.innerHTML = '';
        const grouped = new Map();
        (currentGameTriggerEvents || []).forEach(ev => {
            const cat = ev.category || '';
            if (!grouped.has(cat)) grouped.set(cat, []);
            grouped.get(cat).push(ev);
        });
        grouped.forEach((items, cat) => {
            if (cat) {
                const og = document.createElement('optgroup');
                og.label = cat;
                items.forEach(ev => {
                    const opt = document.createElement('option');
                    opt.value = ev.event;
                    opt.textContent = ev.label || ev.event;
                    og.appendChild(opt);
                });
                evSel.appendChild(og);
            } else {
                items.forEach(ev => {
                    const opt = document.createElement('option');
                    opt.value = ev.event;
                    opt.textContent = ev.label || ev.event;
                    evSel.appendChild(opt);
                });
            }
        });
        const customOpt = document.createElement('option');
        customOpt.value = '__custom__';
        customOpt.textContent = 'Custom Telemetry Event...';
        evSel.appendChild(customOpt);
    }

    const isEdit = Boolean(existingRule);
    if (titleEl) titleEl.textContent = isEdit ? `Edit Trigger: ${existingRule.name || existingRule.id}` : 'Add Event Trigger';
    if (idEl) idEl.value = isEdit ? (existingRule.id || '') : '';
    if (nameEl) { nameEl.value = isEdit ? (existingRule.name || '') : ''; nameEl.style.borderColor = ''; }

    const targetEv = isEdit ? (existingRule.event || '') : (currentGameTriggerEvents[0]?.event || '__custom__');
    const hasKnownEv = (currentGameTriggerEvents || []).some(e => e.event === targetEv);
    if (evSel) evSel.value = hasKnownEv ? targetEv : '__custom__';
    if (customEv) {
        customEv.value = hasKnownEv ? '' : targetEv;
        customEv.classList.toggle('hidden', hasKnownEv);
    }

    if (condEl) condEl.value = isEdit ? (existingRule.condition || '') : '';
    if (typeEl) typeEl.value = isEdit ? (existingRule.action_type || 'keybind') : 'keybind';
    if (delayEl) delayEl.value = isEdit ? String(existingRule.delay_ms || 0) : '0';
    if (cdEl) cdEl.value = isEdit ? String(existingRule.cooldown_sec != null ? existingRule.cooldown_sec : 5) : '5';
    if (phraseEl) phraseEl.value = isEdit ? (existingRule.phrase || '') : '';
    if (holdEl) holdEl.value = isEdit ? String(existingRule.hold_ms || 0) : '0';
    if (macroEl) macroEl.value = isEdit ? (existingRule.macro_name || '') : '';
    if (stepsEl) stepsEl.value = isEdit && Array.isArray(existingRule.steps) ? JSON.stringify(existingRule.steps, null, 2) : '[{"action": "click", "button": "right", "hold_ms": 5800}]';
    if (goalEl) goalEl.value = isEdit ? (existingRule.goal || '') : '';
    if (speakEl) speakEl.value = isEdit ? (existingRule.speak_text || '') : '';
    if (labelEl) labelEl.value = isEdit ? (existingRule.action_label || '') : '';
    if (enChk) enChk.checked = isEdit ? Boolean(existingRule.enabled) : true;

    syncTriggerActionFields();
    modal.classList.remove('hidden');
    if (nameEl) nameEl.focus();
}

function closeTriggerModal() {
    const modal = document.getElementById('modal-edit-trigger');
    if (modal) modal.classList.add('hidden');
}

async function handleGenerateTrigger() {
    const aiInput = document.getElementById('input-trigger-ai-prompt');
    const btn = document.getElementById('btn-generate-trigger');
    const statusEl = document.getElementById('trigger-ai-status');
    const instruction = (aiInput?.value || '').trim();
    if (!instruction) {
        if (aiInput) aiInput.focus();
        return;
    }
    if (btn) { btn.disabled = true; btn.textContent = 'Generating...'; }
    if (statusEl) statusEl.textContent = 'Soleneth is drafting your When/If -> Then trigger...';
    try {
        const res = await window.pywebview.api.generate_game_trigger_from_text(activeGameId, instruction);
        if (res && res.success && res.trigger) {
            const t = res.trigger;
            const nameEl = document.getElementById('input-trigger-name');
            const evSel = document.getElementById('select-trigger-event');
            const customEv = document.getElementById('input-trigger-custom-event');
            const condEl = document.getElementById('input-trigger-condition');
            const typeEl = document.getElementById('select-trigger-action-type');
            const delayEl = document.getElementById('input-trigger-delay-ms');
            const cdEl = document.getElementById('input-trigger-cooldown-sec');
            const phraseEl = document.getElementById('input-trigger-phrase');
            const holdEl = document.getElementById('input-trigger-hold-ms');
            const macroEl = document.getElementById('input-trigger-macro-name');
            const stepsEl = document.getElementById('textarea-trigger-steps');
            const goalEl = document.getElementById('input-trigger-goal');
            const speakEl = document.getElementById('input-trigger-speak-text');
            const labelEl = document.getElementById('input-trigger-action-label');

            if (nameEl && t.name) nameEl.value = t.name;
            if (t.event && evSel) {
                const known = (currentGameTriggerEvents || []).some(e => e.event === t.event);
                evSel.value = known ? t.event : '__custom__';
                if (customEv) {
                    customEv.value = known ? '' : t.event;
                    customEv.classList.toggle('hidden', known);
                }
            }
            if (condEl && t.condition !== undefined) condEl.value = t.condition || '';
            if (typeEl && t.action_type) typeEl.value = t.action_type;
            if (delayEl && t.delay_ms != null) delayEl.value = String(t.delay_ms);
            if (cdEl && t.cooldown_sec != null) cdEl.value = String(t.cooldown_sec);
            if (phraseEl && t.phrase) phraseEl.value = t.phrase;
            if (holdEl && t.hold_ms != null) holdEl.value = String(t.hold_ms);
            if (macroEl && t.macro_name) macroEl.value = t.macro_name;
            if (stepsEl && Array.isArray(t.steps)) stepsEl.value = JSON.stringify(t.steps, null, 2);
            if (goalEl && t.goal) goalEl.value = t.goal;
            if (speakEl && t.speak_text) speakEl.value = t.speak_text;
            if (labelEl && t.action_label) labelEl.value = t.action_label;
            syncTriggerActionFields();
            if (statusEl) statusEl.textContent = 'Draft ready! Review or tweak the fields below, then click Save Trigger.';
        } else if (statusEl) {
            statusEl.textContent = (res && res.error) || 'Could not draft trigger.';
        }
    } catch (e) {
        console.error("generate_game_trigger_from_text error:", e);
        if (statusEl) statusEl.textContent = 'Error generating trigger.';
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = '✨ Generate'; }
    }
}

async function handleConfirmSaveTrigger() {
    if (!activeGameId) return;
    const idEl = document.getElementById('input-trigger-id');
    const nameEl = document.getElementById('input-trigger-name');
    const evSel = document.getElementById('select-trigger-event');
    const customEv = document.getElementById('input-trigger-custom-event');
    const condEl = document.getElementById('input-trigger-condition');
    const typeEl = document.getElementById('select-trigger-action-type');
    const delayEl = document.getElementById('input-trigger-delay-ms');
    const cdEl = document.getElementById('input-trigger-cooldown-sec');
    const phraseEl = document.getElementById('input-trigger-phrase');
    const holdEl = document.getElementById('input-trigger-hold-ms');
    const macroEl = document.getElementById('input-trigger-macro-name');
    const stepsEl = document.getElementById('textarea-trigger-steps');
    const goalEl = document.getElementById('input-trigger-goal');
    const speakEl = document.getElementById('input-trigger-speak-text');
    const labelEl = document.getElementById('input-trigger-action-label');
    const enChk = document.getElementById('chk-trigger-enabled');
    const errEl = document.getElementById('trigger-modal-error');

    const name = (nameEl?.value || '').trim();
    const selVal = evSel ? evSel.value : '__custom__';
    const eventName = selVal === '__custom__' ? (customEv?.value || '').trim() : selVal;
    const evObj = (currentGameTriggerEvents || []).find(e => e.event === eventName);
    const actionType = typeEl ? typeEl.value : 'keybind';

    if (!name) {
        if (nameEl) { nameEl.style.borderColor = 'var(--accent-rose)'; nameEl.focus(); }
        return;
    }
    if (!eventName) {
        if (errEl) { errEl.textContent = 'Please select or enter a telemetry event name.'; errEl.style.display = 'block'; }
        return;
    }

    let parsedSteps = null;
    if (actionType === 'key_sequence') {
        try {
            parsedSteps = JSON.parse(stepsEl?.value || '[]');
            if (!Array.isArray(parsedSteps) || parsedSteps.length === 0) {
                throw new Error('Steps must be a non-empty JSON array.');
            }
        } catch (parseErr) {
            if (errEl) { errEl.textContent = `Invalid steps JSON: ${parseErr.message}`; errEl.style.display = 'block'; }
            return;
        }
    }

    const rule = {
        id: (idEl?.value || '').trim(),
        name,
        event: eventName,
        event_label: evObj ? evObj.label : eventName,
        condition: (condEl?.value || '').trim(),
        action_type: actionType,
        action_label: (labelEl?.value || '').trim(),
        phrase: (phraseEl?.value || '').trim(),
        hold_ms: parseInt(holdEl?.value || '0', 10) || 0,
        macro_name: (macroEl?.value || '').trim(),
        steps: parsedSteps,
        goal: (goalEl?.value || '').trim(),
        speak_text: (speakEl?.value || '').trim(),
        delay_ms: parseInt(delayEl?.value || '0', 10) || 0,
        cooldown_sec: parseFloat(cdEl?.value || '5') || 0,
        enabled: Boolean(enChk ? enChk.checked : true),
    };

    try {
        const res = await window.pywebview.api.save_game_trigger(activeGameId, rule);
        if (res && res.success) {
            currentGameTriggersList = res.triggers || [];
            closeTriggerModal();
            renderGameTriggersTable(currentGameTriggersList);
        } else if (errEl) {
            errEl.textContent = (res && res.error) || 'Failed to save trigger.';
            errEl.style.display = 'block';
        }
    } catch (e) {
        console.error("save_game_trigger error:", e);
    }
}

async function handleScanGamePois(e) {
    if (!activeGameId || !window.pywebview?.api?.scan_game_pois) return;
    const btn = e ? e.currentTarget : document.getElementById('btn-scan-pois');
    const origText = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '🔍 Scanning...'; }
    try {
        const res = await window.pywebview.api.scan_game_pois(activeGameId);
        if (res && res.success) {
            renderGamePoisTable(res.pois || []);
            const added = Number(res.added || 0);
            const updated = Number(res.updated || 0);
            const msg = (added > 0 || updated > 0)
                ? `POI scan complete: ${added} added, ${updated} updated.`
                : 'POI scan complete: all known POIs are already up to date.';
            if (window.solenethUI?.showToast) {
                window.solenethUI.showToast(msg);
            }
        } else {
            alert((res && res.error) || 'Failed to scan POIs.');
        }
    } catch (err) {
        console.error("scan_game_pois error:", err);
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = origText; }
    }
}

function renderCopilotLog(entries) {
    const listEl = document.getElementById('copilot-log-list');
    const badgeEl = document.getElementById('badge-copilot-count');
    if (!listEl) return;

    const list = Array.isArray(entries) ? entries : [];
    if (badgeEl) badgeEl.textContent = list.length;

    if (list.length === 0) {
        listEl.innerHTML = `
            <div style="padding: 24px 12px; text-align: center; color: var(--text-dim); font-size: 0.8rem;">
                No co-pilot observations logged yet.<br>
                Soleneth records landmarks, clues, and milestones as you explore.
            </div>
        `;
        return;
    }

    listEl.innerHTML = '';
    const reversed = [...list].reverse();
    reversed.forEach(entry => {
        const item = document.createElement('div');
        item.className = 'copilot-entry-item';
        const cat = String(entry.category || 'intel').toLowerCase().replace(/[^a-z0-9_-]/g, '');
        const catClass = `cat-${cat}`;
        const locText = entry.location ? `📍 ${escapeGameHtml(entry.location)}` : '';
        const timeText = escapeGameHtml(entry.time_str || '');
        const entryId = String(entry.id || '');

        item.innerHTML = `
            <div class="copilot-entry-header">
                <div style="display: flex; align-items: center;">
                    <span class="copilot-entry-cat ${catClass}">${escapeGameHtml(cat)}</span>
                    ${locText ? `<span class="copilot-entry-loc">${locText}</span>` : ''}
                </div>
                <div class="copilot-entry-right" style="display: flex; align-items: center; gap: 6px;">
                    <span style="font-size: 0.68rem; color: var(--text-dim);">${timeText}</span>
                </div>
            </div>
            <div class="copilot-entry-summary">${escapeGameHtml(entry.summary || '')}</div>
        `;
        const rightContainer = item.querySelector('.copilot-entry-right');
        if (rightContainer) {
            const delBtn = document.createElement('button');
            delBtn.type = 'button';
            delBtn.className = 'copilot-entry-del';
            delBtn.title = 'Dismiss';
            delBtn.textContent = '✕';
            delBtn.onclick = () => deleteCopilotEntry(entryId);
            rightContainer.appendChild(delBtn);
        }
        listEl.appendChild(item);
    });
}

async function deleteCopilotEntry(entryId) {
    if (!activeGameId || !entryId) return;
    try {
        const res = await window.pywebview.api.delete_copilot_log_entry(activeGameId, entryId);
        if (res && res.success) {
            const profile = currentGamesData?.profiles?.[activeGameId];
            if (profile && Array.isArray(profile.copilot_log)) {
                profile.copilot_log = profile.copilot_log.filter(e => e.id !== entryId);
                renderCopilotLog(profile.copilot_log);
            }
        }
    } catch (e) {
        console.error("deleteCopilotEntry error:", e);
    }
}

async function handleClearCopilotLog() {
    if (!activeGameId) return;
    if (!confirm("Clear all Co-Pilot observations and milestone entries for this game?")) return;
    try {
        const res = await window.pywebview.api.clear_copilot_log(activeGameId);
        if (res && res.success) {
            const profile = currentGamesData?.profiles?.[activeGameId];
            if (profile) profile.copilot_log = [];
            renderCopilotLog([]);
        }
    } catch (e) {
        console.error("handleClearCopilotLog error:", e);
    }
}

// --- Modal & In-App Dialog Controllers ---

function openAddGameModal() {
    const modal = document.getElementById('modal-add-game');
    if (!modal) return;
    const nameInput = document.getElementById('input-add-game-name');
    const procInput = document.getElementById('input-add-game-proc');
    const procPanel = document.getElementById('panel-running-processes');
    if (nameInput) {
        nameInput.value = '';
        nameInput.style.borderColor = '';
    }
    if (procInput) procInput.value = '';
    if (procPanel) procPanel.classList.add('hidden');
    resetAddGameRepoMatch();
    modal.classList.remove('hidden');
    if (nameInput) nameInput.focus();
}

function closeAddGameModal() {
    const modal = document.getElementById('modal-add-game');
    if (modal) modal.classList.add('hidden');
    resetAddGameRepoMatch();
}

async function handleBrowseGameExe() {
    try {
        const res = await window.pywebview.api.browse_game_executable();
        if (res && res.success) {
            const procInput = document.getElementById('input-add-game-proc');
            const nameInput = document.getElementById('input-add-game-name');
            if (procInput) {
                procInput.value = res.file_path || res.file_name || '';
                procInput.style.borderColor = 'var(--accent-emerald)';
                procInput.style.boxShadow = '0 0 0 2px rgba(16, 185, 129, 0.25)';
                setTimeout(() => {
                    if (procInput) {
                        procInput.style.borderColor = '';
                        procInput.style.boxShadow = '';
                    }
                }, 3000);
                procInput.dispatchEvent(new Event('input', { bubbles: true }));
                procInput.dispatchEvent(new Event('change', { bubbles: true }));
                procInput.scrollLeft = procInput.scrollWidth;
            }
            if (nameInput && !nameInput.value.trim()) {
                nameInput.value = res.suggested_name || '';
                nameInput.dispatchEvent(new Event('input', { bubbles: true }));
                nameInput.dispatchEvent(new Event('change', { bubbles: true }));
            }
        }
    } catch (err) {
        console.error("Failed browsing game executable:", err);
    }
}

let cachedRunningProcesses = null;

async function toggleRunningProcesses() {
    const panel = document.getElementById('panel-running-processes');
    if (!panel) return;
    const isHidden = panel.classList.contains('hidden');
    if (isHidden) {
        panel.classList.remove('hidden');
        await loadRunningProcesses();
    } else {
        panel.classList.add('hidden');
    }
}

async function loadRunningProcesses() {
    const list = document.getElementById('list-running-processes');
    if (!list) return;
    list.innerHTML = '<div style="padding: 12px; text-align: center; color: var(--text-dim); font-size: 0.8rem;">Scanning running processes...</div>';
    try {
        const res = await window.pywebview.api.get_running_processes();
        cachedRunningProcesses = res;
        renderRunningProcessesList(res);
    } catch (err) {
        list.innerHTML = '<div style="padding: 12px; text-align: center; color: var(--accent-rose); font-size: 0.8rem;">Could not load running processes.</div>';
    }
}

function renderRunningProcessesList(data, filterText = '') {
    const list = document.getElementById('list-running-processes');
    if (!list) return;
    list.innerHTML = '';

    const q = (filterText || '').toLowerCase().trim();
    const apps = (data && data.applications) || [];
    const procs = (data && data.processes) || [];

    const filteredApps = apps.filter(a => !q || a.name.toLowerCase().includes(q) || (a.title && a.title.toLowerCase().includes(q)));
    const filteredProcs = procs.filter(p => !q || p.toLowerCase().includes(q));

    if (filteredApps.length === 0 && filteredProcs.length === 0) {
        list.innerHTML = '<div style="padding: 12px; text-align: center; color: var(--text-dim); font-size: 0.8rem;">No matching processes found.</div>';
        return;
    }

    // 1. Applications with windows
    if (filteredApps.length > 0) {
        const sectionHeader = document.createElement('div');
        sectionHeader.style.cssText = 'padding: 6px 10px; background: rgba(59, 130, 246, 0.08); font-size: 0.72rem; color: var(--accent-cyan); font-weight: 700;';
        sectionHeader.textContent = 'RUNNING WINDOWED APPLICATIONS';
        list.appendChild(sectionHeader);

        filteredApps.forEach(app => {
            const item = document.createElement('div');
            item.className = 'proc-item';
            item.innerHTML = `
                <span class="proc-item-title">🪟 ${escapeGameHtml(app.title || app.name)}</span>
                <span class="proc-item-exe">${escapeGameHtml(app.name)}</span>
            `;
            item.onclick = () => selectRunningProcess(app.name, app.title);
            list.appendChild(item);
        });
    }

    // 2. All running processes
    if (filteredProcs.length > 0) {
        const sectionHeader = document.createElement('div');
        sectionHeader.style.cssText = 'padding: 6px 10px; background: var(--bg-panel); font-size: 0.72rem; color: var(--text-muted); font-weight: 700;';
        sectionHeader.textContent = 'ALL RUNNING PROCESSES';
        list.appendChild(sectionHeader);

        filteredProcs.forEach(pname => {
            const item = document.createElement('div');
            item.className = 'proc-item';
            item.innerHTML = `
                <span class="proc-item-title" style="color: var(--text-secondary);">⚡ ${escapeGameHtml(pname)}</span>
                <span class="proc-item-exe">${escapeGameHtml(pname)}</span>
            `;
            item.onclick = () => selectRunningProcess(pname);
            list.appendChild(item);
        });
    }
}

function selectRunningProcess(exeName, windowTitle = '') {
    const procInput = document.getElementById('input-add-game-proc');
    const nameInput = document.getElementById('input-add-game-name');
    if (procInput) procInput.value = exeName;
    if (nameInput && !nameInput.value.trim()) {
        let clean = windowTitle || exeName.replace(/\.exe$/i, '');
        clean = clean.replace(/([a-z])([A-Z0-9])/g, '$1 $2').replace(/[_-]/g, ' ').trim();
        nameInput.value = clean.charAt(0).toUpperCase() + clean.slice(1);
    }
    const panel = document.getElementById('panel-running-processes');
    if (panel) panel.classList.add('hidden');
    scheduleAddGameRepoLookup();
}

function handleFilterRunningProcesses(e) {
    const query = e.target.value;
    if (cachedRunningProcesses) {
        renderRunningProcessesList(cachedRunningProcesses, query);
    }
}

async function handleOpenTaskManager() {
    try {
        await window.pywebview.api.open_task_manager();
    } catch (err) {
        console.error("Failed opening task manager:", err);
    }
}

async function handleConfirmAddGame() {
    const nameInput = document.getElementById('input-add-game-name');
    const procInput = document.getElementById('input-add-game-proc');
    const name = (nameInput?.value || '').trim();
    const proc = (procInput?.value || '').trim();

    if (!name) {
        if (nameInput) {
            nameInput.style.borderColor = 'var(--accent-rose)';
            nameInput.focus();
        }
        return;
    }

    try {
        const res = await window.pywebview.api.add_game_profile(name, proc);
        if (res && res.success) {
            closeAddGameModal();
            await loadGamesUI();
        } else {
            alert((res && res.error) || 'Failed to add game profile.');
        }
    } catch (err) {
        console.error("add_game_profile error:", err);
    }
}

// Add Keybind Modal Handlers
let addKeybindScope = 'game';

function _populateAppSelectOptions(selectEl, selectedVal = 'Global') {
    if (!selectEl) return;
    const prof = currentGamesData?.profiles?.[activeGameId];
    const apps = Array.isArray(prof?.companion_apps) ? prof.companion_apps : [];
    const names = ['Global'];
    apps.forEach(app => {
        const label = String(app?.name || app?.id || '').trim();
        if (label && !names.includes(label)) names.push(label);
    });
    selectEl.innerHTML = '';
    names.forEach(n => {
        const opt = document.createElement('option');
        opt.value = n;
        opt.textContent = n;
        selectEl.appendChild(opt);
    });
    selectEl.value = names.includes(selectedVal) ? selectedVal : 'Global';
}

function openAddKeybindModal(scope = 'game') {
    if (!activeGameId) {
        alert("Please select or add a game first.");
        return;
    }
    addKeybindScope = (scope === 'third_party') ? 'third_party' : 'game';
    const modal = document.getElementById('modal-add-keybind');
    if (!modal) return;
    const p = document.getElementById('input-bind-phrase');
    const k = document.getElementById('input-bind-key');
    const m = document.getElementById('input-bind-mods');
    const d = document.getElementById('input-bind-desc');
    const appField = document.getElementById('field-bind-app');
    const appSel = document.getElementById('select-bind-app');
    if (p) { p.value = ''; p.style.borderColor = ''; }
    if (k) { k.value = ''; k.style.borderColor = ''; }
    if (m) m.value = '';
    if (d) d.value = '';
    if (appField) appField.classList.toggle('hidden', addKeybindScope !== 'third_party');
    if (appSel && addKeybindScope === 'third_party') {
        _populateAppSelectOptions(appSel, 'Global');
    }
    modal.classList.remove('hidden');
    if (p) p.focus();
}

function closeAddKeybindModal() {
    const modal = document.getElementById('modal-add-keybind');
    if (modal) modal.classList.add('hidden');
}

async function handleConfirmAddKeybind() {
    const p = document.getElementById('input-bind-phrase');
    const k = document.getElementById('input-bind-key');
    const m = document.getElementById('input-bind-mods');
    const d = document.getElementById('input-bind-desc');
    const appSel = document.getElementById('select-bind-app');

    const phrase = (p?.value || '').trim();
    const key = (k?.value || '').trim();
    const modsInput = (m?.value || '').trim();
    const modifiers = modsInput ? modsInput.split(',').map(s => s.trim().toLowerCase()).filter(Boolean) : [];
    const desc = (d?.value || '').trim() || phrase;

    if (!phrase) {
        if (p) { p.style.borderColor = 'var(--accent-rose)'; p.focus(); }
        return;
    }
    if (!key) {
        if (k) { k.style.borderColor = 'var(--accent-rose)'; k.focus(); }
        return;
    }

    try {
        if (addKeybindScope === 'third_party') {
            const appName = (appSel?.value || 'Global').trim() || 'Global';
            const res = await window.pywebview.api.save_third_party_keybind(activeGameId, phrase, key, modifiers, desc, appName);
            if (res && res.success) {
                currentGamesData.profiles[activeGameId].third_party_keybinds = res.third_party_keybinds;
                closeAddKeybindModal();
                renderActiveGameDetail();
            }
        } else {
            const res = await window.pywebview.api.save_game_keybind(activeGameId, phrase, key, modifiers, desc);
            if (res && res.success) {
                currentGamesData.profiles[activeGameId].keybinds = res.keybinds;
                closeAddKeybindModal();
                renderActiveGameDetail();
            }
        }
    } catch (e) {
        console.error("save keybind error:", e);
    }
}

// Legacy alias pointing to modern in-app modal
const promptAddGame = openAddGameModal;

// Delete Active Game Profile
async function promptDeleteGame() {
    if (!activeGameId || !currentGamesData || !currentGamesData.profiles || !currentGamesData.profiles[activeGameId]) {
        return;
    }
    const profile = currentGamesData.profiles[activeGameId];
    if (!confirm(`Are you sure you want to delete "${profile.display_name || activeGameId}" and all its macros?`)) {
        return;
    }
    try {
        const res = await window.pywebview.api.delete_game_profile(activeGameId);
        if (res && res.success) {
            await loadGamesUI();
        } else {
            alert((res && res.error) || "Failed to delete game profile.");
        }
    } catch (e) {
        console.error("delete_game_profile error:", e);
    }
}

// Macro Testing
async function testMacro(phrase) {
    try {
        const res = await window.pywebview.api.test_game_macro(phrase);
        if (res && res.status === 'executed') {
            console.log(`Pulsed ${phrase} via DirectInput`);
        } else {
            alert((res && res.message) || 'Execution error');
        }
    } catch (e) {
        console.error("testMacro error:", e);
    }
}

// Macro Deletion
async function deleteMacro(phrase) {
    if (!confirm(`Delete voice trigger "${phrase}"?`)) return;
    try {
        const res = await window.pywebview.api.delete_game_keybind(activeGameId, phrase);
        if (res && res.success) {
            currentGamesData.profiles[activeGameId].keybinds = res.keybinds;
            renderActiveGameDetail();
        }
    } catch (e) {
        console.error("deleteMacro error:", e);
    }
}

async function deleteThirdPartyKeybind(phrase) {
    if (!confirm(`Delete 3rd-party voice trigger "${phrase}"?`)) return;
    try {
        const res = await window.pywebview.api.delete_third_party_keybind(activeGameId, phrase);
        if (res && res.success) {
            currentGamesData.profiles[activeGameId].third_party_keybinds = res.third_party_keybinds;
            renderActiveGameDetail();
        }
    } catch (e) {
        console.error("deleteThirdPartyKeybind error:", e);
    }
}

let _gameVrSaveTimer = null;
let _gameVrControlsWired = false;

function _formatGameVrSliderDisplay(id, rawVal) {
    const num = Number(rawVal);
    switch (id) {
        case 'gameVrScaleSlider':
            return { valId: 'gameVrScaleVal', text: `${num.toFixed(2)}x` };
        case 'gameVrOpacitySlider':
            return { valId: 'gameVrOpacityVal', text: `${Math.round(num)}%` };
        case 'gameVrOffsetXSlider':
            return { valId: 'gameVrOffsetXVal', text: `${num > 0 ? '+' : ''}${num.toFixed(2)} m` };
        case 'gameVrOffsetYSlider':
            return { valId: 'gameVrOffsetYVal', text: `${num > 0 ? '+' : ''}${num.toFixed(2)} m` };
        case 'gameVrDepthSlider':
            return { valId: 'gameVrDepthVal', text: `${num.toFixed(2)} m` };
        case 'gameVrCurvatureSlider':
            return { valId: 'gameVrCurvatureVal', text: `${Math.round(num)}%` };
        case 'gameVrRollSlider':
            return { valId: 'gameVrRollVal', text: `${num > 0 ? '+' : ''}${Math.round(num)}°` };
        case 'gameVrYawSlider':
            return { valId: 'gameVrYawVal', text: `${num > 0 ? '+' : ''}${Math.round(num)}°` };
        case 'gameVrPitchSlider':
            return { valId: 'gameVrPitchVal', text: `${num > 0 ? '+' : ''}${Math.round(num)}°` };
        case 'gameVrHmdSmoothingSlider':
            return { valId: 'gameVrHmdSmoothingVal', text: `${Math.round(num)}%` };
        case 'gameVrWristSmoothingSlider':
            return { valId: 'gameVrWristSmoothingVal', text: `${Math.round(num)}%` };
        default:
            return null;
    }
}

function _collectGameVrPayload() {
    const numVal = (id, fallback) => {
        const el = document.getElementById(id);
        const v = el ? parseFloat(el.value) : NaN;
        return Number.isFinite(v) ? v : fallback;
    };
    return {
        vr_anchor: document.getElementById('gameVrAnchorSelect')?.value || 'cockpit',
        vr_wrist_auto_hide: Boolean(document.getElementById('gameVrWristAutoHideCheck')?.checked ?? true),
        vr_scale: numVal('gameVrScaleSlider', 1.0),
        vr_opacity: numVal('gameVrOpacitySlider', 95) / 100.0,
        vr_x: numVal('gameVrOffsetXSlider', 0.0),
        vr_y: numVal('gameVrOffsetYSlider', -0.12),
        vr_depth: numVal('gameVrDepthSlider', 1.25),
        vr_curvature: numVal('gameVrCurvatureSlider', 12) / 100.0,
        vr_roll: numVal('gameVrRollSlider', 0),
        vr_yaw: numVal('gameVrYawSlider', 0),
        vr_pitch: numVal('gameVrPitchSlider', 0),
        vr_hmd_smoothing: numVal('gameVrHmdSmoothingSlider', 60) / 100.0,
        vr_wrist_smoothing: numVal('gameVrWristSmoothingSlider', 60) / 100.0,
    };
}

function renderGameVrTab(data) {
    if (!data) return;
    const overrideEnabled = Boolean(data.override_enabled);
    const chkOverride = document.getElementById('chkGameVrOverride');
    if (chkOverride) chkOverride.checked = overrideEnabled;

    const badge = document.getElementById('gameVrProfileBadge');
    if (badge) {
        const hmd = data.headset_name || 'Default HMD';
        badge.textContent = overrideEnabled ? `Override Active (${hmd})` : `Using Global Defaults (${hmd})`;
        badge.className = `step-status-pill ${overrideEnabled ? 'done' : 'pending'}`;
    }

    const body = document.getElementById('gameVrOverrideBody');
    if (body) {
        body.style.opacity = overrideEnabled ? '1' : '0.45';
        body.style.pointerEvents = overrideEnabled ? 'auto' : 'none';
    }

    const presetSel = document.getElementById('gameVrPresetSelect');
    if (presetSel) {
        const presets = data.presets && typeof data.presets === 'object' ? data.presets : {};
        const names = Object.keys(presets);
        presetSel.innerHTML = '';
        (names.length ? names : ['Default']).forEach((name) => {
            const opt = document.createElement('option');
            opt.value = name;
            opt.textContent = name;
            presetSel.appendChild(opt);
        });
        if (data.active_preset && names.includes(data.active_preset)) {
            presetSel.value = data.active_preset;
        }
    }

    const autoWrap = document.getElementById('gameVrAutoSwitchWrap');
    const chkAuto = document.getElementById('chkGameVrAutoSwitch');
    if (autoWrap) {
        autoWrap.style.display = data.has_auto_switch_triggers ? 'block' : 'none';
    }
    if (chkAuto) {
        chkAuto.checked = Boolean(data.auto_switch_enabled);
    }

    const s = data.settings || {};
    const anchorSel = document.getElementById('gameVrAnchorSelect');
    if (anchorSel) anchorSel.value = s.vr_anchor || 'cockpit';

    const wristHideChk = document.getElementById('gameVrWristAutoHideCheck');
    if (wristHideChk) wristHideChk.checked = (s.vr_wrist_auto_hide !== false);

    const sliderValues = {
        gameVrScaleSlider: Number(s.vr_scale ?? 1.0).toFixed(2),
        gameVrOpacitySlider: String(Math.round(Number(s.vr_opacity ?? 0.95) * 100)),
        gameVrOffsetXSlider: Number(s.vr_x ?? 0.0).toFixed(2),
        gameVrOffsetYSlider: Number(s.vr_y ?? -0.12).toFixed(2),
        gameVrDepthSlider: Number(s.vr_depth ?? 1.25).toFixed(2),
        gameVrCurvatureSlider: String(Math.round(Number(s.vr_curvature ?? 0.12) * 100)),
        gameVrRollSlider: String(Math.round(Number(s.vr_roll ?? 0))),
        gameVrYawSlider: String(Math.round(Number(s.vr_yaw ?? 0))),
        gameVrPitchSlider: String(Math.round(Number(s.vr_pitch ?? 0))),
        gameVrHmdSmoothingSlider: String(Math.round(Number(s.vr_hmd_smoothing ?? 0.60) * 100)),
        gameVrWristSmoothingSlider: String(Math.round(Number(s.vr_wrist_smoothing ?? 0.60) * 100)),
    };

    Object.entries(sliderValues).forEach(([sliderId, val]) => {
        const el = document.getElementById(sliderId);
        if (el) el.value = val;
        const dispInfo = _formatGameVrSliderDisplay(sliderId, val);
        if (dispInfo) {
            const dispEl = document.getElementById(dispInfo.valId);
            if (dispEl) dispEl.textContent = dispInfo.text;
        }
    });
}
window.renderGameVrTab = renderGameVrTab;

async function refreshGameVrTab(gameId) {
    const gid = gameId || activeGameId;
    if (!gid || !window.pywebview?.api?.get_game_vr_settings) return;
    try {
        const res = await window.pywebview.api.get_game_vr_settings(gid);
        if (res && res.success && gid === activeGameId) {
            renderGameVrTab(res);
        }
    } catch (err) {
        console.warn('Could not load per-game VR settings:', err);
    }
}
window.refreshGameVrTab = refreshGameVrTab;

function _scheduleGameVrSave() {
    if (!activeGameId || !window.pywebview?.api?.update_game_vr_settings) return;
    const targetGid = activeGameId;
    clearTimeout(_gameVrSaveTimer);
    _gameVrSaveTimer = setTimeout(async () => {
        try {
            await window.pywebview.api.update_game_vr_settings(targetGid, _collectGameVrPayload());
        } catch (err) {
            console.warn('Could not update per-game VR settings:', err);
        }
    }, 120);
}

function wireGameVrControls() {
    if (_gameVrControlsWired) return;
    _gameVrControlsWired = true;

    const chkOverride = document.getElementById('chkGameVrOverride');
    if (chkOverride) {
        chkOverride.addEventListener('change', async () => {
            if (!activeGameId || !window.pywebview?.api?.set_game_vr_override) return;
            const res = await window.pywebview.api.set_game_vr_override(activeGameId, Boolean(chkOverride.checked));
            if (res && res.success) renderGameVrTab(res);
        });
    }

    const presetSel = document.getElementById('gameVrPresetSelect');
    const presetInp = document.getElementById('gameVrPresetNameInput');
    const btnSavePreset = document.getElementById('btnGameSaveVrPreset');
    const btnDelPreset = document.getElementById('btnGameDeleteVrPreset');
    const chkAutoSwitch = document.getElementById('chkGameVrAutoSwitch');

    if (presetSel) {
        presetSel.addEventListener('change', async () => {
            if (!activeGameId || !window.pywebview?.api?.apply_vr_preset) return;
            await window.pywebview.api.apply_vr_preset(presetSel.value, activeGameId);
            await refreshGameVrTab(activeGameId);
        });
    }
    if (btnSavePreset) {
        btnSavePreset.addEventListener('click', async () => {
            if (!activeGameId || !window.pywebview?.api?.save_vr_preset) return;
            const name = (presetInp?.value || presetSel?.value || '').trim();
            if (!name) return;
            const res = await window.pywebview.api.save_vr_preset(name, activeGameId);
            if (res && res.success) {
                if (presetInp) presetInp.value = '';
                await refreshGameVrTab(activeGameId);
            }
        });
    }
    if (btnDelPreset) {
        btnDelPreset.addEventListener('click', async () => {
            if (!activeGameId || !window.pywebview?.api?.delete_vr_preset || !presetSel?.value) return;
            await window.pywebview.api.delete_vr_preset(presetSel.value, activeGameId);
            await refreshGameVrTab(activeGameId);
        });
    }
    if (chkAutoSwitch) {
        chkAutoSwitch.addEventListener('change', async () => {
            if (!activeGameId || !window.pywebview?.api?.set_vr_preset_auto_switch) return;
            await window.pywebview.api.set_vr_preset_auto_switch(Boolean(chkAutoSwitch.checked), activeGameId);
        });
    }

    document.getElementById('btnGameRecenterVrHud')?.addEventListener('click', async () => {
        if (window.pywebview?.api?.recenter_vr_hud) {
            await window.pywebview.api.recenter_vr_hud();
        }
    });
    document.getElementById('btnGameResetVrSettings')?.addEventListener('click', async () => {
        if (!activeGameId || !window.pywebview?.api?.reset_game_vr_settings) return;
        const res = await window.pywebview.api.reset_game_vr_settings(activeGameId);
        if (res && res.success) {
            await refreshGameVrTab(activeGameId);
        }
    });

    document.getElementById('gameVrAnchorSelect')?.addEventListener('change', _scheduleGameVrSave);
    document.getElementById('gameVrWristAutoHideCheck')?.addEventListener('change', _scheduleGameVrSave);

    [
        'gameVrScaleSlider',
        'gameVrOpacitySlider',
        'gameVrOffsetXSlider',
        'gameVrOffsetYSlider',
        'gameVrDepthSlider',
        'gameVrCurvatureSlider',
        'gameVrRollSlider',
        'gameVrYawSlider',
        'gameVrPitchSlider',
        'gameVrHmdSmoothingSlider',
        'gameVrWristSmoothingSlider',
    ].forEach((sliderId) => {
        const el = document.getElementById(sliderId);
        if (!el) return;
        el.addEventListener('input', () => {
            const dispInfo = _formatGameVrSliderDisplay(sliderId, el.value);
            if (dispInfo) {
                const dispEl = document.getElementById(dispInfo.valId);
                if (dispEl) dispEl.textContent = dispInfo.text;
            }
            _scheduleGameVrSave();
        });
    });

    document.querySelectorAll('#game-subtab-vr .vr-step-btn').forEach((btn) => {
        if (btn.dataset.wiredVrStep) return;
        btn.dataset.wiredVrStep = '1';
        btn.addEventListener('click', () => {
            const targetId = btn.dataset.target;
            const delta = parseFloat(btn.dataset.step || '0');
            const slider = targetId ? document.getElementById(targetId) : null;
            if (!slider || !Number.isFinite(delta)) return;
            const minV = parseFloat(slider.min);
            const maxV = parseFloat(slider.max);
            const curV = parseFloat(slider.value || '0');
            let nextV = curV + delta;
            if (Number.isFinite(minV)) nextV = Math.max(minV, nextV);
            if (Number.isFinite(maxV)) nextV = Math.min(maxV, nextV);
            const stepStr = String(slider.step || '1');
            const decimals = stepStr.includes('.') ? stepStr.split('.')[1].length : 0;
            slider.value = nextV.toFixed(decimals);
            slider.dispatchEvent(new Event('input', { bubbles: true }));
        });
    });
}

let _gameHudTabControlsWired = false;
let _lastHudTabSettings = null;
let _editingHudTabId = null;

function formatHudTabDisplayLabel(label) {
    const clean = String(label || '').trim() || 'Tab';
    return /\bhud$/i.test(clean) ? clean : `${clean} HUD`;
}

function _parseHudPhrases(raw) {
    const seen = new Set();
    const out = [];
    String(raw || '').split(',').forEach((part) => {
        const norm = part.trim().replace(/\s+/g, ' ').toLowerCase();
        if (norm && !seen.has(norm)) {
            seen.add(norm);
            out.push(norm);
        }
    });
    return out;
}

function _showHudTabFeedback(msg, isError = false) {
    const statusEl = document.getElementById('gameHudTabVoiceStatus');
    if (statusEl) {
        statusEl.textContent = msg || '';
        statusEl.style.color = isError ? 'var(--accent-rose)' : '';
    }
    if (msg && window.solenethUI?.showToast) {
        window.solenethUI.showToast(msg);
    }
}

function renderGameHudTabSettings(data) {
    _lastHudTabSettings = data || null;
    const kbVal = (data && data.cycle_hotkey) ? data.cycle_hotkey : 'Not Set';
    const kbDisp = document.getElementById('hudTabCycleKeybindDisplay');
    if (kbDisp) {
        kbDisp.textContent = kbVal;
    }
    if (window.solenethUI && typeof window.solenethUI.syncHudTabCycleKeybindUI === 'function') {
        window.solenethUI.syncHudTabCycleKeybindUI(kbVal);
    }
    const ctrlDisp = document.getElementById('hudTabCycleControllerBindDisplay');
    if (ctrlDisp) {
        ctrlDisp.textContent = (data && (data.cycle_controller_display || data.cycle_controller_binding))
            ? (data.cycle_controller_display || data.cycle_controller_binding)
            : 'Not Set';
    }

    const tbody = document.getElementById('tbody-game-hud-tabs');
    const badge = document.getElementById('badge-hud-tabs-count');
    const resetBtn = document.getElementById('btnResetGameHudTabVoice');
    const statusEl = document.getElementById('gameHudTabVoiceStatus');
    if (!tbody) return;

    tbody.innerHTML = '';
    const tabs = Array.isArray(data?.hud_tabs) ? data.hud_tabs : [];
    const hasPanel = Boolean(data?.has_panel && tabs.length > 0);
    if (!hasPanel) {
        _editingHudTabId = null;
        if (badge) badge.textContent = '0';
        if (resetBtn) resetBtn.disabled = true;
        tbody.innerHTML = '<tr><td colspan="3" style="text-align: center; color: var(--text-muted); padding: 16px;">This game module does not declare custom HUD tabs.</td></tr>';
        if (statusEl) {
            statusEl.textContent = '';
            statusEl.style.color = '';
        }
        return;
    }

    const allTabs = [
        { id: 'chat', label: 'Chat', isBuiltin: true },
        ...tabs.map((t) => ({ ...t, isBuiltin: false })),
    ];
    if (badge) badge.textContent = String(allTabs.length);
    if (resetBtn) resetBtn.disabled = false;

    const voiceMap = data?.voice_commands || {};
    const defaultMap = data?.default_voice_commands || {};
    const userOverrides = data?.user_overrides || {};

    allTabs.forEach((tab) => {
        const phrases = Array.isArray(voiceMap[tab.id]) ? voiceMap[tab.id] : [];
        const defPhrases = Array.isArray(defaultMap[tab.id]) ? defaultMap[tab.id] : [];
        const isCustom = Boolean(
            Array.isArray(userOverrides[tab.id]) &&
            userOverrides[tab.id].length > 0 &&
            JSON.stringify(phrases) !== JSON.stringify(defPhrases)
        );
        const displayLabel = formatHudTabDisplayLabel(tab.label);
        const isEditing = _editingHudTabId === tab.id;

        const tr = document.createElement('tr');

        const originTag = tab.isBuiltin
            ? '<span class="badge-status" style="font-size: 0.65rem; margin-left: 6px;">Built-in</span>'
            : '<span style="font-size: 0.65rem; color: var(--text-dim); margin-left: 6px;">(Module)</span>';
        const customTag = isCustom
            ? '<span class="badge-status badge-info" style="font-size: 0.65rem; margin-left: 6px;">(Custom)</span>'
            : '';

        const tdName = document.createElement('td');
        tdName.innerHTML = `<strong>${escapeGameHtml(displayLabel)}</strong>${originTag}`;
        tr.appendChild(tdName);

        const tdPhrases = document.createElement('td');
        if (isEditing) {
            const inp = document.createElement('input');
            inp.type = 'text';
            inp.className = 'hud-input hud-tab-inline-input';
            inp.value = phrases.join(', ');
            inp.placeholder = `e.g. hud ${tab.id}`;
            inp.style.cssText = 'width: 100%; padding: 5px 8px; font-size: 0.82rem;';
            const errEl = document.createElement('div');
            errEl.className = 'hud-tab-inline-error';
            errEl.style.cssText = 'display: none; color: var(--accent-rose); font-size: 0.74rem; margin-top: 4px;';
            tdPhrases.appendChild(inp);
            tdPhrases.appendChild(errEl);
            setTimeout(() => {
                try { inp.focus(); inp.select(); } catch (_) {}
            }, 0);
            inp.addEventListener('keydown', (ev) => {
                if (ev.key === 'Enter') {
                    ev.preventDefault();
                    tr.querySelector('.hud-tab-save-btn')?.click();
                } else if (ev.key === 'Escape') {
                    ev.preventDefault();
                    _editingHudTabId = null;
                    renderGameHudTabSettings(_lastHudTabSettings);
                }
            });
        } else {
            const formatted = phrases.length
                ? phrases.map((p) => `"${escapeGameHtml(p)}"`).join(', ')
                : '<span style="color: var(--text-muted);">No phrases</span>';
            tdPhrases.innerHTML = `<span>${formatted}</span>${customTag}`;
        }
        tr.appendChild(tdPhrases);

        const tdActions = document.createElement('td');
        tdActions.className = 'custom-macro-actions-cell';
        if (isEditing) {
            const saveBtn = document.createElement('button');
            saveBtn.type = 'button';
            saveBtn.className = 'btn-primary-sm hud-tab-save-btn';
            saveBtn.textContent = 'Save';
            saveBtn.onclick = async () => {
                const inp = tdPhrases.querySelector('.hud-tab-inline-input');
                const errEl = tdPhrases.querySelector('.hud-tab-inline-error');
                const parsed = _parseHudPhrases(inp ? inp.value : '');
                if (!parsed.length) {
                    if (errEl) {
                        errEl.textContent = 'Enter at least one non-empty voice phrase.';
                        errEl.style.display = 'block';
                    }
                    return;
                }
                if (!activeGameId || !window.pywebview?.api?.save_game_hud_tab_settings) return;
                try {
                    const res = await window.pywebview.api.save_game_hud_tab_settings(activeGameId, {
                        tab_id: tab.id,
                        phrases: parsed,
                    });
                    if (res && res.success) {
                        _editingHudTabId = null;
                        renderGameHudTabSettings(res);
                        _showHudTabFeedback(`Saved phrases for ${displayLabel}`);
                    } else {
                        const msg = res?.error || 'Failed to save phrases.';
                        if (errEl) {
                            errEl.textContent = msg;
                            errEl.style.display = 'block';
                        }
                    }
                } catch (err) {
                    console.error('save_game_hud_tab_settings error:', err);
                    _showHudTabFeedback('Failed to save HUD tab phrases.', true);
                }
            };

            const cancelBtn = document.createElement('button');
            cancelBtn.type = 'button';
            cancelBtn.className = 'btn-secondary-sm';
            cancelBtn.style.marginLeft = '4px';
            cancelBtn.textContent = 'Cancel';
            cancelBtn.onclick = () => {
                _editingHudTabId = null;
                renderGameHudTabSettings(_lastHudTabSettings);
            };

            tdActions.appendChild(saveBtn);
            tdActions.appendChild(cancelBtn);
        } else {
            const editBtn = document.createElement('button');
            editBtn.type = 'button';
            editBtn.className = 'btn-secondary-sm';
            editBtn.textContent = 'Edit';
            editBtn.onclick = () => {
                _editingHudTabId = tab.id;
                renderGameHudTabSettings(_lastHudTabSettings);
            };

            tdActions.appendChild(editBtn);
        }
        tr.appendChild(tdActions);

        tbody.appendChild(tr);
    });

    if (statusEl && !statusEl.textContent) {
        statusEl.textContent = data?.has_user_overrides
            ? 'Custom per-game voice overrides active.'
            : 'Using module default voice commands.';
        statusEl.style.color = '';
    }
}

async function refreshGameHudTabSettings(gameId) {
    const gid = gameId || activeGameId;
    if (!gid) return;
    if (!window.pywebview?.api?.get_game_hud_tab_settings) {
        console.warn('get_game_hud_tab_settings API not available.');
        return;
    }
    try {
        const res = await window.pywebview.api.get_game_hud_tab_settings(gid);
        if (res && res.success && gid === activeGameId) {
            _editingHudTabId = null;
            renderGameHudTabSettings(res);
        } else if (res && !res.success) {
            console.warn('get_game_hud_tab_settings returned error:', res.error);
        }
    } catch (err) {
        console.error('Could not load HUD tab settings:', err);
    }
}
window.refreshGameHudTabSettings = refreshGameHudTabSettings;

function wireGameHudTabControls() {
    if (_gameHudTabControlsWired) return;
    _gameHudTabControlsWired = true;

    const kbBtn = document.getElementById('hudTabCycleKeybindBtn');
    const kbResetBtn = document.getElementById('hudTabCycleKeybindResetBtn');
    if (kbBtn) {
        kbBtn.addEventListener('click', () => {
            if (!window.solenethUI?.startHudTabCycleKeybindRecording) return;
            if (window.solenethUI.isRecordingHudTabCycleKeybind) {
                window.solenethUI.stopHudTabCycleKeybindRecording(_lastHudTabSettings?.cycle_hotkey || 'Not Set');
                return;
            }
            window.solenethUI.startHudTabCycleKeybindRecording(async (rec) => {
                if (!rec) {
                    const disp = document.getElementById('hudTabCycleKeybindDisplay');
                    if (disp) disp.textContent = _lastHudTabSettings?.cycle_hotkey || 'Not Set';
                    return;
                }
                if (window.pywebview?.api?.set_hud_tab_cycle_hotkey) {
                    const res = await window.pywebview.api.set_hud_tab_cycle_hotkey(rec.hotkey, rec.vk, rec.modifiers);
                    if (res && res.success) {
                        await refreshGameHudTabSettings(activeGameId);
                    }
                }
            });
        });
    }
    if (kbResetBtn) {
        kbResetBtn.addEventListener('click', async () => {
            if (window.solenethUI?.stopHudTabCycleKeybindRecording) {
                window.solenethUI.stopHudTabCycleKeybindRecording('Not Set');
            }
            if (window.pywebview?.api?.reset_hud_tab_cycle_hotkey) {
                await window.pywebview.api.reset_hud_tab_cycle_hotkey();
                await refreshGameHudTabSettings(activeGameId);
            }
        });
    }

    const ctrlBtn = document.getElementById('hudTabCycleControllerBindBtn');
    const ctrlClearBtn = document.getElementById('hudTabCycleControllerClearBtn');
    if (ctrlBtn) {
        ctrlBtn.addEventListener('click', async () => {
            if (typeof window.solenethCaptureControllerButton !== 'function') return;
            const res = await window.solenethCaptureControllerButton(
                'Press any button on your Gamepad or HOTAS stick/throttle to cycle Floating HUD tabs...',
                'capture_hud_tab_cycle_controller_button'
            );
            if (res && res.success) {
                await refreshGameHudTabSettings(activeGameId);
            }
        });
    }
    if (ctrlClearBtn) {
        ctrlClearBtn.addEventListener('click', async () => {
            if (window.pywebview?.api?.clear_hud_tab_cycle_controller_binding) {
                await window.pywebview.api.clear_hud_tab_cycle_controller_binding();
                await refreshGameHudTabSettings(activeGameId);
            }
        });
    }

    document.getElementById('btnResetGameHudTabVoice')?.addEventListener('click', async () => {
        if (!activeGameId) return;
        try {
            let res = null;
            if (window.pywebview?.api?.reset_game_hud_tab_settings) {
                res = await window.pywebview.api.reset_game_hud_tab_settings(activeGameId);
            } else if (window.pywebview?.api?.save_game_hud_tab_settings) {
                res = await window.pywebview.api.save_game_hud_tab_settings(activeGameId, { reset: true });
            }
            if (res && res.success) {
                _editingHudTabId = null;
                renderGameHudTabSettings(res);
                _showHudTabFeedback('HUD tab voice commands reset to module defaults');
            } else {
                _showHudTabFeedback(res?.error || 'Could not reset HUD tab voice commands.', true);
            }
        } catch (err) {
            console.error('reset_game_hud_tab_settings error:', err);
            _showHudTabFeedback('Could not reset HUD tab voice commands.', true);
        }
    });
}

function initGamesTabEvents() {
    // Games Sub-Navigation
    document.querySelectorAll('.game-subtab-btn').forEach(btn => {
        btn.addEventListener('click', () => switchGameSubtab(btn.dataset.gameSubtab));
    });
    wireGameVrControls();
    wireGameHudTabControls();

    // Inline Game Display-Name Rename
    document.getElementById('btn-rename-game')?.addEventListener('click', openRenameGameInline);
    document.getElementById('btn-save-rename-game')?.addEventListener('click', confirmRenameGame);
    document.getElementById('btn-cancel-rename-game')?.addEventListener('click', closeRenameGameInline);
    document.getElementById('input-rename-game')?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') { e.preventDefault(); confirmRenameGame(); }
        else if (e.key === 'Escape') { e.preventDefault(); closeRenameGameInline(); }
    });

    // Special Instructions autosave & Reset to Module Default
    document.getElementById('textarea-game-special-instructions')?.addEventListener('input', (e) => {
        if (!activeGameId || !window.pywebview?.api?.set_game_special_instructions) return;
        const targetGid = activeGameId;
        const val = e.target.value;
        const statusEl = document.getElementById('special-instructions-save-status');
        const resetBtn = document.getElementById('btn-reset-special-instructions');
        if (statusEl) statusEl.textContent = 'Saving...';
        clearTimeout(specialInstructionsDebounceTimer);
        specialInstructionsDebounceTimer = setTimeout(async () => {
            try {
                const res = await window.pywebview.api.set_game_special_instructions(targetGid, val);
                if (res && res.success && activeGameId === targetGid) {
                    if (statusEl) {
                        statusEl.textContent = 'Saved';
                        setTimeout(() => { if (statusEl && statusEl.textContent === 'Saved') statusEl.textContent = ''; }, 1800);
                    }
                    if (resetBtn) resetBtn.classList.toggle('hidden', !(res.module_default && res.is_custom));
                }
            } catch (err) {
                console.error("set_game_special_instructions error:", err);
                if (statusEl && activeGameId === targetGid) statusEl.textContent = 'Error saving';
            }
        }, 550);
    });
    document.getElementById('btn-reset-special-instructions')?.addEventListener('click', async () => {
        if (!activeGameId || !window.pywebview?.api?.set_game_special_instructions) return;
        try {
            const res = await window.pywebview.api.set_game_special_instructions(activeGameId, null);
            if (res && res.success) {
                const area = document.getElementById('textarea-game-special-instructions');
                const resetBtn = document.getElementById('btn-reset-special-instructions');
                if (area) area.value = res.text || '';
                if (resetBtn) resetBtn.classList.add('hidden');
            }
        } catch (err) {
            console.error("reset special_instructions error:", err);
        }
    });

    // Modal Add / Edit Event Trigger actions
    document.getElementById('btn-add-trigger')?.addEventListener('click', () => openTriggerModal(null));
    document.getElementById('btn-close-edit-trigger-modal')?.addEventListener('click', closeTriggerModal);
    document.getElementById('btn-cancel-edit-trigger')?.addEventListener('click', closeTriggerModal);
    document.getElementById('btn-confirm-save-trigger')?.addEventListener('click', handleConfirmSaveTrigger);
    document.getElementById('btn-generate-trigger')?.addEventListener('click', handleGenerateTrigger);
    document.getElementById('select-trigger-action-type')?.addEventListener('change', syncTriggerActionFields);
    document.getElementById('select-trigger-event')?.addEventListener('change', (e) => {
        const customEv = document.getElementById('input-trigger-custom-event');
        if (customEv) customEv.classList.toggle('hidden', e.target.value !== '__custom__');
    });
    document.getElementById('modal-edit-trigger')?.addEventListener('click', (e) => {
        if (e.target.id === 'modal-edit-trigger') closeTriggerModal();
    });

    // Companion Chit-Chat settings autosave
    const persistChitChat = async () => {
        if (!activeGameId || !window.pywebview?.api?.set_game_chitchat_settings) return;
        const freqEl = document.getElementById('select-game-chitchat-freq');
        const profEl = document.getElementById('chk-game-chitchat-profanity');
        const emoEl = document.getElementById('chk-game-chitchat-emotive');
        const jokesEl = document.getElementById('chk-game-chitchat-jokes');
        const factsEl = document.getElementById('chk-game-chitchat-facts');
        const relEl = document.getElementById('chk-game-chitchat-relevant');
        const popEl = document.getElementById('chk-game-chitchat-pop-culture');
        const cLocalEl = document.getElementById('chk-game-chat-local');
        const cSysEl = document.getElementById('chk-game-chat-system');
        const cNpcEl = document.getElementById('chk-game-chat-npc');
        const cShipScanEl = document.getElementById('chk-game-ship-scan');
        const cSquadEl = document.getElementById('chk-game-chat-squadron');
        const cPlayerEl = document.getElementById('chk-game-chat-player');
        const cTransEl = document.getElementById('chk-game-chat-translate');
        const webDiscEl = document.getElementById('chk-game-chitchat-web-discovery');
        const stEl = document.getElementById('chitchat-save-status');
        try {
            const res = await window.pywebview.api.set_game_chitchat_settings(
                activeGameId,
                freqEl ? freqEl.value : 'off',
                Boolean(profEl && profEl.checked),
                Boolean(emoEl && emoEl.checked),
                Boolean(jokesEl && jokesEl.checked),
                factsEl ? Boolean(factsEl.checked) : true,
                relEl ? Boolean(relEl.checked) : true,
                Boolean(cLocalEl && cLocalEl.checked),
                Boolean(cSysEl && cSysEl.checked),
                Boolean(cNpcEl && cNpcEl.checked),
                cSquadEl ? Boolean(cSquadEl.checked) : true,
                cPlayerEl ? Boolean(cPlayerEl.checked) : true,
                cTransEl ? Boolean(cTransEl.checked) : true,
                Boolean(cShipScanEl && cShipScanEl.checked),
                Boolean(popEl && popEl.checked),
                webDiscEl ? Boolean(webDiscEl.checked) : true,
            );
            if (res && res.success) {
                const prof = currentGamesData?.profiles?.[activeGameId];
                if (prof) {
                    prof.chitchat_frequency = res.frequency;
                    prof.chitchat_allow_profanity = res.allow_profanity;
                    prof.chitchat_emotive_voice = res.emotive_voice;
                    prof.chitchat_topic_jokes = res.topic_jokes;
                    prof.chitchat_topic_facts = res.topic_facts;
                    prof.chitchat_topic_relevant = res.topic_relevant;
                    prof.chitchat_topic_pop_culture = res.topic_pop_culture;
                    prof.chitchat_topic_web_discovery = res.topic_web_discovery;
                    prof.chitchat_chat_local = res.chat_local;
                    prof.chitchat_chat_system = res.chat_system;
                    prof.chitchat_chat_npc = res.chat_npc;
                    prof.chitchat_ship_scan = res.ship_scan;
                    prof.chitchat_chat_squadron = res.chat_squadron;
                    prof.chitchat_chat_player = res.chat_player;
                    prof.chitchat_chat_translate = res.chat_translate;
                }
                if (stEl) {
                    stEl.textContent = 'Saved';
                    setTimeout(() => { if (stEl && stEl.textContent === 'Saved') stEl.textContent = ''; }, 1800);
                }
            }
        } catch (err) {
            console.error("set_game_chitchat_settings error:", err);
        }
    };
    document.getElementById('select-game-chitchat-freq')?.addEventListener('change', persistChitChat);
    document.getElementById('chk-game-chitchat-profanity')?.addEventListener('change', persistChitChat);
    document.getElementById('chk-game-chitchat-emotive')?.addEventListener('change', persistChitChat);
    document.getElementById('chk-game-chitchat-jokes')?.addEventListener('change', persistChitChat);
    document.getElementById('chk-game-chitchat-facts')?.addEventListener('change', persistChitChat);
    document.getElementById('chk-game-chitchat-relevant')?.addEventListener('change', persistChitChat);
    document.getElementById('chk-game-chitchat-pop-culture')?.addEventListener('change', persistChitChat);
    document.getElementById('chk-game-chitchat-web-discovery')?.addEventListener('change', persistChitChat);
    document.getElementById('chk-game-chat-local')?.addEventListener('change', persistChitChat);
    document.getElementById('chk-game-chat-system')?.addEventListener('change', persistChitChat);
    document.getElementById('chk-game-chat-npc')?.addEventListener('change', persistChitChat);
    document.getElementById('chk-game-ship-scan')?.addEventListener('change', persistChitChat);
    document.getElementById('chk-game-chat-squadron')?.addEventListener('change', persistChitChat);
    document.getElementById('chk-game-chat-player')?.addEventListener('change', persistChitChat);
    document.getElementById('chk-game-chat-translate')?.addEventListener('change', persistChitChat);

    // Ambient Radio Chatter settings autosave (Elite Dangerous only)
    const persistAmbientRadio = async () => {
        if (!activeGameId || !window.pywebview?.api?.set_game_ambient_radio_settings) return;
        const freqEl = document.getElementById('select-game-ambient-radio-freq');
        const stEl = document.getElementById('chk-game-ambient-station');
        const npcEl = document.getElementById('chk-game-ambient-npc');
        const carEl = document.getElementById('chk-game-ambient-carrier');
        const bpEl = document.getElementById('chk-game-ambient-bandpass');
        const statusEl = document.getElementById('ambient-radio-save-status');
        try {
            const res = await window.pywebview.api.set_game_ambient_radio_settings(
                activeGameId,
                freqEl ? freqEl.value : 'off',
                stEl ? Boolean(stEl.checked) : true,
                npcEl ? Boolean(npcEl.checked) : true,
                carEl ? Boolean(carEl.checked) : true,
                bpEl ? Boolean(bpEl.checked) : true,
            );
            if (res && res.success) {
                const prof = currentGamesData?.profiles?.[activeGameId];
                if (prof) {
                    prof.ambient_radio = {
                        frequency: res.frequency,
                        station_enabled: res.station_enabled,
                        npc_enabled: res.npc_enabled,
                        carrier_enabled: res.carrier_enabled,
                        bandpass_filter: res.bandpass_filter,
                    };
                }
                if (statusEl) {
                    statusEl.textContent = 'Saved';
                    setTimeout(() => { if (statusEl && statusEl.textContent === 'Saved') statusEl.textContent = ''; }, 1800);
                }
            }
        } catch (err) {
            console.error("set_game_ambient_radio_settings error:", err);
        }
    };
    document.getElementById('select-game-ambient-radio-freq')?.addEventListener('change', persistAmbientRadio);
    document.getElementById('chk-game-ambient-station')?.addEventListener('change', persistAmbientRadio);
    document.getElementById('chk-game-ambient-npc')?.addEventListener('change', persistAmbientRadio);
    document.getElementById('chk-game-ambient-carrier')?.addEventListener('change', persistAmbientRadio);
    document.getElementById('chk-game-ambient-bandpass')?.addEventListener('change', persistAmbientRadio);

    // Ship Pets settings autosave, auto-download & test playback
    let shipPetNameTimer = null;
    const persistShipPet = async (autoDownloadIfMissing = false) => {
        if (!activeGameId || !window.pywebview?.api?.set_game_ship_pet_settings) return;
        const enabledEl = document.getElementById('chk-game-ship-pet-enabled');
        const typeEl = document.getElementById('select-game-ship-pet-type');
        const nameEl = document.getElementById('input-game-ship-pet-name');
        const freqEl = document.getElementById('select-game-ship-pet-freq');
        const statusEl = document.getElementById('ship-pet-save-status');
        const isEnabled = enabledEl ? Boolean(enabledEl.checked) : false;
        const petType = typeEl ? (typeEl.value || 'cat') : 'cat';
        const petName = nameEl ? nameEl.value.trim() : '';
        const freq = freqEl ? (freqEl.value || 'moderate') : 'moderate';
        try {
            const res = await window.pywebview.api.set_game_ship_pet_settings(
                activeGameId,
                isEnabled,
                petType,
                petName,
                freq,
            );
            if (res && res.success) {
                const prof = currentGamesData?.profiles?.[activeGameId];
                if (prof) {
                    prof.ship_pet = {
                        enabled: res.enabled,
                        pet_type: res.pet_type,
                        pet_name: res.pet_name,
                        frequency: res.frequency,
                    };
                }
                updateShipPetPackUi(res.sound_pack);
                if (statusEl) {
                    statusEl.textContent = 'Saved';
                    setTimeout(() => { if (statusEl && statusEl.textContent === 'Saved') statusEl.textContent = ''; }, 1800);
                }
                if (autoDownloadIfMissing && isEnabled && res.sound_pack && !res.sound_pack.installed && res.sound_pack.download_url && !res.sound_pack.is_external) {
                    downloadShipPetSounds(activeGameId, petType, false, false);
                }
            }
        } catch (err) {
            console.error("set_game_ship_pet_settings error:", err);
        }
    };
    document.getElementById('chk-game-ship-pet-enabled')?.addEventListener('change', () => persistShipPet(true));
    document.getElementById('select-game-ship-pet-type')?.addEventListener('change', () => persistShipPet(true));
    document.getElementById('select-game-ship-pet-freq')?.addEventListener('change', () => persistShipPet(false));
    document.getElementById('input-game-ship-pet-name')?.addEventListener('input', () => {
        if (shipPetNameTimer) clearTimeout(shipPetNameTimer);
        shipPetNameTimer = setTimeout(() => persistShipPet(false), 450);
    });
    document.getElementById('input-game-ship-pet-name')?.addEventListener('change', () => {
        if (shipPetNameTimer) clearTimeout(shipPetNameTimer);
        persistShipPet(false);
    });
    document.getElementById('btn-download-ship-pet-sounds')?.addEventListener('click', (ev) => {
        if (!activeGameId) return;
        const btn = ev.currentTarget;
        const isExt = Boolean(btn && btn.dataset && btn.dataset.external === '1');
        const typeEl = document.getElementById('select-game-ship-pet-type');
        downloadShipPetSounds(activeGameId, typeEl ? (typeEl.value || 'cat') : 'cat', false, isExt);
    });
    document.getElementById('btn-test-ship-pet-sound')?.addEventListener('click', async () => {
        if (!activeGameId || !window.pywebview?.api?.test_game_ship_pet_sound) return;
        const typeEl = document.getElementById('select-game-ship-pet-type');
        const statusEl = document.getElementById('ship-pet-save-status');
        const petType = typeEl ? (typeEl.value || 'cat') : 'cat';
        try {
            const res = await window.pywebview.api.test_game_ship_pet_sound(activeGameId, petType);
            if (statusEl) {
                if (res && res.success) {
                    statusEl.textContent = `Played: ${res.clip || res.behavior || petType}`;
                } else {
                    statusEl.textContent = (res && res.error) ? res.error : 'Could not play sound.';
                }
                setTimeout(() => { if (statusEl && statusEl.textContent.startsWith('Played:')) statusEl.textContent = ''; }, 3000);
            }
        } catch (err) {
            console.error("test_game_ship_pet_sound error:", err);
        }
    });

    // Per-Game Action Confirmations Radio Wiring (Silent / Succinct / Verbose)
    document.querySelectorAll('input[name="gameConfirmationLevel"]').forEach((radio) => {
        radio.addEventListener('change', async () => {
            if (!radio.checked || !activeGameId) return;
            const lvl = radio.value || 'verbose';
            const stEl = document.getElementById('confirmation-level-save-status');
            try {
                const res = await window.pywebview.api.set_game_confirmation_level(activeGameId, lvl);
                if (res && res.success) {
                    const prof = currentGamesData?.profiles?.[activeGameId];
                    if (prof) prof.confirmation_level = res.level;
                    if (stEl) {
                        stEl.textContent = 'Saved';
                        setTimeout(() => { if (stEl && stEl.textContent === 'Saved') stEl.textContent = ''; }, 1800);
                    }
                }
            } catch (err) {
                console.error("set_game_confirmation_level error:", err);
            }
        });
    });

    // Per-Game Response Length Radio Wiring (Concise / Balanced / Detailed)
    document.querySelectorAll('input[name="gameResponseLength"]').forEach((radio) => {
        radio.addEventListener('change', async () => {
            if (!radio.checked || !activeGameId) return;
            const lvl = radio.value || 'balanced';
            const stEl = document.getElementById('response-length-save-status');
            try {
                const res = await window.pywebview.api.set_game_response_length(activeGameId, lvl);
                if (res && res.success) {
                    const prof = currentGamesData?.profiles?.[activeGameId];
                    if (prof) prof.response_length = res.level;
                    if (stEl) {
                        stEl.textContent = 'Saved';
                        setTimeout(() => { if (stEl && stEl.textContent === 'Saved') stEl.textContent = ''; }, 1800);
                    }
                }
            } catch (err) {
                console.error("set_game_response_length error:", err);
            }
        });
    });

    // Live UI sync when user switches confirmation level by voice in-game
    window.addEventListener('soleneth_confirmation_level_changed', (ev) => {
        const lvl = (ev?.detail?.level || '').toLowerCase();
        const gid = ev?.detail?.game_id || activeGameId;
        if (!lvl) return;
        if (gid && currentGamesData?.profiles?.[gid]) {
            currentGamesData.profiles[gid].confirmation_level = lvl;
        }
        if (!gid || gid === activeGameId) {
            const r = document.querySelector(`input[name="gameConfirmationLevel"][value="${lvl}"]`);
            if (r) r.checked = true;
        }
    });

    // Modal Add / Edit POI actions & Scan POIs
    document.getElementById('btn-scan-pois')?.addEventListener('click', handleScanGamePois);
    document.getElementById('btn-add-poi')?.addEventListener('click', () => openPoiModal(null));
    document.getElementById('btn-close-edit-poi-modal')?.addEventListener('click', closePoiModal);
    document.getElementById('btn-cancel-edit-poi')?.addEventListener('click', closePoiModal);
    document.getElementById('btn-confirm-save-poi')?.addEventListener('click', handleConfirmSavePoi);
    document.getElementById('modal-edit-poi')?.addEventListener('click', (e) => {
        if (e.target.id === 'modal-edit-poi') closePoiModal();
    });

    // Game View Mode toggle (<Module Label> | Settings) & Bridge Fullscreen
    document.getElementById('btn-game-view-panel')?.addEventListener('click', () => setGameViewMode('panel'));
    document.getElementById('btn-game-view-settings')?.addEventListener('click', () => setGameViewMode('settings'));
    document.getElementById('btn-bridge-fullscreen')?.addEventListener('click', () => {
        setBridgeFullscreen(!bridgeFullscreenActive);
    });
    if (!window._solenethBridgeFullscreenEscBound) {
        window._solenethBridgeFullscreenEscBound = true;
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && bridgeFullscreenActive) {
                e.preventDefault();
                setBridgeFullscreen(false);
            }
        });
    }

    // Add Game buttons & Community Repo Modules modal buttons
    document.getElementById('btn-add-game')?.addEventListener('click', openAddGameModal);
    document.getElementById('btn-add-game-empty')?.addEventListener('click', openAddGameModal);
    document.getElementById('btn-open-repo-modules')?.addEventListener('click', openRepoModulesModal);
    document.getElementById('btn-open-repo-modules-empty')?.addEventListener('click', openRepoModulesModal);
    document.getElementById('btn-close-repo-modules-modal')?.addEventListener('click', closeRepoModulesModal);
    document.getElementById('btn-close-repo-modules-footer')?.addEventListener('click', closeRepoModulesModal);
    document.getElementById('btn-repo-modules-update-all')?.addEventListener('click', handleUpdateAllRepoModules);
    document.getElementById('btn-repo-modules-refresh')?.addEventListener('click', () => loadRepoModulesModal(true));
    document.getElementById('input-repo-modules-search')?.addEventListener('input', (e) => {
        repoModalSearch = (e.target?.value || '').trim();
        renderRepoModulesModal();
    });
    document.querySelectorAll('#repo-modules-filter-pills .repo-filter-pill').forEach((pill) => {
        pill.addEventListener('click', () => {
            repoModalFilter = pill.dataset.repoFilter || 'all';
            document.querySelectorAll('#repo-modules-filter-pills .repo-filter-pill').forEach((p) => {
                p.classList.toggle('active', p === pill);
            });
            renderRepoModulesModal();
        });
    });
    document.getElementById('select-repo-modules-sort')?.addEventListener('change', (e) => {
        repoModalSort = e.target?.value || 'game_official';
        renderRepoModulesModal();
    });
    document.getElementById('btn-close-repo-preview-modal')?.addEventListener('click', closeRepoModulePreview);
    document.getElementById('btn-close-repo-preview-footer')?.addEventListener('click', closeRepoModulePreview);
    document.getElementById('btn-repo-preview-install')?.addEventListener('click', handleInstallFromPreview);

    // Optional Local Game STT Downloader (above Linked Games)
    wireLocalGameSttDownloader();

    // Modal Add Game actions + debounced Community Repo lookup hook
    document.getElementById('btn-close-add-game-modal')?.addEventListener('click', closeAddGameModal);
    document.getElementById('btn-cancel-add-game')?.addEventListener('click', closeAddGameModal);
    document.getElementById('btn-confirm-add-game')?.addEventListener('click', handleConfirmAddGame);
    document.getElementById('btn-browse-game-exe')?.addEventListener('click', handleBrowseGameExe);
    document.getElementById('btn-toggle-running-procs')?.addEventListener('click', toggleRunningProcesses);
    document.getElementById('btn-refresh-running-procs')?.addEventListener('click', loadRunningProcesses);
    document.getElementById('btn-open-taskmgr')?.addEventListener('click', handleOpenTaskManager);
    document.getElementById('input-filter-running-proc')?.addEventListener('input', handleFilterRunningProcesses);
    document.getElementById('input-add-game-name')?.addEventListener('input', scheduleAddGameRepoLookup);
    document.getElementById('input-add-game-name')?.addEventListener('change', scheduleAddGameRepoLookup);
    document.getElementById('input-add-game-proc')?.addEventListener('input', scheduleAddGameRepoLookup);
    document.getElementById('input-add-game-proc')?.addEventListener('change', scheduleAddGameRepoLookup);
    document.getElementById('btn-add-game-use-repo-module')?.addEventListener('click', handleUseAddGameRepoModule);
    document.getElementById('btn-add-game-ignore-repo-match')?.addEventListener('click', handleIgnoreAddGameRepoMatch);

    // Modal Add Keybind & 3rd-Party Keybind + Vision Capture actions
    document.getElementById('btn-add-keybind')?.addEventListener('click', () => openAddKeybindModal('game'));
    document.getElementById('btn-add-third-party-keybind')?.addEventListener('click', () => openAddKeybindModal('third_party'));
    document.getElementById('btn-close-add-keybind-modal')?.addEventListener('click', closeAddKeybindModal);
    document.getElementById('btn-cancel-add-keybind')?.addEventListener('click', closeAddKeybindModal);
    document.getElementById('btn-confirm-add-keybind')?.addEventListener('click', handleConfirmAddKeybind);
    document.getElementById('input-filter-keybinds')?.addEventListener('input', () => {
        const prof = currentGamesData?.profiles?.[activeGameId];
        if (prof) renderKeybindsTable(prof);
    });
    document.getElementById('input-filter-third-party-keybinds')?.addEventListener('input', () => {
        const prof = currentGamesData?.profiles?.[activeGameId];
        if (prof) renderThirdPartyKeybindsTable(prof);
    });

    // Vision Screen Capture Keybinds Modal
    document.getElementById('btn-capture-game-keybinds')?.addEventListener('click', () => openVisionKeybindsModal('game'));
    document.getElementById('btn-capture-third-party-keybinds')?.addEventListener('click', () => openVisionKeybindsModal('third_party'));
    document.getElementById('btn-close-vision-keybinds-modal')?.addEventListener('click', closeVisionKeybindsModal);
    document.getElementById('btn-cancel-vision-keybinds')?.addEventListener('click', closeVisionKeybindsModal);
    document.getElementById('btn-refresh-vision-windows')?.addEventListener('click', refreshVisionWindowList);
    document.getElementById('btn-run-vision-capture-now')?.addEventListener('click', () => runVisionCaptureKeybinds(false));
    document.getElementById('btn-run-vision-capture-delay')?.addEventListener('click', () => runVisionCaptureKeybinds(true));
    document.getElementById('btn-vision-retake')?.addEventListener('click', showVisionPickerStep);
    document.getElementById('btn-vision-select-all')?.addEventListener('click', () => setVisionReviewAllChecked(true));
    document.getElementById('btn-vision-select-none')?.addEventListener('click', () => setVisionReviewAllChecked(false));
    document.getElementById('chk-vision-toggle-all')?.addEventListener('change', (e) => setVisionReviewAllChecked(Boolean(e.target.checked)));
    document.getElementById('select-vision-default-app')?.addEventListener('change', (e) => applyVisionDefaultApp(e.target.value));
    document.getElementById('btn-import-vision-keybinds')?.addEventListener('click', importSelectedVisionKeybinds);
    document.getElementById('modal-vision-keybinds')?.addEventListener('click', (e) => {
        if (e.target && e.target.id === 'modal-vision-keybinds') closeVisionKeybindsModal();
    });

    // Modal Add / Edit Custom Macro actions
    document.getElementById('btn-add-macro')?.addEventListener('click', () => openMacroModal());
    document.getElementById('btn-close-edit-macro-modal')?.addEventListener('click', closeMacroModal);
    document.getElementById('btn-cancel-edit-macro')?.addEventListener('click', closeMacroModal);
    document.getElementById('btn-confirm-save-macro')?.addEventListener('click', handleConfirmSaveMacro);
    document.getElementById('btn-generate-macro-steps')?.addEventListener('click', handleGenerateMacroSteps);
    document.querySelectorAll('.btn-macro-snippet').forEach(btn => {
        btn.addEventListener('click', () => insertMacroStepSnippet(btn.dataset.snippet));
    });

    // Co-Pilot Vibe Preset & Free-Text Personality autosave
    let copilotVibeDebounce = null;
    const persistCopilotVibe = async () => {
        if (!activeGameId || !window.pywebview?.api?.set_game_copilot_vibe) return;
        const vibeEl = document.getElementById('select-game-copilot-vibe');
        const textEl = document.getElementById('textarea-game-copilot-personality');
        const statusEl = document.getElementById('copilot-vibe-save-status');
        const vibe = vibeEl ? vibeEl.value : 'witty';
        const customText = textEl ? textEl.value : '';
        try {
            const res = await window.pywebview.api.set_game_copilot_vibe(activeGameId, vibe, customText);
            if (res && res.success) {
                const prof = currentGamesData?.profiles?.[activeGameId];
                if (prof) {
                    prof.copilot_vibe = res.vibe;
                    prof.copilot_personality = res.custom_personality;
                }
                if (statusEl) {
                    statusEl.textContent = 'Saved';
                    setTimeout(() => { if (statusEl && statusEl.textContent === 'Saved') statusEl.textContent = ''; }, 1800);
                }
            }
        } catch (err) {
            console.error("set_game_copilot_vibe error:", err);
        }
    };
    document.getElementById('select-game-copilot-vibe')?.addEventListener('change', persistCopilotVibe);
    document.getElementById('textarea-game-copilot-personality')?.addEventListener('input', () => {
        if (copilotVibeDebounce) clearTimeout(copilotVibeDebounce);
        copilotVibeDebounce = setTimeout(persistCopilotVibe, 600);
    });

    // Close modals only when BOTH mousedown and click land on the overlay backdrop
    // (prevents accidental close when highlighting text inside an input and releasing over the backdrop)
    const wireModalBackdropClose = (modalId, closeFn) => {
        const el = document.getElementById(modalId);
        if (!el) return;
        let mouseDownOnBackdrop = false;
        el.addEventListener('mousedown', (e) => {
            mouseDownOnBackdrop = (e.target && e.target.id === modalId);
        });
        el.addEventListener('click', (e) => {
            if (mouseDownOnBackdrop && e.target && e.target.id === modalId) {
                closeFn();
            }
            mouseDownOnBackdrop = false;
        });
    };
    wireModalBackdropClose('modal-add-game', closeAddGameModal);
    wireModalBackdropClose('modal-repo-modules', closeRepoModulesModal);
    wireModalBackdropClose('modal-repo-module-preview', closeRepoModulePreview);
    wireModalBackdropClose('modal-add-keybind', closeAddKeybindModal);
    wireModalBackdropClose('modal-edit-macro', closeMacroModal);
    wireModalBackdropClose('modal-roster-character', closeRosterCharModal);

    // Character Roster accordion, Carrier Roster accordions & Games section accordions
    initCharacterRosterEvents();
    initCarrierRosterEvents('fleet_carrier');
    initCarrierRosterEvents('squadron_carrier');
    initGameSectionAccordions();

    // Close modals on Escape key (close Preview modal first without closing the repo browser underneath)
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
            const previewModal = document.getElementById('modal-repo-module-preview');
            if (previewModal && !previewModal.classList.contains('hidden')) {
                closeRepoModulePreview();
                return;
            }
            closeAddGameModal();
            closeRepoModulesModal();
            closeAddKeybindModal();
            closeMacroModal();
            closePoiModal();
            closeTriggerModal();
            closeEddnConfirmModal();
            closeRosterCharModal();
            closeRenameGameInline();
        }
    });

    // Elite Dangerous Plotter & EDDN Sync Controls
    initEdPlotterAndEddnEvents();

    // Clear Co-Pilot Log
    document.getElementById('btn-clear-copilot-log')?.addEventListener('click', handleClearCopilotLog);

    // Delete Game button
    document.getElementById('btn-delete-game')?.addEventListener('click', promptDeleteGame);

    // Binds Synchronization (Auto-Detection) & Telemetry Toggle
    const fpsBtnInit = document.getElementById('fps-toggle-btn'); if (fpsBtnInit) { fpsBtnInit.onclick = handleToggleFpsMonitoring; }
    const telBtnInit = document.getElementById('btn-toggle-telemetry'); if (telBtnInit) { telBtnInit.onclick = handleToggleTelemetry; }

    document.getElementById('btn-scan-keybinds')?.addEventListener('click', async () => {
        if (!activeGameId) return;
        const btn = document.getElementById('btn-scan-keybinds');
        if (!btn) return;
        btn.disabled = true;
        btn.textContent = 'Scanning files...';

        try {
            const res = await window.pywebview.api.sync_game_bindings(activeGameId);
            if (res && res.success) {
                currentGamesData.profiles[activeGameId].keybinds = res.keybinds;
                renderActiveGameDetail();
                alert(`Auto-detection successful! Loaded ${res.count} keybinds.`);
            } else {
                alert((res && res.reason) || 'Auto-scan could not find bindings for this game. You can add them manually.');
            }
        } catch (e) {
            console.error("sync error:", e);
        } finally {
            btn.disabled = false;
            btn.innerHTML = '<span class="icon">🔍</span> Scan / Sync Keybinds';
        }
    });

    // Per-Game Multiple Main Characters Toggle
    document.getElementById('chk-game-multiple-characters')?.addEventListener('change', async (e) => {
        if (!activeGameId) return;
        const checked = Boolean(e.target.checked);
        try {
            if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.set_game_multiple_characters === 'function') {
                const res = await window.pywebview.api.set_game_multiple_characters(activeGameId, checked);
                if (res && res.success && currentGamesData?.profiles?.[activeGameId]) {
                    currentGamesData.profiles[activeGameId].multiple_main_characters = Boolean(res.multiple_main_characters);
                }
            }
        } catch (err) {
            console.error("Failed saving multiple main characters flag:", err);
        }
    });

    // Per-Game Callsign Autosave
    document.getElementById('input-game-callsign')?.addEventListener('input', (e) => {
        if (!activeGameId) return;
        clearTimeout(callsignDebounceTimer);
        const targetGameId = activeGameId;
        const val = e.target.value;
        callsignDebounceTimer = setTimeout(async () => {
            try {
                if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.set_game_callsign === 'function') {
                    const res = await window.pywebview.api.set_game_callsign(targetGameId, val);
                    if (res && res.success && currentGamesData?.profiles?.[targetGameId]) {
                        currentGamesData.profiles[targetGameId].callsign = res.callsign;
                    }
                }
            } catch (err) {
                console.error("Failed saving game callsign:", err);
            }
        }, 450);
    });

    // 3rd-Party Co-Pilot Alert Suppression Autosave
    document.getElementById('input-game-suppress-alerts')?.addEventListener('input', (e) => {
        if (!activeGameId) return;
        clearTimeout(suppressAlertsDebounceTimer);
        const targetGameId = activeGameId;
        const rawVal = e.target.value;
        suppressAlertsDebounceTimer = setTimeout(async () => {
            try {
                if (window.pywebview?.api?.set_game_suppress_alerts) {
                    const res = await window.pywebview.api.set_game_suppress_alerts(targetGameId, rawVal);
                    if (res && res.success && currentGamesData?.profiles?.[targetGameId]) {
                        currentGamesData.profiles[targetGameId].suppress_alerts_when_running = res.suppress_alerts_when_running || [];
                        if (Array.isArray(res.companion_apps)) {
                            currentGamesData.profiles[targetGameId].companion_apps = res.companion_apps;
                            refreshCompanionAppsStatus(targetGameId);
                        }
                    }
                }
            } catch (err) {
                console.error("Failed saving alert suppression processes:", err);
            }
        }, 500);
    });

    // 3rd-Party Companion App Modal Triggers & Controls
    document.getElementById('btn-add-companion-app')?.addEventListener('click', openAddCompanionAppModal);
    document.getElementById('btn-close-add-companion-modal')?.addEventListener('click', closeAddCompanionAppModal);
    document.getElementById('btn-cancel-add-companion')?.addEventListener('click', closeAddCompanionAppModal);
    document.getElementById('btn-confirm-add-companion')?.addEventListener('click', confirmAddCompanionApp);
    document.getElementById('btn-browse-companion-exe')?.addEventListener('click', handleBrowseCompanionExe);
    document.getElementById('btn-toggle-companion-running-procs')?.addEventListener('click', toggleCompanionRunningProcesses);
    document.getElementById('btn-refresh-companion-running-procs')?.addEventListener('click', loadCompanionRunningProcesses);
    document.getElementById('input-filter-companion-running-proc')?.addEventListener('input', (e) => {
        if (cachedRunningProcesses) {
            renderCompanionRunningProcessesList(cachedRunningProcesses, e.target.value);
        }
    });
    document.getElementById('modal-add-companion-app')?.addEventListener('click', (e) => {
        if (e.target && e.target.id === 'modal-add-companion-app') closeAddCompanionAppModal();
    });

    // Tier 2 Community Python Extension Import Button
    document.getElementById('btn-import-game-extension')?.addEventListener('click', async () => {
        if (!window.pywebview?.api?.import_game_extension_dialog) return;
        try {
            const res = await window.pywebview.api.import_game_extension_dialog(activeGameId || '');
            if (res && res.cancelled) return;
            if (res && res.success) {
                await refreshGameExtensions();
                if (window.solenethUI?.showToast) {
                    window.solenethUI.showToast(res.message || `Imported Python extension for ${res.module_id}`);
                }
            } else {
                alert((res && res.error) || 'Failed to import Python extension.');
            }
        } catch (err) {
            console.error("Import game extension error:", err);
        }
    });

    // Copy AI Module Authoring Prompt Button (paste into any LLM -> save .solenethmodule.json -> Import Module)
    document.getElementById('btn-copy-module-ai-prompt')?.addEventListener('click', async (e) => {
        if (!window.pywebview?.api?.get_game_module_ai_prompt) return;
        const btn = e.currentTarget;
        const origText = btn ? btn.textContent : '';
        try {
            const res = await window.pywebview.api.get_game_module_ai_prompt(activeGameId || '');
            if (!res || !res.success || !res.prompt) {
                alert((res && res.error) || 'Could not generate AI module prompt.');
                return;
            }
            let copied = false;
            if (navigator.clipboard && navigator.clipboard.writeText) {
                try {
                    await navigator.clipboard.writeText(res.prompt);
                    copied = true;
                } catch (_) {
                    copied = false;
                }
            }
            if (!copied) {
                const ta = document.createElement('textarea');
                ta.value = res.prompt;
                ta.style.position = 'fixed';
                ta.style.opacity = '0';
                document.body.appendChild(ta);
                ta.select();
                copied = document.execCommand('copy');
                document.body.removeChild(ta);
            }
            if (btn) {
                btn.textContent = '✅ Prompt Copied!';
                setTimeout(() => { btn.textContent = origText; }, 2200);
            }
            if (window.solenethUI?.showToast) {
                window.solenethUI.showToast(
                    `Copied AI Module Builder prompt for ${res.game_name}. Paste into Gemini/ChatGPT/Claude, save as .solenethmodule.json, then click Import Module.`
                );
            }
        } catch (err) {
            console.error("Copy AI module prompt error:", err);
        }
    });

    // Game Module Import / Export / Auto-Build Buttons
    document.getElementById('btn-import-game-module')?.addEventListener('click', async () => {
        if (!window.pywebview?.api?.import_game_module_dialog) return;
        try {
            const res = await window.pywebview.api.import_game_module_dialog();
            if (res && res.cancelled) return;
            if (res && res.success) {
                await loadGamesUI();
                if (res.module_id) await switchActiveGame(res.module_id);
                if (window.solenethUI?.showToast) {
                    window.solenethUI.showToast(`Imported game module: ${res.display_name || res.module_id}`);
                }
            } else {
                alert((res && res.error) || 'Failed to import game module.');
            }
        } catch (err) {
            console.error("Import game module error:", err);
        }
    });

    document.getElementById('btn-export-game-module')?.addEventListener('click', async () => {
        if (!activeGameId || !window.pywebview?.api?.export_game_module_dialog) return;
        try {
            const res = await window.pywebview.api.export_game_module_dialog(activeGameId);
            if (res && res.cancelled) return;
            if (res && res.success) {
                if (window.solenethUI?.showToast) {
                    window.solenethUI.showToast(`Exported module to ${res.exported_path}`);
                }
            } else {
                alert((res && res.error) || 'Failed to export game module.');
            }
        } catch (err) {
            console.error("Export game module error:", err);
        }
    });

    document.getElementById('btn-calibrate-hud-bars')?.addEventListener('click', async (e) => {
        if (!activeGameId || !window.pywebview?.api?.calibrate_game_hud_bars) return;
        const btn = e.currentTarget;
        const origText = btn ? btn.textContent : '';
        if (btn) {
            btn.disabled = true;
            btn.textContent = '🎯 Focusing Game (3s)...';
        }
        if (window.solenethUI?.showToast) {
            window.solenethUI.showToast('Switching to game — unpause if needed. Capturing live HUD in 3 seconds...');
        }
        try {
            const res = await window.pywebview.api.calibrate_game_hud_bars(activeGameId);
            if (res && res.success) {
                if (window.solenethUI?.showToast) {
                    window.solenethUI.showToast(res.message || 'HUD bars calibrated.');
                }
            } else {
                alert((res && res.error) || 'Could not calibrate HUD bars.');
            }
        } catch (err) {
            console.error("HUD bar calibration error:", err);
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.textContent = origText;
            }
        }
    });

    document.getElementById('btn-autobuild-game-module')?.addEventListener('click', async (e) => {
        if (!activeGameId || !window.pywebview?.api?.auto_build_game_module) return;
        const btn = e.currentTarget;
        const origText = btn ? btn.textContent : '';
        // Warn before overwriting an existing local module or shadowing a built-in bundled module
        if (window.pywebview?.api?.get_game_module_status) {
            try {
                const st = await window.pywebview.api.get_game_module_status(activeGameId);
                if (st && st.has_module) {
                    const label = st.display_name || activeGameId;
                    const msg = st.is_user_module
                        ? `A local Game Module already exists for "${label}" (${st.source_path}).\n\nRunning Auto-Build will merge and overwrite that file. Continue?`
                        : `"${label}" already has a built-in Soleneth Game Module.\n\nRunning Auto-Build will save a local override in data/game_modules/ that shadows future built-in updates until deleted. Continue?`;
                    if (!confirm(msg)) return;
                }
            } catch (_) {
                // Non-fatal: proceed if status check unavailable
            }
        }
        if (btn) {
            btn.disabled = true;
            btn.textContent = '✨ Building (Auto-Starting Soleneth)...';
        }
        try {
            const res = await window.pywebview.api.auto_build_game_module(activeGameId);
            if (res && res.success) {
                await loadGamesUI();
                const summary = (res.notes && res.notes.length) ? res.notes.join(' ') : 'Module drafted and assimilated.';
                if (window.solenethUI?.showToast) {
                    window.solenethUI.showToast(`Auto-Built ${res.display_name}: ${summary}`);
                }
            } else {
                alert((res && res.error) || 'Auto-Build module failed.');
            }
        } catch (err) {
            console.error("Auto-build game module error:", err);
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.textContent = origText;
            }
        }
    });

    // Scratchpad Autosave
    document.getElementById('game-scratchpad-input')?.addEventListener('input', (e) => {
        if (!activeGameId) return;
        const targetGameId = activeGameId;
        const text = e.target.value;
        const status = document.getElementById('scratchpad-save-status');
        if (status) status.textContent = 'Saving...';
        clearTimeout(scratchpadDebounceTimer);

        scratchpadDebounceTimer = setTimeout(async () => {
            try {
                await window.pywebview.api.update_game_scratchpad(targetGameId, text);
                if (currentGamesData && currentGamesData.profiles && currentGamesData.profiles[targetGameId]) {
                    currentGamesData.profiles[targetGameId].scratchpad_raw = text;
                }
                if (status && activeGameId === targetGameId) status.textContent = 'All changes saved locally';
            } catch (err) {
                console.error("scratchpad save error:", err);
                if (status && activeGameId === targetGameId) status.textContent = 'Error saving changes';
            }
        }, 600);
    });
}

let telemetryPollInterval = null;

function startTelemetryPolling() {
    if (telemetryPollInterval) clearInterval(telemetryPollInterval);
    telemetryPollInterval = setInterval(async () => {
        const gamesPane = document.getElementById('tab-games');
        if (gamesPane && gamesPane.classList.contains('hidden')) return;
        if (activeGameId && window.pywebview && window.pywebview.api) {
            try {
                const telemetry = await window.pywebview.api.get_game_telemetry();
                if (telemetry && telemetry.active) {
                    updateTelemetryHUD(telemetry);
                }
                if (telemetry) {
                    pushSanitizedPanelTelemetry(telemetry);
                    if (telemetry.copilot_entries) {
                        const profile = currentGamesData?.profiles?.[activeGameId];
                        if (profile) profile.copilot_log = telemetry.copilot_entries;
                        renderCopilotLog(telemetry.copilot_entries);
                    }
                    if (Array.isArray(telemetry.pois)) {
                        renderGamePoisTable(telemetry.pois);
                    }
                    if (telemetry.scratchpad !== undefined && document.activeElement !== document.getElementById('game-scratchpad-input')) {
                        const pad = document.getElementById('game-scratchpad-input');
                        if (pad && pad.value !== telemetry.scratchpad) {
                            pad.value = telemetry.scratchpad;
                            const profile = currentGamesData?.profiles?.[activeGameId];
                            if (profile) profile.scratchpad_raw = telemetry.scratchpad;
                        }
                    }
                }
                // Refresh live running indicators for linked 3rd-party companion apps
                refreshCompanionAppsStatus(activeGameId);
                if (isEliteDangerousProfile(activeGameId)) {
                    if (activeGameSubtab === 'plotter') {
                        refreshEdPlotterState();
                    } else if (activeGameSubtab === 'settings') {
                        refreshEdEddnStatus(activeGameId);
                    }
                }
            } catch (e) {
                // Ignore background poll errors
            }
        }
    }, 2500);
}

// --- 3rd-Party Companion Apps UI & Modal Controller ---

async function refreshCompanionAppsStatus(gameId) {
    if (!gameId || !window.pywebview?.api?.get_game_companion_apps) return;
    try {
        const res = await window.pywebview.api.get_game_companion_apps(gameId);
        if (res && res.success && gameId === activeGameId) {
            const apps = Array.isArray(res.apps) ? res.apps : [];
            if (currentGamesData?.profiles?.[gameId]) {
                currentGamesData.profiles[gameId].companion_apps = apps;
            }
            renderCompanionAppsList(apps);
        }
    } catch (_) {
        // Ignore transient poll errors
    }
}

function renderCompanionAppsList(apps) {
    const container = document.getElementById('game-companion-apps-list');
    if (!container) return;
    const list = Array.isArray(apps) ? apps : [];

    if (list.length === 0) {
        container.innerHTML = `
            <div style="padding: 14px 12px; border: 1px dashed rgba(148, 163, 184, 0.2); border-radius: 8px; text-align: center; color: var(--text-muted); font-size: 0.82rem;">
                No 3rd-party companion programs linked yet. Click <strong>+ Add 3rd-Party Program</strong> to link external maps, telemetry loggers, overlays, or helper apps.
            </div>
        `;
        return;
    }

    container.innerHTML = '';
    list.forEach(app => {
        const row = document.createElement('div');
        row.className = 'companion-app-row';
        row.style.cssText = 'display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding: 9px 12px; border-radius: 8px; background: var(--bg-panel); border: 1px solid rgba(148, 163, 184, 0.16);';

        const isRunning = Boolean(app.running);
        const exeLabel = app.executable ? `<code>${escapeGameHtml(app.executable)}</code>` : '';
        const purposeLabel = app.purpose ? `<span style="color: var(--text-muted); font-size: 0.78rem;">— ${escapeGameHtml(app.purpose)}</span>` : '';
        const hasPath = Boolean(app.path);

        const leftDiv = document.createElement('div');
        leftDiv.style.cssText = 'display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 220px;';
        leftDiv.innerHTML = `
            <span class="badge-status ${isRunning ? 'badge-online' : 'badge-offline'}" style="font-size: 0.68rem; padding: 2px 7px;">
                ${isRunning ? 'RUNNING' : 'IDLE'}
            </span>
            <strong style="color: var(--text-main); font-size: 0.88rem;">${escapeGameHtml(app.name || app.id)}</strong>
            ${exeLabel}
            ${purposeLabel}
        `;

        const rightDiv = document.createElement('div');
        rightDiv.style.cssText = 'display: flex; flex-wrap: wrap; align-items: center; gap: 10px;';

        // Prompt to Launch toggle
        const promptLabel = document.createElement('label');
        promptLabel.style.cssText = 'display: inline-flex; align-items: center; gap: 5px; font-size: 0.76rem; color: var(--text-secondary); cursor: pointer;';
        promptLabel.title = 'Ask to start this program when the game launches if it is not running';
        const promptChk = document.createElement('input');
        promptChk.type = 'checkbox';
        promptChk.checked = app.prompt_to_launch !== false;
        promptChk.onchange = () => toggleCompanionAppFlag(app.id, 'prompt_to_launch', promptChk.checked);
        promptLabel.appendChild(promptChk);
        promptLabel.appendChild(document.createTextNode('Prompt on Launch'));

        // Mute Alerts toggle
        const muteLabel = document.createElement('label');
        muteLabel.style.cssText = 'display: inline-flex; align-items: center; gap: 5px; font-size: 0.76rem; color: var(--text-secondary); cursor: pointer;';
        muteLabel.title = 'Mute duplicate Soleneth ship/HUD voice alerts while this program is running';
        const muteChk = document.createElement('input');
        muteChk.type = 'checkbox';
        muteChk.checked = Boolean(app.mute_soleneth_alerts);
        muteChk.onchange = () => toggleCompanionAppFlag(app.id, 'mute_soleneth_alerts', muteChk.checked);
        muteLabel.appendChild(muteChk);
        muteLabel.appendChild(document.createTextNode('Mute Alerts'));

        // Quiet When Running toggle
        const quietLabel = document.createElement('label');
        quietLabel.style.cssText = 'display: inline-flex; align-items: center; gap: 5px; font-size: 0.76rem; color: var(--text-secondary); cursor: pointer;';
        quietLabel.title = 'Keep Soleneth quiet/passive (no unsolicited alerts or chatter) while this program is running';
        const quietChk = document.createElement('input');
        quietChk.type = 'checkbox';
        quietChk.checked = Boolean(app.quiet_when_running);
        quietChk.onchange = () => toggleCompanionAppFlag(app.id, 'quiet_when_running', quietChk.checked);
        quietLabel.appendChild(quietChk);
        quietLabel.appendChild(document.createTextNode('Quiet When Running'));

        // Global Hotkey (Keep Game Focused) toggle
        const keepFocusLabel = document.createElement('label');
        keepFocusLabel.style.cssText = 'display: inline-flex; align-items: center; gap: 5px; font-size: 0.76rem; color: var(--text-secondary); cursor: pointer;';
        keepFocusLabel.title = 'Fire hotkeys via SendInput without Alt-Tabbing or stealing window focus from the active game';
        const keepFocusChk = document.createElement('input');
        keepFocusChk.type = 'checkbox';
        keepFocusChk.checked = app.keep_game_focused !== false;
        keepFocusChk.onchange = () => toggleCompanionAppFlag(app.id, 'keep_game_focused', keepFocusChk.checked);
        keepFocusLabel.appendChild(keepFocusChk);
        keepFocusLabel.appendChild(document.createTextNode('Global Hotkey (Keep Game Focused)'));

        // Launch button
        const launchBtn = document.createElement('button');
        launchBtn.type = 'button';
        launchBtn.className = 'btn-secondary-sm';
        launchBtn.textContent = isRunning ? 'Active' : '▶ Launch';
        launchBtn.disabled = isRunning;
        launchBtn.title = hasPath ? `Launch ${app.path}` : `Launch ${app.executable || app.name}`;
        launchBtn.onclick = () => launchCompanionApp(app.id);

        // Remove button
        const delBtn = document.createElement('button');
        delBtn.type = 'button';
        delBtn.className = 'btn-danger-sm';
        delBtn.textContent = 'Delete';
        delBtn.onclick = () => removeCompanionApp(app.id, app.name || app.id);

        rightDiv.appendChild(promptLabel);
        rightDiv.appendChild(muteLabel);
        rightDiv.appendChild(quietLabel);
        rightDiv.appendChild(keepFocusLabel);
        if (isEliteDangerousProfile(activeGameId)) {
            const eddnLabel = document.createElement('label');
            eddnLabel.style.cssText = 'display: inline-flex; align-items: center; gap: 5px; font-size: 0.76rem; color: var(--text-secondary); cursor: pointer;';
            eddnLabel.title = 'This companion program uploads telemetry to EDDN (auto-disables Soleneth EDDN Sync)';
            const eddnChk = document.createElement('input');
            eddnChk.type = 'checkbox';
            eddnChk.checked = Boolean(app.syncs_eddn);
            eddnChk.onchange = () => toggleCompanionAppFlag(app.id, 'syncs_eddn', eddnChk.checked);
            eddnLabel.appendChild(eddnChk);
            eddnLabel.appendChild(document.createTextNode('Syncs EDDN'));
            rightDiv.appendChild(eddnLabel);
        }
        rightDiv.appendChild(launchBtn);
        rightDiv.appendChild(delBtn);

        row.appendChild(leftDiv);
        row.appendChild(rightDiv);
        container.appendChild(row);
    });
}

async function toggleCompanionAppFlag(appId, field, value) {
    if (!activeGameId || !window.pywebview?.api?.update_game_companion_app) return;
    try {
        const res = await window.pywebview.api.update_game_companion_app(activeGameId, appId, { [field]: Boolean(value) });
        if (res && res.success) {
            const prof = currentGamesData?.profiles?.[activeGameId];
            if (prof) {
                if (Array.isArray(res.companion_apps)) prof.companion_apps = res.companion_apps;
                if (Array.isArray(res.suppress_alerts_when_running)) {
                    prof.suppress_alerts_when_running = res.suppress_alerts_when_running;
                    const suppressInput = document.getElementById('input-game-suppress-alerts');
                    if (suppressInput) suppressInput.value = res.suppress_alerts_when_running.join(', ');
                }
            }
            if (Array.isArray(res.companion_apps)) renderCompanionAppsList(res.companion_apps);
            if (res.eddn_status) applyEdEddnStatusUI(res.eddn_status);
        }
    } catch (err) {
        console.error("Failed updating companion app toggle:", err);
    }
}

async function launchCompanionApp(appId) {
    if (!activeGameId || !window.pywebview?.api?.launch_game_companion_app) return;
    try {
        const res = await window.pywebview.api.launch_game_companion_app(activeGameId, appId);
        if (res && res.success) {
            if (window.solenethUI?.showToast) {
                window.solenethUI.showToast(res.message || 'Launched companion program.');
            }
            setTimeout(() => refreshCompanionAppsStatus(activeGameId), 1200);
        } else {
            alert((res && res.error) || 'Could not launch companion program.');
        }
    } catch (err) {
        console.error("Failed launching companion app:", err);
    }
}

async function removeCompanionApp(appId, appName) {
    if (!activeGameId || !window.pywebview?.api?.remove_game_companion_app) return;
    if (!confirm(`Remove 3rd-party program "${appName}" from this game?`)) return;
    try {
        const res = await window.pywebview.api.remove_game_companion_app(activeGameId, appId);
        if (res && res.success) {
            const prof = currentGamesData?.profiles?.[activeGameId];
            if (prof) {
                prof.companion_apps = res.companion_apps || [];
                if (Array.isArray(res.suppress_alerts_when_running)) {
                    prof.suppress_alerts_when_running = res.suppress_alerts_when_running;
                    const suppressInput = document.getElementById('input-game-suppress-alerts');
                    if (suppressInput) suppressInput.value = res.suppress_alerts_when_running.join(', ');
                }
            }
            renderCompanionAppsList(res.companion_apps || []);
            if (res.eddn_status) applyEdEddnStatusUI(res.eddn_status);
        }
    } catch (err) {
        console.error("Failed removing companion app:", err);
    }
}

function openAddCompanionAppModal() {
    if (!activeGameId) return;
    const modal = document.getElementById('modal-add-companion-app');
    if (!modal) return;
    const nameInput = document.getElementById('input-companion-app-name');
    const procInput = document.getElementById('input-companion-app-proc');
    const purposeInput = document.getElementById('input-companion-app-purpose');
    const promptChk = document.getElementById('chk-companion-prompt-launch');
    const muteChk = document.getElementById('chk-companion-mute-alerts');
    const quietChk = document.getElementById('chk-companion-quiet-running');
    const keepFocusChk = document.getElementById('chk-companion-keep-focused');
    const eddnLbl = document.getElementById('lbl-companion-syncs-eddn');
    const eddnChk = document.getElementById('chk-companion-syncs-eddn');
    const procPanel = document.getElementById('panel-companion-running-processes');
    if (nameInput) {
        nameInput.value = '';
        nameInput.style.borderColor = '';
    }
    if (procInput) {
        procInput.value = '';
        procInput.style.borderColor = '';
    }
    if (purposeInput) purposeInput.value = '';
    if (promptChk) promptChk.checked = true;
    if (muteChk) muteChk.checked = false;
    if (quietChk) quietChk.checked = false;
    if (keepFocusChk) keepFocusChk.checked = true;
    if (eddnChk) eddnChk.checked = false;
    if (eddnLbl) eddnLbl.classList.toggle('hidden', !isEliteDangerousProfile(activeGameId));
    if (procPanel) procPanel.classList.add('hidden');
    modal.classList.remove('hidden');
    if (nameInput) nameInput.focus();
}

function closeAddCompanionAppModal() {
    const modal = document.getElementById('modal-add-companion-app');
    if (modal) modal.classList.add('hidden');
}

async function handleBrowseCompanionExe() {
    try {
        const fn = window.pywebview?.api?.browse_companion_executable || window.pywebview?.api?.browse_game_executable;
        if (!fn) return;
        const res = await fn();
        if (res && res.success) {
            const procInput = document.getElementById('input-companion-app-proc');
            const nameInput = document.getElementById('input-companion-app-name');
            if (procInput) {
                procInput.value = res.file_path || res.file_name || '';
                procInput.style.borderColor = 'var(--accent-emerald)';
                setTimeout(() => { if (procInput) procInput.style.borderColor = ''; }, 2500);
                procInput.scrollLeft = procInput.scrollWidth;
            }
            if (nameInput && !nameInput.value.trim()) {
                nameInput.value = res.suggested_name || '';
            }
        }
    } catch (err) {
        console.error("Failed browsing companion executable:", err);
    }
}

async function toggleCompanionRunningProcesses() {
    const panel = document.getElementById('panel-companion-running-processes');
    if (!panel) return;
    if (panel.classList.contains('hidden')) {
        panel.classList.remove('hidden');
        await loadCompanionRunningProcesses();
    } else {
        panel.classList.add('hidden');
    }
}

async function loadCompanionRunningProcesses() {
    const list = document.getElementById('list-companion-running-processes');
    if (!list) return;
    list.innerHTML = '<div style="padding: 12px; text-align: center; color: var(--text-dim); font-size: 0.8rem;">Scanning running processes...</div>';
    try {
        const res = await window.pywebview.api.get_running_processes();
        cachedRunningProcesses = res;
        const filterVal = document.getElementById('input-filter-companion-running-proc')?.value || '';
        renderCompanionRunningProcessesList(res, filterVal);
    } catch (err) {
        list.innerHTML = '<div style="padding: 12px; text-align: center; color: var(--accent-rose); font-size: 0.8rem;">Could not load running processes.</div>';
    }
}

function renderCompanionRunningProcessesList(data, filterText = '') {
    const list = document.getElementById('list-companion-running-processes');
    if (!list) return;
    list.innerHTML = '';

    const q = (filterText || '').toLowerCase().trim();
    const apps = (data && data.applications) || [];
    const procs = (data && data.processes) || [];
    const pathMap = (data && data.process_paths) || {};

    const filteredApps = apps.filter(a => !q || a.name.toLowerCase().includes(q) || (a.title && a.title.toLowerCase().includes(q)));
    const filteredProcs = procs.filter(p => !q || p.toLowerCase().includes(q));

    if (filteredApps.length === 0 && filteredProcs.length === 0) {
        list.innerHTML = '<div style="padding: 12px; text-align: center; color: var(--text-dim); font-size: 0.8rem;">No matching processes found.</div>';
        return;
    }

    if (filteredApps.length > 0) {
        const header = document.createElement('div');
        header.style.cssText = 'padding: 6px 10px; background: rgba(59, 130, 246, 0.08); font-size: 0.72rem; color: var(--accent-cyan); font-weight: 700;';
        header.textContent = 'RUNNING WINDOWED APPLICATIONS';
        list.appendChild(header);

        filteredApps.forEach(app => {
            const item = document.createElement('div');
            item.className = 'proc-item';
            item.innerHTML = `
                <span class="proc-item-title">🪟 ${escapeGameHtml(app.title || app.name)}</span>
                <span class="proc-item-exe">${escapeGameHtml(app.name)}</span>
            `;
            const targetPath = app.exe_path || pathMap[app.name.toLowerCase()] || app.name;
            item.onclick = () => selectCompanionRunningProcess(targetPath, app.name, app.title);
            list.appendChild(item);
        });
    }

    if (filteredProcs.length > 0) {
        const header = document.createElement('div');
        header.style.cssText = 'padding: 6px 10px; background: var(--bg-panel); font-size: 0.72rem; color: var(--text-muted); font-weight: 700;';
        header.textContent = 'ALL RUNNING PROCESSES';
        list.appendChild(header);

        filteredProcs.forEach(pname => {
            const item = document.createElement('div');
            item.className = 'proc-item';
            item.innerHTML = `
                <span class="proc-item-title" style="color: var(--text-secondary);">⚡ ${escapeGameHtml(pname)}</span>
                <span class="proc-item-exe">${escapeGameHtml(pname)}</span>
            `;
            const targetPath = pathMap[pname.toLowerCase()] || pname;
            item.onclick = () => selectCompanionRunningProcess(targetPath, pname, '');
            list.appendChild(item);
        });
    }
}

function selectCompanionRunningProcess(targetPath, exeName, windowTitle = '') {
    const procInput = document.getElementById('input-companion-app-proc');
    const nameInput = document.getElementById('input-companion-app-name');
    const panel = document.getElementById('panel-companion-running-processes');
    if (procInput) {
        procInput.value = targetPath || exeName;
        procInput.scrollLeft = procInput.scrollWidth;
    }
    if (nameInput && !nameInput.value.trim()) {
        const cleaned = (windowTitle || exeName.replace(/\.exe$/i, '')).split(' - ')[0].trim();
        nameInput.value = cleaned;
    }
    if (panel) panel.classList.add('hidden');
}

async function confirmAddCompanionApp() {
    if (!activeGameId || !window.pywebview?.api?.add_game_companion_app) return;
    const nameInput = document.getElementById('input-companion-app-name');
    const procInput = document.getElementById('input-companion-app-proc');
    const purposeInput = document.getElementById('input-companion-app-purpose');
    const promptChk = document.getElementById('chk-companion-prompt-launch');
    const muteChk = document.getElementById('chk-companion-mute-alerts');
    const quietChk = document.getElementById('chk-companion-quiet-running');
    const keepFocusChk = document.getElementById('chk-companion-keep-focused');
    const eddnChk = document.getElementById('chk-companion-syncs-eddn');

    const name = (nameInput?.value || '').trim();
    const procOrPath = (procInput?.value || '').trim();
    const purpose = (purposeInput?.value || '').trim();
    const promptToLaunch = promptChk ? Boolean(promptChk.checked) : true;
    const muteAlerts = muteChk ? Boolean(muteChk.checked) : false;
    const quietWhenRunning = quietChk ? Boolean(quietChk.checked) : false;
    const keepGameFocused = keepFocusChk ? Boolean(keepFocusChk.checked) : true;
    const syncsEddn = (eddnChk && isEliteDangerousProfile(activeGameId)) ? Boolean(eddnChk.checked) : false;

    if (!name && !procOrPath) {
        if (nameInput) {
            nameInput.style.borderColor = 'var(--accent-rose)';
            nameInput.focus();
        }
        return;
    }

    try {
        const res = await window.pywebview.api.add_game_companion_app(
            activeGameId,
            name,
            procOrPath,
            purpose,
            muteAlerts,
            promptToLaunch,
            quietWhenRunning,
            syncsEddn,
            keepGameFocused
        );
        if (res && res.success) {
            const prof = currentGamesData?.profiles?.[activeGameId];
            if (prof) {
                prof.companion_apps = res.companion_apps || [];
                if (Array.isArray(res.suppress_alerts_when_running)) {
                    prof.suppress_alerts_when_running = res.suppress_alerts_when_running;
                    const suppressInput = document.getElementById('input-game-suppress-alerts');
                    if (suppressInput) suppressInput.value = res.suppress_alerts_when_running.join(', ');
                }
            }
            renderCompanionAppsList(res.companion_apps || []);
            if (res.eddn_status) applyEdEddnStatusUI(res.eddn_status);
            closeAddCompanionAppModal();
            if (window.solenethUI?.showToast) {
                window.solenethUI.showToast(`Linked 3rd-party program: ${res.app?.name || name}`);
            }
        } else {
            alert((res && res.error) || 'Failed to add 3rd-party program.');
        }
    } catch (err) {
        console.error("Failed adding companion app:", err);
    }
}

async function refreshGameExtensions() {
    const container = document.getElementById('game-extensions-list');
    const badge = document.getElementById('badge-extensions-count');
    if (!container) return;
    if (!window.pywebview?.api?.list_game_extensions) {
        container.innerHTML = '';
        return;
    }
    try {
        const res = await window.pywebview.api.list_game_extensions();
        const exts = (res && res.success && Array.isArray(res.extensions)) ? res.extensions : [];
        if (badge) badge.textContent = String(exts.length);
        renderGameExtensionsList(exts);
    } catch (err) {
        console.error("Failed loading game extensions:", err);
    }
}

function renderGameExtensionsList(exts) {
    const container = document.getElementById('game-extensions-list');
    if (!container) return;
    const list = Array.isArray(exts) ? exts : [];

    if (list.length === 0) {
        container.innerHTML = `
            <div style="padding: 14px 12px; border: 1px dashed rgba(148, 163, 184, 0.2); border-radius: 8px; text-align: center; color: var(--text-muted); font-size: 0.82rem;">
                No homebrew Python extensions installed. Click <strong>+ Import .py Extension</strong> to load a custom <code>GameExtension</code> script for this game.
            </div>
        `;
        return;
    }

    container.innerHTML = '';
    list.forEach(ext => {
        const row = document.createElement('div');
        row.style.cssText = 'display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding: 10px 12px; border-radius: 8px; background: var(--bg-panel); border: 1px solid rgba(148, 163, 184, 0.16);';

        const isOfficialSigned = ext.trust_tier === 'official_signed' || Boolean(ext.auto_trusted);
        const originLabel = ext.origin === 'ota_signed'
            ? 'OTA Signed'
            : (ext.origin === 'bundled' ? 'Bundled' : (ext.origin === 'ota_modified' ? 'Modified OTA' : 'Community'));
        const trustTierBadge = isOfficialSigned
            ? `<span class="badge-status badge-online" style="font-size: 0.68rem; padding: 2px 7px;">Official Signed (Auto-Trusted)</span>`
            : `<span class="badge-status" style="font-size: 0.68rem; padding: 2px 7px; background: rgba(245, 158, 11, 0.18); color: var(--accent-amber); border: 1px solid rgba(245, 158, 11, 0.4);">Community / Modified (SHA-256 Gate)</span>`;

        const statusBadge = isOfficialSigned
            ? `${trustTierBadge}<span class="field-hint" style="font-size: 0.72rem;">${escapeGameHtml(originLabel)}</span>`
            : (ext.trusted
                ? `${trustTierBadge}<span class="badge-status badge-online" style="font-size: 0.68rem; padding: 2px 7px;">TRUSTED</span>`
                : (ext.hash_changed
                    ? `${trustTierBadge}<span class="badge-status" style="font-size: 0.68rem; padding: 2px 7px; background: rgba(239, 68, 68, 0.2); color: var(--accent-rose); border: 1px solid rgba(239, 68, 68, 0.45);">MODIFIED — RE-TRUST</span>`
                    : `${trustTierBadge}<span class="badge-status badge-offline" style="font-size: 0.68rem; padding: 2px 7px;">UNTRUSTED (DISABLED)</span>`));

        const shortSha = ext.sha256 ? String(ext.sha256).slice(0, 12) : '—';
        const leftDiv = document.createElement('div');
        leftDiv.style.cssText = 'display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 220px;';
        leftDiv.innerHTML = `
            ${statusBadge}
            <strong style="color: var(--text-main); font-size: 0.88rem;">${escapeGameHtml(ext.module_id)}</strong>
            <code style="font-size: 0.74rem; opacity: 0.85;">SHA-256: ${escapeGameHtml(shortSha)}…</code>
        `;

        const rightDiv = document.createElement('div');
        rightDiv.style.cssText = 'display: flex; align-items: center; gap: 8px;';

        if (!isOfficialSigned) {
            if (!ext.trusted && ext.origin !== 'ota_modified') {
                const btnTrust = document.createElement('button');
                btnTrust.type = 'button';
                btnTrust.className = 'btn-primary-sm btn-primary-blue';
                btnTrust.textContent = ext.hash_changed ? 'Re-Trust & Enable' : 'Trust & Enable';
                btnTrust.onclick = async () => {
                    const ok = confirm(
                        `Enable Python extension for '${ext.module_id}'?\n\n` +
                        `SHA-256: ${ext.sha256}\n\n` +
                        `Only trust .py extensions from sources you review and trust.`
                    );
                    if (!ok) return;
                    const r = await window.pywebview.api.trust_game_extension(ext.module_id);
                    if (r && r.success) {
                        await refreshGameExtensions();
                        if (window.solenethUI?.showToast) window.solenethUI.showToast(`Trusted & enabled extension '${ext.module_id}'.`);
                    } else {
                        alert((r && r.error) || 'Failed to trust extension.');
                    }
                };
                rightDiv.appendChild(btnTrust);
            } else if (ext.trusted) {
                const btnRevoke = document.createElement('button');
                btnRevoke.type = 'button';
                btnRevoke.className = 'btn-secondary-sm';
                btnRevoke.textContent = 'Revoke Trust';
                btnRevoke.onclick = async () => {
                    const r = await window.pywebview.api.revoke_game_extension(ext.module_id);
                    if (r && r.success) {
                        await refreshGameExtensions();
                        if (window.solenethUI?.showToast) window.solenethUI.showToast(`Revoked trust for extension '${ext.module_id}'.`);
                    }
                };
                rightDiv.appendChild(btnRevoke);
            }

            if (ext.can_delete !== false && ext.origin === 'community') {
                const btnDelete = document.createElement('button');
                btnDelete.type = 'button';
                btnDelete.className = 'btn-danger-sm';
                btnDelete.textContent = 'Delete';
                btnDelete.onclick = async () => {
                    if (!confirm(`Delete Python extension for '${ext.module_id}' from disk?`)) return;
                    const r = await window.pywebview.api.delete_game_extension(ext.module_id);
                    if (r && r.success) {
                        await refreshGameExtensions();
                        if (window.solenethUI?.showToast) window.solenethUI.showToast(`Deleted extension '${ext.module_id}'.`);
                    }
                };
                rightDiv.appendChild(btnDelete);
            }
        }

        row.appendChild(leftDiv);
        row.appendChild(rightDiv);
        container.appendChild(row);
    });
}

async function refreshGameElevationWarning(gameId) {
    const banner = document.getElementById('game-uipi-warning-banner');
    if (!banner) return;
    if (!gameId || !window.pywebview?.api?.check_game_elevation_status) {
        banner.classList.add('hidden');
        banner.textContent = '';
        return;
    }
    try {
        const res = await window.pywebview.api.check_game_elevation_status(gameId);
        if (res && res.uipi_blocked && res.warning) {
            banner.textContent = `⚠️ ${res.warning}`;
            banner.classList.remove('hidden');
        } else {
            banner.classList.add('hidden');
            banner.textContent = '';
        }
    } catch (_) {
        banner.classList.add('hidden');
    }
}

function updateTelemetryHUD(data) {
    const banner = document.getElementById('game-process-indicator');
    if (banner && data && data.active) {
        if (data.status_summary) {
            banner.textContent = data.status_summary;
        } else if (data.star_system) {
            banner.textContent = `${data.star_system} | ${data.docked ? 'Docked (' + data.station + ')' : (data.supercruise ? 'Supercruise' : 'Normal Space')}`;
        } else {
            banner.textContent = 'Telemetry Active';
        }
        banner.className = 'badge-status badge-online';
    }
}

// --- Optional Local Game STT Downloader (NVIDIA Parakeet CPU) ---
let _localSttPollTimer = null;

function renderLocalGameSttStatus(st) {
    const btn = document.getElementById('btn-download-local-stt');
    const badge = document.getElementById('local-stt-status-badge');
    const progWrap = document.getElementById('local-stt-progress-wrap');
    const progBar = document.getElementById('local-stt-progress-bar');
    if (!btn || !badge) return;

    if (st && st.downloading) {
        btn.disabled = true;
        btn.style.opacity = '0.75';
        const pct = Number(st.percent || 0);
        if (progWrap && progBar) {
            progWrap.style.display = 'block';
            progBar.style.width = `${Math.max(2, Math.min(100, pct))}%`;
        }
        if (st.stage === 'extracting') {
            btn.textContent = '⏳ Extracting Model...';
            badge.textContent = 'Extracting Parakeet CPU (~630 MB)...';
            badge.style.color = 'var(--accent-cyan)';
        } else {
            btn.textContent = `⬇ Downloading (${pct}%)`;
            const dlMb = Number(st.downloaded_mb || 0).toFixed(0);
            const totMb = Number(st.total_mb || 482).toFixed(0);
            badge.textContent = `Downloading ${dlMb} / ${totMb} MB...`;
            badge.style.color = 'var(--accent-cyan)';
        }
        return;
    }

    if (progWrap) progWrap.style.display = 'none';
    btn.disabled = false;
    btn.style.opacity = '1';

    if (st && st.installed) {
        btn.textContent = '✓ Local Game STT';
        btn.style.background = 'rgba(34, 197, 94, 0.16)';
        btn.style.border = '1px solid rgba(34, 197, 94, 0.45)';
        btn.style.color = 'var(--accent-emerald)';
        badge.innerHTML = '<span style="color:var(--accent-emerald); font-weight:600;">● Installed</span> <span style="color:var(--text-muted);">(Parakeet CPU)</span>';
    } else if (st && st.stage === 'error') {
        btn.textContent = '⬇ Retry Local Game STT';
        btn.style.background = '';
        btn.style.border = '';
        btn.style.color = '';
        badge.innerHTML = `<span style="color:var(--accent-rose);">● Error</span> <span style="color:var(--text-muted);">(click to retry)</span>`;
        badge.title = st.error || 'Download failed';
    } else {
        btn.textContent = '⬇ Download Local Game STT';
        btn.style.background = '';
        btn.style.border = '';
        btn.style.color = '';
        badge.innerHTML = '<span style="color:var(--accent-amber); font-weight:600;">○ Not Installed</span> <span style="color:var(--text-muted);">(~482 MB)</span>';
    }
}

async function refreshLocalGameSttStatus() {
    try {
        if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.get_local_game_stt_status) {
            return;
        }
        const st = await window.pywebview.api.get_local_game_stt_status();
        renderLocalGameSttStatus(st);
        if (st && st.downloading) {
            if (!_localSttPollTimer) {
                _localSttPollTimer = setInterval(refreshLocalGameSttStatus, 750);
            }
        } else if (_localSttPollTimer) {
            clearInterval(_localSttPollTimer);
            _localSttPollTimer = null;
        }
    } catch (e) {
        console.debug('refreshLocalGameSttStatus error:', e);
    }
}

function wireLocalGameSttDownloader() {
    const btn = document.getElementById('btn-download-local-stt');
    if (btn && !btn._localSttWired) {
        btn._localSttWired = true;
        btn.addEventListener('click', async () => {
            try {
                if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.download_local_game_stt) return;
                const cur = await window.pywebview.api.get_local_game_stt_status();
                if (cur && cur.installed && !cur.downloading) {
                    if (!confirm('Local Game STT (NVIDIA Parakeet CPU) is already installed. Re-download and verify?')) {
                        return;
                    }
                }
                const res = await window.pywebview.api.download_local_game_stt();
                renderLocalGameSttStatus(res);
                if (!_localSttPollTimer) {
                    _localSttPollTimer = setInterval(refreshLocalGameSttStatus, 750);
                }
            } catch (err) {
                console.error('download_local_game_stt error:', err);
            }
        });
    }
    // Poll once pywebview API is ready
    if (window.pywebview && window.pywebview.api) {
        refreshLocalGameSttStatus();
    } else {
        window.addEventListener('pywebviewready', () => refreshLocalGameSttStatus(), { once: true });
        setTimeout(refreshLocalGameSttStatus, 1200);
    }
}

// Global exposure for onclick handlers & external callers
window.testMacro = testMacro;
window.deleteMacro = deleteMacro;
window.deleteCopilotEntry = deleteCopilotEntry;
window.renderCopilotLog = renderCopilotLog;
window.loadGamesUI = loadGamesUI;
window.switchActiveGame = switchActiveGame;
window.promptAddGame = promptAddGame;
window.promptDeleteGame = promptDeleteGame;
window.startTelemetryPolling = startTelemetryPolling;
window.updateTelemetryHUD = updateTelemetryHUD;
window.escapeGameHtml = escapeGameHtml;
window.refreshLocalGameSttStatus = refreshLocalGameSttStatus;

// ============================================================================
// ELITE DANGEROUS: EDDN SYNC & PLOTTER TAB CONTROLLER
// ============================================================================

let _edEventsWired = false;
let _lastPlotterSnapshot = null;

function formatCreditsShort(val) {
    const n = Number(val || 0);
    if (!Number.isFinite(n) || n <= 0) return '0 Cr';
    if (n >= 1_000_000_000) return `${(n / 1_000_000_000).toFixed(2)}B Cr`;
    if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M Cr`;
    if (n >= 1_000) return `${Math.round(n).toLocaleString()} Cr`;
    return `${Math.round(n)} Cr`;
}

function formatLsShort(val) {
    const n = Number(val || 0);
    if (!Number.isFinite(n) || n <= 0) return '—';
    if (n >= 1000) return `${(n / 1000).toFixed(1)}k Ls`;
    return `${Math.round(n)} Ls`;
}

function openEddnConfirmModal() {
    const modal = document.getElementById('modal-eddn-confirm');
    if (modal) modal.classList.remove('hidden');
}

function closeEddnConfirmModal() {
    const modal = document.getElementById('modal-eddn-confirm');
    if (modal) modal.classList.add('hidden');
}

function applyEdEddnStatusUI(status) {
    const chkSync = document.getElementById('chk-game-eddn-sync');
    const lblSync = document.getElementById('lbl-game-eddn-sync');
    const chkDelay = document.getElementById('chk-game-eddn-delay-exobio');
    const lblDelay = document.getElementById('lbl-game-eddn-delay-exobio');
    const conflictNote = document.getElementById('eddn-sync-conflict-note');
    if (!chkSync || !chkDelay) return;

    const hasConflict = Boolean(status && status.conflict);
    const enabled = Boolean(status && status.enabled && !hasConflict);
    const delayed = status && status.delay_exobio_until_docked !== undefined
        ? Boolean(status.delay_exobio_until_docked)
        : true;

    chkSync.checked = enabled;
    chkSync.disabled = hasConflict;
    if (lblSync) lblSync.classList.toggle('eddn-option-disabled', hasConflict);

    chkDelay.checked = delayed;
    chkDelay.disabled = !enabled;
    if (lblDelay) lblDelay.classList.toggle('eddn-option-disabled', !enabled);

    if (conflictNote) {
        if (hasConflict && status.conflict?.message) {
            conflictNote.textContent = status.conflict.message;
            conflictNote.classList.remove('hidden');
        } else {
            conflictNote.textContent = '';
            conflictNote.classList.add('hidden');
        }
    }

    if (activeGameId && currentGamesData?.profiles?.[activeGameId]) {
        currentGamesData.profiles[activeGameId].eddn_sync_enabled = enabled;
        currentGamesData.profiles[activeGameId].eddn_delay_exobio_until_docked = delayed;
    }
}

async function refreshEdEddnStatus(gameId) {
    if (!gameId || !isEliteDangerousProfile(gameId) || !window.pywebview?.api?.get_ed_eddn_status) return;
    try {
        const res = await window.pywebview.api.get_ed_eddn_status(gameId);
        if (res && res.success && gameId === activeGameId) {
            applyEdEddnStatusUI(res);
        }
    } catch (e) {
        console.debug('refreshEdEddnStatus error:', e);
    }
}

async function copyTextWithFeedback(sysName, btnEl = null) {
    if (!sysName) return;
    let copied = false;
    try {
        if (window.pywebview?.api?.ed_plotter_copy_system) {
            const res = await window.pywebview.api.ed_plotter_copy_system(sysName);
            copied = Boolean(res && res.success);
        }
    } catch (_) {
        copied = false;
    }
    if (!copied && navigator.clipboard?.writeText) {
        try {
            await navigator.clipboard.writeText(sysName);
            copied = true;
        } catch (_) {
            copied = false;
        }
    }
    if (btnEl && copied) {
        const orig = btnEl.innerHTML;
        btnEl.textContent = `✓ Copied "${sysName}"`;
        setTimeout(() => { btnEl.innerHTML = orig; }, 1400);
    }
    if (copied && window.solenethUI?.showToast) {
        window.solenethUI.showToast(`Copied "${sysName}" to clipboard.`);
    }
}

function renderStatusCell(hop) {
    const st = hop.status || 'pending';
    if (st === 'completed') {
        return '<span class="plotter-done-badge" title="Cleared">✓</span>';
    }
    if (st === 'current') {
        return '<span class="plotter-next-badge" title="Next Hop">▶ NEXT</span>';
    }
    return `<span style="color: var(--text-muted); font-weight: 600;">#${hop.index || ''}</span>`;
}

function resolveSettingsRouteCurIdx(route) {
    if (!route || !Array.isArray(route.hops) || !route.hops.length) return -1;
    const hops = route.hops;
    const curByStatus = hops.findIndex(h => h && h.status === 'current');
    if (curByStatus >= 0) return curByStatus;
    const hasAnyStatus = hops.some(h => h && typeof h.status === 'string');
    if (hasAnyStatus) {
        const firstPending = hops.findIndex(h => h && h.status !== 'completed' && h.status !== 'passed');
        return firstPending >= 0 ? firstPending : hops.length;
    }
    return Math.max(0, Number(route.current_hop_index || 0));
}

function matchUserRouteToSpansh(route, curIdx, userRoute) {
    if (!userRoute || !Array.isArray(userRoute.hops) || !userRoute.hops.length) return null;
    const userHops = userRoute.hops;
    const userCurIdx = Math.max(0, Number(userRoute.current_hop_index || 0));
    const remUserJumps = Math.max(0, userHops.length - userCurIdx);
    if (remUserJumps <= 0) return null;
    const userDest = String(userRoute.destination_system || userHops[userHops.length - 1]?.system || '').trim();
    const userDestLow = userDest.toLowerCase();
    const routeHops = (route && Array.isArray(route.hops)) ? route.hops : [];
    let matchedAbsIdx = -1;
    const startSearch = Math.max(0, curIdx);
    for (let i = startSearch; i < routeHops.length; i++) {
        const h = routeHops[i];
        if (userDestLow && String(h?.system || '').trim().toLowerCase() === userDestLow) {
            matchedAbsIdx = i;
            break;
        }
    }
    if (matchedAbsIdx >= 0) {
        const subHops = [];
        for (let i = 0; i < userHops.length; i++) {
            const uh = userHops[i];
            if (i === userHops.length - 1 && String(uh?.system || '').trim().toLowerCase() === userDestLow) {
                continue;
            }
            const status = i < userCurIdx ? 'completed' : (i === userCurIdx ? 'current' : 'pending');
            subHops.push({ hop: uh, idx: i, status });
        }
        return {
            matchedAbsIdx,
            subHops,
            remUserJumps,
            totalUserJumps: userHops.length,
            nextImmediateHop: userHops[userCurIdx] || null,
            isDetour: false,
            destSystem: userDest,
        };
    }
    return {
        matchedAbsIdx: -1,
        subHops: userHops.map((uh, i) => ({
            hop: uh,
            idx: i,
            status: i < userCurIdx ? 'completed' : (i === userCurIdx ? 'current' : 'pending'),
        })),
        remUserJumps,
        totalUserJumps: userHops.length,
        nextImmediateHop: userHops[userCurIdx] || null,
        isDetour: true,
        destSystem: userDest,
    };
}

function buildSettingsSubStarBadge(uh) {
    const sc = String(uh?.star_class || '').trim();
    const scoop = Boolean(uh?.scoopable) || (Boolean(sc) && ['K', 'G', 'B', 'F', 'O', 'A', 'M'].includes(sc.charAt(0).toUpperCase()));
    if (!sc) return '<span class="plotter-star-badge plotter-star-standard">—</span>';
    return scoop
        ? `<span class="plotter-star-badge plotter-star-fuel">⛽ ${escapeGameHtml(sc)}</span>`
        : `<span class="plotter-star-badge plotter-star-standard">${escapeGameHtml(sc)}</span>`;
}

function appendNestedInGameSubRows(tbody, subHops, mode) {
    if (!tbody || !Array.isArray(subHops) || !subHops.length) return;
    subHops.forEach(item => {
        const uh = item.hop || {};
        const tr = document.createElement('tr');
        const stCls = item.status === 'completed'
            ? 'plotter-row-completed'
            : (item.status === 'current' ? 'plotter-row-current' : '');
        tr.className = `plotter-sub-row ${stCls}`.trim();
        const stHtml = item.status === 'completed'
            ? '<span class="plotter-done-badge" title="Cleared">↳ ✓</span>'
            : (item.status === 'current'
                ? '<span class="plotter-next-badge" title="Next Jump">↳ ▶</span>'
                : '<span style="color: var(--text-muted); font-weight: 600;">↳</span>');
        const starBadge = buildSettingsSubStarBadge(uh);
        const jDist = uh.distance_ly != null ? `${Number(uh.distance_ly).toFixed(1)} LY` : '—';
        const rDist = uh.remaining_ly != null ? `${Number(uh.remaining_ly).toFixed(1)} LY` : '—';
        if (mode === 'carrier' || mode === 'riches') {
            tr.innerHTML = `
                <td>${stHtml}</td>
                <td class="sub-sys-cell"></td>
                <td>${jDist}</td>
                <td>${starBadge}</td>
                <td>${rDist}</td>
            `;
        } else {
            tr.innerHTML = `
                <td>${stHtml}</td>
                <td class="sub-sys-cell"></td>
                <td>${starBadge}</td>
                <td>${jDist}</td>
                <td>${rDist}</td>
            `;
        }
        const sysCell = tr.querySelector('.sub-sys-cell');
        if (sysCell) {
            const wrap = document.createElement('div');
            wrap.className = 'plotter-sub-indent';
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'plotter-copy-btn plotter-target-text';
            btn.title = 'Click to copy system name';
            btn.innerHTML = `<span>${escapeGameHtml(uh.system || '')}</span><span style="opacity:0.6;font-size:0.74rem;">📋</span>`;
            btn.onclick = () => copyTextWithFeedback(uh.system || '', btn);
            wrap.appendChild(btn);
            sysCell.appendChild(wrap);
        }
        tbody.appendChild(tr);
    });
}

function prependDetourSubRows(tbody, matchInfo, mode) {
    if (!tbody || !matchInfo || !matchInfo.isDetour || !Array.isArray(matchInfo.subHops) || !matchInfo.subHops.length) return;
    const hdr = document.createElement('tr');
    hdr.className = 'plotter-row-current';
    hdr.innerHTML = `
        <td><span class="plotter-next-badge">🧭 DETOUR</span></td>
        <td colspan="2"><strong>In-Game Course → ${escapeGameHtml(matchInfo.destSystem || '')}</strong></td>
        <td>${matchInfo.remUserJumps}j</td>
        <td></td>
    `;
    tbody.appendChild(hdr);
    appendNestedInGameSubRows(tbody, matchInfo.subHops, mode);
}

function buildRouteSummaryText(route, extraSuffix = '', userRoute = null) {
    if (!route || !Array.isArray(route.hops) || route.hops.length === 0) return '';
    const start = route.start_system || route.hops[0]?.system || '—';
    const dest = route.destination_system || route.hops[route.hops.length - 1]?.system || '—';
    const hops = route.hops;
    const isMultiJump = hops.some(h => Number(h?.jumps_to_next || 0) > 0);
    let progressTxt = '';
    if (isMultiJump) {
        const curIdx = resolveSettingsRouteCurIdx(route);
        const effIdx = curIdx >= 0 ? curIdx : 0;
        let totalJumps = Math.max(
            hops.reduce((acc, h) => acc + Math.max(0, Number(h?.jumps_to_next || 0)), 0),
            Number(route.total_jumps || 0)
        );
        let remJumps = hops.slice(effIdx).reduce((acc, h) => acc + Math.max(0, Number(h?.jumps_to_next || 0)), 0);
        const matchInfo = userRoute ? matchUserRouteToSpansh(route, effIdx, userRoute) : null;
        if (matchInfo && !matchInfo.isDetour && matchInfo.matchedAbsIdx === effIdx) {
            const estLeg = Math.max(1, Number(hops[effIdx]?.jumps_to_next || 1));
            remJumps = Math.max(0, remJumps - estLeg + matchInfo.remUserJumps);
            totalJumps = Math.max(remJumps, totalJumps + (matchInfo.totalUserJumps - estLeg));
        }
        const remWp = Math.max(0, hops.length - Math.max(effIdx, Number(hops[0]?.jumps_to_next) === 0 ? 1 : 0));
        progressTxt = `${remJumps}/${totalJumps} jumps (${remWp} waypoints)`;
    } else if (route.route_type === 'user') {
        const rem = route.remaining_jumps ?? Math.max(0, hops.length - Number(route.current_hop_index || 0));
        progressTxt = `${rem}/${hops.length} jumps`;
    } else {
        const cur = route.current_hop_index || 1;
        progressTxt = `Hop ${cur}/${hops.length}`;
    }
    const remLy = route.remaining_ly != null ? `${Number(route.remaining_ly).toFixed(1)} LY` : '';
    const tail = extraSuffix || remLy;
    return `Start: ${start} → Destination: ${dest} | ${progressTxt}${tail ? ` (${tail})` : ''}`;
}

function renderEdPlotterAccordionHeader(sectionKey, route, activeType, extraSuffix = '', userRoute = null) {
    const card = document.getElementById(`plotter-card-${sectionKey}`);
    const summaryEl = document.getElementById(`plotter-summary-${sectionKey}`);
    const badgeActive = document.getElementById(`plotter-badge-active-${sectionKey}`);
    const btnSetActive = document.getElementById(`btn-set-active-${sectionKey}`);
    const btnClear = document.getElementById(`btn-clear-${sectionKey}`);
    const hasRoute = Boolean(route && Array.isArray(route.hops) && route.hops.length > 0);
    const isActive = activeType === sectionKey;

    if (summaryEl) {
        if (hasRoute) {
            summaryEl.textContent = buildRouteSummaryText(route, extraSuffix, userRoute);
            summaryEl.classList.remove('hidden');
        } else {
            summaryEl.textContent = '';
            summaryEl.classList.add('hidden');
        }
    }
    if (badgeActive) badgeActive.classList.toggle('hidden', !(hasRoute && isActive));
    if (btnSetActive) btnSetActive.classList.toggle('hidden', !(hasRoute && !isActive));
    if (btnClear) btnClear.classList.toggle('hidden', !hasRoute);
    if (card) {
        const header = document.getElementById(`plotter-header-${sectionKey}`);
        if (header) header.setAttribute('aria-expanded', card.classList.contains('collapsed') ? 'false' : 'true');
    }
}

function renderNeutronTable(route, telemetry, userRoute = null, isActive = false) {
    const metaEl = document.getElementById('plotter-meta-neutron');
    const tbody = document.getElementById('tbody-plotter-neutron');
    if (!tbody) return;

    if (!route || !Array.isArray(route.hops) || route.hops.length === 0) {
        if (metaEl) metaEl.innerHTML = '<span>No Neutron Superhighway route plotted. Ask Soleneth: <em>"Plot a neutron route to Colonia"</em>.</span>';
        tbody.innerHTML = '<tr><td colspan="5" class="plotter-empty-cell">No route plotted yet.</td></tr>';
        return;
    }

    const curLoc = telemetry?.star_system || 'Unknown';
    if (metaEl) {
        const safeCapItem = (route.safe_jump_range && route.max_boosted_ly)
            ? `<span class="plotter-meta-item">Safe Cap: <strong>${Number(route.safe_jump_range).toFixed(2)} LY</strong> (${Number(route.max_boosted_ly).toFixed(1)} LY @ ${route.supercharge_multiplier || 4}×)</span>`
            : '';
        const modeLabel = route.routing_mode === 'galaxy_rolling'
            ? 'Rolling Window Active'
            : (route.routing_mode === 'galaxy_exact' ? 'Exact Jump-by-Jump' : '');
        const modeItem = modeLabel
            ? `<span class="plotter-meta-item">Router: <strong>${modeLabel}</strong></span>`
            : '';
        metaEl.innerHTML = `
            <span class="plotter-meta-item">Start System: <strong>${escapeGameHtml(route.start_system || '—')}</strong></span>
            <span class="plotter-meta-item">Current Location: <strong>${escapeGameHtml(curLoc)}</strong></span>
            <span class="plotter-meta-item">Final Destination: <strong>${escapeGameHtml(route.destination_system || '—')}</strong></span>
            <span class="plotter-meta-item">Total Jumps: <strong>${route.total_jumps ?? route.hops.length}</strong></span>
            <span class="plotter-meta-item">Remaining LY: <strong>${Number(route.remaining_ly || 0).toFixed(1)} LY</strong></span>
            ${safeCapItem}
            ${modeItem}
        `;
    }

    const curIdx = resolveSettingsRouteCurIdx(route);
    const matchInfo = userRoute ? matchUserRouteToSpansh(route, curIdx, userRoute) : null;

    tbody.innerHTML = '';
    if (isActive && matchInfo && matchInfo.isDetour) {
        prependDetourSubRows(tbody, matchInfo, 'neutron');
    }
    route.hops.forEach((hop, idx) => {
        const tr = document.createElement('tr');
        const st = hop.status || 'pending';
        const isSpine = Boolean(hop.is_macro_spine);
        const isMustRefuel = Boolean(hop.must_refuel);
        const jumpsToNext = Number(hop.jumps_to_next || 1);
        tr.className = st === 'completed'
            ? 'plotter-row-completed'
            : (st === 'current' ? 'plotter-row-current' : (isSpine ? 'plotter-row-spine' : ''));

        const starType = hop.star_type || 'standard';
        const starBadge = starType === 'neutron'
            ? '<span class="plotter-star-badge plotter-star-neutron">⚡ Neutron</span>'
            : (isMustRefuel
                ? '<span class="plotter-star-badge plotter-star-refuel">⛽ REFUEL (KGBFOAM)</span>'
                : (starType === 'fuel'
                    ? '<span class="plotter-star-badge plotter-star-fuel">⛽ Fuel (KGBFOAM)</span>'
                    : '<span class="plotter-star-badge plotter-star-standard">Standard</span>'));
        const spineBadge = isSpine ? ' <span class="plotter-star-badge plotter-star-spine">Corridor</span>' : '';
        const multiJumpTag = (!isSpine && idx > 0 && jumpsToNext > 1)
            ? ` <span class="plotter-star-badge plotter-star-fuel" title="Multi-jump corridor leg">⚠ ${jumpsToNext}j</span>`
            : '';

        tr.innerHTML = `
            <td>${renderStatusCell(hop)}</td>
            <td class="neutron-sys-cell"></td>
            <td>${starBadge}${spineBadge}</td>
            <td>${Number(hop.distance_ly || 0).toFixed(1)} LY${multiJumpTag}</td>
            <td>${Number(hop.remaining_ly || 0).toFixed(1)} LY</td>
        `;
        const sysCell = tr.querySelector('.neutron-sys-cell');
        if (sysCell) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'plotter-copy-btn plotter-target-text';
            btn.title = 'Click to copy system name';
            btn.innerHTML = `<span>${escapeGameHtml(hop.system || '')}</span><span style="opacity:0.6;font-size:0.74rem;">📋</span>`;
            btn.onclick = () => copyTextWithFeedback(hop.system || '', btn);
            sysCell.appendChild(btn);
        }
        tbody.appendChild(tr);
        if (matchInfo && !matchInfo.isDetour && matchInfo.matchedAbsIdx === idx && matchInfo.subHops.length) {
            appendNestedInGameSubRows(tbody, matchInfo.subHops, 'neutron');
        }
    });
}

function renderCargoTable(route, telemetry, uiState, userRoute = null, isActive = false) {
    const metaEl = document.getElementById('plotter-meta-cargo');
    const tbody = document.getElementById('tbody-plotter-cargo');
    const filterVal = uiState?.cargo_facility_filter || route?.facility_filter || 'ports_and_settlements';

    document.querySelectorAll('#cargo-facility-filter-group .plotter-seg-btn').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.cargoFilter === filterVal);
    });

    if (!tbody) return;
    if (!route || !Array.isArray(route.hops) || route.hops.length === 0) {
        if (metaEl) metaEl.innerHTML = '<span>No Cargo Vector trade route plotted. Ask Soleneth: <em>"Plot a cargo trade route"</em>.</span>';
        tbody.innerHTML = '<tr><td colspan="5" class="plotter-empty-cell">No trade route plotted yet.</td></tr>';
        return;
    }

    const startLabel = route.start_station ? `${route.start_system || '—'} / ${route.start_station}` : (route.start_system || '—');
    const curLoc = telemetry?.docked && telemetry?.station
        ? `${telemetry.star_system || '—'} / ${telemetry.station}`
        : (telemetry?.star_system || 'Unknown');
    const destLabel = route.destination_station ? `${route.destination_system || '—'} / ${route.destination_station}` : (route.destination_system || '—');

    if (metaEl) {
        metaEl.innerHTML = `
            <span class="plotter-meta-item">Start System / Port: <strong>${escapeGameHtml(startLabel)}</strong></span>
            <span class="plotter-meta-item">Current Location: <strong>${escapeGameHtml(curLoc)}</strong></span>
            <span class="plotter-meta-item">Final Destination: <strong>${escapeGameHtml(destLabel)}</strong></span>
            <span class="plotter-meta-item">Est. Total Profit: <strong>${escapeGameHtml(formatCreditsShort(route.est_total_profit || 0))}</strong></span>
        `;
    }

    const curIdx = resolveSettingsRouteCurIdx(route);
    const matchInfo = userRoute ? matchUserRouteToSpansh(route, curIdx, userRoute) : null;

    tbody.innerHTML = '';
    if (isActive && matchInfo && matchInfo.isDetour) {
        prependDetourSubRows(tbody, matchInfo, 'cargo');
    }
    route.hops.forEach((hop, idx) => {
        const tr = document.createElement('tr');
        const st = hop.status || 'pending';
        tr.className = st === 'completed' ? 'plotter-row-completed' : (st === 'current' ? 'plotter-row-current' : '');

        const icon = hop.facility_type === 'settlement' ? '🏭' : '🛰️';
        const stnType = hop.station_type_label || (hop.facility_type === 'settlement' ? 'Settlement' : 'Starport');
        const pad = hop.pad_size || 'M';
        const lsStr = formatLsShort(hop.distance_ls);
        const manifestText = hop.is_final_destination
            ? '<strong>SELL ALL (Final Destination)</strong>'
            : escapeGameHtml(hop.buy_manifest_text || '—');
        const profitStr = hop.est_profit > 0 ? formatCreditsShort(hop.est_profit) : '—';

        tr.innerHTML = `
            <td>${renderStatusCell(hop)}</td>
            <td><span class="plotter-target-text"><strong>${escapeGameHtml(hop.system || '')}</strong></span></td>
            <td>
                <div class="plotter-target-text">${icon} <strong>${escapeGameHtml(hop.station || '—')}</strong></div>
                <div class="plotter-facility-badge">${escapeGameHtml(stnType)} · ${escapeGameHtml(pad)} · ${escapeGameHtml(lsStr)}</div>
            </td>
            <td>${manifestText}</td>
            <td><strong>${escapeGameHtml(profitStr)}</strong></td>
        `;
        tbody.appendChild(tr);
        if (matchInfo && !matchInfo.isDetour && matchInfo.matchedAbsIdx === idx && matchInfo.subHops.length) {
            appendNestedInGameSubRows(tbody, matchInfo.subHops, 'cargo');
        }
    });
}

function renderXenoTable(route, telemetry, uiState, userRoute = null, isActive = false) {
    const metaEl = document.getElementById('plotter-meta-xeno');
    const tbody = document.getElementById('tbody-plotter-xeno');
    const hpChk = document.getElementById('chk-xeno-high-payout');
    const hpOnly = uiState?.xeno_high_payout_only !== undefined ? Boolean(uiState.xeno_high_payout_only) : true;
    if (hpChk) hpChk.checked = hpOnly;
    if (!tbody) return;

    if (!route || !Array.isArray(route.hops) || route.hops.length === 0) {
        if (metaEl) metaEl.innerHTML = '<span>No Xeno-Survey route plotted. Ask Soleneth: <em>"Plot an exobiology survey route"</em>.</span>';
        tbody.innerHTML = '<tr><td colspan="5" class="plotter-empty-cell">No exobiology survey plotted yet.</td></tr>';
        return;
    }

    const curLoc = telemetry?.star_system || 'Unknown';
    if (metaEl) {
        metaEl.innerHTML = `
            <span class="plotter-meta-item">Start System: <strong>${escapeGameHtml(route.start_system || '—')}</strong></span>
            <span class="plotter-meta-item">Current Location: <strong>${escapeGameHtml(curLoc)}</strong></span>
            <span class="plotter-meta-item">Final Destination: <strong>${escapeGameHtml(route.destination_system || '—')}</strong></span>
            <span class="plotter-meta-item">Est. Survey Value: <strong>${escapeGameHtml(formatCreditsShort(route.est_survey_value || 0))}</strong></span>
        `;
    }

    const curIdx = resolveSettingsRouteCurIdx(route);
    const matchInfo = userRoute ? matchUserRouteToSpansh(route, curIdx, userRoute) : null;

    tbody.innerHTML = '';
    if (isActive && matchInfo && matchInfo.isDetour) {
        prependDetourSubRows(tbody, matchInfo, 'xeno');
    }
    route.hops.forEach((hop, idx) => {
        const tr = document.createElement('tr');
        const st = hop.status || 'pending';
        tr.className = st === 'completed' ? 'plotter-row-completed' : (st === 'current' ? 'plotter-row-current' : '');

        const ffBadge = hop.first_footfall_bonus
            ? '<span class="plotter-footfall-badge">★ 5x First Footfall</span>'
            : '';
        const targetsHtml = (hop.targets || []).map(t => {
            const valStr = formatCreditsShort(t.value || 0);
            return `<div>${escapeGameHtml(t.species || 'Biological')} <span style="color: var(--text-muted);">(~${escapeGameHtml(valStr)})</span></div>`;
        }).join('') || '—';

        const samplesDone = Number(hop.samples_done || 0);
        const samplesReq = Number(hop.samples_required || 3);
        const samplesCls = samplesDone >= samplesReq ? 'plotter-samples-badge complete' : 'plotter-samples-badge';

        tr.innerHTML = `
            <td>${renderStatusCell(hop)}</td>
            <td><span class="plotter-target-text"><strong>${escapeGameHtml(hop.system || '')}</strong></span></td>
            <td><span class="plotter-target-text"><code>${escapeGameHtml(hop.body || '—')}</code></span>${ffBadge}</td>
            <td>${targetsHtml}</td>
            <td><span class="${samplesCls}">${samplesDone}/${samplesReq}</span></td>
        `;
        tbody.appendChild(tr);
        if (matchInfo && !matchInfo.isDetour && matchInfo.matchedAbsIdx === idx && matchInfo.subHops.length) {
            appendNestedInGameSubRows(tbody, matchInfo.subHops, 'xeno');
        }
    });
}

function renderUserNavTable(userRoute, telemetry) {
    const metaEl = document.getElementById('plotter-meta-user');
    const tbody = document.getElementById('tbody-plotter-user');
    const summaryEl = document.getElementById('plotter-summary-user');
    const badgeActive = document.getElementById('plotter-badge-active-user');
    const hasRoute = Boolean(userRoute && Array.isArray(userRoute.hops) && userRoute.hops.length > 0);
    if (summaryEl) {
        if (hasRoute) {
            summaryEl.textContent = buildRouteSummaryText(userRoute);
            summaryEl.classList.remove('hidden');
        } else {
            summaryEl.textContent = '';
            summaryEl.classList.add('hidden');
        }
    }
    if (badgeActive) badgeActive.classList.toggle('hidden', !hasRoute);
    if (!tbody) return;
    if (!hasRoute) {
        if (metaEl) metaEl.innerHTML = '<span>No in-game route plotted in Galaxy Map.</span>';
        tbody.innerHTML = '<tr><td colspan="5" class="plotter-empty-cell">No in-game route plotted yet.</td></tr>';
        return;
    }
    const curIdx = Math.max(0, Number(userRoute.current_hop_index || 0));
    const curLoc = telemetry?.star_system || 'Unknown';
    if (metaEl) {
        metaEl.innerHTML = `
            <span class="plotter-meta-item">Current Location: <strong>${escapeGameHtml(curLoc)}</strong></span>
            <span class="plotter-meta-item">Destination: <strong>${escapeGameHtml(userRoute.destination_system || '—')}</strong></span>
            <span class="plotter-meta-item">Remaining Jumps: <strong>${userRoute.remaining_jumps ?? Math.max(0, userRoute.hops.length - curIdx)}</strong></span>
            <span class="plotter-meta-item">Remaining LY: <strong>${Number(userRoute.remaining_ly || 0).toFixed(1)} LY</strong></span>
        `;
    }
    tbody.innerHTML = '';
    userRoute.hops.forEach((hop, idx) => {
        const tr = document.createElement('tr');
        const st = idx < curIdx ? 'completed' : (idx === curIdx ? 'current' : 'pending');
        tr.className = st === 'completed' ? 'plotter-row-completed' : (st === 'current' ? 'plotter-row-current' : '');
        const sc = String(hop.star_class || '').trim();
        const starBadge = hop.scoopable
            ? `<span class="plotter-star-badge plotter-star-fuel">⛽ ${escapeGameHtml(sc || 'Scoopable')}</span>`
            : `<span class="plotter-star-badge plotter-star-standard">${escapeGameHtml(sc || 'Standard')}</span>`;
        tr.innerHTML = `
            <td>${renderStatusCell({ status: st, index: idx + 1 })}</td>
            <td class="user-sys-cell"></td>
            <td>${starBadge}</td>
            <td>${hop.distance_ly != null ? Number(hop.distance_ly).toFixed(1) + ' LY' : '—'}</td>
            <td>${hop.remaining_ly != null ? Number(hop.remaining_ly).toFixed(1) + ' LY' : '—'}</td>
        `;
        const sysCell = tr.querySelector('.user-sys-cell');
        if (sysCell) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'plotter-copy-btn plotter-target-text';
            btn.innerHTML = `<span>${escapeGameHtml(hop.system || '')}</span><span style="opacity:0.6;font-size:0.74rem;">📋</span>`;
            btn.onclick = () => copyTextWithFeedback(hop.system || '', btn);
            sysCell.appendChild(btn);
        }
        tbody.appendChild(tr);
    });
}

function renderCarrierTable(route, telemetry, userRoute = null, isActive = false) {
    const metaEl = document.getElementById('plotter-meta-carrier');
    const tbody = document.getElementById('tbody-plotter-carrier');
    if (!tbody) return;
    if (!route || !Array.isArray(route.hops) || route.hops.length === 0) {
        if (metaEl) metaEl.innerHTML = '<span>No Fleet Carrier route plotted. Ask Soleneth: <em>"Plot a carrier route to Colonia"</em>.</span>';
        tbody.innerHTML = '<tr><td colspan="5" class="plotter-empty-cell">No carrier route plotted yet.</td></tr>';
        return;
    }
    const curLoc = telemetry?.star_system || 'Unknown';
    if (metaEl) {
        metaEl.innerHTML = `
            <span class="plotter-meta-item">Start: <strong>${escapeGameHtml(route.start_system || '—')}</strong></span>
            <span class="plotter-meta-item">Current: <strong>${escapeGameHtml(curLoc)}</strong></span>
            <span class="plotter-meta-item">Destination: <strong>${escapeGameHtml(route.destination_system || '—')}</strong></span>
            <span class="plotter-meta-item">Tritium Used: <strong>${Number(route.total_tritium_used || 0).toLocaleString()} t</strong></span>
            <span class="plotter-meta-item">Refuel Stops: <strong>${Number(route.restock_stops || 0)}</strong></span>
        `;
    }
    const curIdx = resolveSettingsRouteCurIdx(route);
    const matchInfo = userRoute ? matchUserRouteToSpansh(route, curIdx, userRoute) : null;
    tbody.innerHTML = '';
    if (isActive && matchInfo && matchInfo.isDetour) {
        prependDetourSubRows(tbody, matchInfo, 'carrier');
    }
    route.hops.forEach((hop, idx) => {
        const tr = document.createElement('tr');
        const st = hop.status || 'pending';
        tr.className = st === 'completed' ? 'plotter-row-completed' : (st === 'current' ? 'plotter-row-current' : '');
        const tags = [];
        if (hop.fuel_used != null) tags.push(`${hop.fuel_used}t Trit`);
        if (hop.restock_tritium) tags.push('⛽ Refuel');
        if (hop.has_icy_ring) tags.push('🧊 Icy Ring');
        tr.innerHTML = `
            <td>${renderStatusCell(hop)}</td>
            <td class="car-sys-cell"></td>
            <td>${hop.distance_ly != null ? Number(hop.distance_ly).toFixed(1) + ' LY' : '—'}</td>
            <td>${escapeGameHtml(tags.join(' · ') || '—')}</td>
            <td>${hop.fuel_in_tank != null ? Number(hop.fuel_in_tank).toLocaleString() + ' t' : '—'}</td>
        `;
        const sysCell = tr.querySelector('.car-sys-cell');
        if (sysCell) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'plotter-copy-btn plotter-target-text';
            btn.innerHTML = `<span>${escapeGameHtml(hop.system || '')}</span><span style="opacity:0.6;font-size:0.74rem;">📋</span>`;
            btn.onclick = () => copyTextWithFeedback(hop.system || '', btn);
            sysCell.appendChild(btn);
        }
        tbody.appendChild(tr);
        if (matchInfo && !matchInfo.isDetour && matchInfo.matchedAbsIdx === idx && matchInfo.subHops.length) {
            appendNestedInGameSubRows(tbody, matchInfo.subHops, 'carrier');
        }
    });
}

function renderRichesTable(route, telemetry, userRoute = null, isActive = false) {
    const metaEl = document.getElementById('plotter-meta-riches');
    const tbody = document.getElementById('tbody-plotter-riches');
    if (!tbody) return;
    if (!route || !Array.isArray(route.hops) || route.hops.length === 0) {
        if (metaEl) metaEl.innerHTML = '<span>No Cartography Run route plotted. Ask Soleneth: <em>"Plot a Cartography Run route"</em>.</span>';
        tbody.innerHTML = '<tr><td colspan="5" class="plotter-empty-cell">No Cartography Run route plotted yet.</td></tr>';
        return;
    }
    const curLoc = telemetry?.star_system || 'Unknown';
    if (metaEl) {
        metaEl.innerHTML = `
            <span class="plotter-meta-item">Start: <strong>${escapeGameHtml(route.start_system || '—')}</strong></span>
            <span class="plotter-meta-item">Current: <strong>${escapeGameHtml(curLoc)}</strong></span>
            <span class="plotter-meta-item">Destination: <strong>${escapeGameHtml(route.destination_system || 'Loop')}</strong></span>
            <span class="plotter-meta-item">Est. Value: <strong>${escapeGameHtml(formatCreditsShort(route.est_total_value || 0))}</strong></span>
        `;
    }
    const curIdx = resolveSettingsRouteCurIdx(route);
    const matchInfo = userRoute ? matchUserRouteToSpansh(route, curIdx, userRoute) : null;
    tbody.innerHTML = '';
    if (isActive && matchInfo && matchInfo.isDetour) {
        prependDetourSubRows(tbody, matchInfo, 'riches');
    }
    route.hops.forEach((hop, idx) => {
        const tr = document.createElement('tr');
        const st = hop.status || 'pending';
        tr.className = st === 'completed' ? 'plotter-row-completed' : (st === 'current' ? 'plotter-row-current' : '');
        const bList = Array.isArray(hop.bodies) ? hop.bodies : [];
        const bodyTxt = bList.map(b => `${b.name || b.body || '?'} (${b.subtype || b.type || 'Body'})`).join(', ') || '—';
        tr.innerHTML = `
            <td>${renderStatusCell(hop)}</td>
            <td class="ric-sys-cell"></td>
            <td>${hop.distance_ly != null ? Number(hop.distance_ly).toFixed(1) + ' LY' : '—'}</td>
            <td>${escapeGameHtml(bodyTxt)}</td>
            <td><strong>${escapeGameHtml(hop.est_system_value != null ? formatCreditsShort(hop.est_system_value) : '—')}</strong></td>
        `;
        const sysCell = tr.querySelector('.ric-sys-cell');
        if (sysCell) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'plotter-copy-btn plotter-target-text';
            btn.innerHTML = `<span>${escapeGameHtml(hop.system || '')}</span><span style="opacity:0.6;font-size:0.74rem;">📋</span>`;
            btn.onclick = () => copyTextWithFeedback(hop.system || '', btn);
            sysCell.appendChild(btn);
        }
        tbody.appendChild(tr);
        if (matchInfo && !matchInfo.isDetour && matchInfo.matchedAbsIdx === idx && matchInfo.subHops.length) {
            appendNestedInGameSubRows(tbody, matchInfo.subHops, 'riches');
        }
    });
}

function renderShadowTable(route, telemetry, userRoute = null, isActive = false) {
    const metaEl = document.getElementById('plotter-meta-shadow');
    const tbody = document.getElementById('tbody-plotter-shadow');
    if (!tbody) return;
    if (!route || !Array.isArray(route.hops) || route.hops.length === 0) {
        if (metaEl) metaEl.innerHTML = '<span>No Shadow Run plotted. Ask Soleneth: <em>"Plan a 5 hop shadow run"</em> or use Plan &amp; Start above.</span>';
        tbody.innerHTML = '<tr><td colspan="5" class="plotter-empty-cell">No Shadow Run plotted yet.</td></tr>';
        return;
    }
    const curLoc = telemetry?.star_system || 'Unknown';
    if (metaEl) {
        metaEl.innerHTML = `
            <span class="plotter-meta-item">Start: <strong>${escapeGameHtml(route.start_system || '—')}</strong></span>
            <span class="plotter-meta-item">Current: <strong>${escapeGameHtml(curLoc)}</strong></span>
            <span class="plotter-meta-item">Legs: <strong>${route.hops.length}</strong></span>
            ${route.est_total_profit_label ? `<span class="plotter-meta-item">Est. Profit: <strong>${escapeGameHtml(route.est_total_profit_label)}</strong></span>` : ''}
        `;
    }
    const curIdx = resolveSettingsRouteCurIdx(route);
    const matchInfo = userRoute ? matchUserRouteToSpansh(route, curIdx, userRoute) : null;
    tbody.innerHTML = '';
    if (isActive && matchInfo && matchInfo.isDetour) {
        prependDetourSubRows(tbody, matchInfo, 'shadow');
    }
    route.hops.forEach((hop, idx) => {
        const tr = document.createElement('tr');
        const st = hop.status || 'pending';
        tr.className = st === 'completed' ? 'plotter-row-completed' : (st === 'current' ? 'plotter-row-current' : '');
        const legTag = hop.is_final_destination
            ? '🏁 Final Sell'
            : (hop.leg_type === 'illegal' ? '🔴 Smuggle' : '🟢 Legal Backhaul');
        const secTxt = hop.drop_security || hop.risk_level || '';
        const stnTxt = hop.station ? ` — ${hop.station}` : '';
        const padTxt = hop.pad_size ? ` (Pad ${hop.pad_size})` : '';
        const hintParts = [hop.sell_hint, hop.buy_hint].filter(Boolean).map(escapeGameHtml);
        if (hop.destination_system) {
            hintParts.push(`→ ${escapeGameHtml(hop.destination_system)}${hop.destination_station ? ` (${escapeGameHtml(hop.destination_station)})` : ''}`);
        }
        tr.innerHTML = `
            <td>${renderStatusCell(hop)}</td>
            <td class="shadow-sys-cell"></td>
            <td><strong>${legTag}</strong>${secTxt ? `<div style="font-size:0.74rem;color:var(--text-muted);">${escapeGameHtml(secTxt)}</div>` : ''}</td>
            <td>${hintParts.join(' · ') || '—'}</td>
            <td><strong>${escapeGameHtml(hop.est_profit_label || '—')}</strong></td>
        `;
        const sysCell = tr.querySelector('.shadow-sys-cell');
        if (sysCell) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'plotter-copy-btn plotter-target-text';
            btn.title = 'Click to copy system name';
            btn.innerHTML = `<span>${escapeGameHtml(hop.system || '')}</span><span style="opacity:0.6;font-size:0.74rem;">📋</span>`;
            btn.onclick = () => copyTextWithFeedback(hop.system || '', btn);
            sysCell.appendChild(btn);
            if (stnTxt || padTxt) {
                const sub = document.createElement('div');
                sub.style.cssText = 'font-size:0.74rem;color:var(--text-muted);margin-top:2px;';
                sub.textContent = `${hop.station || ''}${padTxt}`;
                sysCell.appendChild(sub);
            }
        }
        tbody.appendChild(tr);
        if (matchInfo && !matchInfo.isDetour && matchInfo.matchedAbsIdx === idx && matchInfo.subHops.length) {
            appendNestedInGameSubRows(tbody, matchInfo.subHops, 'shadow');
        }
    });
}

let _settingsMiningMode = 'merits';
let _settingsMiningGoal = 'reinforce';
let _settingsMiningCandidates = [];
let _settingsMiningPowerDirty = false;
let _settingsMiningModeInitialized = false;

function renderMiningTable(route, telemetry, userRoute = null, isActive = false) {
    const metaEl = document.getElementById('plotter-meta-mining');
    const tbody = document.getElementById('tbody-plotter-mining');
    if (!tbody) return;
    if (!route || !Array.isArray(route.hops) || route.hops.length === 0) {
        if (metaEl) metaEl.innerHTML = '<span>No Mining Route plotted. Ask Soleneth: <em>"Start a mining for merits near me"</em> or use Search Spots / Plot Best above.</span>';
        tbody.innerHTML = '<tr><td colspan="5" class="plotter-empty-cell">No Mining Route plotted yet.</td></tr>';
        return;
    }
    const curLoc = telemetry?.star_system || 'Unknown';
    const modeTag = route.mining_mode === 'profit'
        ? 'PROFIT'
        : `MERITS: ${String(route.merit_goal || 'reinforce').toUpperCase()}`;
    if (metaEl) {
        metaEl.innerHTML = `
            <span class="plotter-meta-item">Mode: <strong>${escapeGameHtml(modeTag)}</strong></span>
            <span class="plotter-meta-item">Mineral: <strong>${escapeGameHtml(route.mineral || 'Platinum')}</strong></span>
            ${Number(route.sell_price || 0) > 0 ? `<span class="plotter-meta-item">Sell: <strong>${Number(route.sell_price).toLocaleString()} Cr/t</strong></span>` : ''}
            ${route.demand != null ? `<span class="plotter-meta-item">Demand: <strong>${Number(route.demand).toLocaleString()}</strong></span>` : ''}
            ${Number(route.est_cargo_profit || 0) > 0 ? `<span class="plotter-meta-item">Hold Est.: <strong>${escapeGameHtml(formatCreditsShort(route.est_cargo_profit))}</strong></span>` : ''}
            ${route.curated_badge ? `<span class="plotter-meta-item">Spot: <strong>${escapeGameHtml(route.curated_badge)}</strong></span>` : ''}
            <span class="plotter-meta-item">Current: <strong>${escapeGameHtml(curLoc)}</strong></span>
        `;
    }
    const curIdx = resolveSettingsRouteCurIdx(route);
    const matchInfo = userRoute ? matchUserRouteToSpansh(route, curIdx, userRoute) : null;
    tbody.innerHTML = '';
    if (isActive && matchInfo && matchInfo.isDetour) {
        prependDetourSubRows(tbody, matchInfo, 'mining');
    }
    route.hops.forEach((hop, idx) => {
        const tr = document.createElement('tr');
        const st = hop.status || 'pending';
        tr.className = st === 'completed' ? 'plotter-row-completed' : (st === 'current' ? 'plotter-row-current' : '');
        const isMine = String(hop.role || '') === 'mine';
        const distTxt = hop.distance_ly != null ? `${Number(hop.distance_ly).toFixed(1)} LY` : '—';
        if (isMine) {
            const bodyTxt = hop.short_body || hop.body || 'Ring';
            const lsTxt = hop.distance_ls != null ? ` · ${Math.round(Number(hop.distance_ls)).toLocaleString()} Ls` : '';
            const badgeHtml = hop.curated_badge
                ? ` <span style="color:#34d399;font-size:0.72rem;font-weight:600;">${escapeGameHtml(hop.curated_badge)}</span>`
                : '';
            const hsTxt = Number(hop.hotspot_count || 0) > 0
                ? `${escapeGameHtml(hop.mineral || '')} ×${hop.hotspot_count} HS`
                : `${escapeGameHtml(hop.mineral || '')} (${escapeGameHtml(hop.mining_style || 'laser')})`;
            const resTxt = hop.reserve_level ? ` · ${escapeGameHtml(hop.reserve_level)}` : '';
            const pwrTxt = hop.power ? ` · ${escapeGameHtml(hop.power)}${hop.power_state ? ` (${escapeGameHtml(hop.power_state)})` : ''}` : '';
            tr.innerHTML = `
                <td>${renderStatusCell(hop)}</td>
                <td class="mining-sys-cell"></td>
                <td><strong>⛏️ MINE</strong> · ${escapeGameHtml(hop.ring_type || '')}${badgeHtml}</td>
                <td>${hsTxt}${resTxt}${pwrTxt}</td>
                <td>${distTxt}</td>
            `;
            const sysCell = tr.querySelector('.mining-sys-cell');
            if (sysCell) {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'plotter-copy-btn plotter-target-text';
                btn.title = 'Click to copy system name';
                btn.innerHTML = `<span>${escapeGameHtml(hop.system || '')}</span><span style="opacity:0.6;font-size:0.74rem;">📋</span>`;
                btn.onclick = () => copyTextWithFeedback(hop.system || '', btn);
                sysCell.appendChild(btn);
                const sub = document.createElement('div');
                sub.style.cssText = 'font-size:0.74rem;color:var(--text-muted);margin-top:2px;';
                sub.textContent = `🪐 ${bodyTxt}${lsTxt}`;
                sysCell.appendChild(sub);
            }
        } else {
            const stnTxt = hop.station || 'Station';
            const lsTxt = hop.distance_ls != null ? ` · ${Math.round(Number(hop.distance_ls)).toLocaleString()} Ls` : '';
            const fcTag = hop.is_carrier ? ' <span style="font-size:0.7rem;color:#fbbf24;">[CARRIER]</span>' : '';
            const jumpsTxt = Number(hop.laden_jumps || 0) > 0 ? ` · ~${hop.laden_jumps}j laden` : '';
            const taxWarn = hop.bulk_tax_warning ? ' <span style="color:#fbbf24;" title="Demand < 4× cargo hold (bulk-sale tax risk)">⚠ Bulk Tax</span>' : '';
            const others = Array.isArray(hop.other_commodities) ? hop.other_commodities.slice(0, 3) : [];
            const othersHtml = others.length
                ? `<div style="font-size:0.72rem;color:var(--text-muted);">Also: ${others.map(o => `${escapeGameHtml(o.abbr || o.name)} ${Math.round(Number(o.sell_price || 0) / 1000)}k`).join(' · ')}</div>`
                : '';
            tr.innerHTML = `
                <td>${renderStatusCell(hop)}</td>
                <td class="mining-sys-cell"></td>
                <td><strong>💰 SELL</strong> · ${escapeGameHtml(hop.mineral || '')}${jumpsTxt}</td>
                <td><div><strong>${Number(hop.sell_price || 0).toLocaleString()} Cr</strong> · Dem ${Number(hop.demand || 0).toLocaleString()}${taxWarn}${hop.market_age_label ? ` · ${escapeGameHtml(hop.market_age_label)}` : ''}</div>${othersHtml}</td>
                <td>${distTxt}</td>
            `;
            const sysCell = tr.querySelector('.mining-sys-cell');
            if (sysCell) {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'plotter-copy-btn plotter-target-text';
                btn.title = 'Click to copy system name';
                btn.innerHTML = `<span>${escapeGameHtml(hop.system || '')}</span><span style="opacity:0.6;font-size:0.74rem;">📋</span>`;
                btn.onclick = () => copyTextWithFeedback(hop.system || '', btn);
                sysCell.appendChild(btn);
                const sub = document.createElement('div');
                sub.style.cssText = 'font-size:0.74rem;color:var(--text-muted);margin-top:2px;';
                sub.innerHTML = `🛰️ ${escapeGameHtml(stnTxt)}${fcTag} · Pad ${escapeGameHtml(hop.pad_size || 'M')}${escapeGameHtml(lsTxt)}`;
                sysCell.appendChild(sub);
            }
        }
        tbody.appendChild(tr);
        if (matchInfo && !matchInfo.isDetour && matchInfo.matchedAbsIdx === idx && matchInfo.subHops.length) {
            appendNestedInGameSubRows(tbody, matchInfo.subHops, 'mining');
        }
    });
}

function syncSettingsMiningControls() {
    const isMerits = _settingsMiningMode !== 'profit';
    document.querySelectorAll('#settings-mining-mode-group [data-settings-mining-mode]').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.settingsMiningMode === _settingsMiningMode);
    });
    document.querySelectorAll('#settings-mining-goal-group [data-settings-mining-goal]').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.settingsMiningGoal === _settingsMiningGoal);
    });
    document.getElementById('settings-mining-goal-wrap')?.classList.toggle('hidden', !isMerits);
    document.getElementById('settings-mining-power-wrap')?.classList.toggle('hidden', !isMerits);
    document.getElementById('settings-mining-opp-wrap')?.classList.toggle('hidden', !(isMerits && _settingsMiningGoal === 'undermine'));
    document.getElementById('settings-mining-max-sell-wrap')?.classList.toggle('hidden', isMerits);
    const fcLbl = document.getElementById('lbl-settings-mining-fc');
    if (fcLbl) fcLbl.classList.toggle('hidden', isMerits);
    if (isMerits) {
        const fcChk = document.getElementById('chk-settings-mining-fc');
        if (fcChk) fcChk.checked = false;
    }
}

function renderConstructionTable(route, telemetry, userRoute = null, isActive = false) {
    const metaEl = document.getElementById('plotter-meta-construction');
    const tbody = document.getElementById('tbody-plotter-construction');
    const unEl = document.getElementById('settings-construction-unassigned');
    if (unEl) {
        const unItems = (route && Array.isArray(route.unassigned_items)) ? route.unassigned_items : [];
        if (unItems.length) {
            unEl.innerHTML = `⚠️ <strong>Out of Radius — Expand Search:</strong> ${unItems.map(it => `${escapeGameHtml(it.name || '')} (${Number(it.remaining || 0).toLocaleString()}t)`).join(', ')}`;
            unEl.classList.remove('hidden');
        } else {
            unEl.classList.add('hidden');
        }
    }
    if (!tbody) return;
    const hops = (route && Array.isArray(route.hops)) ? route.hops : [];
    if (!hops.length) {
        if (metaEl) metaEl.innerHTML = '<span>No Construction Supply route plotted yet.</span>';
        tbody.innerHTML = '<tr><td colspan="5" class="plotter-empty-cell">No Construction Supply route plotted yet.</td></tr>';
        return;
    }
    if (metaEl) {
        const pTitle = escapeGameHtml(route.project_name || route.delivery_station || 'Construction Site');
        const modeTag = route.haul_mode === 'focus' ? `FOCUS: ${escapeGameHtml(route.focus_commodity || '')}` : 'CONSOLIDATED';
        const hauled = Number(route.total_hauled_tonnage || 0).toLocaleString();
        const cap = Number(route.cargo_capacity || 0).toLocaleString();
        const remLy = Number(route.total_distance_ly || 0) > 0 ? ` · ${Number(route.remaining_ly || 0).toFixed(1)} LY rem` : '';
        metaEl.innerHTML = `<span><strong>${pTitle}</strong> · ${modeTag} · ${hauled} / ${cap}t loaded${remLy}</span>`;
    }
    tbody.innerHTML = hops.map((hop, idx) => {
        const isDeliv = Boolean(hop.is_delivery_stop || hop.role === 'delivery');
        const sysTxt = escapeGameHtml(hop.system || '');
        const stnTxt = escapeGameHtml(hop.station || '');
        const roleTxt = isDeliv ? '🏗️ DELIVERY (PINNED)' : `🛒 PICKUP · Pad ${escapeGameHtml(hop.pad_size || 'M')}${hop.distance_ls != null ? ` · ${Math.round(Number(hop.distance_ls)).toLocaleString()} LS` : ''}`;
        const itemsArr = isDeliv ? (hop.deliver_items || []) : (hop.buy_items || []);
        const manifestHtml = itemsArr.length
            ? itemsArr.map(it => `<span class="badge-status badge-info" style="margin:1px 3px 1px 0;font-size:0.72rem;">${escapeGameHtml(it.name)} × ${Number(it.qty || 0).toLocaleString()}t</span>`).join('')
            : escapeGameHtml(hop.buy_manifest_text || '—');
        const loadTxt = isDeliv
            ? `${Number(hop.stop_tonnage || 0).toLocaleString()}t`
            : `${Number(hop.stop_tonnage || 0).toLocaleString()} / ${Number(hop.cargo_capacity || 0).toLocaleString()}t`;
        const distTxt = hop.distance_ly != null ? `${Number(hop.distance_ly).toFixed(1)} LY` : '—';
        return `<tr class="${hop.status === 'completed' ? 'plotter-row-completed' : (hop.status === 'current' ? 'plotter-row-current' : '')}">
            <td>${renderStatusCell(hop)}</td>
            <td><div><strong>${sysTxt}</strong></div><div style="font-size:0.72rem;color:var(--text-muted);">${isDeliv ? '🏗️' : '🛰️'} ${stnTxt}</div></td>
            <td>${roleTxt}</td>
            <td>${manifestHtml}</td>
            <td><div><strong>${loadTxt}</strong></div><div style="font-size:0.71rem;color:var(--text-muted);">${distTxt}</div></td>
        </tr>`;
    }).join('');
}

function renderCustomTable(route, telemetry, userRoute = null, isActive = false) {
    const metaEl = document.getElementById('plotter-meta-custom');
    const tbody = document.getElementById('tbody-plotter-custom');
    if (!tbody) return;
    const hops = (route && Array.isArray(route.hops)) ? route.hops : [];
    if (!hops.length) {
        if (metaEl) metaEl.innerHTML = '<span>No Custom Route loaded yet.</span>';
        tbody.innerHTML = '<tr><td colspan="5" class="plotter-empty-cell">No Custom Route loaded yet.</td></tr>';
        return;
    }
    if (metaEl) {
        const title = escapeGameHtml(route.title || 'Custom Route');
        const optTag = route.optimized ? ' · Optimized' : '';
        const remLy = Number(route.total_distance_ly || 0) > 0 ? ` · ${Number(route.remaining_ly || 0).toFixed(1)} LY rem` : '';
        metaEl.innerHTML = `<span><strong>${title}</strong> · ${hops.length} stops${route.is_loop ? ' (Loop)' : ''}${optTag}${remLy}</span>`;
    }
    tbody.innerHTML = hops.map(hop => {
        const purposeTxt = escapeGameHtml(hop.purpose || hop.label || (hop.is_return_leg ? 'Return Origin' : 'Waypoint'));
        const padTxt = hop.pad_size ? ` · Pad ${escapeGameHtml(hop.pad_size)}` : '';
        const lsTxt = hop.distance_ls != null ? ` · ${Math.round(Number(hop.distance_ls)).toLocaleString()} Ls` : '';
        const stnSub = hop.station ? `<div style="font-size:0.72rem;color:var(--text-muted);">🛰️ ${escapeGameHtml(hop.station)}${padTxt}${lsTxt}</div>` : '';
        const distTxt = hop.distance_ly != null ? `${Number(hop.distance_ly).toFixed(1)} LY` : '—';
        return `<tr class="${hop.status === 'completed' ? 'plotter-row-completed' : (hop.status === 'current' ? 'plotter-row-current' : '')}">
            <td>${renderStatusCell(hop)}</td>
            <td><div><strong>${escapeGameHtml(hop.system || '')}</strong></div>${stnSub}</td>
            <td><span class="badge-status badge-info" style="font-size:0.72rem;">${hop.is_return_leg ? '↩ ' : ''}${purposeTxt}</span></td>
            <td>${escapeGameHtml(hop.notes || '—')}</td>
            <td>${distTxt}</td>
        </tr>`;
    }).join('');
}

let _settingsConstructionHaulMode = 'consolidate';
let _settingsConstructionMetaLoaded = false;
let _settingsCustomBookmarksLoaded = false;

async function refreshSettingsConstructionProjects() {
    if (!activeGameId || !window.pywebview?.api?.dispatch_game_extension_action) return;
    try {
        const res = await window.pywebview.api.dispatch_game_extension_action(activeGameId, 'get_construction_projects', {});
        const projs = (res && Array.isArray(res.projects)) ? res.projects : [];
        const metaEl = document.getElementById('settings-construction-project-meta');
        const selEl = document.getElementById('sel-settings-construction-focus');
        if (projs.length) {
            const p = projs[0];
            const remList = (p.resources || []).filter(r => Number(r.remaining || 0) > 0).sort((a, b) => Number(b.remaining || 0) - Number(a.remaining || 0));
            if (metaEl) metaEl.textContent = `Active Project: ${p.name || p.id} (${p.system || '—'}) · ${remList.length} item(s) · ${Number(p.remaining_total || 0).toLocaleString()} t remaining`;
            if (selEl) {
                const prev = selEl.value;
                selEl.innerHTML = remList.map(r => `<option value="${escapeGameHtml(r.name)}">${escapeGameHtml(r.name)} (${Number(r.remaining || 0).toLocaleString()} t)</option>`).join('');
                if (prev && remList.some(r => r.name === prev)) selEl.value = prev;
            }
        } else if (metaEl) {
            metaEl.textContent = 'No active construction project detected.';
        }
        _settingsConstructionMetaLoaded = true;
    } catch (_) {}
}

async function refreshSettingsCustomBookmarks() {
    if (!activeGameId || !window.pywebview?.api?.dispatch_game_extension_action) return;
    try {
        const res = await window.pywebview.api.dispatch_game_extension_action(activeGameId, 'list_bookmarks', {});
        const bms = (res && Array.isArray(res.bookmarks)) ? res.bookmarks : [];
        const bar = document.getElementById('settings-custom-bookmarks-bar');
        if (bar) {
            bar.innerHTML = bms.length
                ? bms.slice(0, 16).map(bm => {
                    const stopTxt = bm.body_or_station ? `${bm.system_name} / ${bm.body_or_station}` : String(bm.system_name || '');
                    return `<button type="button" class="btn-secondary-sm" style="padding:2px 7px;font-size:0.71rem;" data-settings-bm-append="${escapeGameHtml(stopTxt)}" title="Append ${escapeGameHtml(stopTxt)}">+ ${escapeGameHtml(bm.name || bm.system_name)}</button>`;
                }).join('')
                : '<span style="font-size:0.72rem;color:var(--text-muted);">No saved bookmarks.</span>';
        }
        _settingsCustomBookmarksLoaded = true;
    } catch (_) {}
}

function syncSettingsPlotterFormInputs(data) {
    const tel = (data && data.telemetry) || {};
    const uiState = (data && data.ui_state) || {};
    const setValIfIdle = (id, v, onlyWhenEmpty = false) => {
        const el = document.getElementById(id);
        if (!el || document.activeElement === el) return;
        if (v == null || String(v).trim() === '') return;
        if (onlyWhenEmpty && String(el.value || '').trim() !== '') return;
        el.value = String(v);
    };

    const sys = tel.star_system || '';
    ['inp-settings-neutron-src', 'inp-settings-cargo-src', 'inp-settings-xeno-src',
        'inp-settings-riches-src', 'inp-settings-mining-src'].forEach(id => setValIfIdle(id, sys, true));

    const carrierSys = String(tel.carrier_poi_system || (tel.carrier_poi && tel.carrier_poi.system) || '').trim();
    const carrierSrcEl = document.getElementById('inp-settings-carrier-src');
    if (carrierSrcEl) {
        if (carrierSys) carrierSrcEl.placeholder = `Carrier POI: ${carrierSys}`;
        setValIfIdle('inp-settings-carrier-src', carrierSys || sys, true);
    }
    const poiDl = document.getElementById('settingsEdPoiDatalist');
    if (poiDl) {
        const pois = Array.isArray(tel.known_pois) ? tel.known_pois : [];
        const opts = [];
        const seen = new Set();
        if (sys) {
            seen.add(sys.toLowerCase());
            opts.push(`<option value="${escapeGameHtml(sys)}">Current Ship System</option>`);
        }
        if (carrierSys && !seen.has(carrierSys.toLowerCase())) {
            seen.add(carrierSys.toLowerCase());
            const lbl = tel.carrier_poi_name ? `${tel.carrier_poi_name} (Carrier POI)` : 'Fleet Carrier POI';
            opts.push(`<option value="${escapeGameHtml(carrierSys)}">${escapeGameHtml(lbl)}</option>`);
        }
        pois.forEach(p => {
            if (!p || !p.system) return;
            const psys = String(p.system).trim();
            if (!psys || seen.has(psys.toLowerCase())) return;
            seen.add(psys.toLowerCase());
            const lbl = p.name ? `${p.name} (${psys})` : psys;
            opts.push(`<option value="${escapeGameHtml(psys)}">${escapeGameHtml(lbl)}</option>`);
        });
        const nextHtml = opts.join('');
        const actEl = document.activeElement;
        const listFocused = Boolean(actEl && actEl.getAttribute && actEl.getAttribute('list') === poiDl.id);
        if (!listFocused && poiDl.dataset.lastHtml !== nextHtml) {
            poiDl.innerHTML = nextHtml;
            poiDl.dataset.lastHtml = nextHtml;
        }
    }

    const maxJr = Number(tel.max_jump_range || 0);
    const curJr = Number(tel.current_jump_range || 0);
    const ladenJr = Number(tel.laden_jump_range || 0);
    const unladen = curJr || maxJr;
    const cargoJr = ladenJr || curJr || maxJr;
    if (unladen > 0) {
        setValIfIdle('inp-settings-xeno-jr', unladen.toFixed(2), true);
    }
    if (cargoJr > 0) {
        setValIfIdle('inp-settings-neutron-jr', cargoJr.toFixed(2), true);
        setValIfIdle('inp-settings-cargo-jr', cargoJr.toFixed(2), true);
    }
    if (Number(tel.cargo_capacity || 0) > 0) setValIfIdle('inp-settings-cargo-cap', tel.cargo_capacity, true);

    const cargoMode = uiState.cargo_route_mode || 'multi_hop';
    document.querySelectorAll('#cargo-route-mode-group .plotter-seg-btn').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.cargoMode === cargoMode);
    });
    const cargoHops = Math.max(1, Math.min(20, Number(uiState.cargo_max_hops || 10) || 10));
    setValIfIdle('inp-settings-cargo-hops', cargoHops, false);
    document.querySelectorAll('#cargo-hops-presets-group [data-settings-cargo-hops]').forEach(btn => {
        btn.classList.toggle('active', Number(btn.dataset.settingsCargoHops) === cargoHops);
    });
    const cargoHopsWrap = document.getElementById('settings-cargo-hops-wrap');
    if (cargoHopsWrap) cargoHopsWrap.classList.toggle('hidden', cargoMode === 'loop');

    const chkXeno = document.getElementById('chk-xeno-high-payout');
    if (chkXeno && typeof uiState.xeno_high_payout_only === 'boolean') {
        chkXeno.checked = uiState.xeno_high_payout_only;
    }
    if (uiState.xeno_radius != null) setValIfIdle('inp-settings-xeno-radius', uiState.xeno_radius, false);

    const rStops = Math.max(1, Math.min(100, Number(uiState.riches_stops || 25) || 25));
    setValIfIdle('inp-settings-riches-stops', rStops, false);
    document.querySelectorAll('#riches-stops-presets-group [data-settings-riches-stops]').forEach(btn => {
        btn.classList.toggle('active', Number(btn.dataset.settingsRichesStops) === rStops);
    });
    if (uiState.riches_radius != null) setValIfIdle('inp-settings-riches-radius', uiState.riches_radius, false);
    if (uiState.riches_min_value != null) setValIfIdle('inp-settings-riches-minval', uiState.riches_min_value, false);

    const sHops = Math.max(2, Math.min(20, Number(uiState.shadow_hops || 5) || 5));
    const sLeg = Math.max(15, Math.min(120, Number(uiState.shadow_max_leg_ly || 45) || 45));
    setValIfIdle('inp-settings-shadow-hops', sHops, false);
    setValIfIdle('inp-settings-shadow-leg', sLeg, false);
    document.querySelectorAll('#shadow-hops-presets-group [data-settings-shadow-hops]').forEach(btn => {
        btn.classList.toggle('active', Number(btn.dataset.settingsShadowHops) === sHops);
    });

    if (!_settingsMiningModeInitialized) {
        if (uiState.mining_mode === 'profit' || uiState.mining_mode === 'merits') {
            _settingsMiningMode = uiState.mining_mode;
        }
        if (['reinforce', 'acquire', 'undermine'].includes(uiState.mining_merit_goal)) {
            _settingsMiningGoal = uiState.mining_merit_goal;
        }
        _settingsMiningModeInitialized = true;
    }
    const pledgedPower = String((data && data.pledged_power) || tel.pledged_power || '').trim();
    const mPowEl = document.getElementById('sel-settings-mining-power');
    if (mPowEl && !_settingsMiningPowerDirty && document.activeElement !== mPowEl && pledgedPower) {
        mPowEl.value = pledgedPower;
    }
    const mDemEl = document.getElementById('inp-settings-mining-min-demand');
    if (mDemEl && Number(tel.cargo_capacity || 0) > 0) {
        mDemEl.placeholder = `Auto (${Number(tel.cargo_capacity) * 4})`;
    }
    syncSettingsMiningControls();
}

function renderPlotterNextHopBind(bindData) {
    const keyDisp = document.getElementById('plotter-next-hop-key-display');
    const ctrlDisp = document.getElementById('plotter-next-hop-ctrl-display');
    const hk = String((bindData && (bindData.display || bindData.hotkey)) || '').trim();
    const ct = String((bindData && (bindData.controller_display || bindData.controller_binding)) || '').trim();
    if (keyDisp) {
        keyDisp.textContent = hk || 'Not Set';
        keyDisp.className = `badge-status ${hk ? 'badge-info' : 'badge-offline'}`;
    }
    if (ctrlDisp) {
        ctrlDisp.textContent = ct || 'Not Set';
        ctrlDisp.className = `badge-status ${ct ? 'badge-info' : 'badge-offline'}`;
    }
}

function renderEdPlotterState(data) {
    if (!data || !data.success) return;
    _lastPlotterSnapshot = data;

    const tel = data.telemetry || {};
    const uiState = data.ui_state || {};
    const routes = data.routes || {};
    const activeRt = data.active_route_type || null;
    const userRoute = (data.user_nav_route && Array.isArray(data.user_nav_route.hops) && data.user_nav_route.hops.length > 0)
        ? data.user_nav_route
        : null;
    const userRemJumps = userRoute ? Math.max(0, userRoute.hops.length - Math.max(0, Number(userRoute.current_hop_index || 0))) : 0;
    const hasUserRoute = Boolean(userRoute && userRemJumps > 0);
    const isUserNested = hasUserRoute && ['neutron', 'cargo', 'xeno', 'carrier', 'riches', 'shadow', 'mining', 'construction', 'custom'].some(rt => {
        const cand = routes[rt];
        if (!cand || !Array.isArray(cand.hops) || !cand.hops.length) return false;
        const m = matchUserRouteToSpansh(cand, resolveSettingsRouteCurIdx(cand), userRoute);
        return Boolean(m && !m.isDetour);
    });

    // Top Header Bar
    const locEl = document.getElementById('plotter-current-location');
    if (locEl) {
        const sys = tel.star_system || 'Unknown';
        locEl.textContent = (tel.docked && tel.station) ? `${sys} — ${tel.station}` : sys;
    }
    const specsEl = document.getElementById('plotter-ship-specs');
    if (specsEl) {
        const parts = [];
        if (tel.ship_name || tel.ship_type) parts.push(tel.ship_name || tel.ship_type);
        const curJr = Number(tel.current_jump_range || 0);
        const maxJr = Number(tel.max_jump_range || 0);
        if (curJr > 0 && maxJr > 0 && Math.abs(maxJr - curJr) >= 0.05) {
            parts.push(`${curJr.toFixed(2)} LY Jump (Max ${maxJr.toFixed(1)})`);
        } else if (curJr > 0) {
            parts.push(`${curJr.toFixed(2)} LY Jump`);
        } else if (maxJr > 0) {
            parts.push(`${maxJr.toFixed(1)} LY Jump`);
        }
        if (tel.cargo_capacity > 0) parts.push(`${tel.cargo_capacity}t Cargo`);
        if (tel.ship_pad_size) parts.push(`Pad ${tel.ship_pad_size}`);
        specsEl.textContent = parts.length ? parts.join(' · ') : 'Waiting for ship Loadout telemetry...';
    }
    const ownerEl = document.getElementById('plotter-active-owner');
    const nextHopEl = document.getElementById('plotter-active-next-hop');
    if (ownerEl) {
        ownerEl.textContent = activeRt ? (data.active_route_label || activeRt) : 'None';
        ownerEl.className = `badge-status ${activeRt ? 'badge-info' : 'badge-offline'}`;
    }
    if (nextHopEl) {
        let nextLabel = data.active_next_hop?.system || '—';
        if (activeRt && routes[activeRt] && hasUserRoute) {
            const ar = routes[activeRt];
            const arIdx = resolveSettingsRouteCurIdx(ar);
            const m = matchUserRouteToSpansh(ar, arIdx, userRoute);
            if (m && !m.isDetour && m.matchedAbsIdx === arIdx && m.nextImmediateHop?.system) {
                const subSys = String(m.nextImmediateHop.system).trim();
                if (subSys && subSys.toLowerCase() !== nextLabel.toLowerCase()) {
                    nextLabel = `${nextLabel} (via ${subSys})`;
                }
            }
        }
        nextHopEl.textContent = nextLabel;
    }

    // Apply persisted collapsed states & show/hide Fleet Carrier / In-Game sections dynamically
    const collapsed = uiState.collapsed || {};
    ['neutron', 'cargo', 'xeno', 'carrier', 'riches', 'shadow', 'mining', 'construction', 'custom', 'user'].forEach(sec => {
        const card = document.getElementById(`plotter-card-${sec}`);
        if (card) card.classList.toggle('collapsed', Boolean(collapsed[sec]));
    });
    syncSettingsPlotterFormInputs(data);
    const carrierCard = document.getElementById('plotter-card-carrier');
    if (carrierCard) {
        const showCarrier = Boolean(data.has_carrier_poi || (routes.carrier && Array.isArray(routes.carrier.hops) && routes.carrier.hops.length > 0));
        carrierCard.classList.toggle('hidden', !showCarrier);
    }
    const userCard = document.getElementById('plotter-card-user');
    if (userCard) {
        userCard.classList.toggle('hidden', !hasUserRoute || isUserNested);
    }

    renderPlotterNextHopBind(data.next_hop_bind || {});

    // Render each section header + body
    renderEdPlotterAccordionHeader('neutron', routes.neutron, activeRt, '', userRoute);
    renderNeutronTable(routes.neutron, tel, userRoute, activeRt === 'neutron');

    renderEdPlotterAccordionHeader(
        'cargo',
        routes.cargo,
        activeRt,
        routes.cargo?.est_total_profit ? formatCreditsShort(routes.cargo.est_total_profit) : '',
        userRoute
    );
    renderCargoTable(routes.cargo, tel, uiState, userRoute, activeRt === 'cargo');

    renderEdPlotterAccordionHeader(
        'xeno',
        routes.xeno,
        activeRt,
        routes.xeno?.est_survey_value ? formatCreditsShort(routes.xeno.est_survey_value) : '',
        userRoute
    );
    renderXenoTable(routes.xeno, tel, uiState, userRoute, activeRt === 'xeno');

    renderUserNavTable(userRoute, tel);

    renderEdPlotterAccordionHeader(
        'carrier',
        routes.carrier,
        activeRt,
        routes.carrier?.total_tritium_used ? `${Number(routes.carrier.total_tritium_used).toLocaleString()}t` : '',
        userRoute
    );
    renderCarrierTable(routes.carrier, tel, userRoute, activeRt === 'carrier');

    renderEdPlotterAccordionHeader(
        'riches',
        routes.riches,
        activeRt,
        routes.riches?.est_total_value ? formatCreditsShort(routes.riches.est_total_value) : '',
        userRoute
    );
    renderRichesTable(routes.riches, tel, userRoute, activeRt === 'riches');

    renderEdPlotterAccordionHeader(
        'shadow',
        routes.shadow,
        activeRt,
        routes.shadow?.est_total_profit_label || '',
        userRoute
    );
    renderShadowTable(routes.shadow, tel, userRoute, activeRt === 'shadow');

    const miningSum = routes.mining
        ? [routes.mining.mineral || 'Platinum', Number(routes.mining.sell_price || 0) > 0 ? `${Math.round(Number(routes.mining.sell_price) / 1000)}k` : ''].filter(Boolean).join(' · ')
        : '';
    renderEdPlotterAccordionHeader('mining', routes.mining, activeRt, miningSum, userRoute);
    renderMiningTable(routes.mining, tel, userRoute, activeRt === 'mining');

    const conSum = routes.construction
        ? `${Number(routes.construction.total_hauled_tonnage || 0).toLocaleString()} / ${Number(routes.construction.cargo_capacity || 0).toLocaleString()}t`
        : '';
    renderEdPlotterAccordionHeader('construction', routes.construction, activeRt, conSum, userRoute);
    renderConstructionTable(routes.construction, tel, userRoute, activeRt === 'construction');
    if (!_settingsConstructionMetaLoaded) refreshSettingsConstructionProjects();

    const customSum = routes.custom
        ? `${routes.custom.title || 'Custom'} · ${(routes.custom.hops || []).length} stops`
        : '';
    renderEdPlotterAccordionHeader('custom', routes.custom, activeRt, customSum, userRoute);
    renderCustomTable(routes.custom, tel, userRoute, activeRt === 'custom');
    if (!_settingsCustomBookmarksLoaded) refreshSettingsCustomBookmarks();
}

async function refreshEdPlotterState() {
    if (!activeGameId || !isEliteDangerousProfile(activeGameId) || !window.pywebview?.api?.get_ed_plotter_state) return;
    try {
        const res = await window.pywebview.api.get_ed_plotter_state();
        if (res && res.success) {
            renderEdPlotterState(res);
        }
    } catch (e) {
        console.debug('refreshEdPlotterState error:', e);
    }
}

function initEdPlotterAndEddnEvents() {
    if (_edEventsWired) return;
    _edEventsWired = true;

    // 1. EDDN Sync Checkbox -> Confirmation Modal on Enable
    const chkEddn = document.getElementById('chk-game-eddn-sync');
    const chkDelay = document.getElementById('chk-game-eddn-delay-exobio');
    const btnCancelConfirm = document.getElementById('btn-cancel-eddn-confirm');
    const btnCloseConfirm = document.getElementById('btn-close-eddn-confirm-modal');
    const btnConfirmEnable = document.getElementById('btn-confirm-enable-eddn');
    const modalConfirm = document.getElementById('modal-eddn-confirm');

    if (chkEddn) {
        chkEddn.addEventListener('change', async () => {
            if (!activeGameId || !isEliteDangerousProfile(activeGameId)) return;
            if (chkEddn.checked) {
                // Intercept turning ON and open confirmation modal before activating
                chkEddn.checked = false;
                openEddnConfirmModal();
                return;
            }
            try {
                const res = await window.pywebview.api.set_ed_eddn_sync(activeGameId, false);
                if (res) applyEdEddnStatusUI(res);
            } catch (err) {
                console.error('set_ed_eddn_sync(false) error:', err);
            }
        });
    }

    if (chkDelay) {
        chkDelay.addEventListener('change', async () => {
            if (!activeGameId || !isEliteDangerousProfile(activeGameId)) return;
            try {
                const res = await window.pywebview.api.set_ed_eddn_delay_exobio(activeGameId, Boolean(chkDelay.checked));
                if (res) applyEdEddnStatusUI(res);
            } catch (err) {
                console.error('set_ed_eddn_delay_exobio error:', err);
            }
        });
    }

    if (btnCancelConfirm) btnCancelConfirm.addEventListener('click', closeEddnConfirmModal);
    if (btnCloseConfirm) btnCloseConfirm.addEventListener('click', closeEddnConfirmModal);
    if (modalConfirm) {
        modalConfirm.addEventListener('click', (e) => {
            if (e.target && e.target.id === 'modal-eddn-confirm') closeEddnConfirmModal();
        });
    }
    if (btnConfirmEnable) {
        btnConfirmEnable.addEventListener('click', async () => {
            closeEddnConfirmModal();
            if (!activeGameId || !window.pywebview?.api?.set_ed_eddn_sync) return;
            try {
                const res = await window.pywebview.api.set_ed_eddn_sync(activeGameId, true);
                if (res) {
                    applyEdEddnStatusUI(res);
                    if (!res.success && res.error && window.solenethUI?.showToast) {
                        window.solenethUI.showToast(res.error);
                    }
                }
            } catch (err) {
                console.error('set_ed_eddn_sync(true) error:', err);
            }
        });
    }

    // 2. Plotter Top Quick Action Buttons
    document.getElementById('btn-plotter-copy-next')?.addEventListener('click', async () => {
        if (!window.pywebview?.api?.ed_plotter_copy_next_hop) return;
        const res = await window.pywebview.api.ed_plotter_copy_next_hop('');
        if (res && res.success && window.solenethUI?.showToast) {
            window.solenethUI.showToast(`Copied next hop "${res.system}" to clipboard.`);
        }
    });
    document.getElementById('btn-plotter-skip-hop')?.addEventListener('click', async () => {
        if (!window.pywebview?.api?.ed_plotter_skip_hop) return;
        const res = await window.pywebview.api.ed_plotter_skip_hop('');
        if (res && res.success) renderEdPlotterState(res);
    });
    document.getElementById('btn-plotter-clear-active')?.addEventListener('click', async () => {
        if (!window.pywebview?.api?.ed_plotter_clear_route) return;
        const res = await window.pywebview.api.ed_plotter_clear_route('');
        if (res && res.success) renderEdPlotterState(res);
    });

    // 2b. Per-Game Plot Next Hop Keyboard & Controller/HOTAS Binds
    let _plotterKeyRecording = false;
    let _plotterKeyListener = null;
    const stopPlotterKeyRecording = (fallbackTxt = null) => {
        _plotterKeyRecording = false;
        if (_plotterKeyListener) {
            document.removeEventListener('keydown', _plotterKeyListener, true);
            _plotterKeyListener = null;
        }
        const btn = document.getElementById('btn-bind-plotter-next-hop-key');
        const disp = document.getElementById('plotter-next-hop-key-display');
        if (btn) btn.classList.remove('recording');
        if (disp && fallbackTxt !== null) disp.textContent = fallbackTxt || 'Not Set';
    };

    document.getElementById('btn-bind-plotter-next-hop-key')?.addEventListener('click', () => {
        const curBind = (_lastPlotterSnapshot && _lastPlotterSnapshot.next_hop_bind) || {};
        const prevTxt = curBind.display || curBind.hotkey || 'Not Set';
        if (_plotterKeyRecording) {
            stopPlotterKeyRecording(prevTxt);
            return;
        }
        _plotterKeyRecording = true;
        const btn = document.getElementById('btn-bind-plotter-next-hop-key');
        const disp = document.getElementById('plotter-next-hop-key-display');
        if (btn) btn.classList.add('recording');
        if (disp) {
            disp.textContent = 'PRESS KEY COMBO...';
            disp.className = 'badge-status badge-info';
        }
        _plotterKeyListener = async (e) => {
            if (['Control', 'Shift', 'Alt', 'Meta'].includes(e.key)) return;
            e.preventDefault();
            e.stopPropagation();
            if (e.key === 'Escape') {
                stopPlotterKeyRecording(prevTxt);
                renderPlotterNextHopBind(curBind);
                return;
            }
            const mods = [];
            const dParts = [];
            if (e.ctrlKey) { mods.push('Control'); dParts.push('Ctrl'); }
            if (e.altKey) { mods.push('Alt'); dParts.push('Alt'); }
            if (e.shiftKey) { mods.push('Shift'); dParts.push('Shift'); }
            let kName = e.code || e.key;
            if (kName.startsWith('Key')) kName = kName.substring(3);
            if (kName.startsWith('Digit')) kName = kName.substring(5);
            if (kName === 'Backquote') kName = '~';
            dParts.push(kName);
            const hotkeyStr = dParts.join('+');
            const vk = e.keyCode || null;
            stopPlotterKeyRecording(hotkeyStr);
            if (activeGameId && window.pywebview?.api?.set_ed_plotter_next_hop_hotkey) {
                const res = await window.pywebview.api.set_ed_plotter_next_hop_hotkey(activeGameId, hotkeyStr, vk, mods, hotkeyStr);
                if (res && res.success) {
                    if (_lastPlotterSnapshot) _lastPlotterSnapshot.next_hop_bind = res;
                    renderPlotterNextHopBind(res);
                }
            }
        };
        document.addEventListener('keydown', _plotterKeyListener, true);
    });

    document.getElementById('btn-clear-plotter-next-hop-key')?.addEventListener('click', async () => {
        stopPlotterKeyRecording();
        if (activeGameId && window.pywebview?.api?.clear_ed_plotter_next_hop_bind) {
            const res = await window.pywebview.api.clear_ed_plotter_next_hop_bind(activeGameId, 'key');
            if (res && res.success) {
                if (_lastPlotterSnapshot) _lastPlotterSnapshot.next_hop_bind = res;
                renderPlotterNextHopBind(res);
            }
        }
    });

    document.getElementById('btn-bind-plotter-next-hop-ctrl')?.addEventListener('click', async () => {
        if (!activeGameId || typeof window.solenethCaptureControllerButton !== 'function') return;
        const res = await window.solenethCaptureControllerButton(
            'Press any button on your Gamepad or HOTAS stick/throttle for Plot Next Hop...',
            'capture_ed_plotter_next_hop_controller'
        );
        if (res && res.success) {
            if (_lastPlotterSnapshot) _lastPlotterSnapshot.next_hop_bind = res;
            renderPlotterNextHopBind(res);
        }
    });

    document.getElementById('btn-clear-plotter-next-hop-ctrl')?.addEventListener('click', async () => {
        if (activeGameId && window.pywebview?.api?.clear_ed_plotter_next_hop_bind) {
            const res = await window.pywebview.api.clear_ed_plotter_next_hop_bind(activeGameId, 'controller');
            if (res && res.success) {
                if (_lastPlotterSnapshot) _lastPlotterSnapshot.next_hop_bind = res;
                renderPlotterNextHopBind(res);
            }
        }
    });

    // 3. Collapsible Route Accordions + Set Active / Clear buttons
    ['neutron', 'cargo', 'xeno', 'carrier', 'riches', 'shadow', 'mining', 'construction', 'custom', 'user'].forEach(sec => {
        const header = document.getElementById(`plotter-header-${sec}`);
        const card = document.getElementById(`plotter-card-${sec}`);
        const toggleSec = async () => {
            if (!card) return;
            const willCollapse = !card.classList.contains('collapsed');
            card.classList.toggle('collapsed', willCollapse);
            if (header) header.setAttribute('aria-expanded', willCollapse ? 'false' : 'true');
            if (window.pywebview?.api?.ed_plotter_set_section_collapsed) {
                try {
                    await window.pywebview.api.ed_plotter_set_section_collapsed(sec, willCollapse);
                } catch (_) {}
            }
        };
        if (header) {
            header.addEventListener('click', (e) => {
                if (e.target.closest('button')) return;
                toggleSec();
            });
            header.addEventListener('keydown', (e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                    if (e.target.closest('button')) return;
                    e.preventDefault();
                    toggleSec();
                }
            });
        }
        document.getElementById(`btn-set-active-${sec}`)?.addEventListener('click', async (e) => {
            e.stopPropagation();
            if (!window.pywebview?.api?.ed_plotter_set_active_route) return;
            const res = await window.pywebview.api.ed_plotter_set_active_route(sec);
            if (res && res.success) renderEdPlotterState(res);
        });
        document.getElementById(`btn-clear-${sec}`)?.addEventListener('click', async (e) => {
            e.stopPropagation();
            if (!window.pywebview?.api?.ed_plotter_clear_route) return;
            const res = await window.pywebview.api.ed_plotter_clear_route(sec);
            if (res && res.success) renderEdPlotterState(res);
        });
    });

    const btnImportSpansh = document.getElementById('btn-import-spansh-neutron');
    const inpImportSpansh = document.getElementById('input-import-spansh-neutron');
    if (btnImportSpansh && inpImportSpansh) {
        btnImportSpansh.addEventListener('click', (e) => {
            e.stopPropagation();
            inpImportSpansh.value = '';
            inpImportSpansh.click();
        });
        inpImportSpansh.addEventListener('change', async () => {
            const file = inpImportSpansh.files && inpImportSpansh.files[0];
            if (!file || !window.pywebview?.api?.ed_plotter_import_spansh_neutron) return;
            try {
                const rawText = await file.text();
                const res = await window.pywebview.api.ed_plotter_import_spansh_neutron(file.name, rawText);
                if (!res || !res.success) {
                    alert((res && res.error) || 'Failed to import Spansh route.');
                    return;
                }
                if (res.plotter) renderEdPlotterState(res.plotter);
                if (window.pywebview?.api?.get_game_telemetry) {
                    try {
                        const latestTel = await window.pywebview.api.get_game_telemetry();
                        if (latestTel && typeof pushSanitizedPanelTelemetry === 'function') {
                            pushSanitizedPanelTelemetry(latestTel, true);
                        }
                    } catch (_) {}
                }
            } catch (err) {
                alert(`Import failed: ${err?.message || err}`);
            }
        });
    }

    // 4. Cargo Vector Facility Filter Segmented Pills
    document.querySelectorAll('#cargo-facility-filter-group .plotter-seg-btn').forEach(btn => {
        btn.addEventListener('click', async () => {
            const ff = btn.dataset.cargoFilter;
            if (!ff || !window.pywebview?.api?.ed_plotter_set_cargo_filter) return;
            document.querySelectorAll('#cargo-facility-filter-group .plotter-seg-btn').forEach(b => {
                b.classList.toggle('active', b.dataset.cargoFilter === ff);
            });
            const res = await window.pywebview.api.ed_plotter_set_cargo_filter(ff);
            if (res && res.success) renderEdPlotterState(res);
        });
    });

    // 5. Xeno-Survey High Payout Only Filter Checkbox
    document.getElementById('chk-xeno-high-payout')?.addEventListener('change', async (e) => {
        if (!window.pywebview?.api?.ed_plotter_set_xeno_high_payout) return;
        const res = await window.pywebview.api.ed_plotter_set_xeno_high_payout(Boolean(e.target.checked));
        if (res && res.success) renderEdPlotterState(res);
    });

    // 6. Cross-Surface Synced Route Preferences & Inline Plan Route Buttons
    const callSettingsPlotterExt = async (extAction, payload) => {
        if (!window.pywebview?.api?.dispatch_game_extension_action) return null;
        const gid = activeGameId || 'elite_dangerous';
        const res = await window.pywebview.api.dispatch_game_extension_action(gid, extAction, payload || {});
        await refreshEdPlotterState();
        return res;
    };

    document.querySelectorAll('#cargo-route-mode-group [data-cargo-mode]').forEach(btn => {
        btn.addEventListener('click', async () => {
            const cmode = btn.dataset.cargoMode || 'multi_hop';
            document.querySelectorAll('#cargo-route-mode-group [data-cargo-mode]').forEach(b => b.classList.toggle('active', b === btn));
            const hopsWrap = document.getElementById('settings-cargo-hops-wrap');
            if (hopsWrap) hopsWrap.classList.toggle('hidden', cmode === 'loop');
            await callSettingsPlotterExt('set_cargo_route_mode', { mode: cmode });
        });
    });

    document.querySelectorAll('#cargo-hops-presets-group [data-settings-cargo-hops]').forEach(btn => {
        btn.addEventListener('click', async () => {
            const val = Math.max(1, Math.min(20, Number(btn.dataset.settingsCargoHops || 10) || 10));
            const inp = document.getElementById('inp-settings-cargo-hops');
            if (inp) inp.value = String(val);
            await callSettingsPlotterExt('set_plotter_prefs', { cargo_max_hops: val });
        });
    });
    document.getElementById('inp-settings-cargo-hops')?.addEventListener('change', async (e) => {
        const val = Math.max(1, Math.min(20, Number(e.target?.value || 10) || 10));
        await callSettingsPlotterExt('set_plotter_prefs', { cargo_max_hops: val });
    });

    document.getElementById('inp-settings-xeno-radius')?.addEventListener('change', async (e) => {
        const val = Math.max(5, Math.min(250, Number(e.target?.value || 50) || 50));
        await callSettingsPlotterExt('set_plotter_prefs', { xeno_radius: val });
    });

    document.querySelectorAll('#riches-stops-presets-group [data-settings-riches-stops]').forEach(btn => {
        btn.addEventListener('click', async () => {
            const val = Math.max(1, Math.min(100, Number(btn.dataset.settingsRichesStops || 25) || 25));
            const inp = document.getElementById('inp-settings-riches-stops');
            if (inp) inp.value = String(val);
            await callSettingsPlotterExt('set_plotter_prefs', { riches_stops: val });
        });
    });
    document.getElementById('inp-settings-riches-stops')?.addEventListener('change', async (e) => {
        const val = Math.max(1, Math.min(100, Number(e.target?.value || 25) || 25));
        await callSettingsPlotterExt('set_plotter_prefs', { riches_stops: val });
    });
    document.getElementById('inp-settings-riches-radius')?.addEventListener('change', async (e) => {
        const val = Math.max(5, Math.min(250, Number(e.target?.value || 25) || 25));
        await callSettingsPlotterExt('set_plotter_prefs', { riches_radius: val });
    });
    document.getElementById('inp-settings-riches-minval')?.addEventListener('change', async (e) => {
        const val = Math.max(0, Number(e.target?.value || 500000) || 500000);
        await callSettingsPlotterExt('set_plotter_prefs', { riches_min_value: val });
    });

    document.querySelectorAll('#shadow-hops-presets-group [data-settings-shadow-hops]').forEach(btn => {
        btn.addEventListener('click', async () => {
            const val = Math.max(2, Math.min(20, Number(btn.dataset.settingsShadowHops || 5) || 5));
            const inp = document.getElementById('inp-settings-shadow-hops');
            if (inp) inp.value = String(val);
            await callSettingsPlotterExt('set_plotter_prefs', { shadow_hops: val });
        });
    });
    document.getElementById('inp-settings-shadow-hops')?.addEventListener('change', async (e) => {
        const val = Math.max(2, Math.min(20, Number(e.target?.value || 5) || 5));
        await callSettingsPlotterExt('set_plotter_prefs', { shadow_hops: val });
    });
    document.getElementById('inp-settings-shadow-leg')?.addEventListener('change', async (e) => {
        const val = Math.max(15, Math.min(120, Number(e.target?.value || 45) || 45));
        await callSettingsPlotterExt('set_plotter_prefs', { shadow_max_leg_ly: val });
    });

    const wireSettingsPlanBtn = (btnId, statusId, buildPayload) => {
        document.getElementById(btnId)?.addEventListener('click', async () => {
            const btn = document.getElementById(btnId);
            const stEl = document.getElementById(statusId);
            const origText = btn ? btn.textContent : 'Plan Route';
            if (btn) { btn.disabled = true; btn.textContent = 'Planning...'; }
            if (stEl) stEl.textContent = 'Querying Spansh...';
            try {
                const payload = buildPayload();
                const res = await callSettingsPlotterExt('plot_spansh_route', payload);
                if (stEl) {
                    stEl.textContent = (res && res.success)
                        ? `Ready (${res.total_hops || 0} hops).`
                        : ((res && (res.error || res.warning)) || 'Planning failed.');
                }
            } catch (err) {
                if (stEl) stEl.textContent = `Error: ${err?.message || err}`;
            } finally {
                if (btn) { btn.disabled = false; btn.textContent = origText; }
            }
        });
    };
    const strOrNull = (id) => {
        const s = String(document.getElementById(id)?.value || '').trim();
        return s || null;
    };
    const numOrNull = (id) => {
        const s = String(document.getElementById(id)?.value || '').trim();
        return s ? Number(s) : null;
    };

    wireSettingsPlanBtn('btn-settings-plot-neutron', 'status-settings-plot-neutron', () => ({
        route_type: 'neutron',
        source: strOrNull('inp-settings-neutron-src'),
        destination: strOrNull('inp-settings-neutron-dest'),
        jump_range: numOrNull('inp-settings-neutron-jr'),
        efficiency: numOrNull('inp-settings-neutron-eff') || 60,
    }));
    wireSettingsPlanBtn('btn-settings-plot-cargo', 'status-settings-plot-cargo', () => {
        const activeModeBtn = document.querySelector('#cargo-route-mode-group [data-cargo-mode].active');
        const cargoRouteMode = (activeModeBtn && activeModeBtn.dataset.cargoMode) || 'multi_hop';
        const activeFacBtn = document.querySelector('#cargo-facility-filter-group [data-cargo-filter].active');
        return {
            route_type: 'cargo',
            source: strOrNull('inp-settings-cargo-src'),
            cargo_capacity: numOrNull('inp-settings-cargo-cap'),
            jump_range: numOrNull('inp-settings-cargo-jr'),
            cargo_route_mode: cargoRouteMode,
            allow_loop: cargoRouteMode === 'loop',
            max_hops: cargoRouteMode === 'loop' ? 2 : Math.max(1, Math.min(20, numOrNull('inp-settings-cargo-hops') || 10)),
            facility_filter: (activeFacBtn && activeFacBtn.dataset.cargoFilter) || 'ports_and_settlements',
        };
    });
    wireSettingsPlanBtn('btn-settings-plot-xeno', 'status-settings-plot-xeno', () => ({
        route_type: 'xeno',
        source: strOrNull('inp-settings-xeno-src'),
        destination: strOrNull('inp-settings-xeno-dest'),
        radius: numOrNull('inp-settings-xeno-radius') || 50,
        jump_range: numOrNull('inp-settings-xeno-jr'),
        high_payout_only: Boolean(document.getElementById('chk-xeno-high-payout')?.checked),
    }));
    wireSettingsPlanBtn('btn-settings-plot-carrier', 'status-settings-plot-carrier', () => ({
        route_type: 'carrier',
        source: strOrNull('inp-settings-carrier-src'),
        destination: strOrNull('inp-settings-carrier-dest'),
        tritium_fuel: numOrNull('inp-settings-carrier-fuel'),
        capacity_used: numOrNull('inp-settings-carrier-used'),
    }));
    wireSettingsPlanBtn('btn-settings-plot-riches', 'status-settings-plot-riches', () => ({
        route_type: 'riches',
        source: strOrNull('inp-settings-riches-src'),
        destination: strOrNull('inp-settings-riches-dest'),
        radius: numOrNull('inp-settings-riches-radius') || 25,
        max_results: Math.max(1, Math.min(100, Math.round(numOrNull('inp-settings-riches-stops') || 25))),
        min_value: numOrNull('inp-settings-riches-minval') || 500000,
    }));
    wireSettingsPlanBtn('btn-settings-plot-shadow', 'status-settings-plot-shadow', () => ({
        route_type: 'shadow',
        hops: Math.max(2, Math.min(20, Math.round(numOrNull('inp-settings-shadow-hops') || 5))),
        max_leg_ly: Math.max(15, Math.min(120, Math.round(numOrNull('inp-settings-shadow-leg') || 45))),
    }));

    const collectSettingsMiningPayload = () => {
        const isMerits = _settingsMiningMode !== 'profit';
        const minDemRaw = String(document.getElementById('inp-settings-mining-min-demand')?.value || '').trim();
        const ageChk = Boolean(document.getElementById('chk-settings-mining-max-age')?.checked);
        const ageVal = Number(document.getElementById('inp-settings-mining-max-age')?.value || 48);
        return {
            mining_mode: _settingsMiningMode,
            merit_goal: _settingsMiningGoal,
            reference_system: strOrNull('inp-settings-mining-src') || '',
            radius_ly: numOrNull('inp-settings-mining-radius') || 200,
            mineral: String(document.getElementById('sel-settings-mining-mineral')?.value || 'Platinum'),
            mining_style: String(document.getElementById('sel-settings-mining-style')?.value || 'auto'),
            ring_type: String(document.getElementById('sel-settings-mining-ring')?.value || 'hotspots'),
            reserve_level: String(document.getElementById('sel-settings-mining-reserve')?.value || 'all'),
            your_power: isMerits ? String(document.getElementById('sel-settings-mining-power')?.value || '').trim() : '',
            opposing_power: (isMerits && _settingsMiningGoal === 'undermine') ? String(document.getElementById('sel-settings-mining-opp-power')?.value || 'Any') : 'Any',
            min_pad: String(document.getElementById('sel-settings-mining-pad')?.value || 'auto'),
            min_demand: minDemRaw === '' ? 'auto' : Math.max(0, Number(minDemRaw) || 0),
            max_demand: numOrNull('inp-settings-mining-max-demand') ?? 90000,
            max_age_hours: ageChk ? Math.max(1, ageVal || 48) : 0,
            max_ls: Math.max(0, numOrNull('inp-settings-mining-max-ls') || 0),
            bgs_state: String(document.getElementById('sel-settings-mining-bgs')?.value || 'Any'),
            curated_filter: String(document.getElementById('sel-settings-mining-curated')?.value || 'all'),
            max_sell_ly: numOrNull('inp-settings-mining-max-sell') || 80,
            exclude_permit: Boolean(document.getElementById('chk-settings-mining-exclude-permit')?.checked),
            include_fleet_carriers: isMerits ? false : Boolean(document.getElementById('chk-settings-mining-fc')?.checked),
        };
    };

    const renderSettingsMiningCandidates = (rows) => {
        const wrap = document.getElementById('settings-mining-results-wrap');
        const tbody = document.getElementById('tbody-settings-mining-results');
        if (!wrap || !tbody) return;
        const list = Array.isArray(rows) ? rows : [];
        if (!list.length) {
            wrap.classList.add('hidden');
            tbody.innerHTML = '';
            return;
        }
        wrap.classList.remove('hidden');
        tbody.innerHTML = list.map((r, idx) => {
            const pr = r.primary_ring || {};
            const curBadge = pr.curated_badge ? ` <span style="color:#34d399;font-size:0.7rem;font-weight:600;">${escapeGameHtml(pr.curated_badge)}</span>` : '';
            const hsTxt = Number(pr.hotspot_count || 0) > 0 ? `×${pr.hotspot_count} HS` : escapeGameHtml(r.mining_style || '');
            const fcTag = r.sell_is_carrier ? ' <span style="font-size:0.68rem;color:#fbbf24;">[FC]</span>' : '';
            const taxTag = r.bulk_tax_warning ? ' <span style="color:#fbbf24;" title="Demand < 4× cargo">⚠</span>' : '';
            const legTxt = Number(r.sell_leg_ly || 0) > 0 ? ` · +${Number(r.sell_leg_ly).toFixed(1)} LY${r.laden_jumps ? ` (~${r.laden_jumps}j)` : ''}` : ' · Same Sys';
            const others = Array.isArray(r.other_commodities) ? r.other_commodities.slice(0, 3) : [];
            const otherCell = others.length ? others.map(o => `${escapeGameHtml(o.abbr || o.name)} ${Math.round(Number(o.sell_price || 0) / 1000)}k`).join('<br>') : '—';
            return `<tr>
                <td><div><strong>${escapeGameHtml(r.mine_system || '')}</strong> <span style="color:var(--text-muted);">(${Number(r.mine_distance_ly || 0).toFixed(1)} LY)</span></div><div style="font-size:0.72rem;color:var(--text-muted);">🪐 ${escapeGameHtml(pr.short_ring_name || pr.ring_name || '')} · ${escapeGameHtml(pr.ring_type || '')} · ${escapeGameHtml(pr.reserve_level || '')} · ${hsTxt}${curBadge}</div></td>
                <td><div><strong>${escapeGameHtml(r.sell_system || '')}</strong> → ${escapeGameHtml(r.sell_station || '')}${fcTag} [${escapeGameHtml(r.sell_pad_size || 'M')}]</div><div style="font-size:0.72rem;color:var(--text-muted);"><strong style="color:#34d399;">${Number(r.sell_price || 0).toLocaleString()} Cr</strong> · Dem ${Number(r.demand || 0).toLocaleString()}${taxTag} · ${escapeGameHtml(r.market_age_label || '')}${legTxt}</div></td>
                <td style="font-size:0.72rem;">${otherCell}</td>
                <td><div>${escapeGameHtml(r.sell_power_state || r.mine_power_state || '—')}</div><div style="font-size:0.71rem;color:var(--text-muted);">${escapeGameHtml(r.sell_bgs_state || r.mine_power || '')}</div></td>
                <td><button type="button" class="btn-primary-sm" data-settings-mining-plot-idx="${idx}">Plot</button></td>
            </tr>`;
        }).join('');
    };

    document.querySelectorAll('#settings-mining-mode-group [data-settings-mining-mode]').forEach(btn => {
        btn.addEventListener('click', async () => {
            _settingsMiningMode = btn.dataset.settingsMiningMode || 'merits';
            syncSettingsMiningControls();
            await callSettingsPlotterExt('set_plotter_prefs', { mining_mode: _settingsMiningMode });
        });
    });
    document.querySelectorAll('#settings-mining-goal-group [data-settings-mining-goal]').forEach(btn => {
        btn.addEventListener('click', async () => {
            _settingsMiningGoal = btn.dataset.settingsMiningGoal || 'reinforce';
            syncSettingsMiningControls();
            await callSettingsPlotterExt('set_plotter_prefs', { mining_merit_goal: _settingsMiningGoal });
        });
    });
    document.getElementById('sel-settings-mining-power')?.addEventListener('change', () => {
        _settingsMiningPowerDirty = true;
    });
    document.getElementById('btn-settings-search-mining')?.addEventListener('click', async () => {
        const btn = document.getElementById('btn-settings-search-mining');
        const stEl = document.getElementById('status-settings-plot-mining');
        if (btn) { btn.disabled = true; btn.textContent = 'Searching...'; }
        if (stEl) stEl.textContent = 'Searching Spansh mining rings & markets...';
        try {
            const gid = activeGameId || 'elite_dangerous';
            const res = await window.pywebview.api.dispatch_game_extension_action(gid, 'mining_search_spots', collectSettingsMiningPayload());
            if (res && res.success) {
                _settingsMiningCandidates = Array.isArray(res.results) ? res.results : [];
                renderSettingsMiningCandidates(_settingsMiningCandidates);
                if (stEl) stEl.textContent = res.warning || `Found ${res.total_found || _settingsMiningCandidates.length} spot(s). Click Plot on any row.`;
            } else {
                _settingsMiningCandidates = [];
                renderSettingsMiningCandidates([]);
                if (stEl) stEl.textContent = (res && res.error) || 'Mining search failed.';
            }
        } catch (err) {
            if (stEl) stEl.textContent = `Error: ${err?.message || err}`;
        } finally {
            if (btn) { btn.disabled = false; btn.textContent = 'Search Spots'; }
        }
    });
    document.getElementById('btn-settings-reset-mining')?.addEventListener('click', () => {
        _settingsMiningPowerDirty = false;
        const setVal = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
        setVal('inp-settings-mining-radius', '200');
        setVal('sel-settings-mining-mineral', 'Platinum');
        setVal('sel-settings-mining-style', 'auto');
        setVal('sel-settings-mining-ring', 'hotspots');
        setVal('sel-settings-mining-reserve', 'all');
        setVal('sel-settings-mining-pad', 'auto');
        setVal('inp-settings-mining-min-demand', '');
        setVal('inp-settings-mining-max-demand', '90000');
        setVal('inp-settings-mining-max-age', '48');
        setVal('inp-settings-mining-max-ls', '');
        setVal('sel-settings-mining-bgs', 'Any');
        setVal('sel-settings-mining-curated', 'all');
        setVal('inp-settings-mining-max-sell', '80');
        const ageChk = document.getElementById('chk-settings-mining-max-age'); if (ageChk) ageChk.checked = true;
        const permChk = document.getElementById('chk-settings-mining-exclude-permit'); if (permChk) permChk.checked = true;
        const fcChk = document.getElementById('chk-settings-mining-fc'); if (fcChk) fcChk.checked = false;
        _settingsMiningCandidates = [];
        renderSettingsMiningCandidates([]);
        const stEl = document.getElementById('status-settings-plot-mining'); if (stEl) stEl.textContent = 'Filters reset.';
    });
    document.getElementById('tbody-settings-mining-results')?.addEventListener('click', async (ev) => {
        const b = ev.target && ev.target.closest ? ev.target.closest('[data-settings-mining-plot-idx]') : null;
        if (!b) return;
        const idx = parseInt(b.dataset.settingsMiningPlotIdx || '-1', 10);
        const cand = _settingsMiningCandidates[idx];
        if (!cand) return;
        const stEl = document.getElementById('status-settings-plot-mining');
        if (stEl) stEl.textContent = 'Loading route...';
        const res = await callSettingsPlotterExt('mining_plot_candidate', { candidate: cand });
        if (stEl) {
            stEl.textContent = (res && res.success)
                ? `Active → ${cand.mine_system || 'ready'} (copied).`
                : ((res && res.error) || 'Failed to load candidate.');
        }
    });
    wireSettingsPlanBtn('btn-settings-plot-mining', 'status-settings-plot-mining', () => ({
        route_type: 'mining',
        ...collectSettingsMiningPayload(),
    }));

    document.querySelectorAll('#settings-construction-mode-group [data-settings-construction-mode]').forEach(btn => {
        btn.addEventListener('click', () => {
            _settingsConstructionHaulMode = btn.dataset.settingsConstructionMode || 'consolidate';
            document.querySelectorAll('#settings-construction-mode-group [data-settings-construction-mode]').forEach(x => {
                x.classList.toggle('active', x.dataset.settingsConstructionMode === _settingsConstructionHaulMode);
            });
            document.getElementById('settings-construction-focus-wrap')?.classList.toggle('hidden', _settingsConstructionHaulMode !== 'focus');
        });
    });
    wireSettingsPlanBtn('btn-settings-plot-construction', 'status-settings-plot-construction', () => ({
        route_type: 'construction',
        haul_mode: _settingsConstructionHaulMode,
        focus_commodity: String(document.getElementById('sel-settings-construction-focus')?.value || ''),
        radius_ly: numOrNull('inp-settings-construction-radius') || 50,
        pad_size: String(document.getElementById('sel-settings-construction-pad')?.value || 'auto'),
        max_ls: numOrNull('inp-settings-construction-max-ls') || 5000,
        exclude_planetary: Boolean(document.getElementById('chk-settings-construction-exclude-planetary')?.checked),
    }));

    wireSettingsPlanBtn('btn-settings-custom-traders', 'status-settings-plot-custom', () => ({
        route_type: 'custom',
        preset: 'material_traders',
        include_return: Boolean(document.getElementById('chk-settings-custom-loop')?.checked),
        optimize_order: Boolean(document.getElementById('chk-settings-custom-optimize')?.checked),
    }));
    wireSettingsPlanBtn('btn-settings-custom-engineer-tour', 'status-settings-plot-custom', () => ({
        route_type: 'custom',
        preset: 'engineer_tour',
        include_return: Boolean(document.getElementById('chk-settings-custom-loop')?.checked),
        optimize_order: Boolean(document.getElementById('chk-settings-custom-optimize')?.checked),
    }));
    wireSettingsPlanBtn('btn-settings-plot-custom', 'status-settings-plot-custom', () => ({
        route_type: 'custom',
        title: strOrNull('inp-settings-custom-title') || 'Custom Route',
        is_loop: Boolean(document.getElementById('chk-settings-custom-loop')?.checked),
        return_to_origin: Boolean(document.getElementById('chk-settings-custom-loop')?.checked),
        optimize_order: Boolean(document.getElementById('chk-settings-custom-optimize')?.checked),
        stops: String(document.getElementById('inp-settings-custom-stops')?.value || ''),
    }));
    document.getElementById('settings-custom-bookmarks-bar')?.addEventListener('click', (ev) => {
        const b = ev.target && ev.target.closest ? ev.target.closest('[data-settings-bm-append]') : null;
        if (!b) return;
        const stopTxt = String(b.getAttribute('data-settings-bm-append') || '').trim();
        const ta = document.getElementById('inp-settings-custom-stops');
        if (stopTxt && ta) {
            const cur = ta.value.trim();
            ta.value = cur ? `${cur}\n${stopTxt}` : stopTxt;
            ta.focus();
        }
    });
}

window.refreshEdPlotterState = refreshEdPlotterState;
window.renderEdPlotterState = renderEdPlotterState;
window.refreshEdEddnStatus = refreshEdEddnStatus;

// =========================================================================
// MULTI-VOICE CHARACTER ROSTER & CUSTOM TTS ACCENTS
// =========================================================================

function formatAccentTitle(accent) {
    const raw = String(accent || 'default').trim();
    if (!raw || raw.toLowerCase() === 'default') return 'Default';
    return raw.replace(/\b\w/g, ch => ch.toUpperCase());
}

function updateCopilotVibeDisabledState(rosterEnabled) {
    const wrapper = document.getElementById('copilot-vibe-wrapper');
    const vibeSelect = document.getElementById('select-game-copilot-vibe');
    const personaArea = document.getElementById('textarea-game-copilot-personality');
    const overrideBadge = document.getElementById('copilot-vibe-override-badge');
    const isOff = Boolean(rosterEnabled);
    if (wrapper) wrapper.classList.toggle('roster-vibe-disabled', isOff);
    if (vibeSelect) vibeSelect.disabled = isOff;
    if (personaArea) personaArea.disabled = isOff;
    if (overrideBadge) overrideBadge.classList.toggle('hidden', !isOff);
}

async function ensureTtsVoicesLoaded() {
    if (cachedTtsVoices.length && cachedTtsAccents.length) {
        populateRosterVoiceAndAccentDropdowns();
        return;
    }
    if (!window.pywebview?.api?.get_tts_voices_and_accents) return;
    try {
        const res = await window.pywebview.api.get_tts_voices_and_accents();
        if (res && res.success) {
            cachedTtsVoices = Array.isArray(res.voices) ? res.voices : [];
            cachedTtsAccents = Array.isArray(res.accents) ? res.accents : [];
            populateRosterVoiceAndAccentDropdowns();
        }
    } catch (err) {
        console.error("get_tts_voices_and_accents error:", err);
    }
}

function setRosterSelectedVoiceCard(voiceId) {
    const voiceInput = document.getElementById('select-roster-char-voice');
    const nameEl = document.getElementById('roster-voice-display-name');
    const subEl = document.getElementById('roster-voice-subtitle');
    const chosen = String(voiceId || 'Achernar').trim() || 'Achernar';
    if (voiceInput) voiceInput.value = chosen;

    let displayName = chosen;
    let subtitle = 'Gemini Live 1 voice';
    const vObj = (typeof window !== 'undefined' && window.VoiceLibraryModal && typeof window.VoiceLibraryModal.findVoice === 'function')
        ? window.VoiceLibraryModal.findVoice(chosen)
        : null;
    if (vObj) {
        displayName = vObj.display_name || vObj.id || chosen;
        const parts = [];
        if (vObj.description) parts.push(vObj.description);
        else if (vObj.persona) parts.push(vObj.persona);
        if (vObj.pitch) parts.push(`${vObj.pitch} pitch`);
        if (vObj.language_code) parts.push(vObj.language_code);
        if (parts.length) subtitle = parts.join(' · ');
    } else {
        const legacyMatch = cachedTtsVoices.find(v => (v.id || v.name) === chosen || v.name === chosen);
        if (legacyMatch) {
            displayName = legacyMatch.display_name || legacyMatch.name || chosen;
            const trait = legacyMatch.trait || legacyMatch.description || '';
            const gender = legacyMatch.gender || '';
            subtitle = [trait, gender].filter(Boolean).join(' · ') || subtitle;
        }
    }
    if (nameEl) nameEl.textContent = displayName;
    if (subEl) subEl.textContent = subtitle;
}

function populateRosterVoiceAndAccentDropdowns() {
    const voiceSel = document.getElementById('select-roster-char-voice');
    if (voiceSel) {
        setRosterSelectedVoiceCard(voiceSel.value || 'Achernar');
    }

    const accentSel = document.getElementById('select-roster-char-accent');
    if (accentSel) {
        const prevAcc = accentSel.value;
        accentSel.innerHTML = '';
        const defOpt = document.createElement('option');
        defOpt.value = 'default';
        defOpt.textContent = 'Voice Default (Native)';
        accentSel.appendChild(defOpt);

        cachedTtsAccents.forEach(acc => {
            const opt = document.createElement('option');
            opt.value = acc;
            opt.textContent = formatAccentTitle(acc);
            accentSel.appendChild(opt);
        });

        const custOpt = document.createElement('option');
        custOpt.value = '__custom__';
        custOpt.textContent = 'Custom...';
        accentSel.appendChild(custOpt);

        if (prevAcc && Array.from(accentSel.options).some(o => o.value === prevAcc)) {
            accentSel.value = prevAcc;
        }
    }
}

function refreshRosterPositionDatalist(roster) {
    const dl = document.getElementById('datalist-roster-positions');
    if (!dl) return;
    const basePositions = ['Companion', 'Co-Pilot', 'First Officer', 'Navigation', 'Tactical / Combat', 'Lore / Intel', 'Science'];
    const seen = new Set(basePositions.map(p => p.toLowerCase()));
    const combined = [...basePositions];
    (roster || []).forEach(m => {
        const pos = String(m?.position || '').trim();
        if (pos && !seen.has(pos.toLowerCase())) {
            seen.add(pos.toLowerCase());
            combined.push(pos);
        }
    });
    dl.innerHTML = combined.map(p => `<option value="${escapeGameHtml(p)}"></option>`).join('');
}

async function loadCharacterRoster(gameId) {
    if (!gameId || !window.pywebview?.api?.get_game_character_roster) return;
    try {
        const res = await window.pywebview.api.get_game_character_roster(gameId);
        if (gameId !== activeGameId) return;
        if (res && res.success) {
            currentGameRoster = Array.isArray(res.roster) ? res.roster : [];
            currentGameRosterEnabled = Boolean(res.enabled);
            currentGameCrewBanterEnabled = Boolean(res.crew_banter_enabled);
            renderCharacterRoster(currentGameRoster, currentGameRosterEnabled, currentGameCrewBanterEnabled);
        }
    } catch (err) {
        console.error("loadCharacterRoster error:", err);
    }
}

function renderCharacterRoster(roster, enabled, crewBanterEnabled = currentGameCrewBanterEnabled) {
    const list = Array.isArray(roster) ? roster : [];
    const isEnabled = Boolean(enabled);
    const banterEnabled = Boolean(crewBanterEnabled);
    currentGameRoster = list;
    currentGameRosterEnabled = isEnabled;
    currentGameCrewBanterEnabled = banterEnabled;

    const chk = document.getElementById('chk-game-character-roster-enabled');
    if (chk) chk.checked = isEnabled;

    const banterChk = document.getElementById('chk-game-crew-banter');
    const banterLbl = document.getElementById('lbl-game-crew-banter');
    if (banterChk) {
        banterChk.checked = banterEnabled;
        banterChk.disabled = !isEnabled;
    }
    if (banterLbl) {
        banterLbl.classList.toggle('eddn-option-disabled', !isEnabled);
    }

    updateCopilotVibeDisabledState(isEnabled);
    refreshRosterPositionDatalist(list);

    const summaryEl = document.getElementById('roster-summary-characters');
    if (summaryEl) {
        if (!isEnabled) {
            summaryEl.textContent = 'Off • Single Co-Pilot Vibe';
        } else if (list.length === 0) {
            summaryEl.textContent = 'On • 0 Characters (Add a character)';
        } else {
            const prim = list.find(m => m.is_primary) || list[0];
            const primAcc = formatAccentTitle(prim.accent || 'default');
            const primPaceRaw = (typeof window.normalizeVoicePace === 'function')
                ? window.normalizeVoicePace(prim.voice_pace, 'natural')
                : String(prim.voice_pace || 'natural').toLowerCase();
            const primPaceLbl = primPaceRaw !== 'natural'
                ? ` • ${(window.VOICE_PACE_LABELS && window.VOICE_PACE_LABELS[primPaceRaw]) || primPaceRaw}`
                : '';
            const primLabel = `${prim.name || prim.position} (${prim.voice || 'Achernar'} • ${primAcc}${primPaceLbl})`;
            summaryEl.textContent = `${list.length} Character${list.length === 1 ? '' : 's'} • Primary: ${primLabel}`;
        }
    }

    const tbody = document.getElementById('tbody-character-roster');
    if (!tbody) return;
    if (list.length === 0) {
        tbody.innerHTML = '<tr><td colspan="5" class="plotter-empty-cell">No custom characters configured. Click + Add Character to create a voice persona.</td></tr>';
        return;
    }

    tbody.innerHTML = list.map(m => {
        const id = escapeGameHtml(m.id || '');
        const name = escapeGameHtml(m.name || 'Unnamed');
        const pos = escapeGameHtml(m.position || 'Companion');
        const voice = escapeGameHtml(m.voice || 'Achernar');
        const accent = escapeGameHtml(formatAccentTitle(m.accent || 'default'));
        const paceKey = (typeof window.normalizeVoicePace === 'function')
            ? window.normalizeVoicePace(m.voice_pace, 'natural')
            : String(m.voice_pace || 'natural').toLowerCase();
        const paceLabel = (window.VOICE_PACE_LABELS && window.VOICE_PACE_LABELS[paceKey]) || 'Natural';
        const paceHtml = paceKey !== 'natural' ? ` <span style="color: var(--text-muted);">• ${escapeGameHtml(paceLabel)}</span>` : '';
        const miscRaw = String(m.misc || '').trim();
        const miscShort = miscRaw.length > 95 ? `${miscRaw.slice(0, 92)}...` : miscRaw;
        const miscHtml = miscShort
            ? `<div style="font-size: 0.78rem; color: var(--text-muted);">${escapeGameHtml(miscShort)}</div>`
            : '<span style="color: var(--text-muted);">—</span>';
        const mediaBadgeHtml = m.handles_media
            ? ' <span style="display:inline-block;margin-left:6px;padding:1px 6px;border-radius:999px;font-size:0.68rem;font-weight:600;background:rgba(56,189,248,0.16);border:1px solid rgba(56,189,248,0.35);color:var(--accent-cyan,#38bdf8);">🎵 Media</span>'
            : '';
        return `
            <tr data-roster-id="${id}">
                <td><strong>${name}</strong>${mediaBadgeHtml}</td>
                <td>${pos}</td>
                <td>${voice} <span style="color: var(--text-muted);">• ${accent}</span>${paceHtml}</td>
                <td>${miscHtml}</td>
                <td style="text-align: right; white-space: nowrap;">
                    <button type="button" class="btn-secondary-sm btn-roster-row-test" data-id="${id}" title="Test Voice Preview">🔊</button>
                    <button type="button" class="btn-secondary-sm btn-roster-row-edit" data-id="${id}" title="Edit Character">✏️</button>
                    <button type="button" class="btn-danger-sm btn-roster-row-delete" data-id="${id}" title="Delete Character">🗑️</button>
                </td>
            </tr>
        `;
    }).join('');

    tbody.querySelectorAll('.btn-roster-row-test').forEach(btn => {
        btn.addEventListener('click', () => {
            const member = currentGameRoster.find(x => x.id === btn.dataset.id);
            if (member) handleTestRosterVoice(member.voice || 'Achernar', member.accent || 'default', member.voice_pace || 'natural');
        });
    });
    tbody.querySelectorAll('.btn-roster-row-edit').forEach(btn => {
        btn.addEventListener('click', () => {
            const member = currentGameRoster.find(x => x.id === btn.dataset.id);
            if (member) openRosterCharModal(member);
        });
    });
    tbody.querySelectorAll('.btn-roster-row-delete').forEach(btn => {
        btn.addEventListener('click', () => handleDeleteRosterChar(btn.dataset.id));
    });
}

function setRosterAccordionExpanded(expanded) {
    const card = document.getElementById('roster-card-characters');
    const header = document.getElementById('roster-header-characters');
    const chevron = document.getElementById('roster-chevron-characters');
    if (!card) return;
    card.classList.toggle('collapsed', !expanded);
    if (header) header.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    if (chevron) chevron.textContent = expanded ? '▾' : '▸';
}

function syncRosterCustomAccentInput() {
    const accentSel = document.getElementById('select-roster-char-accent');
    const customRow = document.getElementById('roster-custom-accent-row');
    if (!accentSel || !customRow) return;
    customRow.classList.toggle('hidden', accentSel.value !== '__custom__');
}

function openRosterCharModal(member = null, rosterKind = 'ship_crew') {
    currentModalRosterKind = rosterKind || 'ship_crew';
    return _openRosterCharModalImpl(member, currentModalRosterKind);
}

async function _openRosterCharModalImpl(member = null, rosterKind = 'ship_crew') {
    await ensureTtsVoicesLoaded();
    const modal = document.getElementById('modal-roster-character');
    if (!modal) return;

    const titleEl = document.getElementById('modal-roster-char-title');
    const idEl = document.getElementById('input-roster-char-id');
    const nameEl = document.getElementById('input-roster-char-name');
    const posEl = document.getElementById('input-roster-char-position');
    const voiceSel = document.getElementById('select-roster-char-voice');
    const accentSel = document.getElementById('select-roster-char-accent');
    const customAccentEl = document.getElementById('input-roster-char-custom-accent');
    const miscEl = document.getElementById('textarea-roster-char-misc');
    const trigsEl = document.getElementById('input-roster-char-triggers');
    const primChk = document.getElementById('chk-roster-char-primary');
    const mediaChk = document.getElementById('chk-roster-char-media');

    const trigsField = document.getElementById('roster-char-triggers-field');
    const primLabel = document.getElementById('roster-char-primary-label');
    const mediaLabel = document.getElementById('roster-char-media-label');
    const posDatalist = document.getElementById('datalist-roster-positions');

    const isCarrier = rosterKind === 'fleet_carrier' || rosterKind === 'squadron_carrier';
    if (trigsField) trigsField.classList.toggle('hidden', isCarrier);
    if (primLabel) primLabel.classList.toggle('hidden', isCarrier);
    if (mediaLabel) mediaLabel.classList.toggle('hidden', isCarrier);
    if (posDatalist) {
        const defaultPositions = rosterKind === 'fleet_carrier'
            ? ['Deck Control', 'Chief Engineer', 'Navigation Officer', 'Commodities Manager', 'Shipyard & Outfitting Chief', 'Concourse Bartender', 'Redemption & Armory Officer', 'Vista Genomics & Cartographics']
            : rosterKind === 'squadron_carrier'
                ? ['Squadron Flight Control', 'Squadron XO', 'Chief Engineer', 'Navigation Officer', 'Squadron Quartermaster', 'Concourse Bartender']
                : ['Companion', 'Co-Pilot', 'First Officer', 'Navigation', 'Tactical / Combat', 'Lore / Intel', 'Science'];
        posDatalist.innerHTML = defaultPositions.map(p => `<option value="${escapeGameHtml(p)}"></option>`).join('');
    }
    if (posEl) {
        posEl.placeholder = isCarrier ? 'e.g., Chief Engineer, Navigation Officer, Bartender' : 'e.g., First Officer';
    }

    const isEdit = Boolean(member && member.id);
    const kindLabel = rosterKind === 'fleet_carrier'
        ? 'Fleet Carrier Crew'
        : (rosterKind === 'squadron_carrier' ? 'Squadron Carrier Crew' : 'Character Persona');
    if (titleEl) titleEl.textContent = isEdit ? `Edit ${kindLabel}: ${member.name || member.position}` : `Add ${kindLabel}`;
    if (idEl) idEl.value = isEdit ? member.id : '';
    if (nameEl) nameEl.value = member?.name || '';
    if (posEl) posEl.value = member?.position || '';
    setRosterSelectedVoiceCard(member?.voice || 'Achernar');

    const rawAcc = String(member?.accent || 'default').trim();
    const accLow = rawAcc.toLowerCase();
    if (accentSel) {
        if (!rawAcc || accLow === 'default') {
            accentSel.value = 'default';
            if (customAccentEl) customAccentEl.value = '';
        } else if (cachedTtsAccents.some(a => a.toLowerCase() === accLow)) {
            accentSel.value = cachedTtsAccents.find(a => a.toLowerCase() === accLow);
            if (customAccentEl) customAccentEl.value = '';
        } else {
            accentSel.value = '__custom__';
            if (customAccentEl) customAccentEl.value = rawAcc;
        }
        syncRosterCustomAccentInput();
    }

    setModalRosterVoicePace(member?.voice_pace || 'natural');

    if (miscEl) miscEl.value = member?.misc || '';
    if (trigsEl) trigsEl.value = Array.isArray(member?.triggers) ? member.triggers.join(', ') : (member?.triggers || '');
    if (primChk) primChk.checked = Boolean(member?.is_primary);
    if (mediaChk) mediaChk.checked = Boolean(member?.handles_media);

    modal.classList.remove('hidden');
    if (nameEl) nameEl.focus();
}

function setModalRosterVoicePace(rawPaceOrIdx) {
    const paceKey = typeof rawPaceOrIdx === 'number'
        ? (typeof window.indexToVoicePace === 'function' ? window.indexToVoicePace(rawPaceOrIdx) : 'natural')
        : (typeof window.normalizeVoicePace === 'function' ? window.normalizeVoicePace(rawPaceOrIdx, 'natural') : 'natural');
    const stopIdx = typeof window.voicePaceToIndex === 'function' ? window.voicePaceToIndex(paceKey) : 1;
    const label = (window.VOICE_PACE_LABELS && window.VOICE_PACE_LABELS[paceKey]) || 'Natural';
    const sliderEl = document.getElementById('input-roster-char-pace');
    const valEl = document.getElementById('rosterCharPaceVal');
    if (sliderEl) sliderEl.value = String(stopIdx);
    if (valEl) valEl.textContent = label;
    return paceKey;
}

function getModalRosterVoicePace() {
    const sliderEl = document.getElementById('input-roster-char-pace');
    if (sliderEl && typeof window.indexToVoicePace === 'function') {
        return window.indexToVoicePace(sliderEl.value);
    }
    return 'natural';
}

function closeRosterCharModal() {
    document.getElementById('modal-roster-character')?.classList.add('hidden');
}

function getModalEffectiveAccent() {
    const accentSel = document.getElementById('select-roster-char-accent');
    const customAccentEl = document.getElementById('input-roster-char-custom-accent');
    if (!accentSel) return 'default';
    if (accentSel.value === '__custom__') {
        return (customAccentEl?.value || '').trim() || 'default';
    }
    return accentSel.value || 'default';
}

function getCurrentVoicePace() {
    if (typeof window.getVoicePaceFromUI === 'function') {
        return window.getVoicePaceFromUI();
    }
    return 'natural';
}

async function handleTestRosterVoice(voiceName, accent, paceOverride) {
    const targetVoice = voiceName || 'Achernar';
    const targetAccent = accent || 'default';
    const pace = paceOverride
        ? (typeof window.normalizeVoicePace === 'function' ? window.normalizeVoicePace(paceOverride, 'natural') : paceOverride)
        : getCurrentVoicePace();
    try {
        if (window.pywebview?.api?.preview_voice) {
            await window.pywebview.api.preview_voice(targetVoice, targetAccent, pace);
            return;
        }
        if (window.pywebview?.api?.preview_tts_voice) {
            await window.pywebview.api.preview_tts_voice(targetVoice, targetAccent, null, null, pace);
        }
    } catch (err) {
        console.error("preview_voice error:", err);
    }
}

async function handleSaveRosterChar() {
    if (!activeGameId) return;
    const isCarrier = currentModalRosterKind === 'fleet_carrier' || currentModalRosterKind === 'squadron_carrier';
    if (isCarrier && !window.pywebview?.api?.save_game_carrier_roster_member) return;
    if (!isCarrier && !window.pywebview?.api?.save_game_character_roster_member) return;
    const idEl = document.getElementById('input-roster-char-id');
    const nameEl = document.getElementById('input-roster-char-name');
    const posEl = document.getElementById('input-roster-char-position');
    const voiceSel = document.getElementById('select-roster-char-voice');
    const miscEl = document.getElementById('textarea-roster-char-misc');
    const trigsEl = document.getElementById('input-roster-char-triggers');
    const primChk = document.getElementById('chk-roster-char-primary');
    const mediaChk = document.getElementById('chk-roster-char-media');

    const name = (nameEl?.value || '').trim();
    const position = (posEl?.value || '').trim();
    if (!name && !position) {
        if (nameEl) nameEl.focus();
        return;
    }

    const memberPayload = {
        id: (idEl?.value || '').trim(),
        name: name || position,
        position: position || name,
        voice: voiceSel?.value || 'Achernar',
        accent: getModalEffectiveAccent(),
        voice_pace: getModalRosterVoicePace(),
        misc: (miscEl?.value || '').trim(),
        triggers: (trigsEl?.value || '').split(',').map(s => s.trim()).filter(Boolean),
        is_primary: Boolean(primChk?.checked),
        handles_media: !isCarrier && Boolean(mediaChk?.checked),
        enabled: true,
    };

    try {
        if (isCarrier) {
            const res = await window.pywebview.api.save_game_carrier_roster_member(
                activeGameId,
                currentModalRosterKind,
                memberPayload,
            );
            if (res && res.success) {
                closeRosterCharModal();
                renderCarrierRoster(currentModalRosterKind, res);
                setCarrierRosterAccordionExpanded(currentModalRosterKind, true);
            }
        } else {
            const res = await window.pywebview.api.save_game_character_roster_member(activeGameId, memberPayload);
            if (res && res.success) {
                closeRosterCharModal();
                renderCharacterRoster(res.roster || [], currentGameRosterEnabled);
                setRosterAccordionExpanded(true);
            }
        }
    } catch (err) {
        console.error("save roster member error:", err);
    }
}

async function handleDeleteRosterChar(memberId, rosterKind = 'ship_crew') {
    if (!activeGameId || !memberId) return;
    const isCarrier = rosterKind === 'fleet_carrier' || rosterKind === 'squadron_carrier';
    try {
        if (isCarrier) {
            if (!window.pywebview?.api?.delete_game_carrier_roster_member) return;
            const res = await window.pywebview.api.delete_game_carrier_roster_member(activeGameId, rosterKind, memberId);
            if (res && res.success) {
                renderCarrierRoster(rosterKind, res);
            }
        } else {
            if (!window.pywebview?.api?.delete_game_character_roster_member) return;
            const res = await window.pywebview.api.delete_game_character_roster_member(activeGameId, memberId);
            if (res && res.success) {
                renderCharacterRoster(res.roster || [], currentGameRosterEnabled);
            }
        }
    } catch (err) {
        console.error("delete roster member error:", err);
    }
}

function initCharacterRosterEvents() {
    const header = document.getElementById('roster-header-characters');
    const card = document.getElementById('roster-card-characters');
    const actions = document.getElementById('roster-actions-characters');
    if (header && card) {
        const toggle = () => {
            const willExpand = card.classList.contains('collapsed');
            setRosterAccordionExpanded(willExpand);
        };
        header.addEventListener('click', toggle);
        header.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                toggle();
            }
        });
    }
    if (actions) {
        actions.addEventListener('click', (e) => e.stopPropagation());
    }

    document.getElementById('chk-game-character-roster-enabled')?.addEventListener('change', async (e) => {
        if (!activeGameId || !window.pywebview?.api?.set_game_character_roster_enabled) return;
        const enabled = Boolean(e.target.checked);
        try {
            const res = await window.pywebview.api.set_game_character_roster_enabled(activeGameId, enabled);
            if (res && res.success) {
                renderCharacterRoster(
                    res.roster || currentGameRoster,
                    res.enabled,
                    res.crew_banter_enabled !== undefined ? res.crew_banter_enabled : currentGameCrewBanterEnabled
                );
                if (enabled) setRosterAccordionExpanded(true);
            }
        } catch (err) {
            console.error("set_game_character_roster_enabled error:", err);
        }
    });

    document.getElementById('chk-game-crew-banter')?.addEventListener('change', async (e) => {
        if (!activeGameId || !window.pywebview?.api?.set_game_crew_banter_enabled) return;
        const enabled = Boolean(e.target.checked);
        try {
            const res = await window.pywebview.api.set_game_crew_banter_enabled(activeGameId, enabled);
            if (res && res.success) {
                currentGameCrewBanterEnabled = Boolean(res.crew_banter_enabled);
            }
        } catch (err) {
            console.error("set_game_crew_banter_enabled error:", err);
        }
    });

    document.getElementById('btn-add-roster-character')?.addEventListener('click', (e) => {
        e.stopPropagation();
        openRosterCharModal(null);
    });
    document.getElementById('btn-close-roster-char-modal')?.addEventListener('click', closeRosterCharModal);
    document.getElementById('btn-cancel-roster-char')?.addEventListener('click', closeRosterCharModal);
    document.getElementById('btn-save-roster-char')?.addEventListener('click', handleSaveRosterChar);
    document.getElementById('select-roster-char-accent')?.addEventListener('change', syncRosterCustomAccentInput);
    document.getElementById('input-roster-char-pace')?.addEventListener('input', (e) => {
        setModalRosterVoicePace(parseInt(e.target.value, 10));
    });
    document.getElementById('rosterCharPaceVal')?.addEventListener('click', () => setModalRosterVoicePace('natural'));
    document.getElementById('btn-reset-roster-char-pace')?.addEventListener('click', () => setModalRosterVoicePace('natural'));
    document.querySelectorAll('#rosterPaceGroup [data-roster-pace-stop]').forEach((el) => {
        el.addEventListener('click', () => {
            const idx = parseInt(el.dataset.rosterPaceStop, 10);
            if (Number.isFinite(idx)) setModalRosterVoicePace(idx);
        });
    });
    document.getElementById('btn-roster-browse-voice')?.addEventListener('click', async () => {
        if (!window.VoiceLibraryModal || typeof window.VoiceLibraryModal.open !== 'function') return;
        const nameVal = (document.getElementById('input-roster-char-name')?.value || '').trim();
        const posVal = (document.getElementById('input-roster-char-position')?.value || '').trim();
        const label = nameVal || posVal || 'Character Persona';
        const curVoice = document.getElementById('select-roster-char-voice')?.value || 'Achernar';
        await window.VoiceLibraryModal.open({
            title: `Voice Library — ${label}`,
            currentVoiceId: curVoice,
            accent: getModalEffectiveAccent(),
            voicePace: getModalRosterVoicePace(),
            onSelect: (voiceObj) => {
                const pickedId = (voiceObj && (voiceObj.id || voiceObj.display_name)) || curVoice;
                setRosterSelectedVoiceCard(pickedId);
            }
        });
    });
    document.getElementById('btn-roster-test-voice')?.addEventListener('click', () => {
        const v = document.getElementById('select-roster-char-voice')?.value || 'Achernar';
        const acc = getModalEffectiveAccent();
        handleTestRosterVoice(v, acc, getModalRosterVoicePace());
    });
}

// =========================================================================
// Game-Agnostic Declarative Module Callouts Row
// =========================================================================

async function loadModuleCalloutToggles(gameId) {
    const row = document.getElementById('game-module-callouts-row');
    const container = document.getElementById('game-module-callouts-toggles');
    const statusEl = document.getElementById('module-callouts-save-status');
    if (!row || !container) return;

    if (!gameId || !window.pywebview?.api?.get_game_callout_toggles) {
        row.classList.add('hidden');
        container.innerHTML = '';
        return;
    }

    try {
        const res = await window.pywebview.api.get_game_callout_toggles(gameId);
        if (gameId !== activeGameId) return;
        const toggles = (res && res.success && Array.isArray(res.toggles)) ? res.toggles : [];
        const settings = (res && res.settings && typeof res.settings === 'object') ? res.settings : {};

        if (toggles.length === 0) {
            row.classList.add('hidden');
            container.innerHTML = '';
            return;
        }

        container.innerHTML = '';
        if (statusEl) statusEl.textContent = '';

        toggles.forEach((item) => {
            if (!item || !item.key) return;
            const key = String(item.key).trim();
            const label = String(item.label || key).trim();
            const icon = String(item.icon || '').trim();
            const desc = String(item.description || '').trim();
            const defVal = item.default !== false;
            const checked = Object.prototype.hasOwnProperty.call(settings, key) ? Boolean(settings[key]) : defVal;

            const lblEl = document.createElement('label');
            lblEl.className = 'game-multi-char-label';
            const inputId = `chk-module-callout-${key.replace(/[^a-zA-Z0-9_-]/g, '_')}`;
            lblEl.setAttribute('for', inputId);
            if (desc) lblEl.title = desc;

            const chk = document.createElement('input');
            chk.type = 'checkbox';
            chk.id = inputId;
            chk.checked = checked;
            chk.dataset.calloutKey = key;

            chk.addEventListener('change', async () => {
                if (!activeGameId || !window.pywebview?.api?.set_game_callout_toggles) return;
                const payload = {};
                container.querySelectorAll('input[type="checkbox"][data-callout-key]').forEach((el) => {
                    payload[el.dataset.calloutKey] = Boolean(el.checked);
                });
                try {
                    const saveRes = await window.pywebview.api.set_game_callout_toggles(activeGameId, payload);
                    if (saveRes && saveRes.success) {
                        const prof = currentGamesData?.profiles?.[activeGameId];
                        if (prof) {
                            prof.module_callouts = { ...(saveRes.settings || payload) };
                        }
                        if (statusEl) {
                            statusEl.textContent = 'Saved';
                            setTimeout(() => { if (statusEl && statusEl.textContent === 'Saved') statusEl.textContent = ''; }, 1800);
                        }
                    }
                } catch (err) {
                    console.error("set_game_callout_toggles error:", err);
                }
            });

            const span = document.createElement('span');
            span.textContent = icon ? `${icon} ${label}` : label;

            lblEl.appendChild(chk);
            lblEl.appendChild(span);
            container.appendChild(lblEl);
        });

        row.classList.remove('hidden');
    } catch (err) {
        console.error("loadModuleCalloutToggles error:", err);
        row.classList.add('hidden');
    }
}

// =========================================================================
// Elite Dangerous Ambient Radio & Fleet / Squadron Carrier Rosters
// =========================================================================

async function loadAmbientRadioSettings(gameId) {
    if (!gameId || !window.pywebview?.api?.get_game_ambient_radio_settings) return;
    try {
        const res = await window.pywebview.api.get_game_ambient_radio_settings(gameId);
        if (gameId !== activeGameId || !res) return;
        const freqEl = document.getElementById('select-game-ambient-radio-freq');
        const stEl = document.getElementById('chk-game-ambient-station');
        const npcEl = document.getElementById('chk-game-ambient-npc');
        const carEl = document.getElementById('chk-game-ambient-carrier');
        const bpEl = document.getElementById('chk-game-ambient-bandpass');
        const statusEl = document.getElementById('ambient-radio-save-status');
        if (freqEl) freqEl.value = res.frequency || 'off';
        if (stEl) stEl.checked = res.station_enabled !== false;
        if (npcEl) npcEl.checked = res.npc_enabled !== false;
        if (carEl) carEl.checked = res.carrier_enabled !== false;
        if (bpEl) bpEl.checked = res.bandpass_filter !== false;
        if (statusEl) statusEl.textContent = '';
    } catch (err) {
        console.error("loadAmbientRadioSettings error:", err);
    }
}

function updateShipPetPackUi(pack) {
    const badgeEl = document.getElementById('ship-pet-pack-badge');
    const dlBtn = document.getElementById('btn-download-ship-pet-sounds');
    const testBtn = document.getElementById('btn-test-ship-pet-sound');
    if (!pack || typeof pack !== 'object') {
        if (badgeEl) {
            badgeEl.textContent = '';
            badgeEl.title = '';
        }
        if (dlBtn) {
            dlBtn.classList.add('hidden');
            dlBtn.dataset.external = '0';
        }
        if (testBtn) testBtn.disabled = false;
        return;
    }
    const installed = Boolean(pack.installed);
    const count = Number(pack.file_count || 0);
    const hasUrl = Boolean(pack.download_url);
    const updateAvail = Boolean(pack.update_available);
    const isExt = Boolean(pack.is_external);
    const hasSha = pack.has_valid_sha256 !== false;
    const owner = String(pack.source_owner || 'community');
    const tipParts = [];
    if (pack.source_repo) tipParts.push(`Hosted at ${pack.source_repo}`);
    if (pack.license) tipParts.push(`License: ${pack.license}`);
    if (pack.notes) tipParts.push(String(pack.notes));
    const tooltip = tipParts.join(' • ');

    if (badgeEl) badgeEl.title = tooltip;
    if (dlBtn) {
        dlBtn.dataset.external = isExt ? '1' : '0';
        dlBtn.title = tooltip || '';
    }

    if (installed) {
        if (badgeEl) {
            badgeEl.textContent = updateAvail
                ? `✓ ${count} sounds (update available)`
                : `✓ ${count} sounds ready`;
        }
        if (dlBtn) {
            dlBtn.textContent = isExt ? '↻ Update External Pack' : '↻ Update Sounds';
            dlBtn.classList.toggle('hidden', !(updateAvail && hasUrl && (!isExt || hasSha)));
        }
        if (testBtn) testBtn.disabled = false;
    } else if (hasUrl && isExt) {
        if (!hasSha) {
            if (badgeEl) badgeEl.textContent = 'External pack missing required SHA-256';
            if (dlBtn) dlBtn.classList.add('hidden');
        } else {
            if (badgeEl) badgeEl.textContent = `External pack by ${owner} on GitHub`;
            if (dlBtn) {
                dlBtn.textContent = '⬇ Download External Pack';
                dlBtn.classList.remove('hidden');
            }
        }
        if (testBtn) testBtn.disabled = true;
    } else {
        if (badgeEl) {
            badgeEl.textContent = hasUrl ? 'Sounds not downloaded' : 'No sound pack configured';
        }
        if (dlBtn) {
            dlBtn.textContent = '⬇ Download Sounds';
            dlBtn.classList.toggle('hidden', !hasUrl);
        }
        if (testBtn) testBtn.disabled = true;
    }
}

async function downloadShipPetSounds(gameId, petType = 'cat', force = false, allowExternal = false) {
    if (!gameId || !window.pywebview?.api?.download_game_ship_pet_sounds) return;
    const badgeEl = document.getElementById('ship-pet-pack-badge');
    const dlBtn = document.getElementById('btn-download-ship-pet-sounds');
    const pretty = petType ? (petType.charAt(0).toUpperCase() + petType.slice(1)) : 'Pet';
    if (badgeEl) badgeEl.textContent = `Downloading ${pretty} sound pack...`;
    if (dlBtn) dlBtn.disabled = true;
    try {
        const res = await window.pywebview.api.download_game_ship_pet_sounds(gameId, petType, Boolean(force), Boolean(allowExternal));
        if (gameId !== activeGameId) return;
        if (res && res.success) {
            updateShipPetPackUi({
                installed: true,
                file_count: res.file_count || 0,
                update_available: false,
                download_url: res.source_url || '',
                is_external: Boolean(res.is_external),
                source_owner: res.source_owner || '',
                source_repo: res.source_repo || '',
                has_valid_sha256: true,
            });
        } else {
            if (badgeEl) badgeEl.textContent = (res && res.error) ? `Download failed: ${res.error}` : 'Download failed';
            if (dlBtn) dlBtn.classList.remove('hidden');
        }
    } catch (err) {
        console.error("downloadShipPetSounds error:", err);
        if (badgeEl) badgeEl.textContent = 'Download failed (offline or unreachable)';
        if (dlBtn) dlBtn.classList.remove('hidden');
    } finally {
        if (dlBtn) dlBtn.disabled = false;
    }
}

async function loadShipPetSettings(gameId) {
    const row = document.getElementById('game-ship-pet-row');
    if (!gameId || !window.pywebview?.api?.get_game_ship_pet_settings) {
        if (row) row.classList.add('hidden');
        return;
    }
    try {
        const res = await window.pywebview.api.get_game_ship_pet_settings(gameId);
        if (gameId !== activeGameId || !res) return;
        const supported = Boolean(res.supported);
        if (row) row.classList.toggle('hidden', !supported);
        if (!supported) return;

        const enabledEl = document.getElementById('chk-game-ship-pet-enabled');
        const typeEl = document.getElementById('select-game-ship-pet-type');
        const nameEl = document.getElementById('input-game-ship-pet-name');
        const freqEl = document.getElementById('select-game-ship-pet-freq');
        const statusEl = document.getElementById('ship-pet-save-status');

        if (typeEl && Array.isArray(res.pets) && res.pets.length > 0) {
            typeEl.innerHTML = '';
            res.pets.forEach((p) => {
                const opt = document.createElement('option');
                opt.value = String(p.id || 'cat');
                opt.textContent = `${p.icon || '🐾'} ${p.label || p.id}`;
                typeEl.appendChild(opt);
            });
        }
        if (enabledEl) enabledEl.checked = Boolean(res.enabled);
        if (typeEl) typeEl.value = res.pet_type || 'cat';
        if (nameEl) nameEl.value = res.pet_name || '';
        if (freqEl) freqEl.value = res.frequency || 'moderate';
        if (statusEl) statusEl.textContent = '';
        updateShipPetPackUi(res.sound_pack);
    } catch (err) {
        console.error("loadShipPetSettings error:", err);
        if (row) row.classList.add('hidden');
    }
}

function _carrierUiIds(rosterKind) {
    const slug = rosterKind === 'squadron_carrier' ? 'squadron-carrier' : 'fleet-carrier';
    return {
        card: `roster-card-${slug}`,
        header: `roster-header-${slug}`,
        chevron: `roster-chevron-${slug}`,
        actions: `roster-actions-${slug}`,
        summary: `roster-summary-${slug}`,
        enabledChk: `chk-game-${slug}-roster-enabled`,
        randomChk: `chk-game-${slug}-random-voices`,
        randomizeBtn: `btn-randomize-${slug}-voices`,
        resetDefaultsBtn: `btn-reset-${slug}-defaults`,
        addBtn: `btn-add-${slug}-character`,
        identInput: `input-${slug}-identifier`,
        identEditBtn: `btn-edit-${slug}-identifier`,
        identDetectBtn: `btn-detect-${slug}-identifier`,
        identStatus: `${slug}-id-status`,
        tbody: `tbody-${slug}-roster`,
    };
}

function setCarrierRosterAccordionExpanded(rosterKind, expanded) {
    const ids = _carrierUiIds(rosterKind);
    const card = document.getElementById(ids.card);
    const header = document.getElementById(ids.header);
    const chevron = document.getElementById(ids.chevron);
    if (!card) return;
    card.classList.toggle('collapsed', !expanded);
    if (header) header.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    if (chevron) chevron.textContent = expanded ? '▾' : '▸';
}

async function loadCarrierRoster(gameId, rosterKind) {
    if (!gameId || !window.pywebview?.api?.get_game_carrier_roster) return;
    try {
        const res = await window.pywebview.api.get_game_carrier_roster(gameId, rosterKind);
        if (gameId !== activeGameId) return;
        if (res && res.success) {
            renderCarrierRoster(rosterKind, res);
        }
    } catch (err) {
        console.error(`loadCarrierRoster(${rosterKind}) error:`, err);
    }
}

function renderCarrierRoster(rosterKind, cfg) {
    const ids = _carrierUiIds(rosterKind);
    const list = Array.isArray(cfg?.roster) ? cfg.roster : [];
    const isEnabled = Boolean(cfg?.enabled);
    const randomVoices = Boolean(cfg?.random_voices);
    const identifier = String(cfg?.identifier || '').trim();

    carrierRosterState[rosterKind] = {
        enabled: isEnabled,
        random_voices: randomVoices,
        identifier,
        roster: list,
    };

    const enabledChk = document.getElementById(ids.enabledChk);
    if (enabledChk) enabledChk.checked = isEnabled;
    const randomChk = document.getElementById(ids.randomChk);
    if (randomChk) randomChk.checked = randomVoices;
    const identInput = document.getElementById(ids.identInput);
    if (identInput && document.activeElement !== identInput) {
        identInput.value = identifier;
    }

    const summaryEl = document.getElementById(ids.summary);
    if (summaryEl) {
        const idTag = identifier ? ` • ${identifier}` : '';
        if (!isEnabled) {
            summaryEl.textContent = `Off • ${randomVoices ? 'Random Voices' : 'Default Deck Control'}${idTag}`;
        } else {
            summaryEl.textContent = `${list.length} Crew${idTag}${randomVoices ? ' • 🎲 Random Voices' : ''}`;
        }
    }

    const tbody = document.getElementById(ids.tbody);
    if (!tbody) return;
    const emptyLabel = rosterKind === 'squadron_carrier' ? 'Squadron Carrier' : 'Fleet Carrier';
    if (list.length === 0) {
        tbody.innerHTML = `<tr><td colspan="5" class="plotter-empty-cell">No ${emptyLabel} crew configured. Click + Add Character to create a crew persona.</td></tr>`;
        return;
    }

    tbody.innerHTML = list.map(m => {
        const id = escapeGameHtml(m.id || '');
        const name = escapeGameHtml(m.name || 'Unnamed');
        const pos = escapeGameHtml(m.position || 'Deck Crew');
        const voice = escapeGameHtml(m.voice || 'Achernar');
        const accent = escapeGameHtml(formatAccentTitle(m.accent || 'default'));
        const paceKey = (typeof window.normalizeVoicePace === 'function')
            ? window.normalizeVoicePace(m.voice_pace, 'natural')
            : String(m.voice_pace || 'natural').toLowerCase();
        const paceLabel = (window.VOICE_PACE_LABELS && window.VOICE_PACE_LABELS[paceKey]) || 'Natural';
        const paceHtml = paceKey !== 'natural' ? ` <span style="color: var(--text-muted);">• ${escapeGameHtml(paceLabel)}</span>` : '';
        const miscRaw = String(m.misc || '').trim();
        const miscShort = miscRaw.length > 95 ? `${miscRaw.slice(0, 92)}...` : miscRaw;
        const miscHtml = miscShort
            ? `<div style="font-size: 0.78rem; color: var(--text-muted);">${escapeGameHtml(miscShort)}</div>`
            : '<span style="color: var(--text-muted);">—</span>';
        return `
            <tr data-roster-id="${id}">
                <td><strong>${name}</strong></td>
                <td>${pos}</td>
                <td>${voice} <span style="color: var(--text-muted);">• ${accent}</span>${paceHtml}</td>
                <td>${miscHtml}</td>
                <td style="text-align: right; white-space: nowrap;">
                    <button type="button" class="btn-secondary-sm btn-carrier-row-test" data-id="${id}" title="Test Voice Preview">🔊</button>
                    <button type="button" class="btn-secondary-sm btn-carrier-row-edit" data-id="${id}" title="Edit Character">✏️</button>
                    <button type="button" class="btn-danger-sm btn-carrier-row-delete" data-id="${id}" title="Delete Character">🗑️</button>
                </td>
            </tr>
        `;
    }).join('');

    tbody.querySelectorAll('.btn-carrier-row-test').forEach(btn => {
        btn.addEventListener('click', () => {
            const member = (carrierRosterState[rosterKind]?.roster || []).find(x => x.id === btn.dataset.id);
            if (member) handleTestRosterVoice(member.voice || 'Achernar', member.accent || 'default', member.voice_pace || 'natural');
        });
    });
    tbody.querySelectorAll('.btn-carrier-row-edit').forEach(btn => {
        btn.addEventListener('click', () => {
            const member = (carrierRosterState[rosterKind]?.roster || []).find(x => x.id === btn.dataset.id);
            if (member) openRosterCharModal(member, rosterKind);
        });
    });
    tbody.querySelectorAll('.btn-carrier-row-delete').forEach(btn => {
        btn.addEventListener('click', () => handleDeleteRosterChar(btn.dataset.id, rosterKind));
    });
}

function initCarrierRosterEvents(rosterKind) {
    const ids = _carrierUiIds(rosterKind);
    const header = document.getElementById(ids.header);
    const card = document.getElementById(ids.card);
    const actions = document.getElementById(ids.actions);

    if (header && card) {
        const toggle = () => setCarrierRosterAccordionExpanded(rosterKind, card.classList.contains('collapsed'));
        header.addEventListener('click', toggle);
        header.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                toggle();
            }
        });
    }
    if (actions) {
        actions.addEventListener('click', (e) => e.stopPropagation());
    }

    document.getElementById(ids.enabledChk)?.addEventListener('change', async (e) => {
        if (!activeGameId || !window.pywebview?.api?.set_game_carrier_roster_settings) return;
        const enabled = Boolean(e.target.checked);
        try {
            const res = await window.pywebview.api.set_game_carrier_roster_settings(activeGameId, rosterKind, enabled, null, null);
            if (res && res.success) {
                renderCarrierRoster(rosterKind, res);
                if (enabled) setCarrierRosterAccordionExpanded(rosterKind, true);
            }
        } catch (err) {
            console.error(`set_game_carrier_roster_settings(${rosterKind}) error:`, err);
        }
    });

    document.getElementById(ids.randomChk)?.addEventListener('change', async (e) => {
        if (!activeGameId || !window.pywebview?.api?.set_game_carrier_roster_settings) return;
        const randomVoices = Boolean(e.target.checked);
        try {
            const res = await window.pywebview.api.set_game_carrier_roster_settings(activeGameId, rosterKind, null, randomVoices, null);
            if (res && res.success) renderCarrierRoster(rosterKind, res);
        } catch (err) {
            console.error(`set_game_carrier_roster_settings(${rosterKind}) random_voices error:`, err);
        }
    });

    document.getElementById(ids.randomizeBtn)?.addEventListener('click', async (e) => {
        e.stopPropagation();
        if (!activeGameId || !window.pywebview?.api?.randomize_game_carrier_roster_voices) return;
        try {
            const res = await window.pywebview.api.randomize_game_carrier_roster_voices(activeGameId, rosterKind);
            if (res && res.success) {
                renderCarrierRoster(rosterKind, res);
                setCarrierRosterAccordionExpanded(rosterKind, true);
                const statusEl = document.getElementById(ids.identStatus);
                if (statusEl) {
                    statusEl.textContent = 'Voices randomized';
                    setTimeout(() => { if (statusEl && statusEl.textContent === 'Voices randomized') statusEl.textContent = ''; }, 2000);
                }
            }
        } catch (err) {
            console.error(`randomize_game_carrier_roster_voices(${rosterKind}) error:`, err);
        }
    });

    document.getElementById(ids.resetDefaultsBtn)?.addEventListener('click', async (e) => {
        e.stopPropagation();
        if (!activeGameId || !window.pywebview?.api?.reset_game_carrier_roster_defaults) return;
        try {
            const res = await window.pywebview.api.reset_game_carrier_roster_defaults(activeGameId, rosterKind);
            if (res && res.success) {
                renderCarrierRoster(rosterKind, res);
                setCarrierRosterAccordionExpanded(rosterKind, true);
            }
        } catch (err) {
            console.error(`reset_game_carrier_roster_defaults(${rosterKind}) error:`, err);
        }
    });

    document.getElementById(ids.addBtn)?.addEventListener('click', (e) => {
        e.stopPropagation();
        openRosterCharModal(null, rosterKind);
    });

    const identInput = document.getElementById(ids.identInput);
    const editBtn = document.getElementById(ids.identEditBtn);
    const detectBtn = document.getElementById(ids.identDetectBtn);

    const saveIdentifierNow = async () => {
        if (!activeGameId || !identInput || !window.pywebview?.api?.set_game_carrier_roster_settings) return;
        const val = identInput.value.trim();
        const statusEl = document.getElementById(ids.identStatus);
        try {
            const res = await window.pywebview.api.set_game_carrier_roster_settings(activeGameId, rosterKind, null, null, val);
            if (res && res.success) {
                renderCarrierRoster(rosterKind, res);
                identInput.readOnly = true;
                if (editBtn) editBtn.textContent = '✏️ Edit';
                if (statusEl) {
                    statusEl.textContent = 'Saved';
                    setTimeout(() => { if (statusEl && statusEl.textContent === 'Saved') statusEl.textContent = ''; }, 1800);
                }
            }
        } catch (err) {
            console.error(`save carrier identifier(${rosterKind}) error:`, err);
        }
    };

    if (editBtn && identInput) {
        editBtn.addEventListener('click', async (e) => {
            e.stopPropagation();
            if (identInput.readOnly) {
                identInput.readOnly = false;
                editBtn.textContent = '💾 Save';
                identInput.focus();
                identInput.select();
            } else {
                await saveIdentifierNow();
            }
        });
    }

    if (identInput) {
        identInput.addEventListener('keydown', async (e) => {
            if (e.key === 'Enter' && !identInput.readOnly) {
                e.preventDefault();
                await saveIdentifierNow();
            } else if (e.key === 'Escape' && !identInput.readOnly) {
                identInput.value = carrierRosterState[rosterKind]?.identifier || '';
                identInput.readOnly = true;
                if (editBtn) editBtn.textContent = '✏️ Edit';
            }
        });
    }

    if (detectBtn) {
        detectBtn.addEventListener('click', async (e) => {
            e.stopPropagation();
            if (!activeGameId || !window.pywebview?.api?.detect_game_carrier_identifier) return;
            const statusEl = document.getElementById(ids.identStatus);
            try {
                const res = await window.pywebview.api.detect_game_carrier_identifier(activeGameId, rosterKind);
                if (res && res.success) {
                    renderCarrierRoster(rosterKind, res);
                    if (identInput) identInput.readOnly = true;
                    if (editBtn) editBtn.textContent = '✏️ Edit';
                    if (statusEl) {
                        statusEl.textContent = res.detected ? 'Detected from logs' : 'Not found in logs';
                        setTimeout(() => { if (statusEl) statusEl.textContent = ''; }, 2400);
                    }
                }
            } catch (err) {
                console.error(`detect_game_carrier_identifier(${rosterKind}) error:`, err);
            }
        });
    }
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initGamesTabEvents);
} else {
    initGamesTabEvents();
}


window.handleDesktopModulesUpdated = function () {
    refreshRepoUpdateBadge(false);
    const repoModal = document.getElementById('modal-repo-modules');
    if (repoModal && !repoModal.classList.contains('hidden')) {
        loadRepoModulesModal(false);
    }
};

// =========================================================================
// Community Modules Popup Modal (#modal-repo-modules) & Add-Game Repo Hook
// =========================================================================

let repoModalModules = [];
let repoModalFilter = 'all';
let repoModalSort = 'game_official';
let repoModalSearch = '';
let repoModalMeta = { offline: false, from_cache: false, last_synced: null, message: '', error: '' };
let repoPreviewState = { entry: null, data: null, activeTab: 'overview', hudSubTab: '', phoneSubTab: '', seq: 0 };
let _repoUpdateAllInFlight = false;
let _startupModuleAutoUpdateRan = false;
const MODULE_AUTO_UPDATE_INTERVAL_MS = 24 * 60 * 60 * 1000;
let _moduleAutoUpdateInFlight = false;
let _moduleAutoUpdateTimerId = null;

function _syncRepoUpdateAllButton() {
    const btn = document.getElementById('btn-repo-modules-update-all');
    if (!btn || _repoUpdateAllInFlight) return;
    const updatableCount = repoModalModules.filter((m) => Boolean(m.installed && m.update_available)).length;
    if (updatableCount > 0) {
        btn.disabled = false;
        btn.className = 'btn-primary-sm';
        btn.textContent = `⬆️ Update All (${updatableCount})`;
    } else {
        btn.disabled = true;
        btn.className = 'btn-secondary-sm';
        btn.textContent = '⬆️ Update All';
    }
}

async function handleUpdateAllRepoModules() {
    if (_repoUpdateAllInFlight || !window.pywebview?.api?.update_all_repo_modules) return;
    const btn = document.getElementById('btn-repo-modules-update-all');
    const refreshBtn = document.getElementById('btn-repo-modules-refresh');
    _repoUpdateAllInFlight = true;
    if (btn) {
        btn.disabled = true;
        btn.textContent = 'Updating…';
    }
    if (refreshBtn) refreshBtn.disabled = true;
    try {
        const res = await window.pywebview.api.update_all_repo_modules(false);
        await loadGamesUI();
        if (activeGameId) await refreshCustomPanelForActiveGame(activeGameId);
        await loadRepoModulesModal(false);
        if (window.solenethUI?.showToast) {
            const updCount = Number(res?.updated_count || 0);
            const failCount = Number(res?.failed_count || 0);
            if (failCount > 0) {
                window.solenethUI.showToast(`Updated ${updCount} module${updCount === 1 ? '' : 's'}; ${failCount} failed.`);
            } else if (updCount > 0) {
                window.solenethUI.showToast(`Updated ${updCount} game module${updCount === 1 ? '' : 's'}.`);
            } else {
                window.solenethUI.showToast('All installed modules are up to date.');
            }
        }
    } catch (err) {
        console.error('handleUpdateAllRepoModules error:', err);
        alert('Failed updating installed modules.');
    } finally {
        _repoUpdateAllInFlight = false;
        if (refreshBtn) refreshBtn.disabled = false;
        _syncRepoUpdateAllButton();
    }
}

async function _runModuleAutoUpdateCheck(forceRefresh = false) {
    if (_moduleAutoUpdateInFlight || !window.pywebview?.api?.run_auto_update_modules) return;
    if (window.solenethUI?.currentConfig?.auto_check_updates === false) return;
    _moduleAutoUpdateInFlight = true;
    try {
        const res = await window.pywebview.api.run_auto_update_modules(Boolean(forceRefresh));
        if (res && Number(res.updated_count || 0) > 0) {
            const names = (Array.isArray(res.updated) ? res.updated : [])
                .map((u) => u.name || u.id || u.package_id)
                .filter(Boolean);
            await loadGamesUI();
            if (activeGameId) await refreshCustomPanelForActiveGame(activeGameId);
            await refreshRepoUpdateBadge(false);
            if (window.solenethUI?.showToast && names.length) {
                window.solenethUI.showToast(`Auto-updated ${names.join(', ')}`);
            }
        } else {
            refreshRepoUpdateBadge(false);
        }
    } catch (_) {
        // Non-fatal background check
    } finally {
        _moduleAutoUpdateInFlight = false;
    }
}

window.runAutoUpdateModulesOnStartup = async function () {
    if (_startupModuleAutoUpdateRan || !window.pywebview?.api?.run_auto_update_modules) return;
    _startupModuleAutoUpdateRan = true;
    await _runModuleAutoUpdateCheck(false);
    if (_moduleAutoUpdateTimerId === null) {
        _moduleAutoUpdateTimerId = setInterval(() => {
            _runModuleAutoUpdateCheck(true);
        }, MODULE_AUTO_UPDATE_INTERVAL_MS);
    }
};

let addGameRepoMatch = null;
let addGameRepoMatchIgnored = false;
let addGameRepoDebounceTimer = null;
let addGameRepoLookupSeq = 0;

function formatLastSyncedTimestamp(ts) {
    if (!ts) return '';
    const d = new Date(Number(ts) * 1000);
    if (Number.isNaN(d.getTime())) return '';
    return `Synced ${d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`;
}

function formatRepoUpdatedDate(isoStr) {
    if (!isoStr) return '';
    const d = new Date(String(isoStr));
    if (Number.isNaN(d.getTime())) return '';
    return d.toLocaleDateString([], { year: 'numeric', month: 'short', day: 'numeric' });
}

function _buildRepoStatsSummaryParts(stats) {
    if (!stats || typeof stats !== 'object') return [];
    const parts = [];
    if (stats.keybind_count > 0) parts.push(`${stats.keybind_count} binds`);
    if (stats.trigger_count > 0) parts.push(`${stats.trigger_count} triggers`);
    if (stats.sequence_count > 0) parts.push(`${stats.sequence_count} macros`);
    if (stats.vr_preset_count > 0) parts.push(`${stats.vr_preset_count} VR`);
    if (stats.companion_tab_count > 0) parts.push(`${stats.companion_tab_count} deck tabs`);
    if (stats.hud_tab_count > 0) parts.push(`${stats.hud_tab_count} HUD tabs`);
    if (stats.character_count > 0) parts.push(`${stats.character_count} crew`);
    return parts;
}

function _confirmSwitchPackIfNeeded(entry) {
    if (!entry || !entry.installed_other_author) return true;
    const gameName = entry.name || entry.game_id || entry.id;
    const curAuthor = entry.installed_game_author || entry.installed_game_author_id || 'current author';
    const curVer = entry.installed_game_version ? ` v${entry.installed_game_version}` : '';
    const newAuthor = entry.author || entry.author_id || 'this author';
    const newVer = entry.version ? ` v${entry.version}` : '';
    return confirm(
        `Replace ${curAuthor}'s ${gameName} pack${curVer} with ${newAuthor}'s${newVer}?\n\n` +
        `Soleneth keeps one active pack per game. Your personal game profile, callsign, and notes will be preserved.`
    );
}

async function _performRepoModuleInstall(entry) {
    if (!entry || !window.pywebview?.api?.install_repo_module) {
        return { ok: false, error: 'Repository install API unavailable.' };
    }
    const res = await window.pywebview.api.install_repo_module(
        entry.id,
        entry.download_url || null,
        true,
        entry.panel_url || null,
        entry.companion_panel_url || null,
        entry.hud_url || null,
    );
    return res;
}

async function refreshRepoUpdateBadge(forceRefresh = false) {
    const badge = document.getElementById('badge-repo-updates');
    if (!badge || !window.pywebview?.api?.list_repo_modules) return;
    try {
        const res = await window.pywebview.api.list_repo_modules(Boolean(forceRefresh));
        const mods = Array.isArray(res?.modules) ? res.modules : [];
        const updateCount = typeof res?.update_count === 'number'
            ? res.update_count
            : mods.filter((m) => Boolean(m.update_available)).length;
        if (updateCount > 0) {
            badge.textContent = `${updateCount} update${updateCount === 1 ? '' : 's'}`;
            badge.classList.remove('hidden');
        } else {
            badge.textContent = '';
            badge.classList.add('hidden');
        }
    } catch (_) {
        // Non-fatal background check
    }
}

function openRepoModulesModal() {
    const modal = document.getElementById('modal-repo-modules');
    if (!modal) return;
    const searchInput = document.getElementById('input-repo-modules-search');
    const sortSelect = document.getElementById('select-repo-modules-sort');
    repoModalFilter = 'all';
    repoModalSearch = '';
    if (searchInput) searchInput.value = '';
    if (sortSelect) sortSelect.value = repoModalSort;
    document.querySelectorAll('#repo-modules-filter-pills .repo-filter-pill').forEach((p) => {
        p.classList.toggle('active', p.dataset.repoFilter === 'all');
    });
    modal.classList.remove('hidden');
    loadRepoModulesModal(false);
    if (searchInput) searchInput.focus();
}

function closeRepoModulesModal() {
    closeRepoModulePreview();
    const modal = document.getElementById('modal-repo-modules');
    if (modal) modal.classList.add('hidden');
}

async function loadRepoModulesModal(forceRefresh = false) {
    const grid = document.getElementById('repo-modules-grid');
    const banner = document.getElementById('repo-modules-banner');
    const syncEl = document.getElementById('repo-modules-last-synced');
    const refreshBtn = document.getElementById('btn-repo-modules-refresh');
    if (!grid) return;

    if (refreshBtn) refreshBtn.disabled = true;
    grid.innerHTML = '<div class="plotter-empty-cell">Loading community modules...</div>';
    if (banner) {
        banner.className = 'hidden';
        banner.innerHTML = '';
    }

    try {
        if (!window.pywebview?.api?.list_repo_modules) {
            grid.innerHTML = '<div class="plotter-empty-cell">GitHub repository API unavailable.</div>';
            return;
        }
        const res = await window.pywebview.api.list_repo_modules(Boolean(forceRefresh));
        repoModalModules = Array.isArray(res?.modules) ? res.modules : [];
        _syncRepoUpdateAllButton();
        repoModalMeta = {
            offline: Boolean(res?.offline),
            from_cache: Boolean(res?.from_cache),
            last_synced: res?.last_synced || null,
            message: res?.message || '',
            error: res?.error || '',
        };
        if (syncEl) {
            syncEl.textContent = formatLastSyncedTimestamp(repoModalMeta.last_synced);
        }
        const updateCount = typeof res?.update_count === 'number'
            ? res.update_count
            : repoModalModules.filter((m) => Boolean(m.update_available)).length;
        const badge = document.getElementById('badge-repo-updates');
        if (badge) {
            if (updateCount > 0) {
                badge.textContent = `${updateCount} update${updateCount === 1 ? '' : 's'}`;
                badge.classList.remove('hidden');
            } else {
                badge.textContent = '';
                badge.classList.add('hidden');
            }
        }
        renderRepoModulesModal();
    } catch (err) {
        console.error('loadRepoModulesModal error:', err);
        repoModalModules = [];
        repoModalMeta = { offline: true, from_cache: false, last_synced: null, message: '', error: 'Failed loading GitHub modules.' };
        renderRepoModulesModal();
    } finally {
        if (refreshBtn) refreshBtn.disabled = false;
        _syncRepoUpdateAllButton();
    }
}

function _sortRepoEntries(list, sortMode) {
    const copy = list.slice();
    if (sortMode === 'updated') {
        copy.sort((a, b) => {
            const ta = a.updated_at ? Date.parse(a.updated_at) || 0 : 0;
            const tb = b.updated_at ? Date.parse(b.updated_at) || 0 : 0;
            if (tb !== ta) return tb - ta;
            if (Boolean(a.official) !== Boolean(b.official)) return a.official ? -1 : 1;
            return String(a.author || a.author_id || '').localeCompare(String(b.author || b.author_id || ''));
        });
    } else if (sortMode === 'author') {
        copy.sort((a, b) => {
            const cmp = String(a.author || a.author_id || '').localeCompare(String(b.author || b.author_id || ''));
            if (cmp !== 0) return cmp;
            return String(a.name || a.game_id || '').localeCompare(String(b.name || b.game_id || ''));
        });
    } else {
        copy.sort((a, b) => {
            const gc = String(a.game_id || a.id || '').localeCompare(String(b.game_id || b.id || ''));
            if (gc !== 0) return gc;
            if (Boolean(a.official) !== Boolean(b.official)) return a.official ? -1 : 1;
            return String(a.author_id || a.author || '').localeCompare(String(b.author_id || b.author || ''));
        });
    }
    return copy;
}

function _renderRepoModuleCardHtml(m) {
    const installedVer = m.installed_version || m.local_version || '';
    const versionBadge = m.update_available && installedVer
        ? `<span class="badge-status badge-online" style="font-size: 0.68rem;">v${escapeGameHtml(installedVer)} → v${escapeGameHtml(m.version || '1.0.0')}</span>`
        : `<span class="field-hint" style="font-size: 0.72rem;">v${escapeGameHtml(m.version || '1.0.0')}</span>`;

    const officialBadge = m.official
        ? `<span class="repo-official-badge" title="Official first-party Soleneth module">✅ Official</span>`
        : `<span class="repo-community-badge" title="Community-contributed pack">👤 Community</span>`;

    const updatedLabel = formatRepoUpdatedDate(m.updated_at);
    const updatedBadge = updatedLabel
        ? `<span class="repo-updated-badge" title="Last updated ${escapeGameHtml(m.updated_at)}">🕒 ${escapeGameHtml(updatedLabel)}</span>`
        : '';

    const originBadge = m.installed && m.has_user_override
        ? `<span class="field-hint" style="font-size: 0.68rem;">• User Override</span>`
        : (m.installed && m.is_bundled ? `<span class="field-hint" style="font-size: 0.68rem;">• Bundled</span>` : '');

    const panelBadgeHtml = (m.has_panel || m.local_has_panel)
        ? `<span class="repo-panel-pill" title="Includes a sandboxed custom dashboard panel (auto-installed with module)">🧩 ${escapeGameHtml(m.panel_label || 'Dashboard')} Panel</span>`
        : '';
    const companionBadgeHtml = (m.has_companion_panel || m.local_has_companion_panel)
        ? `<span class="repo-panel-pill repo-companion-panel-pill" title="Includes a sandboxed Phone Companion Deck UI (auto-installed with module)">📱 ${escapeGameHtml(m.companion_panel_label || m.panel_label || 'Deck')} (Phone)</span>`
        : '';

    const skipFeatures = new Set(['Official', 'Desktop Panel', 'Phone Companion']);
    const featureBadgesHtml = Array.isArray(m.features)
        ? m.features
            .filter((f) => f && !skipFeatures.has(f))
            .map((f) => `<span class="repo-feature-badge">${escapeGameHtml(f)}</span>`)
            .join('')
        : '';

    const pillsRow = (panelBadgeHtml || companionBadgeHtml || featureBadgesHtml)
        ? `<div style="display: flex; flex-wrap: wrap; gap: 5px; align-items: center;">${panelBadgeHtml}${companionBadgeHtml}${featureBadgesHtml}</div>`
        : '';

    const statsParts = _buildRepoStatsSummaryParts(m.stats);
    const statsHtml = statsParts.length
        ? `<div class="repo-stats-line">${statsParts.map((p) => `<span>${escapeGameHtml(p)}</span>`).join('<span>•</span>')}</div>`
        : '';

    const gameKey = m.game_id || m.id;
    let primaryAction = '';
    if (m.installed && m.update_available) {
        primaryAction = `<button type="button" class="btn-primary-sm btn-repo-modal-install" data-mod-id="${escapeGameHtml(m.id)}">⬆️ Update</button>`;
    } else if (m.installed) {
        primaryAction = `<span class="badge-status badge-online" style="font-size: 0.72rem;">Installed ✓</span>`;
    } else if (m.installed_other_author) {
        primaryAction = `<button type="button" class="btn-primary-sm btn-repo-modal-install" data-mod-id="${escapeGameHtml(m.id)}">🔄 Switch Pack</button>`;
    } else {
        primaryAction = `<button type="button" class="btn-primary-sm btn-repo-modal-install" data-mod-id="${escapeGameHtml(m.id)}">📥 Install</button>`;
    }

    const previewBtn = `<button type="button" class="btn-secondary-sm btn-repo-modal-preview" data-mod-id="${escapeGameHtml(m.id)}" title="Inspect module details and sandboxed HTML panels without installing">👁️ Preview</button>`;

    const removeBtn = (m.installed && m.has_user_override)
        ? `<button type="button" class="btn-danger-sm btn-repo-modal-uninstall" data-game-id="${escapeGameHtml(gameKey)}" data-is-bundled="${m.is_bundled ? '1' : '0'}" title="${m.is_bundled ? 'Remove downloaded override and revert to bundled default' : 'Remove downloaded module override'}">${m.is_bundled ? '↩️ Revert' : '🗑️ Remove'}</button>`
        : '';

    const packKey = m.package_id || `${gameKey}/${m.author_id || 'community'}`;
    const autoUpdateHtml = m.installed
        ? `
            <div class="repo-auto-update-row" title="Automatically install newer versions of this pack when Soleneth starts">
                <span class="repo-auto-update-label">🔄 Auto-update</span>
                <label class="hud-switch hud-switch-sm" aria-label="Auto-update ${escapeGameHtml(m.name || gameKey)}">
                    <input type="checkbox" class="chk-repo-auto-update" data-package-id="${escapeGameHtml(packKey)}" data-mod-id="${escapeGameHtml(m.id)}" ${m.auto_update ? 'checked' : ''} />
                    <span class="switch-slider"></span>
                </label>
            </div>
        `
        : '';

    return `
        <div class="repo-module-card${m.official ? ' is-official' : ''}">
            <div style="display: flex; justify-content: space-between; align-items: flex-start; gap: 8px;">
                <div style="min-width: 0;">
                    <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
                        <strong style="color: var(--text-main); font-size: 0.92rem;">${escapeGameHtml(m.author || m.author_id || 'Community')}</strong>
                        ${officialBadge}
                        ${updatedBadge}
                    </div>
                    <div class="field-hint" style="font-size: 0.7rem; margin-top: 2px;">${escapeGameHtml(packKey)} ${originBadge}</div>
                </div>
                ${versionBadge}
            </div>
            <div class="field-hint" style="font-size: 0.78rem; line-height: 1.4;">${escapeGameHtml(m.description || 'Declarative Soleneth game module.')}</div>
            ${pillsRow}
            ${statsHtml}
            ${autoUpdateHtml}
            <div style="display: flex; align-items: center; gap: 7px; flex-wrap: wrap; margin-top: auto; padding-top: 4px;">
                ${primaryAction}
                ${previewBtn}
                ${removeBtn}
                <a class="btn-secondary-sm" href="${escapeGameHtml(m.download_url || '#')}" target="_blank" rel="noopener noreferrer" download style="text-decoration: none; margin-left: auto;">⬇️ JSON</a>
            </div>
        </div>
    `;
}

function renderRepoModulesModal() {
    const grid = document.getElementById('repo-modules-grid');
    const banner = document.getElementById('repo-modules-banner');
    const countEl = document.getElementById('repo-modules-count');
    _syncRepoUpdateAllButton();
    if (!grid) return;

    if (banner) {
        if (repoModalMeta.offline && repoModalModules.length > 0) {
            banner.className = 'repo-offline-banner';
            banner.innerHTML = `
                <span>⚠️ ${escapeGameHtml(repoModalMeta.message || 'Offline — showing cached catalog.')}</span>
                <button type="button" class="btn-secondary-sm" id="btn-repo-banner-retry">↻ Retry Sync</button>
            `;
            document.getElementById('btn-repo-banner-retry')?.addEventListener('click', () => loadRepoModulesModal(true));
        } else if (repoModalMeta.error) {
            banner.className = 'repo-offline-banner';
            banner.innerHTML = `
                <span>⚠️ ${escapeGameHtml(repoModalMeta.error)}</span>
                <button type="button" class="btn-secondary-sm" id="btn-repo-banner-retry">↻ Retry</button>
            `;
            document.getElementById('btn-repo-banner-retry')?.addEventListener('click', () => loadRepoModulesModal(true));
        } else {
            banner.className = 'hidden';
            banner.innerHTML = '';
        }
    }

    if (repoModalModules.length === 0) {
        if (countEl) countEl.textContent = '0 packs';
        const emptyMsg = repoModalMeta.message || repoModalMeta.error || 'GitHub module repository is unreachable and no local cache is available.';
        grid.innerHTML = `
            <div class="plotter-empty-cell" style="padding: 28px 16px;">
                <div style="margin-bottom: 10px;">${escapeGameHtml(emptyMsg)}</div>
                <button type="button" class="btn-primary-sm" id="btn-repo-empty-retry">↻ Retry GitHub Sync</button>
            </div>
        `;
        document.getElementById('btn-repo-empty-retry')?.addEventListener('click', () => loadRepoModulesModal(true));
        return;
    }

    const q = (repoModalSearch || '').toLowerCase();
    const filtered = repoModalModules.filter((m) => {
        if (repoModalFilter === 'official' && !m.official) return false;
        if (repoModalFilter === 'not_installed' && m.installed) return false;
        if (repoModalFilter === 'installed' && !m.installed) return false;
        if (repoModalFilter === 'updates' && !m.update_available) return false;
        if (repoModalFilter === 'with_panel' && !(m.has_panel || m.local_has_panel)) return false;
        if (repoModalFilter === 'with_companion_panel' && !(m.has_companion_panel || m.local_has_companion_panel)) return false;
        if (!q) return true;
        const procs = Array.isArray(m.process_names) ? m.process_names.join(' ') : '';
        const featTerms = Array.isArray(m.features) ? m.features.join(' ') : '';
        const panelTerms = (m.has_panel || m.local_has_panel) ? `${m.panel_label || 'Dashboard'} panel` : '';
        const compTerms = (m.has_companion_panel || m.local_has_companion_panel)
            ? `${m.companion_panel_label || m.panel_label || 'Deck'} phone companion panel`
            : '';
        const haystack = `${m.name || ''} ${m.id || ''} ${m.game_id || ''} ${m.package_id || ''} ${m.description || ''} ${m.author || ''} ${m.author_id || ''} ${procs} ${featTerms} ${panelTerms} ${compTerms}`.toLowerCase();
        return haystack.includes(q);
    });

    if (filtered.length === 0) {
        if (countEl) countEl.textContent = `0 of ${repoModalModules.length} packs`;
        grid.innerHTML = '<div class="plotter-empty-cell">No modules match your search or filter.</div>';
        return;
    }

    const entryById = new Map();
    filtered.forEach((m) => entryById.set(String(m.id), m));

    const sortedAll = _sortRepoEntries(filtered, repoModalSort);
    const groups = new Map();
    sortedAll.forEach((m) => {
        const gid = m.game_id || m.id;
        if (!groups.has(gid)) {
            groups.set(gid, {
                game_id: gid,
                name: m.name || gid,
                process_names: Array.isArray(m.process_names) ? m.process_names : [],
                packs: [],
            });
        }
        groups.get(gid).packs.push(m);
    });

    const orderedGroups = Array.from(groups.values());
    if (repoModalSort === 'game_official') {
        orderedGroups.sort((a, b) => String(a.name || a.game_id).localeCompare(String(b.name || b.game_id)));
    }

    if (countEl) {
        const gCount = orderedGroups.length;
        countEl.textContent = `${filtered.length} pack${filtered.length === 1 ? '' : 's'} across ${gCount} game${gCount === 1 ? '' : 's'}`;
    }

    grid.innerHTML = orderedGroups.map((g) => {
        const exePillsHtml = g.process_names.length
            ? g.process_names.map((exe) => `<span class="repo-exe-pill">${escapeGameHtml(exe)}</span>`).join('')
            : '';
        const packCountBadge = g.packs.length > 1
            ? `<span class="repo-pack-count-badge">${g.packs.length} packs available</span>`
            : '';
        const sortedPacks = _sortRepoEntries(g.packs, repoModalSort === 'author' ? 'author' : (repoModalSort === 'updated' ? 'updated' : 'game_official'));
        return `
            <div class="repo-game-group">
                <div class="repo-game-group-header">
                    <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
                        <strong style="color: var(--text-main); font-size: 0.96rem;">🎮 ${escapeGameHtml(g.name)}</strong>
                        ${packCountBadge}
                    </div>
                    <div style="display: flex; align-items: center; gap: 5px; flex-wrap: wrap;">
                        ${exePillsHtml}
                    </div>
                </div>
                <div class="repo-game-group-cards">
                    ${sortedPacks.map(_renderRepoModuleCardHtml).join('')}
                </div>
            </div>
        `;
    }).join('');

    grid.querySelectorAll('.chk-repo-auto-update').forEach((chk) => {
        chk.addEventListener('change', async () => {
            const pkgId = chk.dataset.packageId || '';
            const modId = chk.dataset.modId || '';
            const entry = entryById.get(modId);
            const enabled = Boolean(chk.checked);
            if (!window.pywebview?.api?.set_module_auto_update || !pkgId) {
                chk.checked = !enabled;
                return;
            }
            chk.disabled = true;
            try {
                const res = await window.pywebview.api.set_module_auto_update(pkgId, enabled);
                if (res && res.ok) {
                    if (entry) entry.auto_update = enabled;
                    if (window.solenethUI?.showToast) {
                        const label = entry?.name || entry?.id || pkgId;
                        window.solenethUI.showToast(
                            enabled
                                ? `Auto-update enabled for ${label}`
                                : `Auto-update disabled for ${label}`
                        );
                    }
                } else {
                    chk.checked = !enabled;
                    alert((res && res.error) || 'Failed updating auto-update preference.');
                }
            } catch (err) {
                chk.checked = !enabled;
                console.error('set_module_auto_update error:', err);
            } finally {
                chk.disabled = false;
            }
        });
    });

    grid.querySelectorAll('.btn-repo-modal-preview').forEach((btn) => {
        btn.addEventListener('click', () => {
            const entry = entryById.get(btn.dataset.modId);
            if (entry) openRepoModulePreview(entry);
        });
    });

    grid.querySelectorAll('.btn-repo-modal-install').forEach((btn) => {
        btn.addEventListener('click', async () => {
            const entry = entryById.get(btn.dataset.modId);
            if (!entry) return;
            if (!_confirmSwitchPackIfNeeded(entry)) return;
            const origText = btn.textContent;
            btn.disabled = true;
            btn.textContent = 'Installing…';
            try {
                const res = await _performRepoModuleInstall(entry);
                if (res && res.ok) {
                    if (res.game_id) activeGameId = res.game_id;
                    await loadGamesUI();
                    if (activeGameId) await refreshCustomPanelForActiveGame(activeGameId);
                    await loadRepoModulesModal(false);
                    if (window.solenethUI?.showToast) {
                        window.solenethUI.showToast(`Installed ${res.module?.name || entry.name || entry.id} (${entry.author || entry.author_id})`);
                    }
                } else {
                    btn.disabled = false;
                    btn.textContent = origText;
                    alert((res && res.error) || 'Failed installing module.');
                }
            } catch (err) {
                btn.disabled = false;
                btn.textContent = origText;
                console.error('repo modal install error:', err);
            }
        });
    });

    grid.querySelectorAll('.btn-repo-modal-uninstall').forEach((btn) => {
        btn.addEventListener('click', async () => {
            const gid = btn.dataset.gameId;
            const isBundled = btn.dataset.isBundled === '1';
            const msg = isBundled
                ? `Remove downloaded override for "${gid}" and revert to the bundled default module? Your personal game profile and notes will be preserved.`
                : `Remove downloaded module "${gid}" from data/game_modules/? Your personal game profile and notes will be preserved.`;
            if (!confirm(msg)) return;
            btn.disabled = true;
            try {
                const res = await window.pywebview.api.uninstall_user_module(gid);
                if (res && res.ok) {
                    await loadGamesUI();
                    if (activeGameId) await refreshCustomPanelForActiveGame(activeGameId);
                    await loadRepoModulesModal(false);
                    if (window.solenethUI?.showToast) {
                        window.solenethUI.showToast(
                            res.reverted_to_bundled
                                ? `Reverted ${gid} to bundled default`
                                : `Removed user module ${gid}`
                        );
                    }
                } else {
                    btn.disabled = false;
                    alert((res && res.error) || 'Failed removing module override.');
                }
            } catch (err) {
                btn.disabled = false;
                console.error('repo modal uninstall error:', err);
            }
        });
    });
}

function closeRepoModulePreview() {
    const modal = document.getElementById('modal-repo-module-preview');
    if (modal) modal.classList.add('hidden');
    const host = document.getElementById('repo-preview-iframe-host');
    if (host) host.innerHTML = '';
    repoPreviewState = { entry: null, data: null, activeTab: 'overview', hudSubTab: '', phoneSubTab: '', seq: repoPreviewState.seq + 1 };
}

async function openRepoModulePreview(entry) {
    const modal = document.getElementById('modal-repo-module-preview');
    const titleEl = document.getElementById('repo-preview-title');
    const badgesEl = document.getElementById('repo-preview-badges');
    const subEl = document.getElementById('repo-preview-subtitle');
    const compareEl = document.getElementById('repo-preview-compare-banner');
    const tabsEl = document.getElementById('repo-preview-tabs');
    const bodyEl = document.getElementById('repo-preview-body');
    const installBtn = document.getElementById('btn-repo-preview-install');
    if (!modal || !bodyEl) return;

    const seq = ++repoPreviewState.seq;
    repoPreviewState = { entry, data: null, activeTab: 'overview', hudSubTab: '', phoneSubTab: '', seq };

    if (titleEl) titleEl.textContent = `${entry.name || entry.game_id || entry.id}`;
    if (subEl) subEl.textContent = `by ${entry.author || entry.author_id || 'Community'} • v${entry.version || '1.0.0'} • ${entry.package_id || entry.id}`;
    if (badgesEl) {
        const updLabel = formatRepoUpdatedDate(entry.updated_at);
        badgesEl.innerHTML = [
            entry.official ? '<span class="repo-official-badge">✅ Official</span>' : '<span class="repo-community-badge">👤 Community</span>',
            updLabel ? `<span class="repo-updated-badge">🕒 ${escapeGameHtml(updLabel)}</span>` : '',
        ].filter(Boolean).join('');
    }
    if (compareEl) compareEl.className = 'hidden';
    if (tabsEl) tabsEl.innerHTML = '<button type="button" class="repo-preview-tab active">Overview</button>';
    bodyEl.innerHTML = '<div class="plotter-empty-cell" style="padding: 36px 16px;">Fetching module details &amp; sandboxed panels from GitHub...</div>';
    if (installBtn) {
        installBtn.disabled = true;
        installBtn.textContent = 'Loading…';
    }
    modal.classList.remove('hidden');

    if (!window.pywebview?.api?.preview_repo_module) {
        bodyEl.innerHTML = '<div class="plotter-empty-cell">Preview API unavailable in this build.</div>';
        return;
    }

    try {
        const res = await window.pywebview.api.preview_repo_module(
            entry.id,
            entry.download_url || null,
            entry.panel_url || null,
            entry.companion_panel_url || null,
            entry.hud_url || null,
        );
        if (seq !== repoPreviewState.seq) return;
        if (!res || !res.ok) {
            bodyEl.innerHTML = `<div class="plotter-empty-cell">⚠️ ${escapeGameHtml((res && res.error) || 'Failed loading preview.')}</div>`;
            return;
        }
        repoPreviewState.data = res;
        repoPreviewState.entry = res.entry || entry;
        renderRepoModulePreview();
    } catch (err) {
        if (seq !== repoPreviewState.seq) return;
        console.error('openRepoModulePreview error:', err);
        bodyEl.innerHTML = '<div class="plotter-empty-cell">⚠️ Network error loading module preview.</div>';
    }
}

function renderRepoModulePreview() {
    const data = repoPreviewState.data;
    if (!data) return;
    const entry = data.entry || repoPreviewState.entry || {};
    const summary = data.manifest_summary || {};
    const panels = data.panels || {};
    const current = data.current_installed || null;

    const compareEl = document.getElementById('repo-preview-compare-banner');
    const tabsEl = document.getElementById('repo-preview-tabs');
    const bodyEl = document.getElementById('repo-preview-body');
    const installBtn = document.getElementById('btn-repo-preview-install');
    if (!tabsEl || !bodyEl) return;

    if (compareEl) {
        if (entry.installed_other_author && current) {
            compareEl.className = 'repo-preview-compare-banner is-overwrite';
            compareEl.innerHTML = `⚠️ <strong>Installing this pack will replace</strong> your active <em>${escapeGameHtml(current.author || current.author_id || 'current')}</em> pack (<code>v${escapeGameHtml(current.version || '1.0.0')}</code>) for <strong>${escapeGameHtml(entry.name || entry.game_id)}</strong>. Your personal game profile and notes will stay intact.`;
        } else if (entry.installed && entry.update_available && current) {
            compareEl.className = 'repo-preview-compare-banner';
            compareEl.innerHTML = `⬆️ Update available: <code>v${escapeGameHtml(current.version || '1.0.0')}</code> → <code>v${escapeGameHtml(entry.version || '1.0.0')}</code>.`;
        } else if (entry.installed) {
            compareEl.className = 'repo-preview-compare-banner';
            compareEl.innerHTML = `✅ This pack (<code>v${escapeGameHtml(entry.version || '1.0.0')}</code>) is currently installed for <strong>${escapeGameHtml(entry.name || entry.game_id)}</strong>.`;
        } else {
            compareEl.className = 'hidden';
            compareEl.innerHTML = '';
        }
    }

    if (installBtn) {
        if (entry.installed && !entry.update_available) {
            installBtn.disabled = true;
            installBtn.textContent = 'Installed ✓';
        } else if (entry.update_available) {
            installBtn.disabled = false;
            installBtn.textContent = `⬆️ Update to v${entry.version || '1.0.0'}`;
        } else if (entry.installed_other_author) {
            installBtn.disabled = false;
            installBtn.textContent = `🔄 Switch to ${entry.author || entry.author_id}`;
        } else {
            installBtn.disabled = false;
            installBtn.textContent = '📥 Install Module';
        }
    }

    const tabs = [{ id: 'overview', label: '📋 Overview' }];
    const hasCustomComp = Boolean(panels.has_companion_panel && panels.companion_panel_html);
    const hasGenericCompTabs = Array.isArray(summary.companion_tabs) && summary.companion_tabs.length > 0;
    if (panels.has_panel && panels.panel_html) {
        tabs.push({ id: 'panel', label: `🧩 ${panels.panel_label || 'Dashboard'} Panel` });
    }
    if (hasCustomComp || hasGenericCompTabs) {
        tabs.push({ id: 'companion', label: `📱 ${panels.companion_panel_label || 'Deck'} (Phone)` });
    }
    if (panels.has_hud && panels.hud_html) {
        tabs.push({ id: 'hud', label: '🪟 HUD Overlay' });
    }
    if (!tabs.some((t) => t.id === repoPreviewState.activeTab)) {
        repoPreviewState.activeTab = 'overview';
    }

    tabsEl.innerHTML = tabs.map((t) => `
        <button type="button" class="repo-preview-tab${t.id === repoPreviewState.activeTab ? ' active' : ''}" data-preview-tab="${escapeGameHtml(t.id)}">${escapeGameHtml(t.label)}</button>
    `).join('');

    tabsEl.querySelectorAll('.repo-preview-tab').forEach((btn) => {
        btn.addEventListener('click', () => {
            repoPreviewState.activeTab = btn.dataset.previewTab || 'overview';
            renderRepoModulePreview();
        });
    });

    const activeTab = repoPreviewState.activeTab;
    if (activeTab === 'overview') {
        const feats = Array.isArray(entry.features) ? entry.features : [];
        const featsHtml = feats.length
            ? `<div style="display:flex;gap:5px;flex-wrap:wrap;margin-top:8px;">${feats.map((f) => `<span class="repo-feature-badge">${escapeGameHtml(f)}</span>`).join('')}</div>`
            : '';
        const tel = summary.telemetry || {};
        const exes = Array.isArray(summary.executables) ? summary.executables : [];
        const statCards = [
            { lbl: 'Telemetry', val: tel.provider_type || 'none' },
            { lbl: 'Keybinds', val: summary.keybind_total ?? 0 },
            { lbl: 'Triggers', val: summary.trigger_total ?? 0 },
            { lbl: 'Macros', val: summary.sequence_total ?? 0 },
            { lbl: 'VR Presets', val: (summary.vr_presets || []).length },
            { lbl: 'Deck Tabs', val: (summary.companion_tabs || []).length },
            { lbl: 'HUD Tabs', val: (summary.hud_tabs || []).length },
            { lbl: 'Characters', val: (summary.characters || []).length },
            { lbl: 'POIs', val: summary.poi_count ?? 0 },
        ];

        const sections = [];
        sections.push(`
            <div class="repo-preview-section">
                <div style="color: var(--text-main); font-size: 0.84rem; line-height: 1.45;">${escapeGameHtml(entry.description || 'Declarative Soleneth game module.')}</div>
                ${featsHtml}
                <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px;align-items:center;">
                    ${exes.map((e) => `<span class="repo-exe-pill">${escapeGameHtml(e)}</span>`).join('')}
                    ${summary.universe_name ? `<span class="field-hint" style="font-size:0.72rem;">• Universe: ${escapeGameHtml(summary.universe_name)}</span>` : ''}
                    ${summary.input_mode ? `<span class="field-hint" style="font-size:0.72rem;">• Input: ${escapeGameHtml(summary.input_mode)}</span>` : ''}
                </div>
            </div>
        `);

        sections.push(`
            <div class="repo-preview-stats-grid">
                ${statCards.map((s) => `<div class="repo-preview-stat-box"><div class="val">${escapeGameHtml(String(s.val))}</div><div class="lbl">${escapeGameHtml(s.lbl)}</div></div>`).join('')}
            </div>
        `);

        if (panels.errors && Object.keys(panels.errors).length > 0) {
            sections.push(`
                <div class="repo-preview-section">
                    <h4>⚠️ Panel Preview Notices</h4>
                    ${Object.entries(panels.errors).map(([k, v]) => `<div class="field-hint" style="font-size:0.75rem;">${escapeGameHtml(k)}: ${escapeGameHtml(v)}</div>`).join('')}
                </div>
            `);
        }

        if (Array.isArray(summary.triggers) && summary.triggers.length > 0) {
            sections.push(`
                <div class="repo-preview-section">
                    <h4>Voice &amp; Event Triggers (${summary.trigger_total})</h4>
                    <div class="repo-preview-list-grid">
                        ${summary.triggers.map((t) => `<div class="repo-preview-chip-item"><strong>${escapeGameHtml(t.name || t.id)}</strong><div class="field-hint" style="font-size:0.68rem;">${escapeGameHtml(t.event || '')}${t.action_type ? ` → ${escapeGameHtml(t.action_type)}` : ''}</div></div>`).join('')}
                    </div>
                </div>
            `);
        }

        if (Array.isArray(summary.keybinds) && summary.keybinds.length > 0) {
            sections.push(`
                <div class="repo-preview-section">
                    <h4>Keybinds &amp; Scanner Actions (${summary.keybind_total})</h4>
                    <div class="repo-preview-list-grid">
                        ${summary.keybinds.map((k) => `<div class="repo-preview-chip-item"><strong>${escapeGameHtml(k.name)}</strong> <span class="repo-exe-pill">${escapeGameHtml(k.key || '—')}</span></div>`).join('')}
                    </div>
                </div>
            `);
        }

        if (Array.isArray(summary.sequences) && summary.sequences.length > 0) {
            sections.push(`
                <div class="repo-preview-section">
                    <h4>Sequences / Macros (${summary.sequence_total})</h4>
                    <div class="repo-preview-list-grid">
                        ${summary.sequences.map((s) => `<div class="repo-preview-chip-item"><strong>${escapeGameHtml(s.name)}</strong> <span class="field-hint" style="font-size:0.68rem;">(${s.step_count} steps)</span></div>`).join('')}
                    </div>
                </div>
            `);
        }

        if (Array.isArray(summary.vr_presets) && summary.vr_presets.length > 0) {
            sections.push(`
                <div class="repo-preview-section">
                    <h4>VR Presets</h4>
                    <div style="display:flex;gap:6px;flex-wrap:wrap;">${summary.vr_presets.map((p) => `<span class="repo-feature-badge">${escapeGameHtml(p)}</span>`).join('')}</div>
                </div>
            `);
        }

        if (Array.isArray(summary.characters) && summary.characters.length > 0) {
            sections.push(`
                <div class="repo-preview-section">
                    <h4>Default Character Roster (${summary.characters.length})</h4>
                    <div class="repo-preview-list-grid">
                        ${summary.characters.map((c) => `<div class="repo-preview-chip-item"><strong>${escapeGameHtml(c.name)}</strong><div class="field-hint" style="font-size:0.68rem;">${escapeGameHtml(c.position || '')}${c.voice ? ` • ${escapeGameHtml(c.voice)}` : ''}</div></div>`).join('')}
                    </div>
                </div>
            `);
        }

        if (summary.special_instructions) {
            sections.push(`
                <div class="repo-preview-section">
                    <h4>Setup Instructions</h4>
                    <div class="field-hint" style="font-size:0.76rem;white-space:pre-wrap;line-height:1.45;">${escapeGameHtml(summary.special_instructions)}</div>
                </div>
            `);
        }

        bodyEl.innerHTML = sections.join('');
        return;
    }

    const resolvedTheme = typeof _getResolvedDesktopTheme === 'function' ? _getResolvedDesktopTheme() : 'dark';
    const previewStateMsg = {
        type: 'soleneth:state',
        game_id: entry.game_id || entry.id || '',
        status: 'preview',
        active_game: entry.name || entry.game_id || '',
        telemetry: {},
        flags: { preview_mode: true },
        tab_data: {},
    };

    const _mountPreviewIframe = (hostEl, html, onLoadedExtra) => {
        const iframe = document.createElement('iframe');
        iframe.setAttribute('sandbox', 'allow-scripts');
        iframe.referrerPolicy = 'no-referrer';
        iframe.style.cssText = 'width: 100%; height: 100%; border: 0; background: transparent; display: block;';
        iframe.addEventListener('load', () => {
            if (!iframe.contentWindow) return;
            const payload = _ensureCurrentThemePayload();
            try {
                iframe.contentWindow.postMessage({ type: 'soleneth:theme', theme: resolvedTheme, themePayload: payload }, '*');
                iframe.contentWindow.postMessage(Object.assign({}, previewStateMsg, { themePayload: payload }), '*');
                if (typeof onLoadedExtra === 'function') onLoadedExtra(iframe);
            } catch (_) {}
        });
        iframe.srcdoc = injectPanelCsp(html);
        hostEl.appendChild(iframe);
        return iframe;
    };

    if (activeTab === 'hud') {
        if (!panels.hud_html) {
            bodyEl.innerHTML = '<div class="plotter-empty-cell">HUD overlay HTML unavailable.</div>';
            return;
        }
        const hudTabsRaw = Array.isArray(summary.hud_tabs) ? summary.hud_tabs : [];
        const hudBottomTabs = [
            { id: 'chat', label: 'Chat', hide_chat_input: false },
            ...hudTabsRaw.filter((t) => t && t.id && t.id !== 'chat'),
        ];
        if (!repoPreviewState.hudSubTab || !hudBottomTabs.some((t) => t.id === repoPreviewState.hudSubTab)) {
            repoPreviewState.hudSubTab = hudTabsRaw.length > 0 ? hudTabsRaw[0].id : 'chat';
        }
        const curHudTab = repoPreviewState.hudSubTab;
        const barHtml = hudBottomTabs.map((t) => `
            <button type="button" class="repo-preview-bottom-tab${t.id === curHudTab ? ' active' : ''}" data-hud-subtab="${escapeGameHtml(t.id)}">${escapeGameHtml(t.label || t.id)}</button>
        `).join('');

        bodyEl.innerHTML = `
            <div class="repo-preview-hud-shell">
                <div class="repo-preview-viewport">
                    <div id="repo-preview-hud-chat-view" class="repo-preview-mock-pane${curHudTab === 'chat' ? '' : ' hidden'}">
                        <div class="repo-preview-mock-badge">🎙️ Floating HUD — Chat</div>
                        <strong style="color: var(--text-main); font-size: 0.96rem;">${escapeGameHtml(entry.name || entry.game_id)}</strong>
                        <p class="field-hint" style="font-size: 0.78rem; max-width: 320px; margin: 0;">Live voice transcripts, quick replies, and co-pilot callouts appear here during gameplay. Switch bottom tabs to preview the module's custom overlay views.</p>
                    </div>
                    <div id="repo-preview-iframe-host" class="repo-preview-iframe-wrap${curHudTab === 'chat' ? ' hidden' : ''}"></div>
                </div>
                <div id="repo-preview-hud-tab-bar" class="repo-preview-bottom-bar" role="tablist" aria-label="HUD Overlay Tabs">
                    ${barHtml}
                </div>
            </div>
        `;

        const host = document.getElementById('repo-preview-iframe-host');
        const chatView = document.getElementById('repo-preview-hud-chat-view');
        const hudIframe = host ? _mountPreviewIframe(host, panels.hud_html, (frame) => {
            if (repoPreviewState.hudSubTab && repoPreviewState.hudSubTab !== 'chat') {
                frame.contentWindow.postMessage({
                    type: 'soleneth:switch_hud_tab',
                    tab: repoPreviewState.hudSubTab,
                    mode: 'normal',
                }, '*');
            }
        }) : null;

        document.querySelectorAll('#repo-preview-hud-tab-bar .repo-preview-bottom-tab').forEach((btn) => {
            btn.addEventListener('click', () => {
                const targetId = btn.dataset.hudSubtab || 'chat';
                repoPreviewState.hudSubTab = targetId;
                document.querySelectorAll('#repo-preview-hud-tab-bar .repo-preview-bottom-tab').forEach((b) => {
                    b.classList.toggle('active', b === btn);
                });
                const isChat = targetId === 'chat';
                if (chatView) chatView.classList.toggle('hidden', !isChat);
                if (host) host.classList.toggle('hidden', isChat);
                if (!isChat && hudIframe && hudIframe.contentWindow) {
                    try {
                        hudIframe.contentWindow.postMessage({
                            type: 'soleneth:switch_hud_tab',
                            tab: targetId,
                            mode: 'normal',
                        }, '*');
                    } catch (_) {}
                }
            });
        });
        return;
    }

    if (activeTab === 'companion') {
        const phoneBottomTabs = hasCustomComp
            ? [
                { id: 'hud', icon: '🎙️', label: 'HUD', kind: 'hud' },
                { id: 'custom_panel', icon: '🎮', label: panels.companion_panel_label || 'Deck', kind: 'custom_panel' },
            ]
            : [
                { id: 'hud', icon: '🎙️', label: 'HUD', kind: 'hud' },
                ...(summary.companion_tabs || []).filter((t) => t && t.id && t.id !== 'hud').map((t) => ({
                    id: t.id,
                    icon: t.icon || '📋',
                    label: t.label || t.id,
                    kind: 'generic',
                    widget: t.widget || '',
                    source: t.source || '',
                })),
            ];

        if (!repoPreviewState.phoneSubTab || !phoneBottomTabs.some((t) => t.id === repoPreviewState.phoneSubTab)) {
            repoPreviewState.phoneSubTab = hasCustomComp
                ? 'custom_panel'
                : (phoneBottomTabs.length > 1 ? phoneBottomTabs[1].id : 'hud');
        }
        const curPhoneTab = repoPreviewState.phoneSubTab;
        const barHtml = phoneBottomTabs.map((t) => `
            <button type="button" class="repo-preview-bottom-tab is-phone${t.id === curPhoneTab ? ' active' : ''}" data-phone-subtab="${escapeGameHtml(t.id)}">
                <span class="repo-preview-bottom-icon">${escapeGameHtml(t.icon)}</span>
                <span class="repo-preview-bottom-label">${escapeGameHtml(t.label)}</span>
            </button>
        `).join('');

        const renderGenericPaneHtml = (tabObj) => {
            if (!tabObj || tabObj.kind !== 'generic') return '';
            return `
                <div class="repo-preview-mock-badge">${escapeGameHtml(tabObj.icon)} Companion Deck Tab</div>
                <strong style="color: var(--text-main); font-size: 0.98rem;">${escapeGameHtml(tabObj.label)}</strong>
                <div style="display: flex; gap: 6px; flex-wrap: wrap; justify-content: center;">
                    ${tabObj.widget ? `<span class="repo-feature-badge">Widget: ${escapeGameHtml(tabObj.widget)}</span>` : ''}
                    ${tabObj.source ? `<span class="repo-exe-pill">Source: ${escapeGameHtml(tabObj.source)}</span>` : ''}
                </div>
                <p class="field-hint" style="font-size: 0.76rem; max-width: 280px; margin: 0;">Rendered automatically by Soleneth's built-in Phone Companion Deck widgets when this game is active.</p>
            `;
        };
        const initTabObj = phoneBottomTabs.find((t) => t.id === curPhoneTab);

        bodyEl.innerHTML = `
            <div class="repo-preview-phone-shell">
                <div class="repo-preview-viewport">
                    <div id="repo-preview-phone-hud-view" class="repo-preview-mock-pane${curPhoneTab === 'hud' ? '' : ' hidden'}">
                        <div class="repo-preview-mock-badge">🎙️ Companion HUD</div>
                        <strong style="color: var(--text-main); font-size: 0.98rem;">${escapeGameHtml(entry.name || entry.game_id)}</strong>
                        <p class="field-hint" style="font-size: 0.76rem; max-width: 280px; margin: 0;">Universal voice HUD with push-to-talk, status indicator, and live transcript feed. Tap the bottom tab to switch back to the game deck.</p>
                    </div>
                    ${hasCustomComp
                        ? `<div id="repo-preview-iframe-host" class="repo-preview-iframe-wrap${curPhoneTab === 'custom_panel' ? '' : ' hidden'}"></div>`
                        : `<div id="repo-preview-phone-generic-view" class="repo-preview-mock-pane${curPhoneTab !== 'hud' ? '' : ' hidden'}">${renderGenericPaneHtml(initTabObj)}</div>`
                    }
                </div>
                <div id="repo-preview-phone-tab-bar" class="repo-preview-bottom-bar is-phone" role="tablist" aria-label="Phone Companion Tabs">
                    ${barHtml}
                </div>
            </div>
        `;

        const host = document.getElementById('repo-preview-iframe-host');
        const hudView = document.getElementById('repo-preview-phone-hud-view');
        const genericView = document.getElementById('repo-preview-phone-generic-view');
        if (hasCustomComp && host) {
            _mountPreviewIframe(host, panels.companion_panel_html);
        }

        document.querySelectorAll('#repo-preview-phone-tab-bar .repo-preview-bottom-tab').forEach((btn) => {
            btn.addEventListener('click', () => {
                const targetId = btn.dataset.phoneSubtab || 'hud';
                repoPreviewState.phoneSubTab = targetId;
                document.querySelectorAll('#repo-preview-phone-tab-bar .repo-preview-bottom-tab').forEach((b) => {
                    b.classList.toggle('active', b === btn);
                });
                const isHud = targetId === 'hud';
                if (hudView) hudView.classList.toggle('hidden', !isHud);
                if (hasCustomComp && host) {
                    host.classList.toggle('hidden', isHud);
                } else if (genericView) {
                    genericView.classList.toggle('hidden', isHud);
                    if (!isHud) {
                        const tObj = phoneBottomTabs.find((t) => t.id === targetId);
                        genericView.innerHTML = renderGenericPaneHtml(tObj);
                    }
                }
            });
        });
        return;
    }

    if (!panels.panel_html) {
        bodyEl.innerHTML = '<div class="plotter-empty-cell">Panel HTML unavailable.</div>';
        return;
    }

    bodyEl.innerHTML = '<div id="repo-preview-iframe-host" class="repo-preview-iframe-shell"></div>';
    const host = document.getElementById('repo-preview-iframe-host');
    if (!host) return;
    _mountPreviewIframe(host, panels.panel_html);
}

async function handleInstallFromPreview() {
    const entry = repoPreviewState.data?.entry || repoPreviewState.entry;
    if (!entry) return;
    if (!_confirmSwitchPackIfNeeded(entry)) return;
    const installBtn = document.getElementById('btn-repo-preview-install');
    const origText = installBtn ? installBtn.textContent : '';
    if (installBtn) {
        installBtn.disabled = true;
        installBtn.textContent = 'Installing…';
    }
    try {
        const res = await _performRepoModuleInstall(entry);
        if (res && res.ok) {
            if (res.game_id) activeGameId = res.game_id;
            closeRepoModulePreview();
            await loadGamesUI();
            if (activeGameId) await refreshCustomPanelForActiveGame(activeGameId);
            await loadRepoModulesModal(false);
            if (window.solenethUI?.showToast) {
                window.solenethUI.showToast(`Installed ${res.module?.name || entry.name || entry.id} (${entry.author || entry.author_id})`);
            }
        } else {
            if (installBtn) {
                installBtn.disabled = false;
                installBtn.textContent = origText;
            }
            alert((res && res.error) || 'Failed installing module.');
        }
    } catch (err) {
        if (installBtn) {
            installBtn.disabled = false;
            installBtn.textContent = origText;
        }
        console.error('handleInstallFromPreview error:', err);
    }
}

function resetAddGameRepoMatch() {
    if (addGameRepoDebounceTimer) {
        clearTimeout(addGameRepoDebounceTimer);
        addGameRepoDebounceTimer = null;
    }
    addGameRepoLookupSeq += 1;
    addGameRepoMatch = null;
    addGameRepoMatchIgnored = false;
    const banner = document.getElementById('add-game-repo-match-banner');
    if (banner) banner.classList.add('hidden');
}

function scheduleAddGameRepoLookup() {
    if (addGameRepoMatchIgnored) return;
    if (addGameRepoDebounceTimer) clearTimeout(addGameRepoDebounceTimer);
    addGameRepoDebounceTimer = setTimeout(runAddGameRepoLookup, 250);
}

async function runAddGameRepoLookup() {
    if (addGameRepoMatchIgnored || !window.pywebview?.api?.match_repo_module) return;
    const name = (document.getElementById('input-add-game-name')?.value || '').trim();
    const proc = (document.getElementById('input-add-game-proc')?.value || '').trim();
    const banner = document.getElementById('add-game-repo-match-banner');
    if (!name && !proc) {
        addGameRepoMatch = null;
        if (banner) banner.classList.add('hidden');
        return;
    }

    const seq = ++addGameRepoLookupSeq;
    try {
        const match = await window.pywebview.api.match_repo_module(name, proc);
        if (seq !== addGameRepoLookupSeq || addGameRepoMatchIgnored) return;
        addGameRepoMatch = match && match.id ? match : null;
        renderAddGameRepoMatchBanner();
    } catch (_) {
        // Non-fatal lookup failure
    }
}

function renderAddGameRepoMatchBanner() {
    const banner = document.getElementById('add-game-repo-match-banner');
    const textEl = document.getElementById('add-game-repo-match-text');
    const descEl = document.getElementById('add-game-repo-match-desc');
    const actionBtn = document.getElementById('btn-add-game-use-repo-module');
    if (!banner || !textEl || !actionBtn) return;

    if (!addGameRepoMatch || addGameRepoMatchIgnored) {
        banner.classList.add('hidden');
        return;
    }

    const m = addGameRepoMatch;
    const ver = escapeGameHtml(m.version || '1.0.0');
    const author = escapeGameHtml(m.author || 'Soleneth');
    const panelSuffix = (m.has_panel ? ` + sandboxed ${escapeGameHtml(m.panel_label || 'Dashboard')} dashboard` : '')
        + (m.has_companion_panel ? ' + Phone Companion UI' : '');
    const packNote = (m.available_pack_count && m.available_pack_count > 1)
        ? ` (${m.available_pack_count} author packs available in Community Modules)`
        : '';
    textEl.innerHTML = `<strong>Community Module Available:</strong> <em>${escapeGameHtml(m.name || m.id)}</em> (<code>v${ver}</code> by ${author}) — includes pre-built telemetry, keybinds &amp; Companion HUD${panelSuffix}${packNote}.`;
    if (descEl) {
        descEl.textContent = m.description || '';
    }
    if (m.installed && !m.update_available) {
        actionBtn.textContent = '✅ Use Installed Module';
    } else if (m.update_available) {
        actionBtn.textContent = '⬆️ Update & Use Module';
    } else {
        actionBtn.textContent = '📥 Install Community Module';
    }
    actionBtn.disabled = false;
    banner.classList.remove('hidden');
}

async function handleUseAddGameRepoModule() {
    if (!addGameRepoMatch || !window.pywebview?.api) return;
    const m = addGameRepoMatch;
    const btn = document.getElementById('btn-add-game-use-repo-module');
    const origText = btn ? btn.textContent : '';
    if (btn) {
        btn.disabled = true;
        btn.textContent = 'Activating…';
    }
    try {
        let res;
        if (m.installed && !m.update_available && window.pywebview.api.ensure_game_profile_for_module) {
            res = await window.pywebview.api.ensure_game_profile_for_module(m.game_id || m.id, true);
        } else if (window.pywebview.api.install_repo_module) {
            res = await window.pywebview.api.install_repo_module(
                m.id,
                m.download_url || null,
                true,
                m.panel_url || null,
                m.companion_panel_url || null,
                m.hud_url || null,
            );
        }
        if (res && res.ok) {
            const targetGid = res.game_id || '';
            closeAddGameModal();
            await loadGamesUI();
            if (targetGid && currentGamesData?.profiles?.[targetGid] && activeGameId !== targetGid) {
                await switchActiveGame(targetGid);
            } else if (activeGameId) {
                await refreshCustomPanelForActiveGame(activeGameId);
            }
            if (window.solenethUI?.showToast) {
                window.solenethUI.showToast(`Activated ${m.name || m.id}`);
            }
        } else {
            if (btn) {
                btn.disabled = false;
                btn.textContent = origText;
            }
            alert((res && res.error) || 'Could not activate community module.');
        }
    } catch (err) {
        if (btn) {
            btn.disabled = false;
            btn.textContent = origText;
        }
        console.error('handleUseAddGameRepoModule error:', err);
    }
}

function handleIgnoreAddGameRepoMatch() {
    addGameRepoMatchIgnored = true;
    addGameRepoMatch = null;
    const banner = document.getElementById('add-game-repo-match-banner');
    if (banner) banner.classList.add('hidden');
}

// =========================================================================
// Collapsible Games Tab Section Accordions (Matches Settings Tab UX)
// =========================================================================

const GAMES_ACCORDION_STORAGE_KEY = 'soleneth_games_accordion_state_v1';

function _readGamesAccordionState() {
    try {
        const raw = localStorage.getItem(GAMES_ACCORDION_STORAGE_KEY);
        const parsed = raw ? JSON.parse(raw) : {};
        return (parsed && typeof parsed === 'object') ? parsed : {};
    } catch (_) {
        return {};
    }
}

function _writeGamesAccordionState(state) {
    try {
        localStorage.setItem(GAMES_ACCORDION_STORAGE_KEY, JSON.stringify(state || {}));
    } catch (_) {
        // Ignore storage errors
    }
}

function _applyGameSectionState(sec, isOpen) {
    if (!sec) return;
    sec.classList.toggle('collapsed', !isOpen);
    const header = sec.querySelector(':scope > .game-accordion-header');
    if (header) {
        header.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
    }
}

function updateGamesAccordionToolbarVisibility(subtabKey = activeGameSubtab) {
    const toolbar = document.getElementById('games-accordion-toolbar');
    const pane = document.getElementById(`game-subtab-${subtabKey}`);
    if (!toolbar || !pane) return;
    const count = pane.querySelectorAll('.game-accordion[data-game-section]').length;
    toolbar.classList.toggle('hidden', count <= 1);
}

function initGameSectionAccordions() {
    const saved = _readGamesAccordionState();
    const sections = document.querySelectorAll('#tab-games section.game-card[data-game-section]');
    sections.forEach((sec) => {
        const key = sec.dataset.gameSection;
        if (!key) return;
        const header = sec.querySelector(':scope > .game-card-header');
        if (!header) return;

        sec.classList.add('game-accordion');
        header.classList.add('game-accordion-header');
        header.setAttribute('role', 'button');
        header.setAttribute('tabindex', '0');

        const titleEl = header.querySelector('h3');
        if (titleEl && !titleEl.querySelector(':scope > .game-accordion-chevron')) {
            const chevron = document.createElement('span');
            chevron.className = 'game-accordion-chevron';
            chevron.setAttribute('aria-hidden', 'true');
            chevron.textContent = '▾';
            titleEl.insertBefore(chevron, titleEl.firstChild);
        }

        if (!sec.querySelector(':scope > .game-accordion-body')) {
            const body = document.createElement('div');
            body.className = 'game-accordion-body';
            let node = header.nextSibling;
            while (node) {
                const next = node.nextSibling;
                body.appendChild(node);
                node = next;
            }
            sec.appendChild(body);
        }

        const isOpen = Object.prototype.hasOwnProperty.call(saved, key)
            ? Boolean(saved[key])
            : sec.dataset.defaultOpen === 'true';
        _applyGameSectionState(sec, isOpen);

        if (!header.dataset.wiredGameAccordion) {
            header.dataset.wiredGameAccordion = '1';
            const toggle = () => {
                const nextOpen = sec.classList.contains('collapsed');
                _applyGameSectionState(sec, nextOpen);
                const st = _readGamesAccordionState();
                st[key] = nextOpen;
                _writeGamesAccordionState(st);
            };
            header.addEventListener('click', (e) => {
                if (e.target && e.target.closest('button, input, select, textarea, a, label')) return;
                toggle();
            });
            header.addEventListener('keydown', (e) => {
                if (e.target && e.target !== header && e.target.closest('button, input, select, textarea, a, label')) return;
                if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    toggle();
                }
            });
        }
    });

    const btnExpandAll = document.getElementById('btn-games-expand-all');
    if (btnExpandAll && !btnExpandAll.dataset.wiredGameAccordion) {
        btnExpandAll.dataset.wiredGameAccordion = '1';
        btnExpandAll.addEventListener('click', () => {
            const pane = document.getElementById(`game-subtab-${activeGameSubtab}`);
            if (!pane) return;
            const st = _readGamesAccordionState();
            pane.querySelectorAll('.game-accordion[data-game-section]').forEach((sec) => {
                const key = sec.dataset.gameSection;
                _applyGameSectionState(sec, true);
                if (key) st[key] = true;
            });
            _writeGamesAccordionState(st);
        });
    }

    const btnCollapseAll = document.getElementById('btn-games-collapse-all');
    if (btnCollapseAll && !btnCollapseAll.dataset.wiredGameAccordion) {
        btnCollapseAll.dataset.wiredGameAccordion = '1';
        btnCollapseAll.addEventListener('click', () => {
            const pane = document.getElementById(`game-subtab-${activeGameSubtab}`);
            if (!pane) return;
            const st = _readGamesAccordionState();
            pane.querySelectorAll('.game-accordion[data-game-section]').forEach((sec) => {
                const key = sec.dataset.gameSection;
                _applyGameSectionState(sec, false);
                if (key) st[key] = false;
            });
            _writeGamesAccordionState(st);
        });
    }

    updateGamesAccordionToolbarVisibility(activeGameSubtab);
}

// =========================================================================
// Sandboxed Per-Game Custom Panel Host (<iframe> + CSP + postMessage)
// =========================================================================

const CUSTOM_PANEL_CSP_META = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data:; font-src data:; connect-src \'none\';">';
const PANEL_ACTION_WINDOW_MS = 2000;
const PANEL_ACTION_MAX_BURST = 5;
const PANEL_PUSH_MIN_INTERVAL_MS = 250; // ~4 Hz max

let mountedPanelIframe = null;
let mountedPanelGameId = '';
let activePanelInfo = { has_panel: false, panel_label: 'Dashboard', html: null };
let activeGameViewMode = 'settings';
let customPanelLoadSeq = 0;
let panelActionTimestamps = [];
let lastPanelPushTs = 0;
let panelFastPollTimer = null;
let lastKnownSanitizedTelemetry = null;
let pendingPanelSwitchTab = '';

const SOLENETH_PANEL_THEME_SHIM = `<script>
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

function injectPanelCsp(html) {
    const raw = String(html || '');
    const inject = CUSTOM_PANEL_CSP_META + '\n' + SOLENETH_PANEL_THEME_SHIM;
    const headMatch = /<head(?:\s[^>]*)?>/i.exec(raw);
    if (headMatch) {
        const idx = headMatch.index + headMatch[0].length;
        return raw.slice(0, idx) + '\n' + inject + raw.slice(idx);
    }
    return inject + '\n' + raw;
}

function _readSavedGameViewMode(gameId) {
    if (!gameId) return 'settings';
    try {
        const v = localStorage.getItem(`soleneth.gameViewMode.${gameId}`);
        return v === 'panel' ? 'panel' : 'settings';
    } catch (_) {
        return 'settings';
    }
}

function _writeSavedGameViewMode(gameId, mode) {
    if (!gameId) return;
    try {
        localStorage.setItem(`soleneth.gameViewMode.${gameId}`, mode === 'panel' ? 'panel' : 'settings');
    } catch (_) {
        // Ignore storage errors
    }
}

function _getResolvedDesktopTheme() {
    const dt = String(document.documentElement.getAttribute('data-theme') || '').toLowerCase();
    if (dt === 'light' || dt === 'dark') return dt;
    if (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches) return 'light';
    return 'dark';
}

let lastKnownThemePayload = null;

function _ensureCurrentThemePayload() {
    if (lastKnownThemePayload && lastKnownThemePayload.tokens) {
        return lastKnownThemePayload;
    }
    const tm = window.SolenethTheme;
    const app = window.SolenethApp;
    if (tm && typeof tm.resolveThemeState === 'function' && typeof tm.buildCrossSurfacePayload === 'function') {
        try {
            const uiCfg = app?.currentConfig?.ui || {};
            const st = app?._lastResolvedThemeState || tm.resolveThemeState(uiCfg.theme || _getResolvedDesktopTheme(), {
                customTheme: uiCfg.custom_theme || {},
                userPresets: uiCfg.custom_theme_presets || [],
                windowsIsDark: app?._windowsIsDark,
                windowsAccentColor: app?._windowsAccentColor,
            });
            lastKnownThemePayload = tm.buildCrossSurfacePayload(st);
            return lastKnownThemePayload;
        } catch (_) {}
    }
    return lastKnownThemePayload;
}

window.syncSandboxedPanelTheme = function (theme, themePayload) {
    const resolved = String(theme || '').toLowerCase() === 'light' ? 'light' : 'dark';
    if (themePayload !== undefined) {
        lastKnownThemePayload = themePayload || null;
    }
    const payload = _ensureCurrentThemePayload();
    if (!mountedPanelIframe || !mountedPanelIframe.contentWindow) return;
    try {
        mountedPanelIframe.contentWindow.postMessage({
            type: 'soleneth:theme',
            theme: resolved,
            themePayload: payload,
        }, '*');
    } catch (_) {}
};

function _sanitizePanelTelemetryPayload(rawTelemetry) {
    const src = (rawTelemetry && typeof rawTelemetry === 'object') ? rawTelemetry : {};
    const forbiddenPattern = /(key|token|secret|password|auth|path|copilot_log|copilot_entries|scratchpad|pois)/i;
    const cleanTel = {};
    Object.keys(src).forEach((k) => {
        if (forbiddenPattern.test(k)) return;
        const val = src[k];
        if (val === undefined || typeof val === 'function') return;
        cleanTel[k] = val;
    });
    const flags = (src.state_flags && typeof src.state_flags === 'object')
        ? src.state_flags
        : ((src.flags && typeof src.flags === 'object') ? src.flags : {});
    return {
        type: 'soleneth:state',
        game_id: activeGameId || '',
        theme: _getResolvedDesktopTheme(),
        themePayload: _ensureCurrentThemePayload(),
        telemetry: cleanTel,
        flags: flags,
        status: src.active ? 'live' : 'standby',
    };
}

function pushSanitizedPanelTelemetry(rawTelemetry, immediate = false) {
    if (rawTelemetry && typeof rawTelemetry === 'object') {
        lastKnownSanitizedTelemetry = rawTelemetry;
    }
    if (!mountedPanelIframe || !mountedPanelIframe.contentWindow) return;
    if (activeGameViewMode !== 'panel') return;
    const gamesPane = document.getElementById('tab-games');
    if (gamesPane && gamesPane.classList.contains('hidden')) return;

    const now = Date.now();
    if (!immediate && (now - lastPanelPushTs) < PANEL_PUSH_MIN_INTERVAL_MS) return;
    lastPanelPushTs = now;

    try {
        const payload = _sanitizePanelTelemetryPayload(rawTelemetry || lastKnownSanitizedTelemetry || {});
        mountedPanelIframe.contentWindow.postMessage(payload, '*');
    } catch (err) {
        console.debug('[PANEL] postMessage push failed:', err);
    }
}

function _startPanelFastTelemetryPoll() {
    if (panelFastPollTimer) clearInterval(panelFastPollTimer);
    panelFastPollTimer = setInterval(async () => {
        if (!mountedPanelIframe || activeGameViewMode !== 'panel' || !activeGameId) return;
        const gamesPane = document.getElementById('tab-games');
        if (gamesPane && gamesPane.classList.contains('hidden')) return;
        if (!window.pywebview?.api?.get_game_telemetry) return;
        try {
            const tel = await window.pywebview.api.get_game_telemetry();
            if (tel) pushSanitizedPanelTelemetry(tel, false);
        } catch (_) {
            // Ignore transient poll errors
        }
    }, 500);
}

function _stopPanelFastTelemetryPoll() {
    if (panelFastPollTimer) {
        clearInterval(panelFastPollTimer);
        panelFastPollTimer = null;
    }
}

function unmountSandboxedPanel() {
    _stopPanelFastTelemetryPoll();
    panelActionTimestamps = [];
    lastPanelPushTs = 0;
    if (mountedPanelIframe) {
        try {
            mountedPanelIframe.srcdoc = '';
        } catch (_) {}
        try {
            mountedPanelIframe.remove();
        } catch (_) {}
        mountedPanelIframe = null;
    }
    mountedPanelGameId = '';
    const host = document.getElementById('game-custom-panel-frame-host');
    if (host) host.innerHTML = '';
}

function mountSandboxedPanel(gameId, html) {
    unmountSandboxedPanel();
    const host = document.getElementById('game-custom-panel-frame-host');
    if (!host || !html) return;

    const iframe = document.createElement('iframe');
    iframe.id = 'game-custom-panel-frame';
    iframe.setAttribute('sandbox', 'allow-scripts');
    iframe.referrerPolicy = 'no-referrer';
    iframe.style.cssText = 'width: 100%; height: 100%; border: 0; background: transparent;';

    iframe.addEventListener('load', async () => {
        if (mountedPanelIframe !== iframe) return;
        let initialTel = lastKnownSanitizedTelemetry;
        if (!initialTel && window.pywebview?.api?.get_game_telemetry) {
            try {
                initialTel = await window.pywebview.api.get_game_telemetry();
            } catch (_) {}
        }
        pushSanitizedPanelTelemetry(initialTel || {}, true);
        if (mountedPanelIframe === iframe && iframe.contentWindow) {
            const payload = _ensureCurrentThemePayload();
            try {
                iframe.contentWindow.postMessage({ type: 'soleneth:theme', theme: _getResolvedDesktopTheme(), themePayload: payload }, '*');
                iframe.contentWindow.postMessage({ type: 'soleneth:fullscreen', fullscreen: bridgeFullscreenActive }, '*');
            } catch (_) {}
        }
        if (pendingPanelSwitchTab && mountedPanelIframe === iframe && iframe.contentWindow) {
            try {
                iframe.contentWindow.postMessage({ type: 'soleneth:switch_panel_tab', tab: pendingPanelSwitchTab }, '*');
            } catch (_) {}
            pendingPanelSwitchTab = '';
        }
    });

    iframe.srcdoc = injectPanelCsp(html);
    host.appendChild(iframe);
    mountedPanelIframe = iframe;
    mountedPanelGameId = gameId;
    _startPanelFastTelemetryPoll();
}

let bridgeFullscreenActive = false;

function setBridgeFullscreen(enabled) {
    const wantFs = Boolean(enabled) && activeGameViewMode === 'panel' && Boolean(activePanelInfo?.has_panel && activePanelInfo?.html);
    const btn = document.getElementById('btn-bridge-fullscreen');
    const panelWrap = document.getElementById('game-sandboxed-panel-container');
    const slotWrap = document.getElementById('bridge-fullscreen-slot');

    bridgeFullscreenActive = wantFs;
    document.body.classList.toggle('bridge-fullscreen-active', wantFs);
    if (panelWrap) {
        panelWrap.classList.toggle('bridge-fullscreen', wantFs);
    }

    if (btn) {
        if (wantFs) {
            if (btn.parentElement !== document.body) {
                document.body.appendChild(btn);
            }
            btn.classList.remove('hidden');
            btn.classList.add('is-fullscreen');
            btn.textContent = '✕ Exit Fullscreen';
            btn.setAttribute('aria-pressed', 'true');
        } else {
            if (slotWrap && btn.parentElement !== slotWrap) {
                slotWrap.appendChild(btn);
            }
            btn.classList.remove('is-fullscreen');
            btn.textContent = '⛶ Enter Fullscreen';
            btn.setAttribute('aria-pressed', 'false');
            btn.classList.toggle('hidden', activeGameViewMode !== 'panel');
        }
    }

    if (mountedPanelIframe && mountedPanelIframe.contentWindow) {
        try {
            mountedPanelIframe.contentWindow.postMessage({ type: 'soleneth:fullscreen', fullscreen: wantFs }, '*');
        } catch (_) {}
    }

    requestAnimationFrame(() => {
        try {
            window.dispatchEvent(new Event('resize'));
        } catch (_) {}
        if (mountedPanelIframe && mountedPanelIframe.contentWindow) {
            try {
                mountedPanelIframe.contentWindow.dispatchEvent(new Event('resize'));
            } catch (_) {}
        }
    });
}

function setGameViewMode(mode, persist = true) {
    const detailsEl = document.getElementById('game-details-content');
    const panelWrap = document.getElementById('game-sandboxed-panel-container');
    const panelBtn = document.getElementById('btn-game-view-panel');
    const settingsBtn = document.getElementById('btn-game-view-settings');
    const fsBtn = document.getElementById('btn-bridge-fullscreen');

    const wantPanel = (mode === 'panel') && Boolean(activePanelInfo?.has_panel && activePanelInfo?.html);
    activeGameViewMode = wantPanel ? 'panel' : 'settings';

    if (panelBtn) {
        panelBtn.classList.toggle('active', wantPanel);
        panelBtn.setAttribute('aria-selected', wantPanel ? 'true' : 'false');
    }
    if (settingsBtn) {
        settingsBtn.classList.toggle('active', !wantPanel);
        settingsBtn.setAttribute('aria-selected', !wantPanel ? 'true' : 'false');
    }

    if (wantPanel) {
        if (detailsEl) detailsEl.classList.add('hidden');
        if (panelWrap) panelWrap.classList.remove('hidden');
        if (fsBtn && !bridgeFullscreenActive) fsBtn.classList.remove('hidden');
        if (window.solenethSidebars?.setTemporaryCollapse) {
            window.solenethSidebars.setTemporaryCollapse('games', true);
        }
        if (mountedPanelGameId !== activeGameId || !mountedPanelIframe) {
            mountSandboxedPanel(activeGameId, activePanelInfo.html);
        }
        if (persist && activeGameId) _writeSavedGameViewMode(activeGameId, 'panel');
    } else {
        if (bridgeFullscreenActive) {
            setBridgeFullscreen(false);
        }
        if (fsBtn) fsBtn.classList.add('hidden');
        unmountSandboxedPanel();
        if (panelWrap) panelWrap.classList.add('hidden');
        if (detailsEl) detailsEl.classList.remove('hidden');
        if (window.solenethSidebars?.restoreUserPreference) {
            window.solenethSidebars.restoreUserPreference('games');
        }
        if (persist && activeGameId && activePanelInfo?.has_panel) {
            _writeSavedGameViewMode(activeGameId, 'settings');
        }
    }
}

async function refreshCustomPanelForActiveGame(gameId) {
    const toggleWrap = document.getElementById('game-view-mode-toggle');
    const panelBtn = document.getElementById('btn-game-view-panel');
    const seq = ++customPanelLoadSeq;

    if (!gameId || !window.pywebview?.api?.get_game_custom_panel) {
        activePanelInfo = { has_panel: false, panel_label: 'Dashboard', html: null };
        if (toggleWrap) toggleWrap.classList.add('hidden');
        setGameViewMode('settings', false);
        return;
    }

    try {
        const info = await window.pywebview.api.get_game_custom_panel(gameId);
        if (seq !== customPanelLoadSeq || gameId !== activeGameId) return;

        if (info && info.has_panel && info.html) {
            activePanelInfo = info;
            if (panelBtn) panelBtn.textContent = info.panel_label || 'Dashboard';
            if (toggleWrap) toggleWrap.classList.remove('hidden');
            const preferredMode = _readSavedGameViewMode(gameId);
            setGameViewMode(preferredMode, false);
        } else {
            activePanelInfo = { has_panel: false, panel_label: info?.panel_label || 'Dashboard', html: null };
            if (toggleWrap) toggleWrap.classList.add('hidden');
            setGameViewMode('settings', false);
        }
    } catch (err) {
        if (seq !== customPanelLoadSeq) return;
        console.debug('[PANEL] get_game_custom_panel failed:', err);
        activePanelInfo = { has_panel: false, panel_label: 'Dashboard', html: null };
        if (toggleWrap) toggleWrap.classList.add('hidden');
        setGameViewMode('settings', false);
    }
}

window.onGamesTabHidden = function () {
    if (bridgeFullscreenActive) {
        setBridgeFullscreen(false);
    }
    unmountSandboxedPanel();
};

window.onGamesTabShown = function () {
    if (activeGameViewMode === 'panel' && activePanelInfo?.has_panel && activePanelInfo?.html && activeGameId) {
        mountSandboxedPanel(activeGameId, activePanelInfo.html);
    }
};

window.switchCustomPanelTab = function (tabId) {
    const clean = String(tabId || '').trim().toLowerCase();
    if (!clean) return;
    if (mountedPanelIframe && mountedPanelIframe.contentWindow) {
        try {
            mountedPanelIframe.contentWindow.postMessage({ type: 'soleneth:switch_panel_tab', tab: clean }, '*');
            pendingPanelSwitchTab = '';
            return;
        } catch (_) {}
    }
    if (activePanelInfo?.has_panel && activePanelInfo?.html) {
        pendingPanelSwitchTab = clean;
        const gamesPane = document.getElementById('tab-games');
        const gamesVisible = !gamesPane || !gamesPane.classList.contains('hidden');
        if (gamesVisible && activeGameViewMode !== 'panel') {
            setGameViewMode('panel', true);
        }
    }
};

// Hardened Iframe -> Soleneth postMessage Listener (strict source, allowlist, & rate limit)
const DESKTOP_PANEL_ALLOWED_ACTIONS = new Set([
    'trigger_bind',
    'speak',
    'send_chat',
    'toggle_chitchat',
    'set_active_plotter_route',
    'copy_next_system',
    'skip_plotter_hop',
    'clear_plotter_route',
    'refresh_snapshot',
    'exit_fullscreen',
    'fullscreen_inline_ack',
    'extension_action',
    'set_ship_autodock',
    'list_game_bookmarks',
    'save_game_bookmark',
    'delete_game_bookmark',
    'plot_game_bookmark',
]);

window.addEventListener('message', async (event) => {
    if (!mountedPanelIframe || !mountedPanelIframe.contentWindow) return;
    if (event.source !== mountedPanelIframe.contentWindow) return;
    const msg = event.data;
    if (!msg || typeof msg !== 'object') return;

    const msgType = String(msg.type || '').trim();
    if (!['soleneth:action', 'soleneth:toast', 'soleneth:trigger_bind', 'soleneth:speak', 'soleneth:send_chat'].includes(msgType)) {
        console.warn('[PANEL] Rejected unrecognized postMessage type:', msgType);
        return;
    }

    if (msgType === 'soleneth:toast') {
        const txt = String(msg.text || '').trim().slice(0, 140);
        if (txt && window.solenethUI?.showToast) {
            window.solenethUI.showToast(txt);
        }
        return;
    }

    const now = Date.now();
    panelActionTimestamps = panelActionTimestamps.filter((ts) => (now - ts) < PANEL_ACTION_WINDOW_MS);
    if (panelActionTimestamps.length >= PANEL_ACTION_MAX_BURST) {
        console.warn('[PANEL] Rate limit exceeded (>5 actions per 2s); dropping:', msgType);
        if (msgType === 'soleneth:action') {
            try {
                mountedPanelIframe.contentWindow.postMessage({
                    type: 'soleneth:action_result',
                    request_id: msg.request_id || null,
                    action: String(msg.action || '').trim(),
                    result: { ok: false, status: 'rate_limited', message: 'Rate limit exceeded (max 5 actions per 2s).' },
                }, '*');
            } catch (_) {}
        }
        return;
    }
    panelActionTimestamps.push(now);

    try {
        if (msgType === 'soleneth:action') {
            const action = String(msg.action || '').trim();
            const requestId = msg.request_id || null;
            const payload = (msg.payload && typeof msg.payload === 'object') ? { ...msg.payload } : {};
            if (!DESKTOP_PANEL_ALLOWED_ACTIONS.has(action)) {
                console.warn('[PANEL] Rejected unrecognized action:', action);
                if (mountedPanelIframe && mountedPanelIframe.contentWindow) {
                    try {
                        mountedPanelIframe.contentWindow.postMessage({
                            type: 'soleneth:action_result',
                            request_id: requestId,
                            action,
                            result: { ok: false, status: 'rejected', message: `Action '${action}' is not allowed.` },
                        }, '*');
                    } catch (_) {}
                }
                return;
            }
            if (action === 'exit_fullscreen') {
                setBridgeFullscreen(false);
                return;
            }
            if (action === 'fullscreen_inline_ack') {
                const fsBtn = document.getElementById('btn-bridge-fullscreen');
                if (fsBtn && bridgeFullscreenActive && payload.active) {
                    fsBtn.classList.add('hidden');
                }
                return;
            }
            if (activeGameId && !payload.game_id) {
                payload.game_id = activeGameId;
            }
            let res = { ok: false, status: 'unavailable', message: 'Desktop bridge unavailable.' };
            if (window.pywebview?.api?.panel_companion_action) {
                res = await window.pywebview.api.panel_companion_action(action, payload);
                if (['save_game_bookmark', 'delete_game_bookmark', 'list_game_bookmarks'].includes(action) && res?.ok) {
                    if (Array.isArray(res.bookmarks)) gameBookmarksState.bookmarks = res.bookmarks;
                    if (Array.isArray(res.categories)) gameBookmarksState.categories = res.categories;
                    if (typeof _renderGameBookmarksCard === 'function' && document.getElementById('card-game-bookmarks')) {
                        _renderGameBookmarksCard();
                    }
                }
                if (['skip_plotter_hop', 'clear_plotter_route', 'set_active_plotter_route', 'toggle_chitchat', 'extension_action', 'set_ship_autodock'].includes(action)) {
                    if (typeof renderEdPlotterState === 'function' && res?.plotter) {
                        renderEdPlotterState(res.plotter);
                    }
                    if (window.pywebview?.api?.get_game_telemetry) {
                        try {
                            const latestTel = await window.pywebview.api.get_game_telemetry();
                            if (latestTel) pushSanitizedPanelTelemetry(latestTel, true);
                        } catch (_) {}
                    }
                }
            } else if (action === 'trigger_bind' && window.pywebview?.api?.panel_trigger_bind) {
                const phrase = String(payload.phrase || '').trim().slice(0, 120);
                if (phrase) res = await window.pywebview.api.panel_trigger_bind(payload.game_id || activeGameId || '', phrase);
            } else if (action === 'speak' && window.pywebview?.api?.panel_speak_tts) {
                const text = String(payload.text || '').trim().slice(0, 240);
                if (text) res = await window.pywebview.api.panel_speak_tts(text);
            } else if (action === 'send_chat' && window.pywebview?.api?.panel_send_chat) {
                const text = String(payload.text || '').trim().slice(0, 500);
                if (text) res = await window.pywebview.api.panel_send_chat(text);
            }
            if (mountedPanelIframe && mountedPanelIframe.contentWindow) {
                mountedPanelIframe.contentWindow.postMessage({
                    type: 'soleneth:action_result',
                    request_id: requestId,
                    action,
                    result: {
                        ok: Boolean(res?.ok),
                        status: String(res?.status || (res?.ok ? 'executed' : 'error')),
                        message: String(res?.message || res?.error || (res?.ok ? 'OK' : 'Action failed.')),
                        ...res,
                    },
                }, '*');
            }
        } else if (msgType === 'soleneth:trigger_bind') {
            const phrase = String(msg.phrase || '').trim().slice(0, 120);
            if (!phrase || !window.pywebview?.api?.panel_trigger_bind) return;
            await window.pywebview.api.panel_trigger_bind(activeGameId || '', phrase);
        } else if (msgType === 'soleneth:speak') {
            const text = String(msg.text || '').trim().slice(0, 240);
            if (!text || !window.pywebview?.api?.panel_speak_tts) return;
            await window.pywebview.api.panel_speak_tts(text);
        } else if (msgType === 'soleneth:send_chat') {
            const text = String(msg.text || '').trim().slice(0, 500);
            if (!text || !window.pywebview?.api?.panel_send_chat) return;
            await window.pywebview.api.panel_send_chat(text);
        }
    } catch (err) {
        console.warn('[PANEL] postMessage action execution failed:', msgType, err);
    }
});

// =========================================================================
// Vision Screen Capture Keybinds Modal Controller
// =========================================================================

let visionCaptureScope = 'game';
let visionExtractedRows = [];
let visionCaptureBusy = false;

async function openVisionKeybindsModal(scope = 'game') {
    if (!activeGameId) {
        alert("Please select or add a game first.");
        return;
    }
    visionCaptureScope = (scope === 'third_party') ? 'third_party' : 'game';
    visionExtractedRows = [];
    const modal = document.getElementById('modal-vision-keybinds');
    if (!modal) return;

    const titleEl = document.getElementById('vision-keybinds-modal-title');
    if (titleEl) {
        titleEl.textContent = visionCaptureScope === 'third_party'
            ? 'Screen Capture 3rd-Party Keybinds'
            : 'Screen Capture Game Keybinds';
    }

    const defaultAppWrap = document.getElementById('vision-review-default-app-wrap');
    const defaultAppSel = document.getElementById('select-vision-default-app');
    if (defaultAppWrap) defaultAppWrap.classList.toggle('hidden', visionCaptureScope !== 'third_party');
    if (defaultAppSel && visionCaptureScope === 'third_party') {
        _populateAppSelectOptions(defaultAppSel, 'Global');
    }

    showVisionPickerStep();
    modal.classList.remove('hidden');
    await refreshVisionWindowList();
}

function closeVisionKeybindsModal() {
    if (visionCaptureBusy) return;
    const modal = document.getElementById('modal-vision-keybinds');
    if (modal) modal.classList.add('hidden');
}

function showVisionPickerStep() {
    document.getElementById('vision-capture-picker-step')?.classList.remove('hidden');
    document.getElementById('vision-capture-review-step')?.classList.add('hidden');
    document.getElementById('btn-vision-retake')?.classList.add('hidden');
    document.getElementById('btn-import-vision-keybinds')?.classList.add('hidden');
    const statusEl = document.getElementById('vision-capture-status');
    if (statusEl) statusEl.textContent = '';
}

function showVisionReviewStep() {
    document.getElementById('vision-capture-picker-step')?.classList.add('hidden');
    document.getElementById('vision-capture-review-step')?.classList.remove('hidden');
    document.getElementById('btn-vision-retake')?.classList.remove('hidden');
    document.getElementById('btn-import-vision-keybinds')?.classList.remove('hidden');
}

async function refreshVisionWindowList() {
    const sel = document.getElementById('select-vision-target-window');
    if (!sel || !window.pywebview?.api?.list_vision_capture_windows) return;
    sel.innerHTML = '<option value="0">Scanning open windows...</option>';
    try {
        const res = await window.pywebview.api.list_vision_capture_windows(activeGameId || '', visionCaptureScope);
        const windows = (res && res.success && Array.isArray(res.windows)) ? res.windows : [];
        const defHwnd = Number(res?.default_hwnd || 0);
        sel.innerHTML = '';

        const primaryOpt = document.createElement('option');
        primaryOpt.value = '0';
        primaryOpt.textContent = 'Active Monitor / Foreground Window';
        sel.appendChild(primaryOpt);

        windows.forEach(w => {
            const opt = document.createElement('option');
            opt.value = String(w.hwnd);
            const procTag = w.process_name ? ` [${w.process_name}]` : '';
            const minTag = w.is_minimized ? ' (Minimized)' : '';
            opt.textContent = `${w.title}${procTag}${minTag}`;
            sel.appendChild(opt);
        });

        if (defHwnd && windows.some(w => Number(w.hwnd) === defHwnd)) {
            sel.value = String(defHwnd);
        } else {
            sel.value = '0';
        }
    } catch (err) {
        console.error("Failed listing vision capture windows:", err);
        sel.innerHTML = '<option value="0">Active Monitor / Foreground Window</option>';
    }
}

async function runVisionCaptureKeybinds(useDelay) {
    if (visionCaptureBusy || !activeGameId || !window.pywebview?.api?.capture_and_extract_keybinds) return;
    const statusEl = document.getElementById('vision-capture-status');
    const btnNow = document.getElementById('btn-run-vision-capture-now');
    const btnDelay = document.getElementById('btn-run-vision-capture-delay');
    const sel = document.getElementById('select-vision-target-window');

    visionCaptureBusy = true;
    if (btnNow) btnNow.disabled = true;
    if (btnDelay) btnDelay.disabled = true;

    try {
        let hwnd = Number(sel?.value || 0);
        if (useDelay) {
            hwnd = 0; // After countdown, capture whichever window the user focused
            for (let sec = 3; sec >= 1; sec--) {
                if (statusEl) statusEl.textContent = `Switch to your game/trainer window... capturing in ${sec}s`;
                await new Promise(r => setTimeout(r, 1000));
            }
        }
        if (statusEl) statusEl.textContent = 'Capturing window & extracting keybinds via Gemini Vision...';
        const res = await window.pywebview.api.capture_and_extract_keybinds(activeGameId, visionCaptureScope, hwnd, 0);
        if (!res || !res.success) {
            if (statusEl) statusEl.textContent = '';
            alert((res && res.error) || 'Failed to extract keybinds from screenshot.');
            return;
        }

        const defaultApp = (document.getElementById('select-vision-default-app')?.value || 'Global').trim() || 'Global';
        visionExtractedRows = (Array.isArray(res.rows) ? res.rows : []).map((r, idx) => ({
            _idx: idx,
            checked: Boolean(r.checked_default),
            merge_status: r.merge_status || 'new',
            existing_phrase: r.existing_phrase || '',
            diff_label: r.diff_label || '',
            voice_phrase: r.voice_phrase || '',
            modifiers: Array.isArray(r.modifiers) ? r.modifiers.join(', ') : String(r.modifiers || ''),
            key: r.key || '',
            description: r.description || '',
            app: defaultApp,
        }));

        renderVisionReviewTable();
        showVisionReviewStep();
    } catch (err) {
        console.error("Vision keybind capture failed:", err);
        alert('Screen capture keybind extraction failed.');
    } finally {
        visionCaptureBusy = false;
        if (btnNow) btnNow.disabled = false;
        if (btnDelay) btnDelay.disabled = false;
    }
}

function renderVisionReviewTable() {
    const tbody = document.getElementById('tbody-vision-review');
    const summaryEl = document.getElementById('vision-review-summary');
    const toggleAllChk = document.getElementById('chk-vision-toggle-all');
    if (!tbody) return;

    const isTp = visionCaptureScope === 'third_party';
    document.querySelectorAll('#modal-vision-keybinds .vision-col-app').forEach(el => {
        el.classList.toggle('hidden', !isTp);
    });

    tbody.innerHTML = '';
    if (visionExtractedRows.length === 0) {
        tbody.innerHTML = `<tr><td colspan="${isTp ? 7 : 6}" style="text-align: center; color: var(--text-muted); padding: 20px;">No keybinds were detected in the screenshot. Click <strong>← Retake</strong> to try another window.</td></tr>`;
        if (summaryEl) summaryEl.textContent = '0 keybinds extracted';
        if (toggleAllChk) toggleAllChk.checked = false;
        return;
    }

    let countNew = 0;
    let countRemapped = 0;
    let countSynced = 0;
    visionExtractedRows.forEach(r => {
        if (r.merge_status === 'synced') countSynced += 1;
        else if (r.merge_status === 'remapped') countRemapped += 1;
        else countNew += 1;
    });
    if (summaryEl) {
        summaryEl.textContent = `${visionExtractedRows.length} extracted (${countNew} new, ${countRemapped} remapped, ${countSynced} already synced)`;
    }
    if (toggleAllChk) {
        toggleAllChk.checked = visionExtractedRows.length > 0 && visionExtractedRows.every(r => r.checked);
    }

    const prof = currentGamesData?.profiles?.[activeGameId];
    const apps = Array.isArray(prof?.companion_apps) ? prof.companion_apps : [];
    const appChoices = ['Global'];
    apps.forEach(a => {
        const label = String(a?.name || a?.id || '').trim();
        if (label && !appChoices.includes(label)) appChoices.push(label);
    });

    visionExtractedRows.forEach(row => {
        const tr = document.createElement('tr');

        let statusHtml = '<span class="badge-status badge-online" style="font-size: 0.68rem; padding: 2px 6px;">New</span>';
        if (row.merge_status === 'synced') {
            statusHtml = '<span class="badge-status badge-offline" style="font-size: 0.68rem; padding: 2px 6px;" title="Already exists with identical key">Already Synced</span>';
        } else if (row.merge_status === 'remapped') {
            const diffTxt = escapeGameHtml(row.diff_label || 'Updated');
            statusHtml = `<span class="badge-status" style="font-size: 0.68rem; padding: 2px 6px; background: rgba(245, 158, 11, 0.18); color: var(--accent-amber); border: 1px solid rgba(245, 158, 11, 0.35);" title="Updates existing binding in place">${diffTxt}</span>`;
        }

        const tdChk = document.createElement('td');
        const chk = document.createElement('input');
        chk.type = 'checkbox';
        chk.checked = Boolean(row.checked);
        chk.onchange = () => {
            row.checked = chk.checked;
            if (toggleAllChk) {
                toggleAllChk.checked = visionExtractedRows.every(r => r.checked);
            }
        };
        tdChk.appendChild(chk);

        const tdStatus = document.createElement('td');
        tdStatus.innerHTML = statusHtml;

        const tdPhrase = document.createElement('td');
        const inpPhrase = document.createElement('input');
        inpPhrase.type = 'text';
        inpPhrase.className = 'modal-input';
        inpPhrase.style.cssText = 'padding: 4px 7px; font-size: 0.78rem;';
        inpPhrase.value = row.voice_phrase;
        inpPhrase.oninput = () => { row.voice_phrase = inpPhrase.value; };
        tdPhrase.appendChild(inpPhrase);

        const tdApp = document.createElement('td');
        tdApp.className = `vision-col-app${isTp ? '' : ' hidden'}`;
        if (isTp) {
            const selApp = document.createElement('select');
            selApp.className = 'modal-input';
            selApp.style.cssText = 'padding: 4px 6px; font-size: 0.76rem;';
            appChoices.forEach(name => {
                const o = document.createElement('option');
                o.value = name;
                o.textContent = name;
                selApp.appendChild(o);
            });
            selApp.value = appChoices.includes(row.app) ? row.app : 'Global';
            selApp.onchange = () => { row.app = selApp.value; };
            tdApp.appendChild(selApp);
        }

        const tdMods = document.createElement('td');
        const inpMods = document.createElement('input');
        inpMods.type = 'text';
        inpMods.className = 'modal-input';
        inpMods.style.cssText = 'padding: 4px 7px; font-size: 0.78rem;';
        inpMods.placeholder = 'None';
        inpMods.value = row.modifiers;
        inpMods.oninput = () => { row.modifiers = inpMods.value; };
        tdMods.appendChild(inpMods);

        const tdKey = document.createElement('td');
        const inpKey = document.createElement('input');
        inpKey.type = 'text';
        inpKey.className = 'modal-input';
        inpKey.style.cssText = 'padding: 4px 7px; font-size: 0.78rem;';
        inpKey.value = row.key;
        inpKey.oninput = () => { row.key = inpKey.value; };
        tdKey.appendChild(inpKey);

        const tdDesc = document.createElement('td');
        const inpDesc = document.createElement('input');
        inpDesc.type = 'text';
        inpDesc.className = 'modal-input';
        inpDesc.style.cssText = 'padding: 4px 7px; font-size: 0.78rem;';
        inpDesc.value = row.description;
        inpDesc.oninput = () => { row.description = inpDesc.value; };
        tdDesc.appendChild(inpDesc);

        tr.appendChild(tdChk);
        tr.appendChild(tdStatus);
        tr.appendChild(tdPhrase);
        tr.appendChild(tdApp);
        tr.appendChild(tdMods);
        tr.appendChild(tdKey);
        tr.appendChild(tdDesc);
        tbody.appendChild(tr);
    });
}

function setVisionReviewAllChecked(checked) {
    visionExtractedRows.forEach(r => { r.checked = Boolean(checked); });
    renderVisionReviewTable();
}

function applyVisionDefaultApp(appName) {
    const clean = String(appName || 'Global').trim() || 'Global';
    visionExtractedRows.forEach(r => { r.app = clean; });
    renderVisionReviewTable();
}

async function importSelectedVisionKeybinds() {
    if (!activeGameId || !window.pywebview?.api?.import_vision_keybinds) return;
    const selected = visionExtractedRows
        .filter(r => r.checked && String(r.voice_phrase || '').trim() && String(r.key || '').trim())
        .map(r => ({
            voice_phrase: String(r.voice_phrase || '').trim(),
            modifiers: String(r.modifiers || '').split(',').map(s => s.trim()).filter(Boolean),
            key: String(r.key || '').trim(),
            description: String(r.description || '').trim(),
            existing_phrase: r.existing_phrase || '',
            app: r.app || 'Global',
        }));

    if (selected.length === 0) {
        alert('Select at least one keybind row to import.');
        return;
    }

    try {
        const res = await window.pywebview.api.import_vision_keybinds(activeGameId, visionCaptureScope, selected);
        if (res && res.success) {
            const prof = currentGamesData?.profiles?.[activeGameId];
            if (prof) {
                if (visionCaptureScope === 'third_party' && res.third_party_keybinds) {
                    prof.third_party_keybinds = res.third_party_keybinds;
                } else if (res.keybinds) {
                    prof.keybinds = res.keybinds;
                }
            }
            closeVisionKeybindsModal();
            renderActiveGameDetail();
            if (window.solenethUI?.showToast) {
                window.solenethUI.showToast(`Imported ${res.added || 0} new and updated ${res.updated || 0} keybind(s).`);
            }
        } else {
            alert((res && res.error) || 'Failed to import keybinds.');
        }
    } catch (err) {
        console.error("Failed importing vision keybinds:", err);
    }
}
