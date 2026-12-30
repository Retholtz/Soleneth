/**
 * Soleneth - Projects Workspace & NotebookLM Cloud Sync Controller
 * Manages local document repositories, drag-and-drop file ingestion, URL scraping,
 * token estimation badges, custom project instructions, and NotebookLM RAG sync.
 */

let currentProjectsData = { active_project: null, projects: {} };
let activeProjectId = null;
window.activeProjectId = null;
let instructionsSaveTimer = null;
let _projectsEventsBound = false;
let projDocViewerFilename = null;
let projDocViewerRawText = '';
let projDocViewerPreviewKind = 'text';
let projDocViewerRawHtml = '';
let projDocViewerSourceHtml = '';
let projDocViewerHtmlMode = 'preview';
let projDocViewerDarkMode = false;
let projDocViewerZoom = 'fit';
let _pendingFallbackUrl = '';

function hideImportUrlFallback() {
    _pendingFallbackUrl = '';
    const box = document.getElementById('import-url-fallback');
    const pastePanel = document.getElementById('import-url-paste-panel');
    const titleInput = document.getElementById('import-url-fallback-title');
    const textInput = document.getElementById('import-url-fallback-text');
    if (box) box.classList.add('hidden');
    if (pastePanel) pastePanel.classList.add('hidden');
    if (titleInput) titleInput.value = '';
    if (textInput) textInput.value = '';
}

function showImportUrlFallback(url, errorCode = '') {
    _pendingFallbackUrl = String(url || '').trim();
    const box = document.getElementById('import-url-fallback');
    const hint = document.getElementById('import-url-fallback-hint');
    const pastePanel = document.getElementById('import-url-paste-panel');
    const titleInput = document.getElementById('import-url-fallback-title');
    const textInput = document.getElementById('import-url-fallback-text');
    if (hint) {
        if (errorCode === 'bot_challenge') {
            hint.textContent = 'This site uses bot protection (e.g., Cloudflare). Save it manually instead:';
        } else if (errorCode === 'http_blocked') {
            hint.textContent = 'This site blocked automated fetching. Save it manually instead:';
        } else {
            hint.textContent = 'Could not fetch page automatically. Save it manually instead:';
        }
    }
    if (pastePanel) pastePanel.classList.add('hidden');
    if (titleInput) titleInput.value = '';
    if (textInput) textInput.value = '';
    if (box) box.classList.remove('hidden');
}

function setImportUrlStatus(msg, kind = '') {
    const statusEl = document.getElementById('import-url-status');
    if (!statusEl) return;
    const text = String(msg || '').trim();
    if (!text) {
        statusEl.textContent = '';
        statusEl.className = 'url-import-status hidden';
        return;
    }
    statusEl.textContent = text;
    statusEl.className = 'url-import-status' + (kind === 'error' ? ' is-error' : (kind === 'success' ? ' is-success' : ''));
}

function setActiveProjectId(pid) {
    activeProjectId = pid || null;
    window.activeProjectId = activeProjectId;
}

