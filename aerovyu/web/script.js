/* ═══════════════════════════════════════════════════════════════
   AeroVyu Intelligent Dashboard — Client Logic
   Connects to /api/agents/status, /api/chat/stream, /api/chat/send
   No external dependencies — vanilla JS only
   ═══════════════════════════════════════════════════════════════ */

(function () {
    'use strict';

    // ── DOM refs ─────────────────────────────────────────────────
    const chatScroll   = document.getElementById('chat-scroll');
    const chatInput    = document.getElementById('chat-input');
    const btnSend      = document.getElementById('btn-send');
    const btnClear     = document.getElementById('btn-clear');
    const agentList    = document.getElementById('agent-list');
    const agentCount   = document.getElementById('agent-count');
    const agentsGrid   = document.getElementById('agents-grid');
    const clockEl      = document.getElementById('clock');
    const healthEl     = document.getElementById('system-health');
    const healthLabel  = document.getElementById('health-label');
    const healthSub    = document.getElementById('health-sub');
    const healthOrb    = document.getElementById('health-orb');
    const logList      = document.getElementById('log-list');
    const sysBadge     = document.getElementById('sys-badge');
    const sysBadgeLabel= document.getElementById('sys-badge-label');
    const panelTitle   = document.getElementById('panel-title');
    const panelSub     = document.getElementById('panel-sub');

    // Stats
    const statTotal    = document.getElementById('stat-total-agents');
    const statOnline   = document.getElementById('stat-online-agents');
    const statCaps     = document.getElementById('stat-total-caps');
    const statUptime   = document.getElementById('stat-uptime');

    // Nav
    const navBtns      = document.querySelectorAll('.nav-btn');
    const sections     = document.querySelectorAll('.section');

    // ── State ────────────────────────────────────────────────────
    const bootTime     = Date.now();
    const MAX_LOGS     = 50;
    let agentData      = {};
    let isSending      = false;
    let currentSection = 'chat';

    // ── Guild ordering (cosmetic grouping) ───────────────────────
    const GUILD_MAP = {
        'orchestrator':  'Orchestration',
        'demo':          'Core',
        'ui':            'UI',
        'data':          'Data Intake',
        'storage':       'Data Management',
        'compliance':    'Security & Compliance',
        'quant':         'Quantitative & Finance',
        'engineering':   'Engineering & Code',
        'output':        'Output & Docs',
        'specialist':    'Specialist',
        'interface':     'Telegram',
        'confidence':    'Orchestration'
    };

    const SECTION_TITLES = {
        'chat':     ['Chat', 'Multi-agent pipeline interface'],
        'agents':   ['Agents', 'Guild registry and status'],
        'voice':    ['Voice Notes', 'Telegram voice recordings archive'],
        'system':   ['System', 'Health, metrics, and events'],
        'settings': ['Settings', 'Preferences and configuration']
    };

    // ── Helpers ──────────────────────────────────────────────────
    function timeStr() {
        return new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    }

    function uptimeStr() {
        const s = Math.floor((Date.now() - bootTime) / 1000);
        if (s < 60) return s + 's';
        if (s < 3600) return Math.floor(s / 60) + 'm ' + (s % 60) + 's';
        const h = Math.floor(s / 3600);
        const m = Math.floor((s % 3600) / 60);
        return h + 'h ' + m + 'm';
    }

    function escapeHtml(str) {
        const div = document.createElement('div');
        div.textContent = str;
        return div.innerHTML;
    }

    function resolveGuild(caps) {
        if (!caps || !caps.length) return 'Core';
        const first = caps[0];
        const prefix = first.split('.')[0];
        return GUILD_MAP[prefix] || prefix.charAt(0).toUpperCase() + prefix.slice(1);
    }

    // ── Clock ────────────────────────────────────────────────────
    function updateClock() {
        clockEl.textContent = timeStr();
        statUptime.textContent = uptimeStr();
    }
    setInterval(updateClock, 1000);
    updateClock();

    // ── Navigation ───────────────────────────────────────────────
    navBtns.forEach(function (btn) {
        btn.addEventListener('click', function () {
            const sectionId = btn.getAttribute('data-section');
            switchSection(sectionId);
        });
    });

    function switchSection(sectionId) {
        currentSection = sectionId;

        // Update nav buttons
        navBtns.forEach(function (b) {
            b.classList.toggle('active', b.getAttribute('data-section') === sectionId);
        });

        // Update sections
        sections.forEach(function (s) {
            s.classList.toggle('active', s.id === 'section-' + sectionId);
        });

        // Update header
        const titles = SECTION_TITLES[sectionId] || ['AeroVyu', ''];
        panelTitle.textContent = titles[0];
        panelSub.textContent = titles[1];
    }

    // ── Activity Logging ─────────────────────────────────────────
    function addLog(level, msg) {
        var entry = document.createElement('div');
        entry.className = 'log-row';
        entry.innerHTML =
            '<span class="log-time">' + timeStr() + '</span>' +
            '<span class="log-lvl ' + level + '">' + level.toUpperCase() + '</span>' +
            '<span class="log-msg">' + escapeHtml(msg) + '</span>';

        logList.insertBefore(entry, logList.firstChild);

        while (logList.children.length > MAX_LOGS) {
            logList.removeChild(logList.lastChild);
        }
    }

    // ── Agent Status Polling ─────────────────────────────────────
    async function fetchAgentStatus() {
        try {
            var res = await fetch('/api/agents/status');
            if (!res.ok) throw new Error('Status endpoint returned ' + res.status);
            agentData = await res.json();
            renderSidebarAgents(agentData);
            renderAgentsGrid(agentData);
            updateStats(agentData);
            updateHealth(true, 'System Healthy', 'All agents operational');
        } catch (err) {
            updateHealth(false, 'System Degraded', 'Cannot reach AeroVyu kernel');
            addLog('warn', 'Agent status poll failed: ' + err.message);
        }
    }

    function updateHealth(online, label, sub) {
        healthEl.className = 'health-indicator ' + (online ? 'healthy' : 'degraded');
        healthLabel.textContent = label;
        healthSub.textContent = sub;
        healthOrb.textContent = online ? '✅' : '⚠️';

        sysBadge.className = 'status-badge ' + (online ? 'healthy' : 'degraded');
        sysBadgeLabel.textContent = online ? 'System Healthy' : 'System Degraded';

        var dot = sysBadge.querySelector('.status-dot');
        if (dot) {
            dot.className = 'status-dot ' + (online ? 'healthy' : 'degraded');
        }
    }

    function renderSidebarAgents(data) {
        var entries = Object.entries(data);
        agentCount.textContent = entries.length;

        // Group by guild
        var guilds = {};
        entries.forEach(function (pair) {
            var aid = pair[0], info = pair[1];
            var guild = resolveGuild(info.capabilities);
            if (!guilds[guild]) guilds[guild] = [];
            guilds[guild].push({ id: aid, status: info.status || 'online', caps: info.capabilities || [] });
        });

        var html = '';
        Object.keys(guilds).sort().forEach(function (guildName) {
            html += '<div class="guild-header">' + escapeHtml(guildName) + '</div>';
            guilds[guildName].forEach(function (agent) {
                var statusClass = agent.status === 'online' ? 'online' : (agent.status === 'warning' ? 'warning' : 'offline');
                html +=
                    '<div class="agent-list-item" title="' + escapeHtml(agent.caps.join(', ')) + '">' +
                        '<div class="agent-list-dot ' + statusClass + '"></div>' +
                        '<div class="agent-list-name">' + escapeHtml(agent.id) + '</div>' +
                        '<div class="agent-list-caps">' + agent.caps.length + '</div>' +
                    '</div>';
            });
        });

        agentList.innerHTML = html || '<div class="guild-header">No agents registered</div>';
    }

    function renderAgentsGrid(data) {
        var entries = Object.entries(data);
        var html = '';
        entries.forEach(function (pair) {
            var aid = pair[0], info = pair[1];
            var status = info.status || 'online';
            var caps = info.capabilities || [];
            var cbState = info.circuit_breaker || 'closed';
            var guild = resolveGuild(caps);

            html +=
                '<div class="agent-card">' +
                    '<div class="ac-header">' +
                        '<div class="ac-dot ' + status + '"></div>' +
                        '<div class="ac-name">' + escapeHtml(aid) + '</div>' +
                        '<span class="ac-cb ' + cbState + '">' + cbState + '</span>' +
                    '</div>' +
                    '<div class="ac-guild">' + escapeHtml(guild) + '</div>' +
                    '<div class="ac-caps">' +
                        caps.map(function (c) { return '<span class="cap-pill">' + escapeHtml(c) + '</span>'; }).join('') +
                    '</div>' +
                '</div>';
        });
        agentsGrid.innerHTML = html || '<div style="color:var(--text-muted);padding:2rem;">No agents registered on bus</div>';
    }

    function updateStats(data) {
        var entries = Object.entries(data);
        var total = entries.length;
        var online = entries.filter(function (p) { return (p[1].status || 'online') === 'online'; }).length;
        var capsSet = new Set();
        entries.forEach(function (p) {
            (p[1].capabilities || []).forEach(function (c) { capsSet.add(c); });
        });

        statTotal.textContent = total;
        statOnline.textContent = online;
        statCaps.textContent = capsSet.size;
    }

    setInterval(fetchAgentStatus, 10000);
    fetchAgentStatus();

    // ── Chat Messages ────────────────────────────────────────────
    function saveMessageToHistory(text, type) {
        try {
            var history = [];
            var historyStr = localStorage.getItem('aerovyu_chat_history');
            if (historyStr) {
                history = JSON.parse(historyStr);
            }
            if (!Array.isArray(history)) {
                history = [];
            }
            history.push({
                type: type,
                text: text,
                timestamp: new Date().toISOString()
            });
            if (history.length > 100) {
                history = history.slice(history.length - 100);
            }
            localStorage.setItem('aerovyu_chat_history', JSON.stringify(history));
        } catch (e) {
            console.error('Failed to save message to history:', e);
        }
    }

    function loadChatHistory() {
        try {
            var historyStr = localStorage.getItem('aerovyu_chat_history');
            if (historyStr) {
                var history = JSON.parse(historyStr);
                if (Array.isArray(history) && history.length > 0) {
                    chatScroll.innerHTML = ''; // Clear default welcome message
                    history.forEach(function (msg) {
                        appendMsg(msg.text, msg.type, false);
                    });
                }
            }
        } catch (e) {
            console.error('Failed to load chat history:', e);
        }
    }

    function appendMsg(text, type, shouldSave = true) {
        var row = document.createElement('div');
        row.className = 'msg-row ' + type;

        var bubble = document.createElement('div');
        bubble.className = 'msg-bubble';

        if (type === 'agent' || type === 'bot') {
            bubble.innerHTML = renderMarkdown(text);
        } else if (type === 'system') {
            bubble.innerHTML = '<span style="color:var(--accent);font-family:var(--mono);font-size:0.8em;">' + escapeHtml(text) + '</span>';
        } else {
            bubble.textContent = text;
        }

        row.appendChild(bubble);

        var ts = document.createElement('div');
        ts.className = 'msg-timestamp';
        ts.textContent = timeStr();
        row.appendChild(ts);

        chatScroll.appendChild(row);
        chatScroll.scrollTop = chatScroll.scrollHeight;

        if (shouldSave) {
            saveMessageToHistory(text, type);
        }
    }


    function showTyping() {
        var row = document.createElement('div');
        row.className = 'msg-row agent';
        row.id = 'typing-indicator';
        row.innerHTML =
            '<div class="msg-bubble">' +
                '<div class="typing-indicator"><span></span><span></span><span></span></div>' +
            '</div>';
        chatScroll.appendChild(row);
        chatScroll.scrollTop = chatScroll.scrollHeight;
    }

    function hideTyping() {
        var el = document.getElementById('typing-indicator');
        if (el) el.remove();
    }

    function renderMarkdown(text) {
        var escaped = escapeHtml(text);
        escaped = escaped.replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>');
        escaped = escaped.replace(/`([^`]+)`/g, '<code style="background:rgba(0,210,255,0.08);padding:0.125rem 0.375rem;border-radius:4px;font-family:var(--font-mono);font-size:0.8em;">$1</code>');
        escaped = escaped.replace(/^### (.+)$/gm, '<strong style="display:block;margin-top:0.75rem;color:var(--accent);">$1</strong>');
        escaped = escaped.replace(/^## (.+)$/gm, '<strong style="display:block;margin-top:0.75rem;font-size:1.1em;color:var(--accent);">$1</strong>');
        escaped = escaped.replace(/^# (.+)$/gm, '<strong style="display:block;margin-top:0.75rem;font-size:1.25em;color:var(--accent);">$1</strong>');
        escaped = escaped.replace(/(https?:\/\/[^\s]+)/g, '<a href="$1" target="_blank" style="color:var(--accent);">$1</a>');
        return escaped;
    }

    // ── Clear Chat ───────────────────────────────────────────────
    const welcomeHtml =
        '<div class="msg-row bot">' +
            '<div class="msg-content">' +
                '<div class="msg-bubble">' +
                    'నమస్కారం! Welcome to AeroVyu.<br><br>' +
                    'I\'m your sovereign multi-agent system. Ask me to scrape websites, translate content, analyse documents, generate reports, review code, or run any pipeline the guilds support.<br><br>' +
                    'Type a command below to begin.' +
                '</div>' +
                '<div class="msg-ts" aria-label="Timestamp">System</div>' +
            '</div>' +
        '</div>';

    btnClear.addEventListener('click', function () {
        chatScroll.innerHTML = welcomeHtml;
        localStorage.removeItem('aerovyu_chat_history');
        addLog('info', 'Chat cleared');
    });

    // ── Send Pipeline Execution ──────────────────────────────────
    async function sendPrompt() {
        var msg = chatInput.value.trim();
        if (!msg || isSending) return;

        isSending = true;
        btnSend.disabled = true;
        chatInput.value = '';

        appendMsg(msg, 'user');
        addLog('info', 'User dispatched: ' + msg.substring(0, 80));
        showTyping();

        try {
            var url = '/api/chat/stream?message=' + encodeURIComponent(msg);
            var eventSource = new EventSource(url);

            eventSource.onmessage = function (event) {
                hideTyping();
                try {
                    var data = JSON.parse(event.data);

                    if (data.status === 'error') {
                        appendMsg('⚠ Pipeline Error: ' + (data.error || 'Unknown error'), 'agent');
                        addLog('error', 'Pipeline failed: ' + (data.error || 'unknown'));
                        eventSource.close();
                        resetSend();
                    } else if (data.status === 'done') {
                        appendMsg(data.result || 'Pipeline completed.', 'agent');
                        addLog('ok', 'Pipeline completed successfully');
                        eventSource.close();
                        resetSend();
                    } else {
                        var statusUpper = (data.status || '').toUpperCase();
                        appendMsg('[' + statusUpper + '] ' + (data.message || ''), 'system');
                        addLog('info', statusUpper + ': ' + (data.message || '').substring(0, 60));
                    }
                } catch (e) {
                    appendMsg(event.data, 'system');
                }
            };

            eventSource.onerror = function () {
                hideTyping();
                eventSource.close();
                if (isSending) {
                    appendMsg('⚠ Connection lost during pipeline execution.', 'agent');
                    addLog('warn', 'SSE connection lost');
                }
                resetSend();
            };

        } catch (err) {
            hideTyping();
            appendMsg('⚠ Failed to initiate pipeline: ' + err.message, 'agent');
            addLog('error', 'Send failed: ' + err.message);
            resetSend();
        }
    }

    function resetSend() {
        isSending = false;
        btnSend.disabled = false;
        chatInput.focus();
    }

    // ── Event Bindings ───────────────────────────────────────────
    btnSend.addEventListener('click', sendPrompt);
    chatInput.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            sendPrompt();
        }
    });

    // ── Settings toggles ─────────────────────────────────────────
    document.querySelectorAll('.btn-toggle').forEach(function (btn) {
        btn.addEventListener('click', function () {
            var pref = btn.getAttribute('data-pref');
            var val = btn.getAttribute('data-value');
            if (!pref) return;

            // Update visual state
            var group = btn.parentElement;
            group.querySelectorAll('.btn-toggle').forEach(function (b) {
                b.classList.remove('selected');
            });
            btn.classList.add('selected');

            // Persist to localStorage
            localStorage.setItem('pref_' + pref, val);

            addLog('info', 'Setting ' + pref + ' = ' + val);
        });
    });

    // Load preferences from localStorage and apply them visually
    const preferences = {
        lang: localStorage.getItem('pref_lang') || 'en',
        output: localStorage.getItem('pref_output') || 'text',
        notify_pipeline: localStorage.getItem('pref_notify_pipeline') || 'on',
        notify_health: localStorage.getItem('pref_notify_health') || 'on'
    };

    Object.keys(preferences).forEach(function (pref) {
        var val = preferences[pref];
        var buttons = document.querySelectorAll('.btn-toggle[data-pref="' + pref + '"]');
        buttons.forEach(function (btn) {
            btn.classList.toggle('selected', btn.getAttribute('data-value') === val);
        });
    });

    // Load Chat History
    loadChatHistory();

    // ── Helper cookie reader ─────────────────────────────────────
    function getCookie(name) {
        var value = "; " + document.cookie;
        var parts = value.split("; " + name + "=");
        if (parts.length === 2) return parts.pop().split(";").shift();
        return "";
    }

    // ── First Run Modal Checking ─────────────────────────────────
    async function checkFirstRun() {
        try {
            var res = await fetch('/api/system/first_run');
            if (res.ok) {
                var data = await res.json();
                if (data.first_run) {
                    var modal = document.getElementById('first-run-modal');
                    var display = document.getElementById('recovery-key-display');
                    if (modal && display) {
                        display.textContent = data.recovery_key;
                        modal.style.display = 'block';
                    }
                }
            }
        } catch (e) {
            console.error('Failed to check first run state:', e);
        }
    }

    var btnAckKey = document.getElementById('btn-ack-key');
    if (btnAckKey) {
        btnAckKey.addEventListener('click', async function () {
            try {
                var csrf = getCookie('csrf_token');
                var res = await fetch('/api/system/first_run/acknowledge', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-AeroVyu-Session': csrf
                    }
                });
                if (res.ok) {
                    document.getElementById('first-run-modal').style.display = 'none';
                    addLog('ok', 'First-run recovery key acknowledged');
                } else {
                    addLog('error', 'Failed to acknowledge first-run key');
                }
            } catch (err) {
                addLog('error', 'Error acknowledging first-run key: ' + err.message);
            }
        });
    }

    var btnCopyKey = document.getElementById('btn-copy-key');
    if (btnCopyKey) {
        btnCopyKey.addEventListener('click', function () {
            var display = document.getElementById('recovery-key-display');
            if (display) {
                navigator.clipboard.writeText(display.textContent.trim()).then(function () {
                    btnCopyKey.textContent = 'Copied!';
                    setTimeout(function () { btnCopyKey.textContent = 'Copy Key'; }, 2000);
                    addLog('info', 'Recovery key copied to clipboard');
                }).catch(function (err) {
                    addLog('error', 'Failed to copy key: ' + err.message);
                });
            }
        });
    }

    // ── Backup Now Button ────────────────────────────────────────
    var btnTriggerBackup = document.getElementById('btn-trigger-backup');
    if (btnTriggerBackup) {
        btnTriggerBackup.addEventListener('click', async function () {
            btnTriggerBackup.disabled = true;
            btnTriggerBackup.textContent = 'Backing up...';
            addLog('info', 'Triggering secure system backup...');
            try {
                var csrf = getCookie('csrf_token');
                var res = await fetch('/api/backup', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-AeroVyu-Session': csrf
                    }
                });
                if (res.ok) {
                    var data = await res.json();
                    if (data.status === 'success' || data.status === 'ok') {
                        addLog('ok', 'Backup created successfully: ' + data.path + ' (' + data.size_bytes + ' bytes)');
                        alert('✅ Backup created successfully!\nPath: ' + data.path + '\nSize: ' + data.size_bytes + ' bytes');
                    } else {
                        addLog('error', 'Backup failed: ' + (data.error || 'Unknown error'));
                        alert('❌ Backup failed: ' + (data.error || 'Unknown error'));
                    }
                } else {
                    addLog('error', 'Backup request returned ' + res.status);
                    alert('❌ Backup request failed.');
                }
            } catch (err) {
                addLog('error', 'Backup error: ' + err.message);
                alert('❌ Backup error: ' + err.message);
            } finally {
                btnTriggerBackup.disabled = false;
                btnTriggerBackup.textContent = 'Backup Now';
            }
        });
    }

    // ── Feeds Health status checking ─────────────────────────────
    async function checkFeedsHealth() {
        try {
            var res = await fetch('/api/feeds/status');
            if (res.ok) {
                var data = await res.json();
                var urls = Object.keys(data);
                var badge = document.getElementById('feed-health-badge');
                var countSpan = document.getElementById('broken-feed-count');
                if (badge && countSpan) {
                    if (urls.length > 0) {
                        countSpan.textContent = urls.length;
                        badge.style.display = 'flex';
                    } else {
                        badge.style.display = 'none';
                    }
                }
                window.brokenFeedsData = data;
            }
        } catch (e) {
            console.error('Failed to fetch feeds health:', e);
        }
    }

    var feedHealthBadge = document.getElementById('feed-health-badge');
    if (feedHealthBadge) {
        feedHealthBadge.addEventListener('click', function () {
            var modal = document.getElementById('broken-feeds-modal');
            var list = document.getElementById('broken-feeds-list');
            if (modal && list) {
                list.innerHTML = '';
                var data = window.brokenFeedsData || {};
                var urls = Object.keys(data);
                if (urls.length === 0) {
                    list.innerHTML = '<div style="color:var(--text-muted);padding:1rem;text-align:center;">No broken feeds! All sources healthy.</div>';
                } else {
                    urls.forEach(function (url) {
                        var item = data[url];
                        var row = document.createElement('div');
                        row.style.background = 'rgba(255,255,255,0.03)';
                        row.style.border = '1px solid rgba(249,115,22,0.3)';
                        row.style.borderRadius = '6px';
                        row.style.padding = '0.75rem';
                        row.style.marginBottom = '0.5rem';
                        row.innerHTML = 
                            '<div style="font-weight:700;color:#f97316;margin-bottom:0.25rem;">' + escapeHtml(item.source || 'unknown').toUpperCase() + ' (' + escapeHtml(item.region || 'worldwide') + ')</div>' +
                            '<div style="font-family:monospace;font-size:0.8rem;word-break:break-all;color:#e2e8f0;margin-bottom:0.25rem;">' + escapeHtml(item.url) + '</div>' +
                            '<div style="font-size:0.75rem;color:var(--text-muted);">Failed checks: <strong style="color:#f97316;">' + item.failures + '</strong> | Detected: ' + escapeHtml(item.timestamp || 'unknown') + '</div>';
                        list.appendChild(row);
                    });
                }
                modal.style.display = 'block';
            }
        });
    }

    var btnCloseBrokenFeeds = document.getElementById('btn-close-broken-feeds');
    if (btnCloseBrokenFeeds) {
        btnCloseBrokenFeeds.addEventListener('click', function () {
            document.getElementById('broken-feeds-modal').style.display = 'none';
        });
    }

    // ── City Mapping Configuration ───────────────────────────────
    async function loadCityMappings() {
        try {
            var res = await fetch('/api/config/city_mappings');
            if (res.ok) {
                var mappings = await res.json();
                renderCityMappings(mappings);
            }
        } catch (e) {
            console.error('Failed to load city mappings:', e);
        }
    }

    function renderCityMappings(mappings) {
        var tbody = document.getElementById('city-mapping-tbody');
        if (!tbody) return;
        tbody.innerHTML = '';
        
        var entries = Object.entries(mappings);
        if (entries.length === 0) {
            tbody.innerHTML = '<tr><td colspan="3" style="text-align:center;color:var(--text-muted);padding:1rem;">No mappings configured</td></tr>';
            return;
        }
        
        entries.forEach(function (pair) {
            var city = pair[0];
            var region = pair[1];
            var row = document.createElement('tr');
            row.style.borderBottom = '1px solid rgba(255,255,255,0.05)';
            row.innerHTML = 
                '<td style="padding:0.5rem 0;font-family:monospace;">' + escapeHtml(city) + '</td>' +
                '<td style="padding:0.5rem 0;font-family:monospace;color:#00d2ff;">' + escapeHtml(region) + '</td>' +
                '<td style="padding:0.5rem 0;text-align:right;"><button class="btn-delete-mapping" data-city="' + escapeHtml(city) + '" style="background:rgba(239,68,68,0.15);color:#ef4444;border:1px solid #ef4444;padding:0.2rem 0.5rem;border-radius:3px;font-size:0.75rem;cursor:pointer;">Delete</button></td>';
            tbody.appendChild(row);
        });

        tbody.querySelectorAll('.btn-delete-mapping').forEach(function (btn) {
            btn.addEventListener('click', async function () {
                var cityToDelete = btn.getAttribute('data-city');
                if (confirm('Are you sure you want to delete the mapping for "' + cityToDelete + '"?')) {
                    delete mappings[cityToDelete];
                    await saveCityMappings(mappings);
                }
            });
        });
    }

    async function saveCityMappings(mappings) {
        try {
            var csrf = getCookie('csrf_token');
            var res = await fetch('/api/config/city_mappings', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-AeroVyu-Session': csrf
                },
                body: JSON.stringify(mappings)
            });
            if (res.ok) {
                addLog('ok', 'City mappings updated');
                renderCityMappings(mappings);
            } else {
                addLog('error', 'Failed to save city mappings');
            }
        } catch (err) {
            addLog('error', 'Error saving city mappings: ' + err.message);
        }
    }

    var btnAddMapping = document.getElementById('btn-add-mapping');
    if (btnAddMapping) {
        btnAddMapping.addEventListener('click', async function () {
            var cityInput = document.getElementById('add-city-name');
            var regionInput = document.getElementById('add-region-name');
            if (!cityInput || !regionInput) return;
            
            var city = cityInput.value.trim().toLowerCase();
            var region = regionInput.value.trim().toLowerCase();
            if (!city || !region) {
                alert('Please enter both city and region names.');
                return;
            }
            
            try {
                var res = await fetch('/api/config/city_mappings');
                if (res.ok) {
                    var mappings = await res.json();
                    mappings[city] = region;
                    await saveCityMappings(mappings);
                    cityInput.value = '';
                    regionInput.value = '';
                }
            } catch (err) {
                addLog('error', 'Failed to load mappings before add: ' + err.message);
            }
        });
    }

    // ── PIN Auth ─────────────────────────────────────────────────
    var pinModal = document.getElementById('pin-modal');
    var pinInput = document.getElementById('pin-input');
    var pinError = document.getElementById('pin-error');
    var pinUnlocked = false;

    async function checkPinRequired() {
        try {
            var res = await fetch('/api/auth/pin/status');
            if (res.ok) {
                var data = await res.json();
                if (data.pin_enabled) {
                    pinModal.style.display = 'flex';
                    if (pinInput) pinInput.focus();
                } else {
                    pinUnlocked = true;
                }
            }
        } catch (e) {
            // If PIN check fails, allow access (graceful degradation)
            pinUnlocked = true;
        }
    }

    window.submitPin = async function () {
        if (!pinInput) return;
        var pin = pinInput.value.trim();
        if (!pin) { if (pinError) pinError.textContent = 'Please enter your PIN.'; return; }
        try {
            var res = await fetch('/api/auth/pin', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ pin: pin })
            });
            if (res.ok) {
                pinUnlocked = true;
                pinModal.style.display = 'none';
                pinInput.value = '';
                if (pinError) pinError.textContent = '';
                addLog('ok', 'Dashboard PIN verified — access granted');
            } else {
                if (pinError) pinError.textContent = 'Incorrect PIN. Please try again.';
                pinInput.value = '';
                pinInput.focus();
            }
        } catch (e) {
            if (pinError) pinError.textContent = 'Error verifying PIN: ' + e.message;
        }
    };

    // ── Voice Notes ───────────────────────────────────────────────
    window.loadVoiceNotes = async function () {
        var listEl = document.getElementById('voice-notes-list');
        var countEl = document.getElementById('voice-notes-count');
        if (!listEl) return;
        try {
            var res = await fetch('/api/voice_notes');
            if (!res.ok) throw new Error('HTTP ' + res.status);
            var data = await res.json();
            var notes = data.voice_notes || [];
            if (countEl) countEl.textContent = notes.length;
            if (notes.length === 0) {
                listEl.innerHTML = '<div style="color: #9ca3af; text-align: center; padding: 2rem;">No voice notes archived yet. Send a voice message on Telegram to create one.</div>';
                return;
            }
            var html = notes.map(function (note) {
                return '<div style="background: rgba(17,24,39,0.7); border: 1px solid rgba(255,255,255,0.07); border-radius: 8px; padding: 0.75rem 1rem; display: flex; align-items: center; gap: 1rem;">' +
                    '<span style="font-size: 1.5rem;">🎙️</span>' +
                    '<div style="flex: 1; min-width: 0;">' +
                        '<div style="font-size: 0.85rem; color: #f3f4f6; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">' + escapeHtml(note.filename) + '</div>' +
                        '<div style="font-size: 0.75rem; color: #9ca3af; margin-top: 0.2rem;">' + note.size_kb + ' KB &middot; ' + note.modified + '</div>' +
                    '</div>' +
                    '<audio controls preload="none" style="height: 32px; max-width: 200px;">' +
                        '<source src="/api/voice_notes/play/' + encodeURIComponent(note.filename) + '" type="audio/ogg">' +
                        'Your browser does not support audio playback.' +
                    '</audio>' +
                '</div>';
            }).join('');
            listEl.innerHTML = html;
        } catch (err) {
            if (listEl) listEl.innerHTML = '<div style="color: #f87171; text-align: center; padding: 2rem;">Failed to load voice notes: ' + escapeHtml(err.message) + '</div>';
            addLog('error', 'Voice notes load failed: ' + err.message);
        }
    };

    // ── Backup Health ─────────────────────────────────────────────
    async function loadBackupHealth() {
        try {
            var res = await fetch('/api/backup/health');
            if (!res.ok) return;
            var data = await res.json();
            var lastEl = document.getElementById('bh-last');
            var countEl = document.getElementById('bh-count');
            var sizeEl = document.getElementById('bh-size');
            var freeEl = document.getElementById('bh-free');
            if (lastEl) lastEl.textContent = data.last_successful_backup || 'never';
            if (countEl) countEl.textContent = data.backup_count !== undefined ? data.backup_count : '—';
            if (sizeEl) sizeEl.textContent = data.backup_size_mb !== undefined ? data.backup_size_mb + ' MB' : '—';
            if (freeEl) freeEl.textContent = data.free_space_mb !== undefined && data.free_space_mb >= 0 ? data.free_space_mb + ' MB' : 'Unknown';
        } catch (e) {
            // Silently ignore — backup agent may not be running
        }
    }

    // ── Key file download ─────────────────────────────────────────
    var btnDownloadKey = document.getElementById('btn-download-key');
    if (btnDownloadKey) {
        btnDownloadKey.addEventListener('click', function () {
            var keyText = document.getElementById('recovery-key-display');
            if (!keyText) return;
            var key = keyText.textContent.trim();
            var blob = new Blob(['AeroVyu Recovery Key\n\n' + key + '\n\nGenerated: ' + new Date().toISOString()], { type: 'text/plain' });
            var url = URL.createObjectURL(blob);
            var a = document.createElement('a');
            a.href = url;
            a.download = 'aerovyu-recovery-key.txt';
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            URL.revokeObjectURL(url);
            addLog('ok', 'Recovery key downloaded as aerovyu-recovery-key.txt');
        });
    }

    // ── Backup now button update ──────────────────────────────────
    var btnBackup = document.getElementById('btn-trigger-backup');
    if (btnBackup) {
        btnBackup.addEventListener('click', async function () {
            btnBackup.disabled = true;
            btnBackup.textContent = 'Backing up...';
            try {
                var csrf = getCookie('csrf_token');
                var res = await fetch('/api/backup', {
                    method: 'POST',
                    headers: { 'X-AeroVyu-Session': csrf }
                });
                var data = await res.json();
                if (data.status === 'ok' || data.status === 'success') {
                    addLog('ok', 'Backup complete: ' + (data.path || ''));
                    await loadBackupHealth(); // refresh stats immediately
                } else {
                    addLog('error', 'Backup failed: ' + (data.error || 'Unknown error'));
                }
            } catch (e) {
                addLog('error', 'Backup request failed: ' + e.message);
            } finally {
                btnBackup.disabled = false;
                btnBackup.textContent = 'Backup Now';
            }
        });
    }

    // ── Start dynamic dashboard loads ────────────────────────────
    checkPinRequired();
    checkFirstRun();
    checkFeedsHealth();
    loadCityMappings();
    loadBackupHealth();
    loadVoiceNotes();

    // Poll feeds health every 15 seconds
    setInterval(checkFeedsHealth, 15000);
    // Refresh backup health every 5 minutes
    setInterval(loadBackupHealth, 300000);

    // ── Initial log entry ────────────────────────────────────────
    addLog('ok', 'Dashboard initialized — connected to AeroVyu kernel');

})();