(function() {
    'use strict';

    // Typewriter rendering was previously a fixed 3-chars-per-8ms interval that
    // re-parsed the entire markdown on every tick — smooth for short answers,
    // but increasingly janky as responses grew. We now drive rendering with
    // requestAnimationFrame and throttle full markdown re-parses, so output
    // keeps pace with the real token stream instead of an artificial speed cap.
    const RENDER_MIN_INTERVAL = 16; // ms between full markdown re-parses (≈60fps ceiling)
    // Typewriter pacing: how many chars to reveal per second. Short answers are
    // drained so we "type them out" at a human-ish rate; long answers keep pace
    // with the incoming token stream (pacing only acts as a ceiling, never a
    // throttle — if the data races ahead, we skip straight to it).
    const TYPING_CHARS_PER_SEC = 60;  // base reveal rate for short text
    const TYPING_CATCHUP_THRESHOLD = 1200;  // chars: above this, follow stream directly
    const WS_STORE_KEY = 'chiyuki.activeSession';
    const WS_COLLAPSE_KEY = 'chiyuki.collapsedWorkspaces';
    const RECENTS_KEY = 'chiyuki.recentWorkspaces';

    // i18n support
    const _i18nData = (typeof window !== 'undefined' && window.CHIYUKI_I18N) || {};
    function t(key, defaults) {
        return _i18nData[key] || defaults || key;
    }

    const socket = io({ transports: ['websocket', 'polling'] });
    let currentSessionId = null;
    let isProcessing = false;
    let currentAiMsg = null;
    let currentAnswerBubble = null;
    let currentThinkingBlock = null;
    let currentThinkingContent = null;
    let currentStreamingEl = null;
    let thinkingStartTime = 0;
    let accumulatedThinkingTime = 0;
    let panelBlockEntries = [];

    let pendingAnswerText = '';
    let displayedAnswerLength = 0;
    let typewriterTimer = null;
    let typewriterRafId = null;
    let lastRenderTs = 0;
    let typewriterRunning = false;
    let toolCallsFired = false;

    // --- workspace state -----------------------------------------------------
    let workspaces = [];           // workspace summaries from the server
    let sessions = [];             // session summaries from the server
    let currentWorkspaceId = null; // workspace owning the active session
    let defaultWorkspaceId = null;
    let pendingWorkspaceId = null; // workspace the next new session should use
    let collapsedWorkspaces = loadCollapsed();
    let pickerTarget = { mode: 'create', workspaceId: null };
    let pickerPath = null;
    let homeDir = null;

    const $ = (sel) => document.querySelector(sel);
    const $$ = (sel) => document.querySelectorAll(sel);

    const chatMessages = $('#chatMessages');
    const sessionList = $('#sessionList');
    const messageInput = $('#messageInput');
    const btnSend = $('#btnSend');
    const btnNewSession = $('#btnNewSession');
    const btnToggleSidebar = $('#btnToggleSidebar');
    const btnClearHistory = $('#btnClearHistory');
    const currentSessionName = $('#currentSessionName');
    const sidebar = $('#sidebar');
    const thinkingPanel = $('#thinkingPanel');
    const thinkingPanelBody = $('#thinkingPanelBody');
    const btnCloseThinkingPanel = $('#btnCloseThinkingPanel');
    const btnAttach = $('#btnAttach');
    const fileInput = $('#fileInput');
    const attachmentsBar = $('#attachmentsBar');
    const uploadProgress = $('#uploadProgress');
    const uploadProgressFill = $('#uploadProgressFill');
    let pendingFiles = [];

    marked.setOptions({
        highlight: function(code, lang) {
            if (lang && hljs.getLanguage(lang)) {
                return hljs.highlight(code, { language: lang }).value;
            }
            return hljs.highlightAuto(code).value;
        },
        breaks: true,
        gfm: true,
    });

    function getConfig() {
        return (typeof window !== 'undefined' && window.CHIYUKI_CONFIG) || {};
    }

    function getAvatarConfig(role) {
        var cfg = getConfig();
        var avatar = cfg.avatar && cfg.avatar[role];
        return avatar || { type: 'text', value: role === 'ai' ? 'AI' : 'U' };
    }

    function renderAvatar(el, role) {
        var cfg = getAvatarConfig(role);
        if (cfg.type === 'image') {
            el.classList.add('avatar-image');
            el.innerHTML = '<img src="' + cfg.value + '" alt="' + role + '">';
        } else {
            el.classList.remove('avatar-image');
            el.textContent = cfg.value;
        }
    }

    function buildIconHtml() {
        var cfg = getConfig();
        var icon = cfg.welcome && cfg.welcome.icon;
        if (!icon) return '<span class="welcome-emoji">✨</span>';
        if (icon.type === 'emoji') return '<span class="welcome-emoji">' + icon.value + '</span>';
        if (icon.type === 'image') return '<img class="welcome-image" src="' + icon.value + '" alt="Welcome">';
        if (icon.type === 'svg') return icon.value;
        return '<span class="welcome-emoji">✨</span>';
    }

    function getWelcomeHtml() {
        var title = t('welcome_title', 'Welcome to Chiyuki');
        var desc = t('welcome_desc', 'Ask anything and watch the AI think in real-time');
        var ws = getWorkspace(currentWorkspaceId) || getWorkspace(pendingWorkspaceId);
        var chip = '';
        if (ws) {
            chip = '<button class="workspace-chip workspace-chip-hero" data-open-workspace-picker="1">' +
                '<svg class="workspace-chip-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">' +
                '<path d="M22 19a2 2 0 01-2 2H4a2 2 0 01-2-2V5a2 2 0 012-2h5l2 3h9a2 2 0 012 2z"></path></svg>' +
                '<span class="workspace-chip-label">' + escapeHtml(ws.name) + '</span>' +
                '<span class="workspace-chip-path">' + escapeHtml(abbreviateHome(ws.path)) + '</span>' +
                '<svg class="workspace-chip-chevron" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">' +
                '<polyline points="6 9 12 15 18 9"></polyline></svg></button>';
        }
        return '<div class="welcome-screen">' +
            '<div class="welcome-icon">' + buildIconHtml() + '</div>' +
            '<h3>' + title + '</h3><p>' + desc + '</p>' +
            '<div class="welcome-workspace">' + chip + '</div></div>';
    }

    function resetSessionState() {
        stopTypewriter();
        resetTypewriter();
        isProcessing = false;
        btnSend.disabled = false;
        messageInput.disabled = false;
        currentAiMsg = null;
        currentAnswerBubble = null;
        currentThinkingBlock = null;
        currentThinkingContent = null;
        currentStreamingEl = null;
        thinkingStartTime = 0;
        accumulatedThinkingTime = 0;
        toolCallsFired = false;
        closeThinkingPanel();
        thinkingPanelBody.innerHTML = '';
        panelBlockEntries = [];
    }

    function showWelcome() {
        chatMessages.innerHTML = getWelcomeHtml();
    }

    function showToast(message, type = '') {
        const container = $('#toastContainer');
        const toast = document.createElement('div');
        toast.className = 'toast ' + type;
        toast.textContent = message;
        container.appendChild(toast);
        setTimeout(() => {
            toast.style.opacity = '0';
            toast.style.transition = 'opacity 0.3s ease';
            setTimeout(() => toast.remove(), 300);
        }, 3000);
    }

    function scrollToBottom() {
        chatMessages.scrollTop = chatMessages.scrollHeight;
    }

    function openThinkingPanel() {
        thinkingPanel.classList.add('open');
    }

    function closeThinkingPanel() {
        thinkingPanel.classList.remove('open');
    }

    function hideWelcome() {
        const welcome = chatMessages.querySelector('.welcome-screen');
        if (welcome) welcome.remove();
    }

    function stopTypewriter() {
        if (typewriterTimer) {
            clearInterval(typewriterTimer);
            typewriterTimer = null;
        }
        if (typewriterRafId) {
            cancelAnimationFrame(typewriterRafId);
            typewriterRafId = null;
        }
        typewriterRunning = false;
    }

    function flushAnswer() {
        stopTypewriter();
        if (!currentAnswerBubble || !pendingAnswerText) return;
        if (pendingAnswerText.length <= displayedAnswerLength) {
            upgradeFileCards(currentAnswerBubble);
            highlightCodeBlocks();
            scrollToBottom();
            return;
        }
        currentAnswerBubble.innerHTML = marked.parse(pendingAnswerText) || '';
        displayedAnswerLength = pendingAnswerText.length;
        lastRenderTs = 0;
        upgradeFileCards(currentAnswerBubble);
        highlightCodeBlocks();
        scrollToBottom();
    }

    function startTypewriter() {
        stopTypewriter();
        displayedAnswerLength = 0;
        lastRenderTs = 0;
        typewriterRunning = true;
        typewriterRafId = requestAnimationFrame(renderTypewriterTick);
    }

    // Reveal any remaining text via the typewriter loop, then reset state once
    // fully drained. Used when the stream has ended but a short answer is still
    // being "typed out" — avoids a jarring one-frame dump of the last few chars.
    function finishTypewriter() {
        if (!currentAnswerBubble || !pendingAnswerText) {
            resetTypewriter();
            return;
        }
        if (displayedAnswerLength >= pendingAnswerText.length) {
            resetTypewriter();
            return;
        }
        typewriterRunning = true;
        typewriterRafId = requestAnimationFrame(function tick() {
            if (!currentAnswerBubble || !pendingAnswerText) {
                resetTypewriter();
                return;
            }
            if (displayedAnswerLength >= pendingAnswerText.length) {
                resetTypewriter();
                return;
            }
            // Reveal the rest at a fast-but-visible pace so the ending looks
            // deliberate rather than instant.
            const step = Math.max(1, Math.round((TYPING_CHARS_PER_SEC * 8) / 1000));
            displayedAnswerLength = Math.min(pendingAnswerText.length, displayedAnswerLength + step);
            const partial = pendingAnswerText.substring(0, displayedAnswerLength);
            try {
                currentAnswerBubble.innerHTML = marked.parse(partial) || '';
            } catch (e) {
                currentAnswerBubble.textContent = partial;
            }
            if (displayedAnswerLength >= pendingAnswerText.length) {
                upgradeFileCards(currentAnswerBubble);
            }
            highlightCodeBlocks();
            scrollToBottom();
            if (displayedAnswerLength >= pendingAnswerText.length) {
                resetTypewriter();
                return;
            }
            typewriterRafId = requestAnimationFrame(tick);
        });
    }

    function renderTypewriterTick() {
        typewriterRafId = null;
        if (!typewriterRunning || !currentAnswerBubble || !pendingAnswerText) return;

        const now = performance.now();
        const elapsed = now - lastRenderTs;

        // A full markdown re-parse is the expensive part — throttle it to the
        // RENDER_MIN_INTERVAL ceiling. Between parses we don't touch the DOM.
        if (elapsed >= RENDER_MIN_INTERVAL) {
            const available = pendingAnswerText.length;
            const remaining = available - displayedAnswerLength;

            if (remaining > 0) {
                // Decide how many chars to reveal this frame.
                let step;
                if (available >= TYPING_CATCHUP_THRESHOLD) {
                    // Long answer: follow the stream directly (no artificial pacing).
                    step = remaining;
                } else {
                    // Short answer: "type it out" — reveal at a human-ish rate,
                    // easing the last few chars so the stop feels soft.
                    step = Math.max(1, Math.round((TYPING_CHARS_PER_SEC * elapsed) / 1000));
                    const tail = available - displayedAnswerLength;
                    if (tail <= 3) step = 1; // finish one char at a time
                }

                displayedAnswerLength = Math.min(available, displayedAnswerLength + step);
                const partial = pendingAnswerText.substring(0, displayedAnswerLength);
                try {
                    currentAnswerBubble.innerHTML = marked.parse(partial) || '';
                } catch (e) {
                    currentAnswerBubble.textContent = partial;
                }
                lastRenderTs = now;
                highlightCodeBlocks();
                scrollToBottom();
            }
        }

        if (displayedAnswerLength >= pendingAnswerText.length) {
            // Stream is (for now) fully drained — idle until more data arrives.
            typewriterRunning = false;
            return;
        }

        typewriterRafId = requestAnimationFrame(renderTypewriterTick);
    }

    function highlightCodeBlocks() {
        document.querySelectorAll('.ai-bubble pre code').forEach(block => {
            if (!block.dataset.highlighted) {
                hljs.highlightElement(block);
                block.dataset.highlighted = '1';
            }
        });
        addCopyButtons();
    }

    function addCopyButtons() {
        document.querySelectorAll('.ai-bubble pre').forEach(pre => {
            if (pre.dataset.copyBtnAdded) return;
            pre.dataset.copyBtnAdded = '1';

            // Wrap pre in a container for positioning
            const wrapper = document.createElement('div');
            wrapper.className = 'code-block-wrapper';
            pre.parentNode.insertBefore(wrapper, pre);
            wrapper.appendChild(pre);

            // Create copy button with SVG icon
            const btn = document.createElement('button');
            btn.className = 'copy-code-btn';
            btn.title = t('copy_code', 'Copy code');
            btn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1"/></svg>';

            btn.addEventListener('click', async (e) => {
                e.stopPropagation();
                const code = pre.querySelector('code');
                const text = code ? code.textContent : pre.textContent;
                try {
                    await navigator.clipboard.writeText(text);
                    showCopiedFeedback(btn);
                } catch (e) {
                    // Fallback for older browsers
                    const textarea = document.createElement('textarea');
                    textarea.value = text;
                    textarea.style.position = 'fixed';
                    textarea.style.opacity = '0';
                    document.body.appendChild(textarea);
                    textarea.select();
                    document.execCommand('copy');
                    document.body.removeChild(textarea);
                    showCopiedFeedback(btn);
                }
            });

            wrapper.appendChild(btn);
        });
    }

    function showCopiedFeedback(btn) {
        btn.classList.add('copied');
        btn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"/></svg>';
        setTimeout(() => {
            btn.classList.remove('copied');
            btn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1"/></svg>';
        }, 2000);
    }

    // ======================================================================
    // Workspace state helpers
    // ======================================================================

    function loadCollapsed() {
        try {
            const raw = localStorage.getItem(WS_COLLAPSE_KEY);
            const parsed = raw ? JSON.parse(raw) : [];
            return Array.isArray(parsed) ? parsed : [];
        } catch (e) {
            return [];
        }
    }

    function saveCollapsed() {
        try {
            localStorage.setItem(WS_COLLAPSE_KEY, JSON.stringify(collapsedWorkspaces));
        } catch (e) { /* ignore quota / privacy mode */ }
    }

    function isCollapsed(wid) {
        return collapsedWorkspaces.indexOf(wid) !== -1;
    }

    function toggleCollapsed(wid) {
        const idx = collapsedWorkspaces.indexOf(wid);
        if (idx === -1) collapsedWorkspaces.push(wid);
        else collapsedWorkspaces.splice(idx, 1);
        saveCollapsed();
    }

    function getWorkspace(wid) {
        if (!wid) return null;
        return workspaces.find(w => w.id === wid) || null;
    }

    function getActiveWorkspaceId() {
        if (currentSessionId) return currentWorkspaceId;
        return pendingWorkspaceId || defaultWorkspaceId;
    }

    function getActiveWorkspace() {
        return getWorkspace(getActiveWorkspaceId());
    }

    function abbreviateHome(path) {
        if (homeDir && path.indexOf(homeDir) === 0) {
            return '~' + path.slice(homeDir.length);
        }
        return path;
    }

    function setWorkspaceState(data) {
        if (!data) return;
        if (Array.isArray(data.workspaces)) workspaces = data.workspaces;
        if (Array.isArray(data.sessions)) sessions = data.sessions;
        if (data.default_workspace_id) defaultWorkspaceId = data.default_workspace_id;
        if (!pendingWorkspaceId && defaultWorkspaceId) pendingWorkspaceId = defaultWorkspaceId;
        renderSidebar();
        renderWorkspaceChip();
        // The welcome screen shows the workspace of the (not yet started)
        // session, so refresh it if it is still on display.
        if (chatMessages.querySelector('.welcome-screen')) showWelcome();
    }

    function renderWorkspaceChip() {
        const ws = getActiveWorkspace();
        const label = ws ? ws.name : t('choose_workspace', 'Choose workspace');
        const chipLabel = $('#currentWorkspaceName');
        if (chipLabel) chipLabel.textContent = label;
        const chip = $('#btnWorkspaceChip');
        if (chip) {
            chip.title = ws ? ws.path : t('choose_workspace', 'Choose workspace');
            chip.classList.toggle('missing', !!(ws && ws.exists === false));
        }
        const accessory = $('#btnWorkspaceChipAccessory');
        const accessoryLabel = $('#accessoryWorkspaceName');
        if (accessoryLabel) {
            if (!ws) {
                accessoryLabel.textContent = t('choose_workspace', 'Choose workspace');
                accessoryLabel.classList.remove('has-path');
            } else {
                accessoryLabel.innerHTML = '<span class="ws-name"></span><span class="ws-path"></span>';
                accessoryLabel.querySelector('.ws-name').textContent = ws.name;
                accessoryLabel.querySelector('.ws-path').textContent = abbreviateHome(ws.path);
                accessoryLabel.classList.add('has-path');
            }
        }
        if (accessory) {
            accessory.title = ws ? ws.path : t('choose_workspace', 'Choose workspace');
            accessory.classList.toggle('missing', !!(ws && ws.exists === false));
        }
    }

    function closeWorkspaceMenus() {
        $$('.workspace-menu').forEach(m => m.remove());
    }

    function openWorkspaceMenu(anchor, ws) {
        closeWorkspaceMenus();
        const menu = document.createElement('div');
        menu.className = 'workspace-menu';
        const items = [
            { key: 'rename', label: t('ws_rename', 'Rename') },
            { key: 'new_session', label: t('ws_new_session', 'New session here') },
            { key: 'set_path', label: t('ws_change_path', 'Change folder…') },
        ];
        if (!ws.is_default) {
            items.push({ key: 'delete', label: t('ws_remove', 'Remove workspace'), danger: true });
        }
        items.forEach(item => {
            const btn = document.createElement('button');
            btn.className = 'workspace-menu-item' + (item.danger ? ' danger' : '');
            btn.textContent = item.label;
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                closeWorkspaceMenus();
                if (item.key === 'rename') openRenameWorkspace(ws);
                else if (item.key === 'new_session') createNewSession(ws.id);
                else if (item.key === 'set_path') openPathPicker(ws.id);
                else if (item.key === 'delete') openRemoveWorkspace(ws);
            });
            menu.appendChild(btn);
        });
        anchor.appendChild(menu);

        // Flip the menu above the row when there is no room below it.
        const rowRect = anchor.getBoundingClientRect();
        const menuHeight = menu.offsetHeight;
        if (rowRect.bottom + menuHeight + 8 > window.innerHeight) {
            menu.classList.add('above');
        }

        const dismiss = (ev) => {
            if (menu.contains(ev.target)) return;
            closeWorkspaceMenus();
            document.removeEventListener('click', dismiss);
        };
        setTimeout(() => document.addEventListener('click', dismiss), 0);
    }

    // ======================================================================
    // Sidebar rendering: workspaces -> sessions, plus an Ungrouped bucket
    // ======================================================================

    function renderSidebar() {
        sessionList.innerHTML = '';
        if (!workspaces.length && !sessions.length) return;

        const template = $('#templateWorkspaceItem');
        const known = {};
        workspaces.forEach(w => { known[w.id] = true; });

        const ungrouped = sessions.filter(s => !s.workspace_id || !known[s.workspace_id]);

        workspaces.forEach(ws => {
            const children = sessions.filter(s => s.workspace_id === ws.id);
            sessionList.appendChild(buildWorkspaceNode(template, ws, children));
        });

        if (ungrouped.length) {
            sessionList.appendChild(buildUngroupedNode(template, ungrouped));
        }
    }

    function buildWorkspaceNode(template, ws, children) {
        const clone = template.content.cloneNode(true);
        const item = clone.querySelector('.workspace-item');
        item.dataset.workspaceId = ws.id;
        if (ws.id === getActiveWorkspaceId()) item.classList.add('active');
        if (ws.exists === false) item.classList.add('missing');
        if (isCollapsed(ws.id)) item.classList.add('collapsed');

        const nameEl = item.querySelector('.workspace-name');
        nameEl.textContent = ws.name;
        nameEl.title = ws.path + (ws.exists === false ? '  ⚠ ' + t('ws_missing', 'Folder not found') : '');

        item.querySelector('.workspace-count').textContent = children.length ? children.length : '';
        if (ws.is_default) item.querySelector('.workspace-icon').classList.add('default');

        item.querySelector('.workspace-toggle').addEventListener('click', (e) => {
            e.stopPropagation();
            toggleCollapsed(ws.id);
            item.classList.toggle('collapsed');
        });

        nameEl.addEventListener('dblclick', (e) => {
            e.stopPropagation();
            openRenameWorkspace(ws);
        });

        item.querySelector('.workspace-new-session').addEventListener('click', (e) => {
            e.stopPropagation();
            createNewSession(ws.id);
        });

        item.querySelector('.workspace-menu-btn').addEventListener('click', (e) => {
            e.stopPropagation();
            openWorkspaceMenu(e.currentTarget.parentNode, ws);
        });

        // Clicking the workspace header opens its first session (or creates one)
        item.querySelector('.workspace-item-row').addEventListener('click', (e) => {
            if (e.target.closest('button')) return;
            if (children.length) switchToSession(children[0].id);
            else createNewSession(ws.id);
        });

        const container = item.querySelector('.workspace-sessions');
        if (!children.length) {
            const empty = document.createElement('div');
            empty.className = 'workspace-empty';
            empty.textContent = t('ws_no_sessions', 'No sessions');
            container.appendChild(empty);
        } else {
            children.forEach(ses => container.appendChild(buildSessionNode(ses)));
        }

        return item;
    }

    function buildUngroupedNode(template, children) {
        const clone = template.content.cloneNode(true);
        const item = clone.querySelector('.workspace-item');
        item.dataset.workspaceId = '__ungrouped__';
        item.classList.add('ungrouped');
        if (isCollapsed('__ungrouped__')) item.classList.add('collapsed');

        item.querySelector('.workspace-name').textContent = t('ws_ungrouped', 'Ungrouped');
        item.querySelector('.workspace-count').textContent = children.length;
        item.querySelector('.workspace-new-session').style.display = 'none';
        item.querySelector('.workspace-menu-btn').style.display = 'none';

        item.querySelector('.workspace-toggle').addEventListener('click', (e) => {
            e.stopPropagation();
            toggleCollapsed('__ungrouped__');
            item.classList.toggle('collapsed');
        });

        const container = item.querySelector('.workspace-sessions');
        children.forEach(ses => container.appendChild(buildSessionNode(ses)));
        return item;
    }

    function buildSessionNode(ses) {
        const template = $('#templateSessionItem');
        const clone = template.content.cloneNode(true);
        const item = clone.querySelector('.session-item');
        item.dataset.sessionId = ses.id;
        if (ses.id === currentSessionId) item.classList.add('active');

        const nameEl = item.querySelector('.session-name');
        nameEl.textContent = ses.name;
        nameEl.title = ses.name;
        item.querySelector('.session-count').textContent = ses.message_count || '';

        nameEl.addEventListener('dblclick', (e) => {
            e.stopPropagation();
            if (nameEl.tagName === 'INPUT') return;
            const input = document.createElement('input');
            input.type = 'text';
            input.className = 'session-rename-input';
            input.value = nameEl.textContent;
            input.maxLength = 50;
            const parent = nameEl.parentNode;
            parent.replaceChild(input, nameEl);
            input.select();
            const finishRename = () => {
                const newName = input.value.trim() || ses.name;
                const span = document.createElement('span');
                span.className = 'session-name';
                span.textContent = newName;
                parent.replaceChild(span, input);
                if (newName !== ses.name) {
                    socket.emit('rename_session', {
                        session_id: ses.id,
                        name: newName,
                    });
                    if (ses.id === currentSessionId) {
                        currentSessionName.textContent = newName;
                    }
                }
            };
            input.addEventListener('blur', finishRename);
            input.addEventListener('keydown', (ev) => {
                if (ev.key === 'Enter') {
                    ev.preventDefault();
                    input.blur();
                }
                if (ev.key === 'Escape') {
                    input.value = ses.name;
                    input.blur();
                }
            });
        });

        item.addEventListener('click', (e) => {
            if (e.target.closest('.btn-delete-session')) return;
            if (e.target.closest('.session-rename-input')) return;
            switchToSession(ses.id);
        });

        item.querySelector('.btn-delete-session').addEventListener('click', (e) => {
            e.stopPropagation();
            deleteSession(ses.id);
        });

        return item;
    }

    function renderSessionList(nextSessions) {
        if (Array.isArray(nextSessions)) sessions = nextSessions;
        renderSidebar();
    }

    function renderSessionHighlight() {
        $$('.session-item').forEach(item => {
            item.classList.toggle('active', item.dataset.sessionId === currentSessionId);
        });
        $$('.workspace-item').forEach(item => {
            item.classList.toggle('active', item.dataset.workspaceId === getActiveWorkspaceId());
        });
    }

    // ======================================================================
    // Directory picker + workspace dialogs
    // ======================================================================

    function openModal(el) {
        el.classList.add('open');
    }

    function closeModal(el) {
        el.classList.remove('open');
    }

    function openPathPicker(workspaceId) {
        pickerTarget = { mode: workspaceId ? 'relocate' : 'create', workspaceId: workspaceId || null };
        const title = $('#pickerTitle');
        if (title) {
            title.textContent = workspaceId
                ? t('ws_change_path', 'Change folder')
                : t('add_workspace', 'Add workspace');
        }
        openModal($('#pickerModal'));
        renderRecents(workspaceId && getWorkspace(workspaceId) ? getWorkspace(workspaceId).path : null);
        const start = workspaceId && getWorkspace(workspaceId) ? getWorkspace(workspaceId).path : null;
        browseTo(start);
    }

    function loadRecents() {
        try {
            const raw = localStorage.getItem(RECENTS_KEY);
            const parsed = raw ? JSON.parse(raw) : [];
            return Array.isArray(parsed) ? parsed : [];
        } catch (e) {
            return [];
        }
    }

    function rememberRecent(path) {
        if (!path) return;
        const list = loadRecents().filter(p => p !== path);
        list.unshift(path);
        try {
            localStorage.setItem(RECENTS_KEY, JSON.stringify(list.slice(0, 8)));
        } catch (e) { /* ignore */ }
    }

    function renderRecents(current) {
        const box = $('#pickerRecents');
        if (!box) return;
        const paths = loadRecents().filter(p => p !== current);
        box.innerHTML = '';
        paths.forEach(p => {
            const btn = document.createElement('button');
            btn.className = 'picker-recent';
            btn.title = p;
            btn.innerHTML = '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">' +
                '<circle cx="12" cy="12" r="9"></circle><polyline points="12 7 12 12 15 14"></polyline></svg>' +
                '<span class="picker-recent-path"></span>';
            btn.querySelector('.picker-recent-path').textContent = abbreviateHome(p);
            btn.addEventListener('click', () => browseTo(p));
            box.appendChild(btn);
        });
    }

    function openWorkspacePicker() {
        openPathPicker(null);
    }

    async function browseTo(path, opts) {
        const options = opts || {};
        const list = $('#pickerList');
        const errorEl = $('#pickerError');
        list.innerHTML = '<div class="picker-loading">' + t('picker_loading', 'Loading…') + '</div>';
        errorEl.textContent = '';

        let url = '/api/fs/dirs?';
        if (path) url += 'path=' + encodeURIComponent(path) + '&';
        if ($('#pickerShowHidden').checked) url += 'show_hidden=true';

        try {
            const res = await fetch(url);
            const data = await res.json();
            if (!data.success) {
                errorEl.textContent = data.error || t('picker_error', 'Cannot open this folder');
                if (data.path && data.path !== path) browseTo(data.path, { keepError: true });
                return;
            }
            pickerPath = data.path;
            if (data.home) homeDir = data.home;
            renderPickerList(data);
        } catch (e) {
            errorEl.textContent = String(e);
        }
    }

    function renderPickerList(data) {
        const list = $('#pickerList');
        const input = $('#pickerPathInput');
        input.value = data.path;
        list.innerHTML = '';

        if (!data.entries.length) {
            const empty = document.createElement('div');
            empty.className = 'picker-empty';
            empty.textContent = t('picker_empty', 'No sub-folders here');
            list.appendChild(empty);
        }

        data.entries.forEach(entry => {
            const row = document.createElement('div');
            row.className = 'picker-entry';
            row.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">' +
                '<path d="M22 19a2 2 0 01-2 2H4a2 2 0 01-2-2V5a2 2 0 012-2h5l2 3h9a2 2 0 012 2z"></path></svg>' +
                '<span class="picker-entry-name"></span>';
            row.querySelector('.picker-entry-name').textContent = entry.name;
            row.addEventListener('click', () => browseTo(entry.path));
            list.appendChild(row);
        });
    }

    function confirmPicker() {
        if (!pickerPath) return;
        rememberRecent(pickerPath);
        if (pickerTarget.mode === 'relocate' && pickerTarget.workspaceId) {
            socket.emit('relocate_workspace', {
                workspace_id: pickerTarget.workspaceId,
                path: pickerPath,
            });
        } else {
            socket.emit('create_workspace', { path: pickerPath, activate: true });
        }
        closeModal($('#pickerModal'));
    }

    function openRenameWorkspace(ws) {
        const modal = $('#wsModal');
        $('#wsModalTitle').textContent = t('ws_rename', 'Rename workspace');
        $('#wsModalDesc').textContent = ws.path;
        const input = $('#wsModalInput');
        input.value = ws.name;
        $('#wsModalError').textContent = '';
        modal.dataset.workspaceId = ws.id;
        openModal(modal);
        input.focus();
        input.select();
    }

    function confirmRenameWorkspace() {
        const modal = $('#wsModal');
        const wid = modal.dataset.workspaceId;
        const name = $('#wsModalInput').value.trim();
        if (!wid || !name) return;
        socket.emit('rename_workspace', { workspace_id: wid, name: name });
        closeModal(modal);
    }

    function openRemoveWorkspace(ws) {
        const modal = $('#wsDeleteModal');
        $('#wsDeleteDesc').textContent = t(
            'ws_remove_confirm',
            'Remove "{name}" from the workspace list? The folder and its session records are kept; its sessions move to the default workspace.'
        ).replace('{name}', ws.name);
        $('#wsDeleteSessions').checked = false;
        modal.dataset.workspaceId = ws.id;
        openModal(modal);
    }

    function confirmRemoveWorkspace() {
        const modal = $('#wsDeleteModal');
        const wid = modal.dataset.workspaceId;
        if (!wid) return;
        socket.emit('delete_workspace', {
            workspace_id: wid,
            delete_sessions: $('#wsDeleteSessions').checked,
        });
        closeModal(modal);
    }

    // ======================================================================
    // Messages
    // ======================================================================

    function createAiMessage() {
        hideWelcome();
        const template = $('#templateAiMsg');
        const clone = template.content.cloneNode(true);
        const msg = clone.querySelector('.message-ai');

        renderAvatar(msg.querySelector('.ai-avatar'), 'ai');
        currentAiMsg = msg;

        const thinkingSection = msg.querySelector('.thinking-section');
        const answerSection = msg.querySelector('.answer-section');
        currentAnswerBubble = answerSection.querySelector('.ai-bubble');
        currentStreamingEl = thinkingSection.querySelector('.thinking-streaming');

        thinkingSection.querySelector('.thinking-header').addEventListener('click', () => {
            openThinkingPanel();
        });

        chatMessages.appendChild(msg);
        scrollToBottom();
        return msg;
    }

    function ensurePanelEntry(step) {
        let entry = panelBlockEntries.find(e => e.panelEntry.dataset.step == step);
        if (!entry) {
            const panelEntry = document.createElement('div');
            panelEntry.className = 'thinking-panel-block';
            panelEntry.dataset.step = step;
            const headerEl = document.createElement('div');
            headerEl.className = 'thinking-panel-block-header';
            const stepLabel = t('step_label', 'Step');
            headerEl.textContent = stepLabel + ' ' + step;
            const contentEl = document.createElement('div');
            contentEl.className = 'thinking-panel-block-content';
            panelEntry.appendChild(headerEl);
            panelEntry.appendChild(contentEl);
            thinkingPanelBody.appendChild(panelEntry);
            entry = { contentEl, panelEntry };
            panelBlockEntries.push(entry);
            entry.panelEntry._acc = '';
        }
        return entry;
    }

    function stripExtraHeadings(text) {
        return text.split('\n').filter(function(line) {
            return !/^\s*#{1,6}\s/.test(line);
        }).join('\n').trim();
    }

    function addThinkingBlock(step, summary) {
        if (!currentAiMsg) return;
        const thinkingSection = currentAiMsg.querySelector('.thinking-section');
        thinkingSection.style.display = 'block';

        let title = '';
        let content = (summary || '').trim();
        const headingMatch = content.match(/^##\s+(.+)$/m);
        if (headingMatch) {
            title = headingMatch[1];
            content = content.replace(headingMatch[0], '').trim();
            content = stripExtraHeadings(content);
        }
        const stepLabel = t('step_label', 'Step');
        const displayTitle = title || (stepLabel + ' ' + step);

        const entry = ensurePanelEntry(step);
        const headerEl = entry.panelEntry.querySelector('.thinking-panel-block-header');
        headerEl.textContent = displayTitle;
        entry.contentEl.innerHTML = marked.parse(content || '') || '';
        entry.panelEntry._acc = content;

        // Update main thinking header title
        const titleEl = currentAiMsg.querySelector('.thinking-header-title');
        if (titleEl) titleEl.textContent = displayTitle;

        currentThinkingBlock = entry.panelEntry;
        currentThinkingContent = entry.contentEl;
        scrollToBottom();

        if (thinkingPanel.classList.contains('open')) {
            thinkingPanelBody.scrollTop = thinkingPanelBody.scrollHeight;
        }
    }

    function updateThinkingContent(text) {
        if (currentThinkingContent) {
            currentThinkingContent.innerHTML = marked.parse(text) || '';
            scrollToBottom();
            if (thinkingPanel.classList.contains('open')) {
                thinkingPanelBody.scrollTop = thinkingPanelBody.scrollHeight;
            }
        }
    }

    function addToolCallCard(id, name, status, args) {
        hideWelcome();
        const card = document.createElement('div');
        card.className = 'tool-call-card';
        card.dataset.toolId = id;
        const runningText = t('tool_running', 'Running...');
        const doneText = t('tool_done', 'Done');
        const argsJson = args ? JSON.stringify(args, null, 2) : '';
        card.innerHTML = `
            <div class="tool-call-header">
                <div class="tool-call-icon">
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                        <path d="M14.7 6.3a1 1 0 000 1.4l1.6 1.6a1 1 0 001.4 0l3.77-3.77a6 6 0 01-7.94 7.94l-6.91 6.91a2.12 2.12 0 01-3-3l6.91-6.91a6 6 0 017.94-7.94l-3.76 3.76z"/>
                    </svg>
                </div>
                <span class="tool-call-name">${escapeHtml(name)}</span>
                <span class="tool-call-status ${status}" id="tst-${id}">${status === 'running' ? runningText : doneText}</span>
                <span class="tool-call-arrow">▶</span>
            </div>
            <div class="tool-call-details">
                <div class="tool-call-section">
                    <div class="tool-call-section-label">${escapeHtml(t('tool_args', 'Arguments'))}</div>
                    <pre class="tool-call-json">${escapeHtml(argsJson) || 'none'}</pre>
                </div>
                <div class="tool-call-section" id="tcs-${id}">
                    <div class="tool-call-section-label">${escapeHtml(t('tool_result', 'Result'))}</div>
                    <pre class="tool-call-json">${escapeHtml(t('tool_waiting', 'Waiting for result...'))}</pre>
                </div>
            </div>
        </div>`;
        const header = card.querySelector('.tool-call-header');
        header.addEventListener('click', () => {
            const details = card.querySelector('.tool-call-details');
            const arrow = card.querySelector('.tool-call-arrow');
            details.classList.toggle('expanded');
            arrow.textContent = details.classList.contains('expanded') ? '▼' : '▶';
        });
        if (currentAiMsg) {
            currentAiMsg.querySelector('.answer-section').appendChild(card);
        } else {
            chatMessages.appendChild(card);
        }
        scrollToBottom();
    }

    function escapeHtml(str) {
        const div = document.createElement('div');
        div.textContent = str;
        return div.innerHTML;
    }

    function addAskCard(data) {
        hideWelcome();
        const options = Array.isArray(data.options) ? data.options : [];
        const multi = !!data.multi;
        const card = document.createElement('div');
        card.className = 'ask-card';
        card.dataset.askId = data.id;

        let optionsHtml = '';
        if (options.length) {
            optionsHtml = '<div class="ask-options">' + options.map((opt, i) =>
                `<button type="button" class="ask-option" data-index="${i}">${escapeHtml(opt)}</button>`
            ).join('') + '</div>';
        }
        const placeholder = multi
            ? t('ask_placeholder_multi', '可多选，也可直接输入回答')
            : t('ask_placeholder', '直接输入回答，或点击上方选项');
        card.innerHTML = `
            <div class="ask-header">
                <span class="ask-badge">?</span>
                <span class="ask-question">${escapeHtml(data.question || '')}</span>
            </div>
            ${optionsHtml}
            <div class="ask-answer-row">
                <input class="ask-input" type="text" placeholder="${escapeHtml(placeholder)}">
                <button type="button" class="ask-submit">${escapeHtml(t('ask_submit', '发送'))}</button>
            </div>
        `;

        const input = card.querySelector('.ask-input');
        const submitBtn = card.querySelector('.ask-submit');

        function finish(answer) {
            if (card.dataset.answered) return;
            card.dataset.answered = '1';
            socket.emit('ask_answer', { id: data.id, answer: answer });
            card.querySelectorAll('.ask-option').forEach(b => { b.disabled = true; });
            input.disabled = true;
            submitBtn.disabled = true;
            card.classList.add('answered');
            let chosen = card.querySelector('.ask-chosen');
            if (answer) {
                if (!chosen) {
                    chosen = document.createElement('div');
                    chosen.className = 'ask-chosen';
                    card.appendChild(chosen);
                }
                chosen.textContent = t('ask_answered', '已回答') + ': ' + answer;
            }
        }

        card.querySelectorAll('.ask-option').forEach(btn => {
            btn.addEventListener('click', () => {
                if (multi) {
                    btn.classList.toggle('selected');
                } else {
                    finish(options[parseInt(btn.dataset.index, 10)]);
                }
            });
        });

        function submit() {
            const picked = Array.from(card.querySelectorAll('.ask-option.selected'))
                .map(b => options[parseInt(b.dataset.index, 10)]);
            const typed = input.value.trim();
            const parts = picked.slice();
            if (typed) {
                typed.split(/[,，、\s]+/).forEach(tok => {
                    const token = tok.trim();
                    if (!token) return;
                    const idx = parseInt(token, 10);
                    if (/^\d+$/.test(token) && idx >= 1 && idx <= options.length) {
                        parts.push(options[idx - 1]);
                    } else {
                        parts.push(token);
                    }
                });
            }
            if (!parts.length) {
                input.focus();
                return;
            }
            finish(parts.join('、'));
        }

        submitBtn.addEventListener('click', submit);
        input.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') { e.preventDefault(); submit(); }
        });

        if (currentAiMsg) {
            currentAiMsg.querySelector('.answer-section').appendChild(card);
        } else {
            chatMessages.appendChild(card);
        }
        scrollToBottom();
        input.focus();
    }

    function createUserMessage(text, attachments) {
        hideWelcome();
        const template = $('#templateUserMsg');
        const clone = template.content.cloneNode(true);
        const bubble = clone.querySelector('.user-bubble');
        bubble.textContent = text || '';
        if (!text) bubble.style.display = 'none';
        if (Array.isArray(attachments) && attachments.length) {
            const files = document.createElement('div');
            files.className = 'message-files';
            attachments.forEach((att) => files.appendChild(buildFileCard(att)));
            clone.querySelector('.message-content').appendChild(files);
        }
        renderAvatar(clone.querySelector('.user-avatar'), 'user');
        chatMessages.appendChild(clone);
        scrollToBottom();
    }

    function resetTypewriter() {
        stopTypewriter();
        pendingAnswerText = '';
        displayedAnswerLength = 0;
    }

    const MAX_ATTACHMENTS = 10;

    // ------------------------------------------------------- file card utils

    const _FILE_ICON_DOC =
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
        'stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>' +
        '<polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="16" y2="17"/></svg>';
    const _FILE_ICON_CODE =
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
        'stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/>' +
        '<polyline points="8 6 2 12 8 18"/></svg>';
    const _FILE_ICON_IMAGE =
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
        'stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/>' +
        '<circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg>';
    const _FILE_ICON_DOWNLOAD =
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" ' +
        'stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>' +
        '<polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';

    const _CODE_EXT = ['PY', 'JS', 'TS', 'TSX', 'JSX', 'VUE', 'GO', 'RS', 'RB', 'PHP',
        'JAVA', 'C', 'H', 'CPP', 'HPP', 'CS', 'LUA', 'SH', 'BASH', 'ZSH', 'SQL',
        'JSON', 'YAML', 'YML', 'TOML', 'XML', 'HTML', 'CSS', 'SCSS'];

    function formatBytes(bytes) {
        const n = Number(bytes);
        if (!isFinite(n) || n < 0) return '';
        if (n < 1024) return n + ' Bytes';
        const units = ['KB', 'MB', 'GB', 'TB'];
        let value = n / 1024, i = 0;
        while (value >= 1024 && i < units.length - 1) { value /= 1024; i++; }
        return value.toFixed(2) + ' ' + units[i];
    }

    // Legacy user history entries stored the model-facing block verbatim.
    function stripFileContents(text) {
        if (!text) return '';
        return String(text).replace(/<file_contents>[\s\S]*?<\/file_contents>/gi, '').trim();
    }

    function fileExt(name) {
        const base = String(name || '').split(/[\\/]/).pop() || '';
        const dot = base.lastIndexOf('.');
        if (dot <= 0 || dot === base.length - 1) return '';
        return base.slice(dot + 1).toUpperCase();
    }

    function fileIconSvg(ext, kind) {
        if (kind === 'image') return _FILE_ICON_IMAGE;
        if (_CODE_EXT.indexOf(ext) !== -1) return _FILE_ICON_CODE;
        return _FILE_ICON_DOC;
    }

    function fileToAttachment(file) {
        const mime = file.type || '';
        return {
            name: file.name,
            size: file.size,
            mime: mime,
            kind: mime.indexOf('image/') === 0 ? 'image' : 'file',
        };
    }

    // Build a card looking like: [icon] Name / EXT size   (download button)
    function buildFileCard(att, options) {
        options = options || {};
        const name = (att && att.name) || 'file';
        const ext = fileExt(name) || 'FILE';
        const kind = (att && att.kind) || ((att && att.mime || '').indexOf('image/') === 0 ? 'image' : 'file');

        const card = document.createElement('div');
        card.className = 'file-card';

        const icon = document.createElement('div');
        icon.className = 'file-card-icon';
        icon.innerHTML = fileIconSvg(ext, kind);

        const info = document.createElement('div');
        info.className = 'file-card-info';
        const nameEl = document.createElement('div');
        nameEl.className = 'file-card-name';
        nameEl.textContent = name;
        nameEl.title = name;
        const metaEl = document.createElement('div');
        metaEl.className = 'file-card-meta';
        const sizeText = (att && att.size != null) ? formatBytes(att.size) : '';
        metaEl.textContent = sizeText ? (ext + ' ' + sizeText) : ext;
        info.appendChild(nameEl);
        info.appendChild(metaEl);

        if (options.showProgress) {
            const bar = document.createElement('div');
            bar.className = 'file-card-progress';
            const fill = document.createElement('div');
            fill.className = 'file-card-progress-fill';
            const pct = Math.max(0, Math.min(100, Math.round((options.progress || 0) * 100)));
            fill.style.width = pct + '%';
            bar.appendChild(fill);
            info.appendChild(bar);
        }

        card.appendChild(icon);
        card.appendChild(info);

        if (att && att.url) {
            const dl = document.createElement('a');
            dl.className = 'file-card-download';
            dl.href = att.url;
            dl.setAttribute('download', name);
            dl.title = t('file_download', '下载');
            dl.innerHTML = _FILE_ICON_DOWNLOAD;
            dl.addEventListener('click', (e) => e.stopPropagation());
            card.appendChild(dl);
        }

        if (options.onRemove) {
            const rm = document.createElement('button');
            rm.type = 'button';
            rm.className = 'file-card-remove';
            rm.title = t('file_remove', '移除');
            rm.textContent = '×';
            rm.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                options.onRemove();
            });
            card.appendChild(rm);
        }

        return card;
    }

    // A link hosted by the file_share plugin carries ?dfile=1 plus metadata.
    function parseServedFileUrl(href) {
        if (!href) return null;
        let url;
        try {
            url = new URL(href, window.location.href);
        } catch (e) {
            return null;
        }
        if (url.searchParams.get('dfile') !== '1') return null;
        const parts = url.pathname.split('/');
        const last = decodeURIComponent(parts[parts.length - 1] || '');
        const name = url.searchParams.get('name') || last || 'file';
        const rawSize = parseInt(url.searchParams.get('size') || '', 10);
        const mime = url.searchParams.get('mime') || '';
        return {
            name: name,
            size: isNaN(rawSize) ? null : rawSize,
            mime: mime,
            url: href,
            kind: mime.indexOf('image/') === 0 ? 'image' : 'file',
        };
    }

    // Turn hosted-file links in rendered markdown into rich, downloadable cards.
    function upgradeFileCards(container) {
        if (!container) return;
        container.querySelectorAll('a[href]').forEach((anchor) => {
            // Skip the download button of a card we already built.
            if (anchor.closest('.file-card')) return;
            const info = parseServedFileUrl(anchor.getAttribute('href'));
            if (!info) return;
            const card = buildFileCard(info);
            const parent = anchor.parentElement;
            if (parent && parent.tagName === 'P' && parent.childNodes.length === 1) {
                parent.replaceWith(card);
            } else {
                anchor.replaceWith(card);
            }
        });
    }

    // Upload with progress; fetch() cannot report upload progress, XHR can.
    function uploadFiles(files, onProgress) {
        return new Promise((resolve, reject) => {
            const fd = new FormData();
            files.forEach((f) => fd.append('files', f));
            const xhr = new XMLHttpRequest();
            xhr.open('POST', '/api/attachments');
            xhr.upload.onprogress = (e) => {
                if (onProgress && e.lengthComputable && e.total) {
                    onProgress(e.loaded / e.total);
                }
            };
            xhr.onload = () => {
                if (xhr.status >= 200 && xhr.status < 300) {
                    try { resolve(JSON.parse(xhr.responseText)); }
                    catch (err) { reject(err); }
                } else {
                    reject(new Error('HTTP ' + xhr.status));
                }
            };
            xhr.onerror = () => reject(new Error('upload failed'));
            xhr.send(fd);
        });
    }

    function addFiles(fileList) {
        const incoming = Array.from(fileList || []);
        for (const f of incoming) {
            if (pendingFiles.length >= MAX_ATTACHMENTS) {
                showToast(t('attach_limit', '最多上传 10 个文件'));
                break;
            }
            pendingFiles.push(f);
        }
        renderAttachments();
    }

    function removeAttachment(index) {
        pendingFiles.splice(index, 1);
        renderAttachments();
    }

    function clearAttachments() {
        pendingFiles = [];
        if (fileInput) fileInput.value = '';
        renderAttachments();
    }

    function renderAttachments() {
        if (!attachmentsBar) return;
        attachmentsBar.innerHTML = '';
        if (!pendingFiles.length) {
            attachmentsBar.style.display = 'none';
            return;
        }
        attachmentsBar.style.display = 'flex';
        pendingFiles.forEach((f, i) => {
            attachmentsBar.appendChild(buildFileCard(fileToAttachment(f), {
                onRemove: () => removeAttachment(i),
            }));
        });
    }

    async function sendMessage() {
        if (isProcessing) return;
        const text = messageInput.value.trim();
        const hasFiles = pendingFiles.length > 0;
        if ((!text && !hasFiles) || !currentSessionId) return;

        isProcessing = true;
        btnSend.disabled = true;
        messageInput.disabled = true;
        currentAiMsg = null;
        currentAnswerBubble = null;
        currentThinkingBlock = null;
        currentThinkingContent = null;
        thinkingStartTime = 0;
        closeThinkingPanel();
        thinkingPanelBody.innerHTML = '';
        panelBlockEntries = [];
        resetTypewriter();

        let outgoing = text;
        let images = [];
        let displayText = text;
        let sentAttachments = [];
        if (hasFiles) {
            const filesToSend = pendingFiles.slice();
            try {
                if (uploadProgress) uploadProgress.style.display = 'block';
                if (uploadProgressFill) uploadProgressFill.style.width = '0%';
                const data = await uploadFiles(filesToSend, (p) => {
                    if (uploadProgressFill) {
                        uploadProgressFill.style.width = Math.round(p * 100) + '%';
                    }
                });
                if (data.text) outgoing = (text ? text + '\n\n' : '') + data.text;
                images = data.images || [];
                sentAttachments = Array.isArray(data.attachments)
                    ? data.attachments
                    : filesToSend.map(fileToAttachment);
                if (Array.isArray(data.skipped) && data.skipped.length) {
                    showToast(t('attach_skipped', '已跳过不支持的文件') + ': ' + data.skipped.join(', '));
                }
            } catch (e) {
                showToast(String(e), 'error');
                sentAttachments = filesToSend.map(fileToAttachment);
                displayText = (text ? text + '\n' : '') + '📎 ' + filesToSend.map(f => f.name).join(', ');
            } finally {
                if (uploadProgressFill) uploadProgressFill.style.width = '100%';
                if (uploadProgress) {
                    setTimeout(() => { uploadProgress.style.display = 'none'; }, 250);
                }
            }
        }
        if (hasFiles && !outgoing.trim()) {
            // Upload failed and there is no text to send: keep the pending
            // cards so the user can retry, and release the input.
            if (uploadProgress) uploadProgress.style.display = 'none';
            isProcessing = false;
            btnSend.disabled = false;
            messageInput.disabled = false;
            showToast(t('attach_failed', '文件发送失败，请重试'), 'error');
            return;
        }
        clearAttachments();

        createUserMessage(displayText, sentAttachments);
        createAiMessage();
        messageInput.value = '';
        messageInput.style.height = 'auto';

        socket.emit('send_message', {
            session_id: currentSessionId,
            message: outgoing,
            display: displayText,
            attachments: sentAttachments,
            images: images,
        });
    }

    function onAnswerChunk(text) {
        if (!currentAnswerBubble) return;
        pendingAnswerText += text;
        if (pendingAnswerText.length > 100000) {
            pendingAnswerText = pendingAnswerText.slice(-100000);
            displayedAnswerLength = Math.min(displayedAnswerLength, pendingAnswerText.length);
        }
    }

    function onMessageComplete() {
        isProcessing = false;
        btnSend.disabled = false;
        messageInput.disabled = false;
        messageInput.focus();
        if (currentAiMsg) upgradeFileCards(currentAiMsg.querySelector('.ai-bubble'));
        highlightCodeBlocks();
        scrollToBottom();
    }

    function createNewSession(workspaceId) {
        const wid = workspaceId || getActiveWorkspaceId();
        pendingWorkspaceId = wid || defaultWorkspaceId;
        socket.emit('create_session', {
            name: t('new_session', 'New Chat'),
            workspace_id: wid,
        });
    }

    function switchToSession(sessionId) {
        if (sessionId === currentSessionId) return;
        resetSessionState();
        currentSessionId = sessionId;
        currentWorkspaceId = (sessions.find(s => s.id === sessionId) || {}).workspace_id || null;
        showWelcome();
        updateCurrentSessionName();
        renderSessionHighlight();
        try { localStorage.setItem(WS_STORE_KEY, sessionId); } catch (e) { /* ignore */ }
        socket.emit('switch_session', { session_id: sessionId });
    }

    function deleteSession(sessionId) {
        const doDelete = () => {
            socket.emit('delete_session', { session_id: sessionId });
            if (sessionId === currentSessionId) {
                resetSessionState();
                currentSessionId = null;
                currentWorkspaceId = null;
                currentSessionName.textContent = t('no_session', 'No Session');
                showWelcome();
                try { localStorage.removeItem(WS_STORE_KEY); } catch (e) { /* ignore */ }
            }
        };

        var confirmMsg = t('delete_session_confirm', 'Delete this session? This cannot be undone.');
        var confirmTitle = t('delete_session_title', 'Delete Session');

        if (typeof showConfirm === 'function') {
            showConfirm(confirmTitle, confirmMsg).then(confirmed => {
                if (confirmed) doDelete();
            });
        } else {
            if (confirm(confirmMsg)) {
                doDelete();
            }
        }
    }

    function clearCurrentHistory() {
        if (!currentSessionId) return;
        resetSessionState();
        socket.emit('clear_history', { session_id: currentSessionId });
        showWelcome();
    }

    function updateCurrentSessionName() {
        const items = $$('.session-item');
        for (const item of items) {
            if (item.dataset.sessionId === currentSessionId) {
                currentSessionName.textContent = item.querySelector('.session-name').textContent;
                return;
            }
        }
        currentSessionName.textContent = currentSessionId ? 'Session' : t('no_session', 'No Session');
    }

    // ======================================================================
    // Socket wiring
    // ======================================================================

    socket.on('connect', () => {
        // The server pushes state:init on connect; restore the last session here.
        let last = null;
        try { last = localStorage.getItem(WS_STORE_KEY); } catch (e) { last = null; }
        const state = window.__lastState;
        const known = state && state.sessions ? state.sessions.some(s => s.id === last) : false;
        if (known) {
            switchToSession(last);
        } else {
            createNewSession();
        }
    });

    socket.on('disconnect', () => {
        var lostMsg = t('connection_lost', 'Connection lost. Reconnecting...');
        showToast(lostMsg, 'error');
    });

    socket.on('state:init', (data) => {
        // Connect already decided which session to open; this only draws the tree.
        window.__lastState = data;
        setWorkspaceState(data);
    });

    socket.on('state:updated', (data) => {
        window.__lastState = data;
        setWorkspaceState(data);
        if (currentSessionId && !sessions.some(s => s.id === currentSessionId)) {
            resetSessionState();
            currentSessionId = null;
            currentWorkspaceId = null;
            currentSessionName.textContent = t('no_session', 'No Session');
            showWelcome();
        }
    });

    socket.on('workspaces:updated', (data) => {
        if (Array.isArray(data.workspaces)) workspaces = data.workspaces;
        renderSidebar();
        renderWorkspaceChip();
    });

    socket.on('workspace:created', (data) => {
        if (!data.workspace) return;
        if (!workspaces.some(w => w.id === data.workspace.id)) workspaces.push(data.workspace);
        pendingWorkspaceId = data.workspace.id;
        rememberRecent(data.workspace.path);
        renderSidebar();
        renderWorkspaceChip();
        showToast(t('ws_added', 'Workspace added') + ': ' + data.workspace.name);
        if (data.activate) createNewSession(data.workspace.id);
    });

    socket.on('workspace:error', (data) => {
        const msg = (data && data.message) || t('ws_error', 'Workspace operation failed');
        showToast(msg, 'error');
    });

    socket.on('session:created', (data) => {
        resetSessionState();
        currentSessionId = data.session_id;
        currentWorkspaceId = data.workspace_id || null;
        pendingWorkspaceId = currentWorkspaceId;
        if (Array.isArray(data.sessions)) sessions = data.sessions;
        if (Array.isArray(data.workspaces)) workspaces = data.workspaces;
        showWelcome();
        renderSidebar();
        updateCurrentSessionName();
        renderWorkspaceChip();
        messageInput.focus();
        try { localStorage.setItem(WS_STORE_KEY, data.session_id); } catch (e) { /* ignore */ }
    });

    socket.on('session:switched', (data) => {
        resetSessionState();
        if (Array.isArray(data.workspaces)) workspaces = data.workspaces;
        if (Array.isArray(data.sessions)) sessions = data.sessions;
        currentSessionId = data.session_id;
        // Resolve the workspace from the id, not from local session guesses.
        currentWorkspaceId = data.workspace_id
            || (sessions.find(s => s.id === data.session_id) || {}).workspace_id
            || defaultWorkspaceId;
        showWelcome();
        renderSidebar();
        updateCurrentSessionName();
        renderWorkspaceChip();
        if (data.history && data.history.length > 0) {
            hideWelcome();
            data.history.forEach(msg => {
                if (msg.role === 'user') {
                    createUserMessage(msg.display || stripFileContents(msg.content), msg.attachments);
                } else if (msg.role === 'assistant') {
                    const template = $('#templateAiMsg');
                    const clone = template.content.cloneNode(true);
                    const aiMsg = clone.querySelector('.message-ai');
                    renderAvatar(aiMsg.querySelector('.ai-avatar'), 'ai');
                    aiMsg.querySelector('.thinking-section').style.display = 'none';
                    const bubble = aiMsg.querySelector('.ai-bubble');
                    bubble.innerHTML = marked.parse(msg.content || '');
                    upgradeFileCards(bubble);
                    chatMessages.appendChild(clone);
                }
            });
            scrollToBottom();
            highlightCodeBlocks();
        }
    });

    socket.on('sessions:updated', (data) => {
        renderSessionList(data.sessions);
        renderSessionHighlight();
        updateCurrentSessionName();
    });

    socket.on('thinking:start', () => {
        if (!currentAiMsg) createAiMessage();
        const thinkingSection = currentAiMsg.querySelector('.thinking-section');
        thinkingSection.style.display = 'block';
        thinkingStartTime = Date.now();
        const header = currentAiMsg.querySelector('.thinking-header');
        header.classList.remove('completed');
        header.querySelector('.thinking-label').textContent = t('thinking_dots', 'Thinking...');
        const titleEl = header.querySelector('.thinking-header-title');
        if (titleEl) titleEl.textContent = '';
    });

    socket.on('thinking:block', (data) => {
        if (!currentAiMsg) createAiMessage();
        addThinkingBlock(data.step, data.summary);
    });

    socket.on('thinking:summary_chunk', (data) => {
        const entry = ensurePanelEntry(data.step);
        const text = (entry.panelEntry._acc || '') + data.text;
        entry.panelEntry._acc = text;
        const cleanText = stripExtraHeadings(text);
        entry.contentEl.innerHTML = marked.parse(cleanText) || '';
        if (!currentThinkingBlock) {
            currentThinkingBlock = entry.panelEntry;
            currentThinkingContent = entry.contentEl;
        }
        scrollToBottom();
        if (thinkingPanel.classList.contains('open')) {
            thinkingPanelBody.scrollTop = thinkingPanelBody.scrollHeight;
        }
    });

    socket.on('thinking:end', () => {
        if (thinkingStartTime > 0) {
            accumulatedThinkingTime += Date.now() - thinkingStartTime;
            thinkingStartTime = 0;
        }
        currentThinkingBlock = null;
        currentThinkingContent = null;

        if (currentAiMsg && accumulatedThinkingTime > 0) {
            const elapsed = (accumulatedThinkingTime / 1000).toFixed(1);
            const header = currentAiMsg.querySelector('.thinking-header');
            const label = header.querySelector('.thinking-label');
            header.classList.add('completed');
            var thoughtMsg = t('thought_for', 'Thought for {time}s').replace('{time}', elapsed);
            label.textContent = thoughtMsg;
        }
    });

    socket.on('answer:start', () => {
        if (toolCallsFired) {
            flushAnswer();
            const answerSection = currentAiMsg.querySelector('.answer-section');
            const newBubble = document.createElement('div');
            newBubble.className = 'ai-bubble';
            answerSection.appendChild(newBubble);
            currentAnswerBubble = newBubble;
            toolCallsFired = false;
            resetTypewriter();
        }
        if (!currentAnswerBubble) {
            currentAnswerBubble = currentAiMsg.querySelector('.ai-bubble');
        }
        if (!typewriterRunning) {
            startTypewriter();
        }
    });

    socket.on('answer:chunk', (data) => {
        onAnswerChunk(data.text);
        // Wake the rAF loop if it idled (e.g. after the stream momentarily
        // drained), so new chunks render immediately instead of waiting for a
        // stale interval tick.
        if (!typewriterRunning && typewriterRafId === null && currentAnswerBubble) {
            typewriterRunning = true;
            typewriterRafId = requestAnimationFrame(renderTypewriterTick);
        }
    });

    socket.on('answer:end', () => {
        // The stream is done producing text. If a short answer is still being
        // "typed out", let the typewriter finish it naturally instead of
        // flushing everything in one frame (which caused the "pop" on short
        // replies). For long answers, dumping the remainder is instantaneous
        // anyway since pacing already followed the stream.
        if (displayedAnswerLength < pendingAnswerText.length) {
            // Keep the typewriter running to reveal the remaining text.
            typewriterRunning = true;
            if (typewriterRafId === null) {
                typewriterRafId = requestAnimationFrame(renderTypewriterTick);
            }
        } else {
            stopTypewriter();
            flushAnswer();
        }
    });

    socket.on('ask:start', (data) => {
        toolCallsFired = true;
        addAskCard(data || {});
    });

    socket.on('tool:exec', (data) => {
        toolCallsFired = true;
        addToolCallCard(data.id, data.name, 'running', data.arguments);
    });

    socket.on('tool:result', (data) => {
        const statusEl = document.getElementById('tst-' + data.id);
        if (statusEl) {
            var doneText = t('tool_done', 'Done');
            statusEl.textContent = doneText;
            statusEl.className = 'tool-call-status done';
        }
        const resultSection = document.getElementById('tcs-' + data.id);
        if (resultSection) {
            const pre = resultSection.querySelector('.tool-call-json');
            if (pre) {
                let output = data.output || 'null';
                if (typeof output === 'string' && output.length > 5000) {
                    output = output.substring(0, 5000) + '\n... (' + output.length + ' total chars)';
                }
                try {
                    output = JSON.stringify(JSON.parse(output), null, 2);
                } catch (e) {
                    output = escapeHtml(output);
                }
                pre.innerHTML = output;
            }
        }
    });

    socket.on('message:complete', (data) => {
        // Final signal — but if a short answer is still being typed out (only a
        // small remainder left), let the typewriter finish it instead of
        // dumping in one frame. Long remnants are dumped directly.
        const remaining = pendingAnswerText.length - displayedAnswerLength;
        if (currentAnswerBubble && pendingAnswerText && remaining > 0 && pendingAnswerText.length < TYPING_CATCHUP_THRESHOLD) {
            finishTypewriter();
        } else {
            flushAnswer();
            resetTypewriter();
        }
        onMessageComplete();
        if (data.history) {
            const item = document.querySelector(`.session-item[data-session-id="${data.session_id}"]`);
            if (item) {
                const countEl = item.querySelector('.session-count');
                const msgCount = Math.floor(data.history.length / 2);
                if (countEl) countEl.textContent = msgCount;
            }
        }
    });

    socket.on('error', (data) => {
        var errMsg = t('error_occurred', 'An error occurred');
        showToast(data.message || errMsg, 'error');
        stopTypewriter();
        resetTypewriter();
        isProcessing = false;
        btnSend.disabled = false;
        messageInput.disabled = false;
    });

    // ======================================================================
    // Local UI events
    // ======================================================================

    /**
     * Attach a listener only when the target exists.
     *
     * Binding used to be a straight `$('#x').addEventListener(...)` chain, so a
     * single missing element (e.g. after a markup change, or when another
     * script replaced part of the DOM) threw and silently killed every later
     * binding — leaving buttons visible but inert.
     */
    function bind(selector, event, handler) {
        const el = document.querySelector(selector);
        if (!el) {
            console.warn('[webui] missing element for ' + selector + ', skipping ' + event);
            return null;
        }
        el.addEventListener(event, handler);
        return el;
    }

    function bindUi() {

        function autoResize() {
            messageInput.style.height = 'auto';
            messageInput.style.height = Math.min(messageInput.scrollHeight, 120) + 'px';
        }

        messageInput.addEventListener('input', autoResize);

        messageInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                sendMessage();
            }
        });

        btnSend.addEventListener('click', sendMessage);
        if (btnAttach && fileInput) {
            btnAttach.addEventListener('click', () => fileInput.click());
            fileInput.addEventListener('change', () => {
                addFiles(fileInput.files);
                fileInput.value = '';
            });
        }
        const inputArea = document.querySelector('.chat-input-area');
        if (inputArea) {
            inputArea.addEventListener('dragover', (e) => {
                e.preventDefault();
                inputArea.classList.add('drag-over');
            });
            inputArea.addEventListener('dragleave', () => inputArea.classList.remove('drag-over'));
            inputArea.addEventListener('drop', (e) => {
                e.preventDefault();
                inputArea.classList.remove('drag-over');
                if (e.dataTransfer && e.dataTransfer.files) addFiles(e.dataTransfer.files);
            });
        }
        btnNewSession.addEventListener('click', () => createNewSession());
        btnClearHistory.addEventListener('click', clearCurrentHistory);
        btnCloseThinkingPanel.addEventListener('click', closeThinkingPanel);

        btnToggleSidebar.addEventListener('click', () => {
            sidebar.classList.toggle('collapsed');
        });

        const btnAddWorkspace = $('#btnAddWorkspace');
        if (btnAddWorkspace) btnAddWorkspace.addEventListener('click', openWorkspacePicker);
        const btnWorkspaceChip = $('#btnWorkspaceChip');
        if (btnWorkspaceChip) btnWorkspaceChip.addEventListener('click', openWorkspacePicker);
        const btnWorkspaceChipAccessory = $('#btnWorkspaceChipAccessory');
        if (btnWorkspaceChipAccessory) btnWorkspaceChipAccessory.addEventListener('click', openWorkspacePicker);

        // Hero workspace chip (rebuilt with the welcome screen)
        chatMessages.addEventListener('click', (e) => {
            if (e.target.closest('[data-open-workspace-picker]')) openWorkspacePicker();
        });

        // Picker modal
        bind('#pickerCancel', 'click', () => closeModal($('#pickerModal')));
        bind('#pickerCancelBtn', 'click', () => closeModal($('#pickerModal')));
        bind('#pickerConfirm', 'click', confirmPicker);
        bind('#pickerUp', 'click', () => {
            if (pickerPath) browseTo(pickerPath + '/..');
        });
        bind('#pickerHome', 'click', () => browseTo('~'));
        bind('#pickerGo', 'click', () => {
            const value = $('#pickerPathInput').value.trim();
            if (value) browseTo(value);
        });
        bind('#pickerPathInput', 'keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                $('#pickerGo').click();
            }
        });
        bind('#pickerShowHidden', 'change', () => browseTo(pickerPath));
        bind('#pickerModal', 'click', (e) => {
            if (e.target === $('#pickerModal')) closeModal($('#pickerModal'));
        });

        // Rename modal
        bind('#wsModalClose', 'click', () => closeModal($('#wsModal')));
        bind('#wsModalCancel', 'click', () => closeModal($('#wsModal')));
        bind('#wsModalConfirm', 'click', confirmRenameWorkspace);
        bind('#wsModalInput', 'keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                confirmRenameWorkspace();
            }
        });
        bind('#wsModal', 'click', (e) => {
            if (e.target === $('#wsModal')) closeModal($('#wsModal'));
        });

        // Remove modal
        bind('#wsDeleteClose', 'click', () => closeModal($('#wsDeleteModal')));
        bind('#wsDeleteCancel', 'click', () => closeModal($('#wsDeleteModal')));
        bind('#wsDeleteConfirm', 'click', confirmRemoveWorkspace);
        bind('#wsDeleteModal', 'click', (e) => {
            if (e.target === $('#wsDeleteModal')) closeModal($('#wsDeleteModal'));
        });

        document.addEventListener('keydown', (e) => {
            if (e.key !== 'Escape') return;
            if (thinkingPanel.classList.contains('open')) {
                closeThinkingPanel();
                return;
            }
            const settingsModal = $('#settingsModal');
            if (settingsModal && settingsModal.classList.contains('open')) {
                closeSettings();
                return;
            }
            closeModal($('#pickerModal'));
            closeModal($('#wsModal'));
            closeModal($('#wsDeleteModal'));
            closeWorkspaceMenus();
        });

        // Set localized placeholder and title attributes
        messageInput.placeholder = t('placeholder_input', 'Type your message... (Enter to send, Shift+Enter for newline)');
        btnSend.title = t('btn_send_title', 'Send message');
        btnToggleSidebar.title = t('btn_toggle_sidebar', 'Toggle sidebar');
        btnClearHistory.title = t('btn_clear_history', 'Clear history');
        btnNewSession.title = t('btn_new_session', 'New Session');
        btnCloseThinkingPanel.title = t('btn_close', 'Close');
        if (btnWorkspaceChip) btnWorkspaceChip.title = t('choose_workspace', 'Choose workspace');
        if (btnWorkspaceChipAccessory) btnWorkspaceChipAccessory.title = t('choose_workspace', 'Choose workspace');
        if (btnAddWorkspace) btnAddWorkspace.title = t('add_workspace', 'Add workspace');
        if (btnAttach) btnAttach.title = t('btn_attach_title', '上传图片或文件');
    }

    // ---------------------------------------------------------------- theme
    const THEME_KEY = 'chiyuki.theme';

    function getThemeMode() {
        try { return localStorage.getItem(THEME_KEY) || 'system'; } catch (e) { return 'system'; }
    }

    function resolveTheme(mode) {
        if (mode === 'system') {
            return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
        }
        return mode;
    }

    function updateThemeSegment(mode) {
        $$('#themeSegmented button').forEach(function (b) {
            b.classList.toggle('active', b.getAttribute('data-theme-mode') === mode);
        });
    }

    function applyTheme(mode) {
        const resolved = resolveTheme(mode);
        document.documentElement.setAttribute('data-theme', resolved);
        updateThemeSegment(mode);
        try {
            window.dispatchEvent(new CustomEvent('chiyuki:themechange', {
                detail: { mode: mode, theme: resolved },
            }));
        } catch (e) { /* ignore */ }
    }

    function setThemeMode(mode) {
        try { localStorage.setItem(THEME_KEY, mode); } catch (e) { /* ignore */ }
        applyTheme(mode);
    }

    // Public helpers so custom-script.js / other extensions can read or
    // change the theme. mode is 'system' | 'light' | 'dark'.
    window.chiyukiTheme = {
        get: function () { return getThemeMode(); },
        resolved: function () { return resolveTheme(getThemeMode()); },
        set: function (mode) { setThemeMode(mode); },
    };

    function initTheme() {
        applyTheme(getThemeMode());
        const media = window.matchMedia('(prefers-color-scheme: light)');
        const onChange = function () {
            if (getThemeMode() === 'system') applyTheme('system');
        };
        if (media.addEventListener) media.addEventListener('change', onChange);
        else if (media.addListener) media.addListener(onChange);

        const toggle = $('#btnThemeToggle');
        if (toggle) {
            toggle.addEventListener('click', function () {
                const next = resolveTheme(getThemeMode()) === 'light' ? 'dark' : 'light';
                setThemeMode(next);
            });
        }
        $$('#themeSegmented button').forEach(function (b) {
            b.addEventListener('click', function () {
                setThemeMode(b.getAttribute('data-theme-mode'));
            });
        });
    }

    // ------------------------------------------------------------- settings
    const settingsState = {
        section: 'general',
        // Shared file editor (used by both 插件配置 and 全局配置).
        groups: [], currentGroup: null, currentFile: null,
        globalFiles: [], currentFormat: 'json',
        original: '', originalData: null, data: null, hints: {},
        editable: false, mode: 'source', sourceDirty: false,
        // General
        general: { web_username: '', thinking_summarize: true },
        // Plugins
        pluginStates: [],
        // Memory
        memoryTab: 'atoms', atoms: [], persistent: [],
        memoryEnabled: true, highlightTimer: null,
    };

    function setSettingsStatus(msg, kind) {
        const el = $('#settingsStatus');
        if (!el) return;
        el.textContent = msg || '';
        el.className = 'settings-status' + (kind ? ' ' + kind : '');
    }

    // ---------------------------------------------------- visual config form

    function cfgPathKey(path) {
        let out = '';
        path.forEach(function (part) {
            if (typeof part === 'number') out += '[' + part + ']';
            else out += (out ? '.' : '') + part;
        });
        return out;
    }

    function cfgSetAt(path, value) {
        let node = settingsState.data;
        for (let i = 0; i < path.length - 1; i++) node = node[path[i]];
        node[path[path.length - 1]] = value;
    }

    function cfgAutoGrow(el) {
        if (!el || el.tagName !== 'TEXTAREA') return;
        el.style.height = 'auto';
        el.style.height = Math.min(el.scrollHeight, 320) + 'px';
    }

    function cfgHint(el, path) {
        const hint = settingsState.hints[cfgPathKey(path)];
        if (!hint) return;
        const div = document.createElement('div');
        div.className = 'cfg-hint';
        div.textContent = hint;
        el.appendChild(div);
    }

    function cfgStringInput(value, path, extraClass) {
        const input = document.createElement('textarea');
        input.className = 'cfg-input' + (extraClass ? ' ' + extraClass : '');
        input.rows = 1;
        input.spellcheck = false;
        input.value = value === null || value === undefined ? '' : String(value);
        input.addEventListener('input', function () {
            cfgSetAt(path, input.value);
            cfgAutoGrow(input);
        });
        requestAnimationFrame(function () { cfgAutoGrow(input); });
        return input;
    }

    function cfgBlankLike(value) {
        if (Array.isArray(value)) return [];
        if (value && typeof value === 'object') {
            const out = {};
            Object.keys(value).forEach(function (k) { out[k] = cfgBlankLike(value[k]); });
            return out;
        }
        if (typeof value === 'number') return 0;
        if (typeof value === 'boolean') return false;
        return '';
    }

    function cfgBuildGroup(title, obj, path, isRoot) {
        const group = document.createElement('div');
        group.className = 'cfg-group' + (isRoot ? ' cfg-root' : '');
        if (title !== null && title !== undefined && title !== '') {
            const head = document.createElement('div');
            head.className = 'cfg-group-title';
            head.textContent = title;
            cfgHint(head, path);
            group.appendChild(head);
        }
        Object.keys(obj).forEach(function (k) {
            group.appendChild(cfgBuildField(k, obj[k], path.concat(k)));
        });
        return group;
    }

    function cfgBuildList(title, arr, path) {
        const group = document.createElement('div');
        group.className = 'cfg-list';
        if (title) {
            const head = document.createElement('div');
            head.className = 'cfg-group-title';
            head.textContent = title;
            cfgHint(head, path);
            group.appendChild(head);
        }

        const items = document.createElement('div');
        items.className = 'cfg-list-items';
        arr.forEach(function (item, index) {
            const itemPath = path.concat(index);
            const row = document.createElement('div');
            row.className = 'cfg-list-item';
            if (item !== null && typeof item === 'object') {
                row.appendChild(cfgBuildGroup(null, item, itemPath, false));
            } else {
                row.appendChild(cfgStringInput(item, itemPath));
            }
            const del = document.createElement('button');
            del.type = 'button';
            del.className = 'cfg-icon-btn';
            del.title = t('settings_remove_item', 'Remove');
            del.textContent = '×';
            del.addEventListener('click', function () {
                arr.splice(index, 1);
                renderSettingsForm();
            });
            row.appendChild(del);
            items.appendChild(row);
        });
        group.appendChild(items);

        const add = document.createElement('button');
        add.type = 'button';
        add.className = 'cfg-add-btn';
        add.textContent = '+ ' + t('settings_add_item', 'Add item');
        add.addEventListener('click', function () {
            const template = arr.length ? arr[0] : '';
            if (template !== null && typeof template === 'object') arr.push(cfgBlankLike(template));
            else if (typeof template === 'number') arr.push(0);
            else if (typeof template === 'boolean') arr.push(false);
            else arr.push('');
            renderSettingsForm();
        });
        group.appendChild(add);
        return group;
    }

    function cfgBuildField(key, value, path) {
        if (Array.isArray(value)) return cfgBuildList(key, value, path);
        if (value !== null && typeof value === 'object') {
            return cfgBuildGroup(key, value, path, false);
        }

        const row = document.createElement('div');
        row.className = 'cfg-field';
        const label = document.createElement('label');
        label.className = 'cfg-label';
        label.textContent = key;
        row.appendChild(label);

        const control = document.createElement('div');
        control.className = 'cfg-control';

        if (typeof value === 'boolean') {
            const sw = document.createElement('label');
            sw.className = 'cfg-switch';
            const cb = document.createElement('input');
            cb.type = 'checkbox';
            cb.checked = value;
            cb.addEventListener('change', function () { cfgSetAt(path, cb.checked); });
            const track = document.createElement('span');
            track.className = 'cfg-switch-track';
            sw.appendChild(cb);
            sw.appendChild(track);
            control.appendChild(sw);
        } else if (typeof value === 'number') {
            const num = document.createElement('input');
            num.type = 'number';
            num.className = 'cfg-input cfg-number';
            num.value = String(value);
            num.addEventListener('input', function () {
                const n = Number(num.value);
                cfgSetAt(path, num.value === '' || isNaN(n) ? 0 : n);
            });
            control.appendChild(num);
        } else {
            control.appendChild(cfgStringInput(value, path));
        }

        row.appendChild(control);
        cfgHint(row, path);
        return row;
    }

    function renderSettingsForm() {
        const host = $('#settingsForm');
        if (!host) return;
        host.innerHTML = '';
        if (!settingsState.editable || !settingsState.data
                || typeof settingsState.data !== 'object') {
            const note = document.createElement('div');
            note.className = 'settings-form-unsupported';
            note.textContent = t('settings_form_unsupported',
                'This format cannot be edited visually; use Source mode.');
            host.appendChild(note);
            return;
        }
        if (Array.isArray(settingsState.data)) {
            host.appendChild(cfgBuildList('', settingsState.data, []));
        } else {
            host.appendChild(cfgBuildGroup(null, settingsState.data, [], true));
        }
    }

    function setSettingsMode(mode) {
        settingsState.mode = mode;
        const codeEditor = $('#settingsCodeEditor');
        const form = $('#settingsForm');
        const seg = $('#settingsModeSegmented');
        if (seg) {
            seg.querySelectorAll('button').forEach(function (b) {
                b.classList.toggle('active', b.getAttribute('data-mode') === mode);
            });
        }
        const hasFile = !!settingsState.currentFile;
        if (codeEditor) codeEditor.style.display = (mode === 'source' && hasFile) ? 'block' : 'none';
        if (form) form.style.display = (mode === 'form' && hasFile) ? 'block' : 'none';
        if (mode === 'source' && hasFile) updateHighlight();
    }

    // ------------------------------------------------- source highlighting

    function updateHighlight() {
        const editor = $('#settingsEditor');
        const wrapper = $('#settingsCodeEditor');
        const code = $('#settingsHighlight');
        if (!editor || !code || !wrapper) return;
        if (!window.hljs) {
            wrapper.classList.add('no-highlight');
            return;
        }
        wrapper.classList.remove('no-highlight');
        const text = editor.value;
        code.textContent = text + (text.endsWith('\n') ? ' ' : '');
        code.className = 'hljs language-' + (settingsState.currentFormat || 'plaintext');
        try {
            window.hljs.highlightElement(code);
        } catch (e) { /* keep plain text on failure */ }
        // Match the overlay scroll to the textarea.
        const pre = wrapper.querySelector('.code-highlight');
        if (pre) {
            pre.scrollTop = editor.scrollTop;
            pre.scrollLeft = editor.scrollLeft;
        }
    }

    function scheduleHighlight() {
        if (settingsState.highlightTimer) clearTimeout(settingsState.highlightTimer);
        settingsState.highlightTimer = setTimeout(updateHighlight, 120);
    }

    async function switchSettingsMode(mode) {
        if (mode === settingsState.mode) return;
        if (mode === 'form' && settingsState.sourceDirty) {
            // Re-parse the (unsaved) source so the form reflects it.
            const editor = $('#settingsEditor');
            try {
                const res = await fetch('/api/settings/config/parse', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ path: settingsState.currentFile.path, content: editor.value }),
                });
                const data = await res.json();
                if (!data.success || !data.editable) {
                    setSettingsStatus((data && data.parse_error) || (data && data.error) || 'parse failed', 'err');
                    return;
                }
                settingsState.data = data.data;
                settingsState.hints = data.hints || {};
                settingsState.editable = true;
                settingsState.sourceDirty = false;
                renderSettingsForm();
            } catch (e) {
                setSettingsStatus(String(e), 'err');
                return;
            }
        }
        setSettingsMode(mode);
    }

    // ------------------------------------------------------------ settings ui

    async function openSettings() {
        const modal = $('#settingsModal');
        if (modal) modal.classList.add('open');
        await setSettingsSection(settingsState.section || 'general');
    }

    function closeSettings() {
        const modal = $('#settingsModal');
        if (modal) modal.classList.remove('open');
    }

    async function loadSettingsGroups() {
        setSettingsStatus('');
        try {
            const res = await fetch('/api/settings/plugins');
            const data = await res.json();
            settingsState.groups = data.groups || [];
        } catch (e) {
            settingsState.groups = [];
            setSettingsStatus(t('settings_load_failed', 'Failed to load configurations') + ': ' + e, 'err');
        }
        renderSettingsGroups();
    }

    function renderSettingsGroups() {
        const list = $('#settingsGroupList');
        if (!list) return;
        list.innerHTML = '';
        settingsState.groups.forEach(function (g) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'settings-group-item';
            const dot = document.createElement('span');
            dot.className = 'settings-group-dot' + (g.loaded ? ' loaded' : '');
            const name = document.createElement('span');
            name.className = 'settings-group-name';
            name.textContent = g.name;
            btn.appendChild(dot);
            btn.appendChild(name);
            btn.addEventListener('click', function () { selectSettingsGroup(g); });
            g._el = btn;
            list.appendChild(btn);
        });
        if (settingsState.groups.length) {
            selectSettingsGroup(settingsState.groups[0]);
        } else {
            selectSettingsFile(null, null);
        }
    }

    function selectSettingsGroup(group) {
        settingsState.currentGroup = group;
        settingsState.groups.forEach(function (g) {
            if (g._el) g._el.classList.toggle('active', g === group);
        });
        renderSettingsFiles(group);
    }

    function renderSettingsFiles(group) {
        const tabs = $('#settingsFileTabs');
        if (!tabs) return;
        tabs.innerHTML = '';
        const files = (group && group.files) || [];
        files.forEach(function (f) {
            const b = document.createElement('button');
            b.type = 'button';
            b.className = 'settings-file-tab';
            b.textContent = f.name;
            b.addEventListener('click', function () { selectSettingsFile(group, f); });
            f._el = b;
            tabs.appendChild(b);
        });
        if (files.length) selectSettingsFile(group, files[0]);
        else selectSettingsFile(null, null);
    }

    async function selectSettingsFile(group, file, keepMode) {
        const activeList = (group && group.files) ? group.files : settingsState.globalFiles;
        (activeList || []).forEach(function (f) {
            if (f._el) f._el.classList.toggle('active', f === file);
        });
        settingsState.currentGroup = group;
        settingsState.currentFile = file;
        settingsState.sourceDirty = false;
        const codeEditor = $('#settingsCodeEditor');
        const form = $('#settingsForm');
        const empty = $('#settingsEmpty');
        const seg = $('#settingsModeSegmented');
        if (!file) {
            if (codeEditor) codeEditor.style.display = 'none';
            const editor = $('#settingsEditor');
            if (editor) editor.value = '';
            if (form) { form.style.display = 'none'; form.innerHTML = ''; }
            if (empty) empty.style.display = 'flex';
            if (seg) seg.style.display = 'none';
            settingsState.data = null;
            settingsState.editable = false;
            settingsState.currentFormat = 'json';
            setSettingsStatus('');
            return;
        }
        if (empty) empty.style.display = 'none';
        if (seg) seg.style.display = 'flex';
        setSettingsStatus(t('settings_loading', 'Loading...'));
        try {
            const res = await fetch('/api/settings/config?path=' + encodeURIComponent(file.path));
            const data = await res.json();
            if (!data.success) {
                setSettingsStatus(data.error || 'load failed', 'err');
                return;
            }
            settingsState.original = data.content;
            settingsState.originalData = data.data ? JSON.parse(JSON.stringify(data.data)) : null;
            settingsState.data = data.data;
            settingsState.hints = data.hints || {};
            settingsState.editable = !!data.editable;
            settingsState.currentFormat = data.format || 'json';
            const editor = $('#settingsEditor');
            if (editor) editor.value = data.content;
            renderSettingsForm();
            setSettingsMode(keepMode ? settingsState.mode : (settingsState.editable ? 'form' : 'source'));
            setSettingsStatus(file.path + (data.parse_error ? ' — ' + data.parse_error : ''));
        } catch (e) {
            setSettingsStatus(String(e), 'err');
        }
    }

    async function saveSettings() {
        if (settingsState.section === 'general') return saveGeneral();
        return saveSettingsFile();
    }

    async function saveSettingsFile() {
        const file = settingsState.currentFile;
        if (!file) return;
        setSettingsStatus(t('settings_saving', 'Saving...'));
        const body = { path: file.path };
        if (settingsState.mode === 'form') {
            body.data = settingsState.data;
        } else {
            const editor = $('#settingsEditor');
            body.content = editor ? editor.value : '';
        }
        try {
            const res = await fetch('/api/settings/config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            });
            const data = await res.json();
            if (!data.success) {
                setSettingsStatus(data.error || 'save failed', 'err');
                return;
            }
            const reload = data.reload || {};
            await selectSettingsFile(settingsState.currentGroup, file, true);
            setSettingsStatus(reload.note || t('settings_saved', 'Saved'), reload.ok ? 'ok' : 'err');
        } catch (e) {
            setSettingsStatus(String(e), 'err');
        }
    }

    async function refreshSettingsGroups() {
        try {
            const res = await fetch('/api/settings/plugins');
            const data = await res.json();
            const groups = data.groups || [];
            const currentId = settingsState.currentGroup && settingsState.currentGroup.id;
            settingsState.groups = groups;
            renderSettingsGroups();
            if (currentId) {
                const match = groups.find(function (g) { return g.id === currentId; });
                if (match) selectSettingsGroup(match);
            }
        } catch (e) { /* ignore */ }
    }

    function resetSettings() {
        if (settingsState.section === 'general') {
            loadGeneral();
            setGeneralStatus(t('settings_reset_done', 'Changes discarded'));
            return;
        }
        if (!settingsState.currentFile) return;
        if (settingsState.mode === 'form') {
            settingsState.data = settingsState.originalData
                ? JSON.parse(JSON.stringify(settingsState.originalData)) : settingsState.data;
            renderSettingsForm();
        } else {
            const editor = $('#settingsEditor');
            if (editor) {
                editor.value = settingsState.original;
                settingsState.sourceDirty = false;
            }
        }
        setSettingsStatus(t('settings_reset_done', 'Changes discarded'));
    }

    // ---------------------------------------------------------- pane status

    function setPaneStatus(sel, msg, kind) {
        const el = $(sel);
        if (!el) return;
        el.textContent = msg || '';
        el.className = 'settings-pane-status' + (kind ? ' ' + kind : '');
    }

    function setGeneralStatus(msg, kind) { setPaneStatus('#settingsGeneralStatus', msg, kind); }
    function setPluginStatus(msg, kind) { setPaneStatus('#settingsPluginStatus', msg, kind); }
    function setMemoryStatus(msg, kind) { setPaneStatus('#memoryStatus', msg, kind); }

    // ------------------------------------------------------------ sections

    async function setSettingsSection(section) {
        settingsState.section = section;
        document.querySelectorAll('.settings-nav-item').forEach(function (b) {
            b.classList.toggle('active', b.getAttribute('data-section') === section);
        });
        const show = function (id, visible) {
            const el = $(id);
            if (el) el.style.display = visible ? 'flex' : 'none';
        };
        show('#settingsPaneGeneral', section === 'general');
        show('#settingsPanePlugins', section === 'plugins');
        show('#settingsPaneFiles', section === 'configs' || section === 'global');
        show('#settingsPaneMemory', section === 'memory');

        const actions = $('#settingsActions');
        if (actions) {
            actions.style.display = (section === 'general' || section === 'configs'
                || section === 'global') ? 'flex' : 'none';
        }
        const side = $('#settingsGroupSide');
        if (side) side.style.display = section === 'configs' ? 'flex' : 'none';
        const empty = $('#settingsEmpty');
        if (empty && section !== 'configs' && section !== 'global') empty.style.display = 'none';

        if (section === 'general') await loadGeneral();
        else if (section === 'plugins') await loadPlugins();
        else if (section === 'configs') await loadSettingsGroups();
        else if (section === 'global') await loadGlobalFiles();
        else if (section === 'memory') await loadMemory();
    }

    // ------------------------------------------------------------- general

    async function loadGeneral() {
        try {
            const res = await fetch('/api/settings/general');
            const data = await res.json();
            if (data.success) {
                settingsState.general = {
                    web_username: data.web_username || '',
                    thinking_summarize: !!data.thinking_summarize,
                };
            }
        } catch (e) { /* keep current */ }
        const userEl = $('#generalUsername');
        if (userEl) userEl.value = settingsState.general.web_username;
        setThinkingMode(settingsState.general.thinking_summarize ? 'summary' : 'raw');
        setGeneralStatus('');
    }

    function setThinkingMode(mode) {
        settingsState.general.thinking_summarize = (mode === 'summary');
        const seg = $('#generalThinkingSeg');
        if (seg) {
            seg.querySelectorAll('button').forEach(function (b) {
                b.classList.toggle('active', b.getAttribute('data-thinking') === mode);
            });
        }
    }

    async function saveGeneral() {
        const userEl = $('#generalUsername');
        const username = userEl ? userEl.value.trim() : '';
        setGeneralStatus(t('settings_saving', 'Saving...'));
        try {
            const res = await fetch('/api/settings/general', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    web_username: username,
                    thinking_summarize: settingsState.general.thinking_summarize,
                }),
            });
            const data = await res.json();
            if (!data.success) {
                setGeneralStatus(data.error || 'save failed', 'err');
                return;
            }
            settingsState.general.web_username = data.web_username || '';
            setGeneralStatus(t('settings_saved', 'Saved') + ' · '
                + (data.thinking_summarize
                    ? t('settings_thinking_summary', 'Summary')
                    : t('settings_thinking_raw', 'Raw')), 'ok');
        } catch (e) {
            setGeneralStatus(String(e), 'err');
        }
    }

    // ------------------------------------------------------------- plugins

    function makeSwitch(checked, disabled, onChange) {
        const sw = document.createElement('label');
        sw.className = 'cfg-switch';
        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.checked = !!checked;
        cb.disabled = !!disabled;
        cb.addEventListener('change', function () { onChange(cb.checked); });
        const track = document.createElement('span');
        track.className = 'cfg-switch-track';
        sw.appendChild(cb);
        sw.appendChild(track);
        return sw;
    }

    async function loadPlugins() {
        setPluginStatus(t('settings_loading', 'Loading...'));
        try {
            const res = await fetch('/api/settings/plugins/manage');
            const data = await res.json();
            settingsState.pluginStates = data.plugins || [];
            setPluginStatus('');
        } catch (e) {
            settingsState.pluginStates = [];
            setPluginStatus(String(e), 'err');
        }
        renderPlugins();
    }

    function renderPlugins() {
        const list = $('#settingsPluginList');
        if (!list) return;
        list.innerHTML = '';
        if (!settingsState.pluginStates.length) {
            const empty = document.createElement('div');
            empty.className = 'settings-memory-empty';
            empty.textContent = t('settings_no_plugins', 'No plugins available');
            list.appendChild(empty);
            return;
        }
        settingsState.pluginStates.forEach(function (p) {
            const item = document.createElement('div');
            item.className = 'settings-plugin-item';

            const info = document.createElement('div');
            info.className = 'settings-plugin-info';
            const name = document.createElement('div');
            name.className = 'settings-plugin-name';
            name.textContent = p.name;
            const desc = document.createElement('div');
            desc.className = 'settings-plugin-desc';
            desc.textContent = p.description || '';
            info.appendChild(name);
            info.appendChild(desc);
            item.appendChild(info);

            if (p.locked) {
                const lock = document.createElement('span');
                lock.className = 'settings-plugin-lock';
                lock.textContent = t('settings_plugin_locked', 'Protected');
                item.appendChild(lock);
            }

            item.appendChild(makeSwitch(p.enabled, p.locked, function (checked) {
                setPluginEnabled(p.name, checked);
            }));

            const reload = document.createElement('button');
            reload.type = 'button';
            reload.className = 'btn-secondary';
            reload.textContent = t('settings_plugin_reload', 'Reload');
            reload.disabled = !!p.locked;
            reload.addEventListener('click', function () { reloadPluginByName(p.name); });
            item.appendChild(reload);

            list.appendChild(item);
        });
    }

    async function setPluginEnabled(name, enabled) {
        setPluginStatus(t('settings_plugin_applying', 'Applying...'));
        try {
            const res = await fetch('/api/settings/plugins/manage', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ name: name, enabled: enabled }),
            });
            const data = await res.json();
            if (data.plugins) settingsState.pluginStates = data.plugins;
            setPluginStatus(data.success
                ? (enabled
                    ? t('settings_plugin_enabled', 'Enabled')
                    : t('settings_plugin_disabled', 'Disabled'))
                : (data.error || t('settings_plugin_apply_failed', 'Operation failed')),
                data.success ? 'ok' : 'err');
        } catch (e) {
            setPluginStatus(String(e), 'err');
        }
        renderPlugins();
    }

    async function reloadPluginByName(name) {
        setPluginStatus(t('settings_plugin_reloading', 'Reloading...'));
        try {
            const res = await fetch('/api/settings/plugins/reload', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ name: name }),
            });
            const data = await res.json();
            if (data.plugins) settingsState.pluginStates = data.plugins;
            setPluginStatus(data.success
                ? t('settings_plugin_reloaded', 'Reloaded')
                : (data.error || t('settings_plugin_reload_failed', 'Reload failed')),
                data.success ? 'ok' : 'err');
        } catch (e) {
            setPluginStatus(String(e), 'err');
        }
        renderPlugins();
    }

    // -------------------------------------------------------- global files

    async function loadGlobalFiles() {
        setSettingsStatus(t('settings_loading', 'Loading...'));
        try {
            const res = await fetch('/api/settings/global');
            const data = await res.json();
            settingsState.globalFiles = data.files || [];
        } catch (e) {
            settingsState.globalFiles = [];
            setSettingsStatus(String(e), 'err');
        }
        renderGlobalTabs();
    }

    function renderGlobalTabs() {
        const tabs = $('#settingsFileTabs');
        if (!tabs) return;
        tabs.innerHTML = '';
        settingsState.globalFiles.forEach(function (f) {
            const b = document.createElement('button');
            b.type = 'button';
            b.className = 'settings-file-tab';
            b.textContent = f.name;
            b.addEventListener('click', function () { selectSettingsFile(null, f); });
            f._el = b;
            tabs.appendChild(b);
        });
        if (settingsState.globalFiles.length) {
            selectSettingsFile(null, settingsState.globalFiles[0]);
        } else {
            selectSettingsFile(null, null);
        }
    }

    // -------------------------------------------------------------- memory

    function parseTags(text) {
        return String(text || '')
            .split(/[,，]/)
            .map(function (s) { return s.trim(); })
            .filter(Boolean);
    }

    async function loadMemory() {
        await refreshMemory();
    }

    async function refreshMemory() {
        if (settingsState.memoryTab === 'atoms') await loadAtoms();
        else await loadPersistent();
    }

    async function loadAtoms() {
        const list = $('#memoryList');
        if (list) list.innerHTML = '<div class="settings-memory-empty">'
            + escapeHtml(t('settings_memory_loading', 'Loading…')) + '</div>';
        const q = $('#memoryQuery') ? $('#memoryQuery').value : '';
        try {
            const res = await fetch('/api/memory/atoms?include_weak=true&limit=500&query='
                + encodeURIComponent(q));
            const data = await res.json();
            settingsState.atoms = data.memories || [];
            settingsState.memoryEnabled = data.enabled !== false;
        } catch (e) {
            settingsState.atoms = [];
        }
        renderMemory();
    }

    async function loadPersistent() {
        const list = $('#memoryList');
        if (list) list.innerHTML = '<div class="settings-memory-empty">'
            + escapeHtml(t('settings_memory_loading', 'Loading…')) + '</div>';
        try {
            const res = await fetch('/api/memory/persistent');
            const data = await res.json();
            settingsState.persistent = data.memories || [];
            settingsState.memoryEnabled = data.enabled !== false;
        } catch (e) {
            settingsState.persistent = [];
        }
        renderMemory();
    }

    function renderMemory() {
        const list = $('#memoryList');
        if (!list) return;
        list.innerHTML = '';
        if (!settingsState.memoryEnabled) {
            list.innerHTML = '<div class="settings-memory-empty">'
                + escapeHtml(t('settings_memory_not_enabled',
                    'Long-term memory plugin is not enabled')) + '</div>';
            return;
        }
        const isAtom = settingsState.memoryTab === 'atoms';
        const items = isAtom ? settingsState.atoms : settingsState.persistent;
        if (!items.length) {
            list.innerHTML = '<div class="settings-memory-empty">'
                + escapeHtml(t('settings_memory_empty', 'No memories yet')) + '</div>';
            return;
        }
        items.forEach(function (m) {
            const item = document.createElement('div');
            item.className = 'settings-memory-item';

            const body = document.createElement('div');
            body.className = 'settings-memory-body';
            const content = document.createElement('div');
            content.className = 'settings-memory-content';
            content.textContent = m.content || '';
            body.appendChild(content);

            const meta = document.createElement('div');
            meta.className = 'settings-memory-meta';
            const bits = [String(m.type || 'unknown')];
            if (m.importance !== undefined && m.importance !== null) bits.push('★' + m.importance);
            if (isAtom && m.status) bits.push(m.status);
            if (isAtom && m.scope) bits.push(m.scope);
            bits.forEach(function (txt) {
                const span = document.createElement('span');
                span.textContent = txt;
                meta.appendChild(span);
            });
            (m.tags || []).forEach(function (tag) {
                const span = document.createElement('span');
                span.className = 'settings-memory-tag';
                span.textContent = tag;
                meta.appendChild(span);
            });
            body.appendChild(meta);
            item.appendChild(body);

            const del = document.createElement('button');
            del.type = 'button';
            del.className = 'btn-secondary';
            del.textContent = t('settings_memory_delete', 'Delete');
            del.addEventListener('click', function () { deleteMemory(m); });
            item.appendChild(del);

            list.appendChild(item);
        });
    }

    async function deleteMemory(m) {
        try {
            let res;
            if (settingsState.memoryTab === 'atoms') {
                res = await fetch('/api/memory/atoms/' + encodeURIComponent(m.atom_id), {
                    method: 'DELETE',
                });
            } else {
                res = await fetch('/api/memory/persistent', {
                    method: 'DELETE',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ content: m.content }),
                });
            }
            const data = await res.json();
            if (!data.success) {
                setMemoryStatus(data.error || t('settings_memory_delete_failed', 'Delete failed'), 'err');
                return;
            }
            setMemoryStatus(t('settings_memory_deleted', 'Deleted'), 'ok');
            refreshMemory();
        } catch (e) {
            setMemoryStatus(String(e), 'err');
        }
    }

    async function addMemory() {
        const contentEl = $('#memoryContent');
        const content = contentEl ? contentEl.value.trim() : '';
        if (!content) {
            setMemoryStatus(t('settings_memory_content_required', 'Content cannot be empty'), 'err');
            return;
        }
        const type = $('#memoryType') ? $('#memoryType').value : 'factual';
        const importance = $('#memoryImportance')
            ? (Number($('#memoryImportance').value) || 7) : 7;
        const tags = parseTags($('#memoryTags') ? $('#memoryTags').value : '');
        const isAtom = settingsState.memoryTab === 'atoms';
        const url = isAtom ? '/api/memory/atoms' : '/api/memory/persistent';
        setMemoryStatus(t('settings_memory_adding', 'Adding...'));
        try {
            const res = await fetch(url, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    content: content, type: type,
                    importance: importance, tags: tags,
                }),
            });
            const data = await res.json();
            if (!data.success) {
                setMemoryStatus(data.error || t('settings_memory_add_failed', 'Add failed'), 'err');
                return;
            }
            if (contentEl) contentEl.value = '';
            const tagsEl = $('#memoryTags');
            if (tagsEl) tagsEl.value = '';
            setMemoryStatus(t('settings_memory_added', 'Added'), 'ok');
            refreshMemory();
        } catch (e) {
            setMemoryStatus(String(e), 'err');
        }
    }

    function initSettings() {
        const openBtn = $('#btnSettings');
        if (openBtn) openBtn.addEventListener('click', openSettings);

        const closeBtn = $('#settingsClose');
        if (closeBtn) closeBtn.addEventListener('click', closeSettings);
        const modal = $('#settingsModal');
        if (modal) {
            modal.addEventListener('click', function (e) {
                if (e.target === modal) closeSettings();
            });
        }
        document.querySelectorAll('.settings-nav-item').forEach(function (b) {
            b.addEventListener('click', function () {
                setSettingsSection(b.getAttribute('data-section'));
            });
        });

        const saveBtn = $('#settingsSave');
        if (saveBtn) saveBtn.addEventListener('click', saveSettings);
        const resetBtn = $('#settingsReset');
        if (resetBtn) resetBtn.addEventListener('click', resetSettings);

        const seg = $('#settingsModeSegmented');
        if (seg) {
            seg.querySelectorAll('button').forEach(function (b) {
                b.addEventListener('click', function () {
                    switchSettingsMode(b.getAttribute('data-mode'));
                });
            });
        }

        const editor = $('#settingsEditor');
        if (editor) {
            editor.addEventListener('input', function () {
                settingsState.sourceDirty = true;
                scheduleHighlight();
            });
            editor.addEventListener('scroll', function () {
                const pre = document.querySelector('#settingsCodeEditor .code-highlight');
                if (pre) {
                    pre.scrollTop = editor.scrollTop;
                    pre.scrollLeft = editor.scrollLeft;
                }
            });
        }

        const thinkSeg = $('#generalThinkingSeg');
        if (thinkSeg) {
            thinkSeg.querySelectorAll('button').forEach(function (b) {
                b.addEventListener('click', function () {
                    setThinkingMode(b.getAttribute('data-thinking'));
                });
            });
        }

        const memTabs = $('#settingsMemoryTabs');
        if (memTabs) {
            memTabs.querySelectorAll('button').forEach(function (b) {
                b.addEventListener('click', function () {
                    settingsState.memoryTab = b.getAttribute('data-memtab');
                    memTabs.querySelectorAll('button').forEach(function (x) {
                        x.classList.toggle('active', x === b);
                    });
                    const addBtn = $('#memoryAdd');
                    if (addBtn) addBtn.textContent = t('settings_memory_add', 'Add');
                    refreshMemory();
                });
            });
        }
        const memRefresh = $('#memoryRefresh');
        if (memRefresh) memRefresh.addEventListener('click', refreshMemory);
        const memAdd = $('#memoryAdd');
        if (memAdd) memAdd.addEventListener('click', addMemory);
        const memQuery = $('#memoryQuery');
        if (memQuery) {
            memQuery.addEventListener('keydown', function (e) {
                if (e.key === 'Enter') { e.preventDefault(); refreshMemory(); }
            });
        }
    }

    // Bind after the DOM exists, and never let one failure disable the UI.
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', runUiSetup);
    } else {
        runUiSetup();
    }

    function runUiSetup() {
        try {
            bindUi();
        } catch (e) {
            console.error('[webui] UI setup failed', e);
        }
        // Keep these independent: a theme failure must not leave the settings
        // dialog (or any other feature) unbound.
        try {
            initTheme();
        } catch (e) {
            console.error('[webui] theme setup failed', e);
        }
        try {
            initSettings();
        } catch (e) {
            console.error('[webui] settings setup failed', e);
        }
        messageInput.focus();
    }
})();