function escapeProjHtml(str) {
    return String(str == null ? '' : str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

async function loadProjectsUI() {
    initProjectsEvents();
    try {
        if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.get_projects_data) {
            return;
        }
        const data = await window.pywebview.api.get_projects_data();
        currentProjectsData = data || { active_project: null, projects: {} };
        setActiveProjectId(currentProjectsData.active_project);

        const projects = currentProjectsData.projects || {};
        const pids = Object.keys(projects);
        if ((!activeProjectId || !projects[activeProjectId]) && pids.length > 0) {
            setActiveProjectId(pids[0]);
        }

        renderProjectsSidebar();
        await renderActiveProjectWorkspace();
    } catch (err) {
        console.error("Failed loading projects UI:", err);
    }
}

function renderProjectsSidebar() {
    const listEl = document.getElementById('projects-list');
    if (!listEl) return;
    listEl.innerHTML = '';

    const projects = (currentProjectsData && currentProjectsData.projects) ? currentProjectsData.projects : {};
    const projectIds = Object.keys(projects).sort((a, b) => {
        const nameA = (projects[a]?.name || a).toLowerCase();
        const nameB = (projects[b]?.name || b).toLowerCase();
        return nameA.localeCompare(nameB, undefined, { numeric: true });
    });

    if (projectIds.length === 0) {
        listEl.innerHTML = `
            <div style="padding: 16px; color: var(--text-muted); font-size: 0.82rem; text-align: center;">
                No projects linked.<br>Click <strong>+ Add</strong> above to create a workspace.
            </div>
        `;
        return;
    }

    projectIds.forEach(pid => {
        const proj = projects[pid];
        const isSync = Boolean(proj.notebooklm && proj.notebooklm.sync_enabled);
        const item = document.createElement('div');
        item.className = `project-item game-item ${pid === activeProjectId ? 'active' : ''}`;
        item.dataset.projectId = pid;
        item.onclick = () => selectProject(pid);

        item.innerHTML = `
            <span class="project-item-name game-item-name">${escapeProjHtml(proj.name || pid)}</span>
            <span class="badge-status ${isSync ? 'badge-online' : 'badge-offline'}">
                ${isSync ? '⚡ CLOUD' : 'LOCAL'}
            </span>
        `;
        listEl.appendChild(item);
    });
}

async function selectProject(pid) {
    if (!pid || pid === activeProjectId) return;
    setActiveProjectId(pid);
    try {
        if (window.pywebview && window.pywebview.api) {
            await window.pywebview.api.set_active_project(pid);
        }
        currentProjectsData.active_project = pid;
    } catch (e) {
        console.error("Failed setting active project:", e);
    }
    renderProjectsSidebar();
    await renderActiveProjectWorkspace();
}

async function renderActiveProjectWorkspace() {
    hideImportUrlFallback();
    setImportUrlStatus('');
    const projects = (currentProjectsData && currentProjectsData.projects) ? currentProjectsData.projects : {};
    const proj = activeProjectId ? projects[activeProjectId] : null;

    const titleEl = document.getElementById('project-title');
    const syncCheckbox = document.getElementById('notebooklm-sync-checkbox');
    const syncHint = document.getElementById('cloud-sync-status-hint');
    const syncBtn = document.getElementById('btn-sync-project');
    const driveBtn = document.getElementById('btn-open-drive-folder');
    const deleteBtn = document.getElementById('delete-project-btn');
    const instInput = document.getElementById('project-instructions');
    const reasoningSel = document.getElementById('project-reasoning-mode');
    const maxStepsSel = document.getElementById('project-max-steps');
    const filesBody = document.getElementById('project-files-body');

    if (!proj) {
        if (titleEl) titleEl.textContent = 'Select a Project';
        if (syncCheckbox) { syncCheckbox.checked = false; syncCheckbox.disabled = true; }
        if (syncHint) { syncHint.textContent = ''; syncHint.className = 'cloud-sync-status-hint'; }
        if (syncBtn) syncBtn.disabled = true;
        if (driveBtn) driveBtn.disabled = true;
        if (deleteBtn) deleteBtn.disabled = true;
        if (instInput) { instInput.value = ''; instInput.disabled = true; }
        if (reasoningSel) { reasoningSel.value = 'auto'; reasoningSel.disabled = true; }
        if (maxStepsSel) { maxStepsSel.value = '12'; maxStepsSel.disabled = true; }
        if (filesBody) {
            filesBody.innerHTML = `
                <tr>
                    <td colspan="3" style="text-align: center; color: var(--text-muted); padding: 24px;">
                        Create or select a project on the left to manage documents, scrape web URLs, and enable Cloud Sync.
                    </td>
                </tr>
            `;
        }
        return;
    }

    const isSynced = Boolean(proj.notebooklm && proj.notebooklm.sync_enabled);
    const hasDriveFolder = Boolean(proj.notebooklm && proj.notebooklm.drive_folder);
    if (titleEl) titleEl.textContent = proj.name || activeProjectId;
    if (syncCheckbox) {
        syncCheckbox.disabled = false;
        syncCheckbox.checked = isSynced;
    }
    if (syncBtn) syncBtn.disabled = false;
    if (driveBtn) {
        driveBtn.disabled = false;
        if (proj.notebooklm && proj.notebooklm.drive_folder) {
            driveBtn.title = `Open synced Google Drive folder: ${proj.notebooklm.drive_folder}`;
        }
    }

    if (syncHint) {
        if (isSynced && hasDriveFolder) {
            syncHint.textContent = '• Synced to Google Drive';
            syncHint.className = 'cloud-sync-status-hint synced';
        } else if (isSynced) {
            syncHint.textContent = '• Enabled';
            syncHint.className = 'cloud-sync-status-hint synced';
        } else {
            syncHint.textContent = '';
            syncHint.className = 'cloud-sync-status-hint';
        }
    }
    if (deleteBtn) deleteBtn.disabled = false;
    if (instInput) {
        instInput.disabled = false;
        instInput.value = proj.custom_instructions || '';
    }
    if (reasoningSel) {
        reasoningSel.disabled = false;
        reasoningSel.value = proj.reasoning_mode || 'auto';
    }
    if (maxStepsSel) {
        maxStepsSel.disabled = false;
        const savedSteps = String(proj.max_steps || 12);
        const hasOpt = Array.from(maxStepsSel.options).some(o => o.value === savedSteps);
        maxStepsSel.value = hasOpt ? savedSteps : '12';
    }

    const chatHeading = document.getElementById('project-chat-heading');
    if (chatHeading) chatHeading.textContent = `💬 ${proj.name || activeProjectId} Conversation`;

    await loadProjectChatHistory(activeProjectId);
    await refreshProjectFilesList();
}

async function refreshProjectFilesList() {
    const filesBody = document.getElementById('project-files-body');
    if (!filesBody || !activeProjectId) return;

    try {
        const files = await window.pywebview.api.list_project_files(activeProjectId);
        filesBody.innerHTML = '';

        if (!files || files.length === 0) {
            filesBody.innerHTML = `
                <tr>
                    <td colspan="3" style="text-align: center; color: var(--text-muted); padding: 20px;">
                        No documents in this project yet. Drag & drop files above or import a Web URL.
                    </td>
                </tr>
            `;
            return;
        }

        files.forEach(file => {
            const tr = document.createElement('tr');
            const tokFormatted = Number(file.estimated_tokens || 0).toLocaleString();
            const isWeb = Boolean(file.source_url);

            // Document Name & Subtle Source Column
            const tdDoc = document.createElement('td');
            const docGroup = document.createElement('div');
            docGroup.className = 'doc-cell-group';

            const nameEl = document.createElement('span');
            nameEl.className = 'doc-clickable-name';
            nameEl.textContent = file.filename;

            const sourceSub = document.createElement('div');
            sourceSub.className = 'doc-source-sub';

            if (isWeb) {
                nameEl.title = `Click to open website in browser:\n${file.source_url}`;
                nameEl.onclick = () => handleOpenWebUrl(file.source_url);
                sourceSub.textContent = '🌐 Web URL';
                sourceSub.title = file.source_url;
            } else {
                nameEl.title = `Click to preview document (${file.filename})`;
                nameEl.onclick = () => handleOpenProjectFile(file.filename);
                if (file.source_type === 'agent_artifact') {
                    sourceSub.textContent = '🤖 Agent Artifact';
                } else if (file.source_type === 'google_drive') {
                    sourceSub.textContent = '☁️ Google Drive';
                } else {
                    sourceSub.textContent = '📄 Local Upload';
                }
            }

            docGroup.appendChild(nameEl);
            docGroup.appendChild(sourceSub);
            tdDoc.appendChild(docGroup);
            tr.appendChild(tdDoc);

            // Tokens Column
            const tdTokens = document.createElement('td');
            tdTokens.className = 'col-tokens';
            tdTokens.innerHTML = `<span class="badge-count">~${tokFormatted} tokens</span>`;
            tr.appendChild(tdTokens);

            // Actions Column
            const tdActions = document.createElement('td');
            tdActions.className = 'col-actions';
            const actGroup = document.createElement('div');
            actGroup.className = 'file-action-buttons';

            if (isWeb) {
                // Primary Action: Open website in default browser
                const webBtn = document.createElement('button');
                webBtn.type = 'button';
                webBtn.className = 'btn-action-sm btn-open-web';
                webBtn.innerHTML = `🌐 Web ↗`;
                webBtn.title = `Launch default browser and open site:\n${file.source_url}`;
                webBtn.onclick = () => handleOpenWebUrl(file.source_url);
                actGroup.appendChild(webBtn);

                // Secondary Action: View local docket file
                const docketBtn = document.createElement('button');
                docketBtn.type = 'button';
                docketBtn.className = 'btn-action-sm btn-open-file';
                docketBtn.innerHTML = `📄 Docket`;
                docketBtn.title = `View local markdown docket file`;
                docketBtn.onclick = () => handleOpenProjectFile(file.filename);
                actGroup.appendChild(docketBtn);
            } else {
                // Local Upload / Deliverable: View inside Soleneth in-app document viewer
                const openBtn = document.createElement('button');
                openBtn.type = 'button';
                openBtn.className = 'btn-action-sm btn-open-file';
                openBtn.innerHTML = `👁️ View`;
                openBtn.title = `Preview document inside Soleneth`;
                openBtn.onclick = () => handleOpenProjectFile(file.filename);
                actGroup.appendChild(openBtn);
            }

            // Delete Button
            const delBtn = document.createElement('button');
            delBtn.type = 'button';
            delBtn.className = 'btn-danger-sm';
            delBtn.innerHTML = `🗑️ Delete`;
            delBtn.title = `Delete file`;
            delBtn.onclick = () => handleDeleteProjectFile(file.filename);
            actGroup.appendChild(delBtn);

            tdActions.appendChild(actGroup);
            tr.appendChild(tdActions);

            filesBody.appendChild(tr);
        });
    } catch (e) {
        console.error("Failed listing project files:", e);
    }
}

function closeProjectDocViewerModal() {
    const modal = document.getElementById('modal-project-doc-viewer');
    if (modal) modal.classList.add('hidden');
    const pageEl = document.getElementById('projectDocPaperPage');
    if (pageEl) {
        pageEl.querySelectorAll('iframe').forEach((f) => {
            try { f.srcdoc = ''; } catch (_) {}
        });
        pageEl.innerHTML = '';
        pageEl.classList.remove('is-pdf-mode', 'is-image-mode', 'is-html-mode');
        if (pageEl.parentElement) pageEl.parentElement.classList.remove('is-pdf-mode', 'is-image-mode', 'is-html-mode');
    }
    const htmlModeBtn = document.getElementById('projDocHtmlModeBtn');
    if (htmlModeBtn) htmlModeBtn.classList.add('hidden');
    projDocViewerFilename = null;
    projDocViewerRawText = '';
    projDocViewerPreviewKind = 'text';
    projDocViewerRawHtml = '';
    projDocViewerSourceHtml = '';
    projDocViewerHtmlMode = 'preview';
}

function renderProjDocHtmlView() {
    const modal = document.getElementById('modal-project-doc-viewer');
    const pageEl = document.getElementById('projectDocPaperPage');
    const htmlModeBtn = document.getElementById('projDocHtmlModeBtn');
    const zoomGroup = modal ? modal.querySelector('.dossier-zoom-group') : null;
    const themeBtn = document.getElementById('projDocThemeBtn');
    const isHtml = projDocViewerPreviewKind === 'html';

    if (htmlModeBtn) {
        htmlModeBtn.classList.toggle('hidden', !isHtml);
        htmlModeBtn.textContent = projDocViewerHtmlMode === 'preview' ? '</> SOURCE' : '🌐 PREVIEW';
    }
    if (!pageEl || !isHtml) return;

    if (projDocViewerHtmlMode === 'preview') {
        pageEl.classList.add('is-html-mode');
        pageEl.classList.remove('fixed-page', 'dark-mode', 'is-pdf-mode', 'is-image-mode');
        pageEl.style.zoom = '1';
        if (pageEl.parentElement) {
            pageEl.parentElement.classList.add('is-html-mode');
            pageEl.parentElement.classList.remove('is-pdf-mode', 'is-image-mode');
        }
        if (zoomGroup) zoomGroup.style.display = 'none';
        if (themeBtn) themeBtn.style.display = 'none';

        pageEl.innerHTML = '';
        const shell = document.createElement('div');
        shell.className = 'doc-html-viewer-shell';
        const iframe = document.createElement('iframe');
        iframe.className = 'doc-html-iframe';
        iframe.setAttribute('sandbox', 'allow-scripts allow-forms allow-modals');
        iframe.referrerPolicy = 'no-referrer';
        iframe.title = projDocViewerFilename || 'HTML Preview';
        iframe.srcdoc = projDocViewerRawHtml;
        shell.appendChild(iframe);
        pageEl.appendChild(shell);
    } else {
        pageEl.classList.remove('is-html-mode');
        if (pageEl.parentElement) pageEl.parentElement.classList.remove('is-html-mode');
        if (zoomGroup) zoomGroup.style.display = '';
        if (themeBtn) themeBtn.style.display = '';
        pageEl.innerHTML = projDocViewerSourceHtml;
        applyProjDocViewerTheme();
        applyProjDocViewerZoom();
        syncProjDocPrintMount();
    }
}

function applyProjDocViewerZoom() {
    const pageEl = document.getElementById('projectDocPaperPage');
    if (!pageEl) return;
    if (projDocViewerZoom === 'fit') {
        pageEl.classList.remove('fixed-page');
        pageEl.style.zoom = '1';
    } else {
        pageEl.classList.add('fixed-page');
        pageEl.style.zoom = String(projDocViewerZoom);
    }
    const sel = document.getElementById('projDocZoomSelect');
    if (sel) sel.value = String(projDocViewerZoom);
}

function stepProjDocViewerZoom(delta) {
    const levels = ['0.75', '0.9', '1', '1.25', '1.5', '1.75', '2'];
    const cur = projDocViewerZoom === 'fit' ? '1' : String(projDocViewerZoom);
    let idx = levels.indexOf(cur);
    if (idx === -1) idx = 2;
    const nextIdx = Math.max(0, Math.min(levels.length - 1, idx + delta));
    projDocViewerZoom = levels[nextIdx];
    applyProjDocViewerZoom();
}

function applyProjDocViewerTheme() {
    const pageEl = document.getElementById('projectDocPaperPage');
    if (pageEl) pageEl.classList.toggle('dark-mode', Boolean(projDocViewerDarkMode));
    const btn = document.getElementById('projDocThemeBtn');
    if (btn) btn.innerText = projDocViewerDarkMode ? '☀️ PAPER' : '🌙 DARK';
}

function syncProjDocPrintMount() {
    const pageEl = document.getElementById('projectDocPaperPage');
    let mount = document.getElementById('dossierPrintMount');
    if (!mount) {
        mount = document.createElement('div');
        mount.id = 'dossierPrintMount';
        mount.className = 'dossier-print-mount';
        mount.setAttribute('aria-hidden', 'true');
        document.body.appendChild(mount);
    }
    mount.innerHTML = pageEl ? pageEl.innerHTML : '';
}

async function handleOpenProjectFile(filename) {
    if (!activeProjectId || !filename) return;
    const api = window.pywebview?.api;
    if (!api) return;

    // Primary path: In-app Document Preview Modal (prevents opening .md in external editors like VS Code)
    if (api.get_project_file_preview) {
        try {
            const res = await api.get_project_file_preview(activeProjectId, filename);
            if (!res || res.status !== 'success' || !res.document) {
                alert((res && res.message) || 'Could not preview document.');
                return;
            }
            const doc = res.document;
            projDocViewerFilename = doc.filename || filename;
            projDocViewerRawText = doc.content_markdown || doc.plain_text || '';
            projDocViewerPreviewKind = doc.preview_kind || 'text';
            projDocViewerRawHtml = doc.raw_html || '';
            projDocViewerSourceHtml = doc.source_html || doc.rendered_html || '';
            projDocViewerHtmlMode = 'preview';

            const modal = document.getElementById('modal-project-doc-viewer');
            const titleEl = document.getElementById('projDocViewerTitle');
            const metaEl = document.getElementById('projDocViewerMeta');
            const pageEl = document.getElementById('projectDocPaperPage');
            const copyRichBtn = document.getElementById('projDocCopyRichBtn');
            const copyRawBtn = document.getElementById('projDocCopyRawBtn');
            const htmlModeBtn = document.getElementById('projDocHtmlModeBtn');
            const zoomGroup = modal ? modal.querySelector('.dossier-zoom-group') : null;
            const themeBtn = document.getElementById('projDocThemeBtn');
            const printBtn = document.getElementById('projDocPrintBtn');
            const isPdf = (doc.preview_kind === 'pdf');
            const isImage = (doc.preview_kind === 'image');
            const isHtml = (doc.preview_kind === 'html');

            if (titleEl) titleEl.textContent = doc.title || doc.filename;
            if (metaEl) metaEl.textContent = doc.meta_summary || doc.filename;
            if (htmlModeBtn) htmlModeBtn.classList.toggle('hidden', !isHtml);
            if (zoomGroup) zoomGroup.style.display = (isPdf || isHtml) ? 'none' : '';
            if (themeBtn) themeBtn.style.display = (isPdf || isHtml) ? 'none' : '';
            if (printBtn) printBtn.style.display = isPdf ? 'none' : '';
            if (copyRichBtn) {
                copyRichBtn.textContent = doc.supports_rich_copy ? '📋 COPY FOR WORD/DOCS' : '📋 COPY TEXT';
                copyRichBtn.style.display = (!isImage && (!isPdf || Boolean(doc.plain_text))) ? '' : 'none';
            }
            if (copyRawBtn) {
                copyRawBtn.textContent = isHtml ? 'HTML' : 'MD';
                copyRawBtn.style.display = (!isPdf && !isImage && projDocViewerRawText) ? '' : 'none';
            }

            if (pageEl) {
                if (isHtml) {
                    renderProjDocHtmlView();
                } else {
                    pageEl.innerHTML = doc.rendered_html || '';
                    pageEl.classList.toggle('is-pdf-mode', isPdf);
                    pageEl.classList.toggle('is-image-mode', isImage);
                    pageEl.classList.remove('is-html-mode');
                    if (pageEl.parentElement) {
                        pageEl.parentElement.classList.toggle('is-pdf-mode', isPdf);
                        pageEl.parentElement.classList.toggle('is-image-mode', isImage);
                        pageEl.parentElement.classList.remove('is-html-mode');
                    }
                    if (isPdf) {
                        pageEl.classList.remove('fixed-page', 'dark-mode');
                        pageEl.style.zoom = '1';
                    } else if (isImage) {
                        projDocViewerZoom = 'fit';
                        applyProjDocViewerTheme();
                        applyProjDocViewerZoom();
                    } else {
                        pageEl.querySelectorAll('table').forEach(tbl => {
                            if (!tbl.parentElement || !tbl.parentElement.classList.contains('dossier-table-wrap')) {
                                const wrap = document.createElement('div');
                                wrap.className = 'dossier-table-wrap';
                                tbl.parentNode.insertBefore(wrap, tbl);
                                wrap.appendChild(tbl);
                            }
                        });
                        pageEl.querySelectorAll('.doc-xlsx-tab-btn').forEach(tabBtn => {
                            tabBtn.addEventListener('click', () => {
                                const idx = tabBtn.dataset.xlsxSheet;
                                pageEl.querySelectorAll('.doc-xlsx-tab-btn').forEach(b => b.classList.toggle('active', b.dataset.xlsxSheet === idx));
                                pageEl.querySelectorAll('.doc-xlsx-sheet').forEach(s => s.classList.toggle('active', s.dataset.sheetIdx === idx));
                                syncProjDocPrintMount();
                            });
                        });
                        const notesChk = pageEl.querySelector('#togglePptxNotesChk');
                        if (notesChk) {
                            notesChk.addEventListener('change', () => {
                                const hide = !notesChk.checked;
                                pageEl.querySelectorAll('.doc-pptx-notes').forEach(n => n.classList.toggle('hidden-notes', hide));
                                syncProjDocPrintMount();
                            });
                        }
                        applyProjDocViewerTheme();
                        applyProjDocViewerZoom();
                    }
                }
                syncProjDocPrintMount();
                const canvas = pageEl.parentElement;
                if (canvas) {
                    canvas.scrollTop = 0;
                    canvas.scrollLeft = 0;
                }
            }

            if (modal) modal.classList.remove('hidden');
            return;
        } catch (e) {
            console.error('Failed rendering in-app project preview:', e);
            alert('Failed to preview file: ' + e);
            return;
        }
    }

    // Legacy fallback if get_project_file_preview is unavailable
    if (api.open_project_file) {
        try {
            const res = await api.open_project_file(activeProjectId, filename);
            if (res && res.status === 'error') {
                alert(res.message || 'Could not open local document.');
            }
        } catch (e) {
            console.error('Failed opening project file:', e);
            alert('Failed to open file: ' + e);
        }
    }
}

async function handleUploadDocumentClick(e) {
    if (e) {
        e.preventDefault();
        e.stopPropagation();
    }
    if (!activeProjectId) {
        alert('Please create or select a project first.');
        return;
    }
    const api = window.pywebview?.api;
    if (api && api.pick_and_upload_project_files) {
        const uploadBtn = document.getElementById('btn-upload-project-doc');
        const origText = uploadBtn ? uploadBtn.textContent : '📤 Upload Document';
        if (uploadBtn) {
            uploadBtn.disabled = true;
            uploadBtn.textContent = '⏳ Selecting...';
        }
        try {
            const res = await api.pick_and_upload_project_files(activeProjectId);
            if (res && res.status === 'success' && res.count > 0) {
                await refreshProjectFilesList();
            } else if (res && res.status === 'error') {
                alert(res.message || 'Could not upload document.');
            }
        } catch (err) {
            console.error('Upload document picker failed:', err);
            alert('Upload error: ' + err);
        } finally {
            if (uploadBtn) {
                uploadBtn.disabled = false;
                uploadBtn.textContent = origText;
            }
        }
        return;
    }
    const fileInput = document.getElementById('file-upload-input');
    if (fileInput) fileInput.click();
}

async function handleSaveProjectReasoningMode() {
    if (!activeProjectId) return;
    const sel = document.getElementById('project-reasoning-mode');
    if (!sel || !window.pywebview?.api?.update_project) return;
    const mode = sel.value || 'auto';
    try {
        const res = await window.pywebview.api.update_project(
            activeProjectId,
            null,
            null,
            null,
            null,
            null,
            mode
        );
        if (res && res.status === 'success' && currentProjectsData.projects[activeProjectId]) {
            currentProjectsData.projects[activeProjectId].reasoning_mode = mode;
        }
    } catch (e) {
        console.error('Failed saving project reasoning mode:', e);
    }
}

async function handleSaveProjectMaxSteps() {
    if (!activeProjectId) return;
    const sel = document.getElementById('project-max-steps');
    if (!sel) return;
    const stepsVal = parseInt(sel.value, 10) || 12;

    // Immediately update any active Continue button label in the chat thread
    document.querySelectorAll('#projectChatHistory .proj-continue-btn').forEach(btn => {
        if (!btn.disabled) {
            btn.textContent = `▶ Continue (+${stepsVal} steps)`;
        }
    });

    if (!window.pywebview?.api?.update_project) return;
    try {
        const res = await window.pywebview.api.update_project(
            activeProjectId,
            null,
            null,
            null,
            null,
            null,
            null,
            stepsVal
        );
        if (res && res.status === 'success' && currentProjectsData.projects[activeProjectId]) {
            currentProjectsData.projects[activeProjectId].max_steps = stepsVal;
        }
    } catch (e) {
        console.error('Failed saving project max steps:', e);
    }
}

async function handleOpenWebUrl(url) {
    if (!url) return;
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.open_external_url) {
        window.open(url, '_blank');
        return;
    }
    try {
        const res = await window.pywebview.api.open_external_url(url);
        if (res && res.status === 'error') {
            alert(res.message || "Could not open URL.");
        }
    } catch (e) {
        console.error("Failed opening external URL:", e);
        window.open(url, '_blank');
    }
}

async function handleDeleteProjectFile(filename) {
    if (!activeProjectId || !filename) return;
    if (!confirm(`Are you sure you want to remove "${filename}" from this project?`)) {
        return;
    }
    try {
        await window.pywebview.api.delete_project_file(activeProjectId, filename);
        await refreshProjectFilesList();
    } catch (e) {
        console.error("Failed deleting project file:", e);
    }
}

async function handleUploadFiles(fileList) {
    if (!fileList || fileList.length === 0) return;

    if (!activeProjectId) {
        alert("Please create or select a project first.");
        return;
    }

    for (const file of Array.from(fileList)) {
        try {
            const base64Content = await new Promise((resolve, reject) => {
                const reader = new FileReader();
                reader.onload = () => {
                    const res = String(reader.result || '');
                    const base64 = res.includes(',') ? res.split(',')[1] : res;
                    resolve(base64);
                };
                reader.onerror = reject;
                reader.readAsDataURL(file);
            });

            await window.pywebview.api.upload_project_file(activeProjectId, file.name, base64Content);
        } catch (err) {
            console.error(`Failed uploading file ${file.name}:`, err);
        }
    }

    await refreshProjectFilesList();
}

async function handleImportProjectUrl() {
    const urlInput = document.getElementById('import-url-input');
    const importBtn = document.getElementById('import-url-btn');
    if (!urlInput) return;

    let url = urlInput.value.trim();
    if (!url) {
        urlInput.focus();
        setImportUrlStatus('Paste or type a web URL (e.g. https://...) first.', 'error');
        return;
    }

    if (!activeProjectId) {
        setImportUrlStatus('Please create or select a project first.', 'error');
        alert("Please create or select a project first.");
        return;
    }

    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.import_project_url) {
        setImportUrlStatus('Desktop bridge not ready yet. Please retry.', 'error');
        return;
    }

    if (!url.startsWith('http://') && !url.startsWith('https://')) {
        url = 'https://' + url;
    }

    const origText = importBtn ? importBtn.textContent : 'Import Web URL';
    if (importBtn) {
        importBtn.disabled = true;
        importBtn.textContent = 'Scraping...';
    }
    hideImportUrlFallback();
    setImportUrlStatus(`Importing web page (${url})…`);

    try {
        const res = await window.pywebview.api.import_project_url(activeProjectId, url);
        if (res && res.status === 'success') {
            urlInput.value = '';
            hideImportUrlFallback();
            const fname = (res.file && res.file.filename) || (res.metadata && res.metadata.filename) || 'web page';
            setImportUrlStatus(`Imported ${fname}`, 'success');
            await refreshProjectFilesList();
        } else {
            const errMsg = (res && res.message) || "Failed to import URL.";
            setImportUrlStatus(errMsg, 'error');
            if (res && res.fallback_available) {
                showImportUrlFallback(res.url || url, res.error_code || '');
            } else {
                alert(errMsg);
            }
        }
    } catch (e) {
        console.error("Failed importing project URL:", e);
        const errMsg = "Error importing URL: " + e;
        setImportUrlStatus(errMsg, 'error');
        alert(errMsg);
    } finally {
        if (importBtn) {
            importBtn.disabled = false;
            importBtn.textContent = origText;
        }
    }
}

async function handleSaveUrlFallback(includePastedText) {
    const urlInput = document.getElementById('import-url-input');
    const titleInput = document.getElementById('import-url-fallback-title');
    const textInput = document.getElementById('import-url-fallback-text');
    const linkOnlyBtn = document.getElementById('btn-save-url-link-only');
    const togglePasteBtn = document.getElementById('btn-toggle-url-paste');
    const savePastedBtn = document.getElementById('btn-save-url-pasted');

    let targetUrl = (_pendingFallbackUrl || (urlInput ? urlInput.value : '') || '').trim();
    if (!targetUrl) {
        setImportUrlStatus('No URL to save.', 'error');
        return;
    }
    if (!targetUrl.startsWith('http://') && !targetUrl.startsWith('https://')) {
        targetUrl = 'https://' + targetUrl;
    }
    if (!activeProjectId) {
        setImportUrlStatus('Please create or select a project first.', 'error');
        return;
    }
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.save_project_url_reference) {
        setImportUrlStatus('Desktop bridge not ready yet. Please retry.', 'error');
        return;
    }

    const titleVal = includePastedText && titleInput ? titleInput.value.trim() : '';
    const textVal = includePastedText && textInput ? textInput.value : '';

    if (linkOnlyBtn) linkOnlyBtn.disabled = true;
    if (togglePasteBtn) togglePasteBtn.disabled = true;
    if (savePastedBtn) savePastedBtn.disabled = true;
    setImportUrlStatus('Saving URL reference…');

    try {
        const res = await window.pywebview.api.save_project_url_reference(
            activeProjectId,
            targetUrl,
            titleVal,
            textVal
        );
        if (res && res.status === 'success') {
            if (urlInput) urlInput.value = '';
            hideImportUrlFallback();
            const fname = (res.file && res.file.filename) || (res.metadata && res.metadata.filename) || 'web_link.md';
            const label = res.mode === 'manual_text'
                ? `Saved URL with pasted text: ${fname}`
                : `Saved link reference: ${fname}`;
            setImportUrlStatus(label, 'success');
            await refreshProjectFilesList();
        } else {
            const errMsg = (res && res.message) || 'Failed to save URL reference.';
            setImportUrlStatus(errMsg, 'error');
        }
    } catch (e) {
        console.error('Failed saving URL fallback reference:', e);
        setImportUrlStatus('Error saving URL reference: ' + e, 'error');
    } finally {
        if (linkOnlyBtn) linkOnlyBtn.disabled = false;
        if (togglePasteBtn) togglePasteBtn.disabled = false;
        if (savePastedBtn) savePastedBtn.disabled = false;
    }
}

async function handleSaveProjectInstructions() {
    if (!activeProjectId) return;
    const instInput = document.getElementById('project-instructions');
    if (!instInput) return;
    const val = instInput.value;

    try {
        const res = await window.pywebview.api.update_project(
            activeProjectId,
            null,
            null,
            val,
            null,
            null
        );
        if (res && res.status === 'success' && currentProjectsData.projects[activeProjectId]) {
            currentProjectsData.projects[activeProjectId].custom_instructions = val;
        }
    } catch (e) {
        console.error("Failed saving project instructions:", e);
    }
}

async function handleToggleNotebookLMSync(checked) {
    if (!activeProjectId) return;
    const syncHint = document.getElementById('cloud-sync-status-hint');
    if (syncHint && checked) {
        syncHint.textContent = '• Syncing...';
        syncHint.className = 'cloud-sync-status-hint syncing';
    }
    try {
        const res = await window.pywebview.api.update_project(
            activeProjectId,
            null,
            null,
            null,
            Boolean(checked),
            null
        );
        if (res && res.status === 'success' && res.project) {
            currentProjectsData.projects[activeProjectId] = res.project;
            renderProjectsSidebar();
            await renderActiveProjectWorkspace();
        }
    } catch (e) {
        console.error("Failed toggling Cloud Sync:", e);
    }
}

async function handleManualSyncProject() {
    if (!activeProjectId || !window.pywebview || !window.pywebview.api) return;
    const syncBtn = document.getElementById('btn-sync-project');
    const syncHint = document.getElementById('cloud-sync-status-hint');
    const origText = syncBtn ? syncBtn.textContent : '🔄 Sync';
    if (syncBtn) {
        syncBtn.disabled = true;
        syncBtn.textContent = '⏳ Syncing...';
    }
    if (syncHint) {
        syncHint.textContent = '• Syncing Google Drive & Cloud...';
        syncHint.className = 'cloud-sync-status-hint syncing';
    }
    try {
        const res = await window.pywebview.api.sync_project(activeProjectId);
        if (res && res.status === 'success') {
            if (res.project) {
                currentProjectsData.projects[activeProjectId] = res.project;
            }
            renderProjectsSidebar();
            await renderActiveProjectWorkspace();
        }
    } catch (e) {
        console.error("Failed syncing project:", e);
    } finally {
        if (syncBtn) {
            syncBtn.disabled = false;
            syncBtn.textContent = origText;
        }
    }
}

async function handleOpenDriveFolder() {
    if (!activeProjectId || !window.pywebview || !window.pywebview.api) return;
    try {
        await window.pywebview.api.open_project_drive_folder(activeProjectId);
    } catch (e) {
        console.error("Failed opening project Drive folder:", e);
    }
}

async function handleOpenNotebookLM() {
    if (!window.pywebview || !window.pywebview.api) return;
    try {
        await window.pywebview.api.open_project_notebooklm(activeProjectId);
    } catch (e) {
        console.error("Failed opening NotebookLM:", e);
    }
}

function openAddProjectModal() {
    const modal = document.getElementById('modal-add-project');
    if (modal) {
        const nameIn = document.getElementById('input-add-project-name');
        const descIn = document.getElementById('input-add-project-desc');
        const instIn = document.getElementById('input-add-project-inst');
        if (nameIn) nameIn.value = '';
        if (descIn) descIn.value = '';
        if (instIn) instIn.value = '';
        modal.classList.remove('hidden');
        if (nameIn) nameIn.focus();
        return;
    }

    const name = prompt("Enter Project Name:");
    if (!name || !name.trim()) return;
    createNewProject(name.trim(), "", "");
}

function closeAddProjectModal() {
    const modal = document.getElementById('modal-add-project');
    if (modal) modal.classList.add('hidden');
}

async function createNewProject(name, description, instructions) {
    const cleanId = name.toLowerCase().trim().replace(/[^a-z0-9_-]/g, '_');
    try {
        const res = await window.pywebview.api.create_project(cleanId, name, description || '', instructions || '');
        if (res && res.status === 'success') {
            closeAddProjectModal();
            await loadProjectsUI();
        } else {
            alert((res && res.message) || "Failed creating project.");
        }
    } catch (e) {
        console.error("Failed creating project:", e);
    }
}

async function handleDeleteActiveProject() {
    if (!activeProjectId) return;
    const proj = currentProjectsData?.projects?.[activeProjectId];
    const name = proj?.name || activeProjectId;
    if (!confirm(`Delete project "${name}" and all its local documents?`)) return;

    try {
        const res = await window.pywebview.api.delete_project(activeProjectId);
        if (res && res.status === 'success') {
            setActiveProjectId(res.active_project || null);
            await loadProjectsUI();
        }
    } catch (e) {
        console.error("Failed deleting project:", e);
    }
}

function initProjectsEvents() {
    if (_projectsEventsBound) return;
    _projectsEventsBound = true;
    const addBtn = document.getElementById('add-project-btn');
    if (addBtn) addBtn.onclick = openAddProjectModal;

    const closeAddModalBtn = document.getElementById('btn-close-add-project-modal');
    if (closeAddModalBtn) closeAddModalBtn.onclick = closeAddProjectModal;

    const cancelAddBtn = document.getElementById('btn-cancel-add-project');
    if (cancelAddBtn) cancelAddBtn.onclick = closeAddProjectModal;

    const confirmAddBtn = document.getElementById('btn-confirm-add-project');
    if (confirmAddBtn) {
        confirmAddBtn.onclick = () => {
            const name = (document.getElementById('input-add-project-name')?.value || '').trim();
            const desc = (document.getElementById('input-add-project-desc')?.value || '').trim();
            const inst = (document.getElementById('input-add-project-inst')?.value || '').trim();
            if (!name) {
                alert("Project Name is required.");
                return;
            }
            createNewProject(name, desc, inst);
        };
    }

    const delBtn = document.getElementById('delete-project-btn');
    if (delBtn) delBtn.onclick = handleDeleteActiveProject;

    const syncCheck = document.getElementById('notebooklm-sync-checkbox');
    if (syncCheck) {
        syncCheck.onchange = (e) => handleToggleNotebookLMSync(e.target.checked);
    }

    const syncNowBtn = document.getElementById('btn-sync-project');
    if (syncNowBtn) syncNowBtn.onclick = handleManualSyncProject;

    const openDriveBtn = document.getElementById('btn-open-drive-folder');
    if (openDriveBtn) openDriveBtn.onclick = handleOpenDriveFolder;

    const instTextarea = document.getElementById('project-instructions');
    if (instTextarea) {
        instTextarea.addEventListener('input', () => {
            if (instructionsSaveTimer) clearTimeout(instructionsSaveTimer);
            instructionsSaveTimer = setTimeout(handleSaveProjectInstructions, 600);
        });
        instTextarea.addEventListener('blur', handleSaveProjectInstructions);
    }

    const uploadDocBtn = document.getElementById('btn-upload-project-doc');
    if (uploadDocBtn) {
        uploadDocBtn.onclick = handleUploadDocumentClick;
    }

    const reasoningSel = document.getElementById('project-reasoning-mode');
    if (reasoningSel) {
        reasoningSel.onchange = handleSaveProjectReasoningMode;
    }

    const maxStepsSel = document.getElementById('project-max-steps');
    if (maxStepsSel) {
        maxStepsSel.onchange = handleSaveProjectMaxSteps;
    }

    // In-App Project Document Viewer Modal Controls
    const docModal = document.getElementById('modal-project-doc-viewer');
    const docCloseBtn = document.getElementById('projDocCloseBtn');
    if (docCloseBtn) docCloseBtn.onclick = closeProjectDocViewerModal;
    if (docModal) {
        docModal.addEventListener('click', (e) => {
            if (e.target === docModal) closeProjectDocViewerModal();
        });
    }
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && docModal && !docModal.classList.contains('hidden')) {
            closeProjectDocViewerModal();
        }
    });
    const docZoomSel = document.getElementById('projDocZoomSelect');
    if (docZoomSel) {
        docZoomSel.onchange = (e) => {
            projDocViewerZoom = e.target.value || 'fit';
            applyProjDocViewerZoom();
        };
    }
    const docZoomOut = document.getElementById('projDocZoomOutBtn');
    if (docZoomOut) docZoomOut.onclick = () => stepProjDocViewerZoom(-1);
    const docZoomIn = document.getElementById('projDocZoomInBtn');
    if (docZoomIn) docZoomIn.onclick = () => stepProjDocViewerZoom(1);
    const docThemeBtn = document.getElementById('projDocThemeBtn');
    if (docThemeBtn) {
        docThemeBtn.onclick = () => {
            projDocViewerDarkMode = !projDocViewerDarkMode;
            applyProjDocViewerTheme();
        };
    }
    const docCopyRichBtn = document.getElementById('projDocCopyRichBtn');
    if (docCopyRichBtn) {
        docCopyRichBtn.onclick = async () => {
            if (!activeProjectId || !projDocViewerFilename) return;
            const orig = docCopyRichBtn.textContent;
            try {
                if (window.pywebview?.api?.copy_project_file_rich_html) {
                    const res = await window.pywebview.api.copy_project_file_rich_html(activeProjectId, projDocViewerFilename);
                    if (res && res.success) {
                        docCopyRichBtn.textContent = '✓ COPIED!';
                        setTimeout(() => { docCopyRichBtn.textContent = orig; }, 1600);
                    }
                } else if (projDocViewerRawText) {
                    await navigator.clipboard.writeText(projDocViewerRawText);
                    docCopyRichBtn.textContent = '✓ COPIED!';
                    setTimeout(() => { docCopyRichBtn.textContent = orig; }, 1600);
                }
            } catch (err) {
                console.error('Copy rich failed:', err);
            }
        };
    }
    const docCopyRawBtn = document.getElementById('projDocCopyRawBtn');
    if (docCopyRawBtn) {
        docCopyRawBtn.onclick = async () => {
            if (!projDocViewerRawText) return;
            const orig = docCopyRawBtn.textContent;
            try {
                await navigator.clipboard.writeText(projDocViewerRawText);
                docCopyRawBtn.textContent = '✓';
                setTimeout(() => { docCopyRawBtn.textContent = orig; }, 1500);
            } catch (err) {
                console.error('Copy raw failed:', err);
            }
        };
    }
    const docOpenExtBtn = document.getElementById('projDocOpenExtBtn');
    if (docOpenExtBtn) {
        docOpenExtBtn.onclick = async () => {
            if (!activeProjectId || !projDocViewerFilename || !window.pywebview?.api?.open_project_file) return;
            try {
                const res = await window.pywebview.api.open_project_file(activeProjectId, projDocViewerFilename);
                if (res && res.status === 'error') alert(res.message || 'Could not open external app.');
            } catch (err) {
                alert('Failed opening external file: ' + err);
            }
        };
    }
    const docHtmlModeBtn = document.getElementById('projDocHtmlModeBtn');
    if (docHtmlModeBtn) {
        docHtmlModeBtn.onclick = () => {
            if (projDocViewerPreviewKind !== 'html') return;
            projDocViewerHtmlMode = projDocViewerHtmlMode === 'preview' ? 'source' : 'preview';
            renderProjDocHtmlView();
        };
    }
    const docPrintBtn = document.getElementById('projDocPrintBtn');
    if (docPrintBtn) {
        docPrintBtn.onclick = () => {
            if (projDocViewerPreviewKind === 'html' && projDocViewerHtmlMode === 'preview') {
                const frame = document.querySelector('#projectDocPaperPage .doc-html-iframe');
                if (frame && frame.contentWindow) {
                    try {
                        frame.contentWindow.print();
                        return;
                    } catch (_) {}
                }
            }
            syncProjDocPrintMount();
            setTimeout(() => window.print(), 60);
        };
    }

    const dropzone = document.getElementById('file-dropzone');
    const fileInput = document.getElementById('file-upload-input');
    if (dropzone && fileInput) {
        dropzone.onclick = (e) => {
            if (e.target !== fileInput && !e.target.closest('#btn-upload-project-doc')) {
                fileInput.click();
            }
        };
        fileInput.onchange = (e) => {
            if (e.target.files && e.target.files.length > 0) {
                handleUploadFiles(e.target.files);
                fileInput.value = '';
            }
        };
        dropzone.addEventListener('dragover', (e) => {
            e.preventDefault();
            dropzone.classList.add('drag-over');
        });
        dropzone.addEventListener('dragleave', () => {
            dropzone.classList.remove('drag-over');
        });
        dropzone.addEventListener('drop', (e) => {
            e.preventDefault();
            dropzone.classList.remove('drag-over');
            if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
                handleUploadFiles(e.dataTransfer.files);
            }
        });
    }

    const importUrlBtn = document.getElementById('import-url-btn');
    if (importUrlBtn) importUrlBtn.onclick = handleImportProjectUrl;

    const importUrlInput = document.getElementById('import-url-input');
    if (importUrlInput) {
        importUrlInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                handleImportProjectUrl();
            }
        });
    }

    const saveUrlLinkOnlyBtn = document.getElementById('btn-save-url-link-only');
    if (saveUrlLinkOnlyBtn) {
        saveUrlLinkOnlyBtn.onclick = () => handleSaveUrlFallback(false);
    }

    const toggleUrlPasteBtn = document.getElementById('btn-toggle-url-paste');
    if (toggleUrlPasteBtn) {
        toggleUrlPasteBtn.onclick = () => {
            const pastePanel = document.getElementById('import-url-paste-panel');
            if (!pastePanel) return;
            const willOpen = pastePanel.classList.contains('hidden');
            pastePanel.classList.toggle('hidden', !willOpen);
            if (willOpen) {
                const textInput = document.getElementById('import-url-fallback-text');
                if (textInput) textInput.focus();
            }
        };
    }

    const cancelUrlPasteBtn = document.getElementById('btn-cancel-url-paste');
    if (cancelUrlPasteBtn) {
        cancelUrlPasteBtn.onclick = () => {
            const pastePanel = document.getElementById('import-url-paste-panel');
            if (pastePanel) pastePanel.classList.add('hidden');
        };
    }

    const saveUrlPastedBtn = document.getElementById('btn-save-url-pasted');
    if (saveUrlPastedBtn) {
        saveUrlPastedBtn.onclick = () => handleSaveUrlFallback(true);
    }

    const dismissUrlFallbackBtn = document.getElementById('btn-dismiss-url-fallback');
    if (dismissUrlFallbackBtn) {
        dismissUrlFallbackBtn.onclick = hideImportUrlFallback;
    }

    initProjectChatUI();
}

async function sendProjectChatText(text) {
    const cleanText = String(text || '').trim();
    if (!cleanText || !activeProjectId) return;

    const webSearch = Boolean(document.getElementById('project-web-search-toggle')?.checked);
    const reasoningMode = document.getElementById('project-reasoning-mode')?.value || 'auto';
    const maxSteps = parseInt(document.getElementById('project-max-steps')?.value || '12', 10) || 12;

    try {
        if (window.pywebview && window.pywebview.api) {
            if (window.pywebview.api.send_workspace_message) {
                await window.pywebview.api.send_workspace_message(
                    'project',
                    activeProjectId,
                    cleanText,
                    webSearch,
                    reasoningMode,
                    maxSteps
                );
            } else if (window.pywebview.api.send_chat_message) {
                await window.pywebview.api.send_chat_message(cleanText);
            }
        }
    } catch (err) {
        renderProjectChatBubble({ type: 'error', content: `Failed to send: ${err}` });
    }
}

function renderProjectChatBubble(item) {
    const container = document.getElementById('projectChatHistory');
    if (!container) return;

    const isAssistant = (item.type === 'assistant' || item.role === 'model');
    if (item.type === 'user' || isAssistant) {
        container.querySelectorAll('.proj-continue-bar').forEach(el => el.remove());
    }

    const bubble = document.createElement('div');
    const safeType = String(item.type || 'system').replace(/[^a-zA-Z0-9_-]/g, '');
    bubble.className = 'chat-bubble ' + safeType;

    const timeStr = item.timestamp 
        ? new Date(item.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
        : new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });

    let senderLabel = 'SYSTEM';
    if (item.type === 'user') {
        senderLabel = item.source === 'voice' ? 'USER [VOICE]' : 'USER [TEXT]';
    } else if (isAssistant) {
        senderLabel = (item.agent_name || 'SOLENETH').toUpperCase();
    } else if (item.type === 'tool') {
        senderLabel = item.name || 'PROJECT TOOL';
    } else if (item.type === 'error') {
        senderLabel = 'ERROR';
    }

    const escape = (str) => {
        const div = document.createElement('div');
        div.innerText = str || '';
        return div.innerHTML;
    };

    const formatAssistantMd = (raw) => {
        let s = escape(raw);
        // Headings
        s = s.replace(/^###\s+(.+)$/gm, '<h4 class="proj-md-h">$1</h4>');
        s = s.replace(/^##\s+(.+)$/gm, '<h3 class="proj-md-h">$1</h3>');
        s = s.replace(/^#\s+(.+)$/gm, '<h3 class="proj-md-h">$1</h3>');
        // Bold & inline code & markdown links (http/https only)
        s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
        s = s.replace(/`([^`\n]+)`/g, '<code class="proj-md-code">$1</code>');
        s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer" class="proj-md-link">$1</a>');
        // Bullets
        s = s.replace(/^\s*[-*]\s+(.+)$/gm, '<div class="proj-md-li">• $1</div>');
        return s;
    };

    const bodyHtml = isAssistant
        ? formatAssistantMd(item.content)
        : escape(item.content);

    const imgCardHtml = (typeof window.buildChatImageCardHtml === 'function')
        ? window.buildChatImageCardHtml(item)
        : '';
    const textHtml = (imgCardHtml && item.image_caption && item.content === item.image_caption)
        ? ''
        : `<div class="bubble-body">${bodyHtml}</div>`;

    bubble.innerHTML = `
        <div class="bubble-meta">
            <span class="sender-tag ${safeType}">${escape(senderLabel)}</span>
            <span class="timestamp">${escape(timeStr)}</span>
        </div>
        ${textHtml}
        ${imgCardHtml}
    `;
    if (imgCardHtml && typeof window.bindChatImageCardEvents === 'function') {
        window.bindChatImageCardEvents(bubble, item);
    }

    const hitStepLimit = isAssistant && (
        Boolean(item.hit_max_iterations) ||
        String(item.content || '').startsWith('Project reasoning reached its maximum step limit (')
    );
    if (hitStepLimit) {
        const curSteps = parseInt(
            document.getElementById('project-max-steps')?.value || String(item.max_steps || 12),
            10
        ) || 12;
        const bar = document.createElement('div');
        bar.className = 'proj-continue-bar';
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'cyber-btn btn-primary-sm proj-continue-btn';
        btn.textContent = `▶ Continue (+${curSteps} steps)`;
        btn.title = 'Resume from the checkpoint above using the selected step budget';
        btn.onclick = async () => {
            if (btn.disabled) return;
            btn.disabled = true;
            btn.textContent = 'Continuing…';
            await sendProjectChatText(
                'Continue from the checkpoint above. Do not redo already completed edits; finish the remaining work and summarize what was completed.'
            );
        };
        bar.appendChild(btn);
        bubble.appendChild(bar);
    }

    container.appendChild(bubble);
    container.scrollTop = container.scrollHeight;
}
window.renderProjectChatBubble = renderProjectChatBubble;

async function loadProjectChatHistory(pid) {
    const container = document.getElementById('projectChatHistory');
    if (!container) return;
    container.innerHTML = '';

    if (!pid) {
        container.innerHTML = `<div class="chat-bubble system"><div class="bubble-body">Select a project to start an isolated conversation.</div></div>`;
        return;
    }

    try {
        if (window.pywebview && window.pywebview.api && window.pywebview.api.get_workspace_history) {
            const res = await window.pywebview.api.get_workspace_history('project', pid);
            if (res && res.history && res.history.length > 0) {
                res.history.forEach(t => renderProjectChatBubble(t));
                return;
            }
        }
    } catch (e) {
        console.error('Failed to load project chat history:', e);
    }

    // Default system welcome bubble
    renderProjectChatBubble({
        type: 'system',
        content: `Project workspace active. Conversations and voice turns here are strictly isolated to this project. Ask questions about your uploaded documents, search the knowledge base, or request summaries.`
    });
}
window.loadProjectChatHistory = loadProjectChatHistory;

function initProjectChatUI() {
    // View Switcher Tabs
    const viewTabs = document.querySelectorAll('#project-view-tabs .view-tab-btn');
    const wsBody = document.getElementById('project-workspace-body');
    viewTabs.forEach(btn => {
        btn.onclick = () => {
            viewTabs.forEach(b => b.classList.remove('active'));
            btn.classList.add('active');
            const view = btn.dataset.view || 'split';
            if (wsBody) {
                wsBody.classList.remove('view-split', 'view-chat', 'view-docs');
                wsBody.classList.add(`view-${view}`);
            }
        };
    });

    // In-Panel Chat Form
    const chatForm = document.getElementById('projectChatForm');
    const chatInput = document.getElementById('projectChatInput');
    if (chatForm && chatInput) {
        chatInput.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') {
                if (window.SolenethSpellcheck && window.SolenethSpellcheck.isOpen && window.SolenethSpellcheck.isOpen()) {
                    return;
                }
                chatInput.blur();
                if (window.pywebview?.api?.set_input_focused) {
                    window.pywebview.api.set_input_focused(false);
                }
            } else if (e.key === 'Enter' && !e.shiftKey && !e.ctrlKey && !e.altKey && !e.metaKey && !e.isComposing) {
                e.preventDefault();
                chatForm.dispatchEvent(new Event('submit', { cancelable: true }));
            }
        });
        chatForm.onsubmit = async (e) => {
            e.preventDefault();
            const text = chatInput.value.trim();
            if (!text || !activeProjectId) return;
            chatInput.value = '';
            chatInput.blur();
            if (window.pywebview?.api?.set_input_focused) {
                window.pywebview.api.set_input_focused(false);
            }

            await sendProjectChatText(text);
        };
    }

    // Quick Chips
    document.querySelectorAll('.proj-chip').forEach(chip => {
        chip.onclick = () => {
            const prompt = chip.dataset.prompt;
            if (chatInput && prompt) {
                chatInput.value = prompt;
                if (chatForm) chatForm.dispatchEvent(new Event('submit', { cancelable: true }));
            }
        };
    });

    // Reset Memory Button
    const resetBtn = document.getElementById('btn-reset-project-chat');
    if (resetBtn) {
        resetBtn.onclick = async () => {
            if (!activeProjectId) return;
            if (!confirm('Reset active AI turn memory for this project?')) return;
            try {
                if (window.pywebview && window.pywebview.api && window.pywebview.api.clear_workspace_history) {
                    await window.pywebview.api.clear_workspace_history('project', activeProjectId);
                }
                const container = document.getElementById('projectChatHistory');
                if (container) container.innerHTML = '';
                renderProjectChatBubble({
                    type: 'system',
                    content: '✨ Project conversation memory reset. Starting a fresh turn.'
                });
            } catch (err) {
                console.error('Error resetting project chat:', err);
            }
        };
    }

    // Clear Chat Transcript Button
    const clearBtn = document.getElementById('btn-clear-project-chat');
    if (clearBtn) {
        clearBtn.onclick = async () => {
            if (!activeProjectId) return;
            if (!confirm('Clear all conversation messages for this project?')) return;
            try {
                if (window.pywebview && window.pywebview.api && window.pywebview.api.clear_workspace_history) {
                    await window.pywebview.api.clear_workspace_history('project', activeProjectId);
                }
                const container = document.getElementById('projectChatHistory');
                if (container) container.innerHTML = '';
                renderProjectChatBubble({
                    type: 'system',
                    content: 'Transcript cleared.'
                });
            } catch (err) {
                console.error('Error clearing project chat transcript:', err);
            }
        };
    }
}

window.refreshProjectFilesList = refreshProjectFilesList;

if (document.readyState !== 'loading') {
    initProjectsEvents();
} else {
    document.addEventListener('DOMContentLoaded', () => {
        initProjectsEvents();
    });
}

window.addEventListener('pywebviewready', () => {
    loadProjectsUI();
});

