/* Nomad KJ Control — Application Logic */

// --- Logging ---

const logArea = document.getElementById('log-area');

// --- Undo/Redo History (server-side, shared across all KJ devices) ---
//
// History lives in the backend (rotation_history table), so it survives a
// service restart and reflects every writer — singer self-submissions, other
// devices, download completions. Undo is two-phase: a preview shows exactly
// what will change, and only an explicit confirm applies it. This replaces the
// old per-browser snapshot stack that silently clobbered concurrent changes.

const rotationHistory = {
    // Mirror of the server's history counts, refreshed by the rotation poll.
    latest: { undo: 0, redo: 0, undo_label: null, redo_label: null },

    async undo() { await this._run('undo'); },
    async redo() { await this._run('redo'); },

    async _run(direction) {
        // Phase 1: preview (no confirm) — applies nothing server-side.
        let preview;
        showRotationIndicator('spin');
        try {
            const resp = await fetch('/rotation/' + direction, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({}),
            });
            preview = await resp.json();
            if (!resp.ok) { showRotationIndicator('error'); return; }
        } catch (e) {
            showRotationIndicator('error');
            return;
        }

        if (preview.success === false) {
            // Stack empty (e.g. another device already used it) — just resync.
            showRotationIndicator('success');
            fetchRotation();
            return;
        }

        if (!confirm(this._previewMessage(direction, preview))) {
            showRotationIndicator('success');
            return;
        }

        // Phase 2: apply, guarded by the revision the preview was computed
        // against. If the rotation changed in between, the server rejects with
        // "stale" and we re-preview so the KJ confirms the real diff.
        showRotationIndicator('spin');
        try {
            const resp = await fetch('/rotation/' + direction, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ confirm: true, expected_rev: preview.rev }),
            });
            const data = await resp.json();
            if (data.success === false && data.reason === 'stale') {
                log('Rotation changed since preview — re-checking…', 'warn');
                // Reload+render the current rotation so the UI matches the
                // freshly-previewed diff, then re-preview.
                await fetchRotation();
                await this._run(direction);
                return;
            }
            if (!resp.ok || data.success === false) {
                showRotationIndicator('error');
                return;
            }
            if (data.entries) {
                rotationData = data.entries;
                renderRotation(rotationData);
                if (data.singer_stats) { renderSingerStats(data.singer_stats); }
            }
            this.updateButtons(data.history);
            showRotationIndicator('success');
        } catch (e) {
            showRotationIndicator('error');
        }
    },

    _previewMessage(direction, preview) {
        const d = preview.diff || { removed: [], added: [], changed: [] };
        const verb = direction === 'undo' ? 'Undo' : 'Redo';
        const fmt = (e) => `${e.singer}${e.song_artist ? ' — ' + e.song_artist : ''}`;
        const lines = [`${verb}: ${preview.label || 'last change'}`, ''];
        if (d.removed.length) {
            lines.push(`Will REMOVE ${d.removed.length}:`);
            d.removed.forEach(e => lines.push('  − ' + fmt(e)));
        }
        if (d.added.length) {
            lines.push(`Will ADD BACK ${d.added.length}:`);
            d.added.forEach(e => lines.push('  + ' + fmt(e)));
        }
        if (d.changed.length) {
            lines.push(`Will CHANGE ${d.changed.length}:`);
            d.changed.forEach(e => lines.push(
                `  ~ ${fmt(e)} (${e.before ? e.before.status : '?'} → ${e.status})`));
        }
        if (!d.removed.length && !d.added.length && !d.changed.length) {
            lines.push('(reorder only — no singers added or removed)');
        }
        lines.push('', 'Continue?');
        return lines.join('\n');
    },

    updateButtons(history) {
        if (history) this.latest = history;
        const h = this.latest || { undo: 0, redo: 0 };
        const undoBtn = document.getElementById('rotation-undo-btn');
        const redoBtn = document.getElementById('rotation-redo-btn');
        if (undoBtn) {
            undoBtn.disabled = !h.undo;
            undoBtn.title = h.undo
                ? `Undo${h.undo_label ? ' “' + h.undo_label + '”' : ''} (${h.undo} left)`
                : 'Nothing to undo';
        }
        if (redoBtn) {
            redoBtn.disabled = !h.redo;
            redoBtn.title = h.redo
                ? `Redo${h.redo_label ? ' “' + h.redo_label + '”' : ''} (${h.redo} left)`
                : 'Nothing to redo';
        }
    },
};

// --- Singer picker: suggest tonight's singers while typing a name ---
// Picking a listed singer keeps their exact spelling. That matters beyond
// tidiness: a singer's phone finds songs the KJ typed in by matching the names
// that phone has submitted under, so "Ashlee" vs "Ashlee A" would leave the
// song off their My songs. 📱 marks singers who have the phone app.

const knownSingers = { list: [], fetchedAt: 0, pending: null };
const KNOWN_SINGERS_TTL_MS = 15000;

function loadKnownSingers() {
    if (Date.now() - knownSingers.fetchedAt < KNOWN_SINGERS_TTL_MS) {
        return Promise.resolve(knownSingers.list);
    }
    if (!knownSingers.pending) {
        knownSingers.pending = fetch('/rotation/singers/known')
            .then(r => (r.ok ? r.json() : { singers: knownSingers.list }))
            .then(d => {
                knownSingers.list = d.singers || [];
                knownSingers.fetchedAt = Date.now();
                return knownSingers.list;
            })
            .catch(() => knownSingers.list)
            .finally(() => { knownSingers.pending = null; });
    }
    return knownSingers.pending;
}

// Same folding as the server's sing._fold_name: case/accent-insensitive,
// punctuation treated as spaces.
function foldSingerName(name) {
    return (name || '').normalize('NFKD').replace(/[\u0300-\u036f]/g, '')
        .replace(/[^\p{L}\p{N}\s]/gu, ' ').toLowerCase().split(/\s+/).filter(Boolean).join(' ');
}

// How likely two singer names are the same person (0 = unrelated). Used to
// float probable duplicates to the top of the Merge modal: "Ashlee" ↔
// "Ashlee R" (same first name), "Ash" ↔ "Ashlee R" (prefix), "Ashley" ↔
// "Ashlee" (a typo in the first name).
function singerNameSimilarity(a, b) {
    const fa = foldSingerName(a);
    const fb = foldSingerName(b);
    if (!fa || !fb) return 0;
    if (fa === fb) return 100;
    const [firstA] = fa.split(' ');
    const [firstB] = fb.split(' ');
    if (firstA === firstB) return 80;
    const short = fa.length <= fb.length ? fa : fb;
    const long = short === fa ? fb : fa;
    if (short.length >= 3 && long.startsWith(short)) return 60;
    if (firstA.length >= 3 && firstB.length >= 3
            && (firstA.startsWith(firstB) || firstB.startsWith(firstA))) return 50;
    const budget = Math.max(firstA.length, firstB.length) >= 7 ? 2 : 1;
    if (Math.min(firstA.length, firstB.length) >= 4 && firstA[0] === firstB[0]
            && editDistance(firstA, firstB) <= budget) return 40;
    return 0;
}

function editDistance(a, b) {
    const prev = Array.from({ length: b.length + 1 }, (_, j) => j);
    for (let i = 1; i <= a.length; i++) {
        let diag = prev[0];
        prev[0] = i;
        for (let j = 1; j <= b.length; j++) {
            const tmp = prev[j];
            prev[j] = Math.min(prev[j] + 1, prev[j - 1] + 1,
                diag + (a[i - 1] === b[j - 1] ? 0 : 1));
            diag = tmp;
        }
    }
    return prev[b.length];
}

// Rank known singers against what's typed: exact → name prefix → word prefix
// → substring. `auto` is the index to pre-highlight, set only for a sure match
// (the exact name, or the first name of exactly one singer — the same
// conservative rule the phone uses for duet partners), so Tab/Enter on a
// genuinely new name still adds it as typed.
function rankSingerSuggestions(typed, list, exclude) {
    const q = foldSingerName(typed);
    if (!q) return { items: [], auto: -1 };
    const excluded = new Set((exclude || []).map(foldSingerName));
    const scored = [];
    for (const s of list) {
        const fold = foldSingerName(s.name);
        if (!fold || excluded.has(fold)) continue;
        let score = -1;
        if (fold === q) score = 0;
        else if (fold.startsWith(q)) score = 1;
        else if (fold.split(' ').some(w => w.startsWith(q))) score = 2;
        else if (fold.includes(q)) score = 3;
        if (score >= 0) scored.push({ ...s, fold, score });
    }
    scored.sort((a, b) => a.score - b.score || a.name.localeCompare(b.name));
    const items = scored.slice(0, 8);
    let auto = items.findIndex(s => s.fold === q);
    if (auto < 0 && !q.includes(' ')) {
        const firstNameHits = scored.filter(s => s.fold.split(' ')[0] === q);
        if (firstNameHits.length === 1) auto = items.indexOf(firstNameHits[0]);
    }
    return { items, auto };
}

// Attach the dropdown to a singer <input> inside a .singer-input-container.
// Must be attached BEFORE the input's own keydown handler: when the dropdown
// consumes a key it stops the others from seeing it. Enter picks and then
// lets the form's own Enter handling (jump to the song field) carry on.
function attachSingerSuggest(input, { onPick, getExcluded }) {
    const container = input.closest('.singer-input-container') || input.parentNode;
    const box = document.createElement('div');
    box.className = 'singer-suggest hidden';
    container.appendChild(box);
    let items = [];
    let active = -1;

    const close = () => { box.classList.add('hidden'); box.innerHTML = ''; items = []; active = -1; };
    const paint = () => {
        box.innerHTML = '';
        if (!items.length) { box.classList.add('hidden'); return; }
        items.forEach((s, i) => {
            const row = document.createElement('div');
            row.className = 'singer-suggest-item' + (i === active ? ' active' : '');
            row.textContent = s.name;
            if (s.on_phone) {
                const phone = document.createElement('span');
                phone.className = 'singer-suggest-phone';
                phone.textContent = '📱';
                phone.title = 'Has the singer app — can manage their own songs';
                row.appendChild(phone);
            }
            // mousedown (not click) so the input keeps focus.
            row.addEventListener('mousedown', (e) => {
                e.preventDefault();
                e.stopPropagation();
                pick(i);
            });
            box.appendChild(row);
        });
        const hint = document.createElement('div');
        hint.className = 'singer-suggest-hint';
        hint.textContent = active >= 0
            ? 'Tab/Enter: use highlighted · Esc: new singer as typed'
            : '↓ to pick an existing singer · keep typing for a new one';
        box.appendChild(hint);
        box.classList.remove('hidden');
    };
    const refresh = async () => {
        const typed = input.value;
        const list = await loadKnownSingers();
        if (input.value !== typed) return;   // typed on while loading
        const ranked = rankSingerSuggestions(typed, list, getExcluded ? getExcluded() : []);
        items = ranked.items;
        active = ranked.auto;
        paint();
    };
    const pick = (i) => {
        const s = items[i];
        close();
        if (!s) return;
        input.value = '';
        onPick(s.name);
        input.focus();
    };

    box.addEventListener('click', (e) => e.stopPropagation());
    input.addEventListener('input', refresh);
    input.addEventListener('focus', () => { if (input.value.trim()) refresh(); });
    input.addEventListener('blur', () => setTimeout(close, 150));
    input.addEventListener('keydown', (e) => {
        if (box.classList.contains('hidden') || !items.length) return;
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            e.stopImmediatePropagation();
            const step = e.key === 'ArrowDown' ? 1 : -1;
            active = (active + step + items.length + 1) % (items.length + 1);
            if (active === items.length) active = -1;   // wrap through "none"
            paint();
        } else if (e.key === 'Escape') {
            e.preventDefault();
            e.stopImmediatePropagation();
            close();
        } else if (active >= 0 && (e.key === 'Tab' || e.key === ',' || e.key === '&')) {
            e.preventDefault();
            e.stopImmediatePropagation();
            pick(active);
        } else if (active >= 0 && e.key === 'Enter') {
            pick(active);   // then the form's Enter handler moves on
        }
    });
    return { close };
}

// --- Singer pill input state ---
const singerPillInput = {
    pills: [],

    render() {
        const container = document.getElementById('singer-input-container');
        if (!container) return;
        container.querySelectorAll('.singer-pill').forEach(el => el.remove());
        const input = document.getElementById('rotation-singer');
        this.pills.forEach((name, idx) => {
            const pill = document.createElement('span');
            pill.className = 'singer-pill';
            pill.textContent = name;
            const x = document.createElement('span');
            x.className = 'singer-pill-x';
            x.textContent = '\u00d7';
            x.onclick = (e) => { e.stopPropagation(); this.removePill(idx); };
            pill.appendChild(x);
            container.insertBefore(pill, input);
        });
    },

    addPill(name) {
        const trimmed = name.trim();
        if (!trimmed) return;
        this.pills.push(trimmed);
        this.render();
    },

    removePill(idx) {
        this.pills.splice(idx, 1);
        this.render();
        document.getElementById('rotation-singer').focus();
    },

    clear() {
        this.pills = [];
        this.render();
    },

    getSingers() {
        const input = document.getElementById('rotation-singer');
        const remaining = input ? input.value.trim() : '';
        const all = [...this.pills];
        if (remaining) all.push(remaining);
        return all;
    },
};

function log(message, type = 'info') {
    const entry = document.createElement('div');
    entry.className = `log-entry ${type}`;
    entry.textContent = `[${new Date().toLocaleTimeString()}] ${message}`;
    logArea.prepend(entry);
}

// --- Feedback (#12) ---

function flashElement(el, type = 'success') {
    el.classList.remove('flash-success', 'flash-error');
    void el.offsetWidth; // force reflow to restart animation
    el.classList.add(type === 'success' ? 'flash-success' : 'flash-error');
}

// --- Clipboard ---

function createCopyBtn(text) {
    const btn = document.createElement('button');
    btn.className = 'copy-btn';
    btn.textContent = 'Copy';
    btn.title = 'Copy name to clipboard';
    btn.onclick = (e) => {
        e.stopPropagation();
        navigator.clipboard.writeText(text).then(() => {
            btn.textContent = 'Copied!';
            setTimeout(() => { btn.textContent = 'Copy'; }, 1500);
        });
    };
    return btn;
}

// --- API ---

async function apiCall(endpoint, body) {
    try {
        const response = await fetch(endpoint, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
        });
        const data = await response.json();
        if (!response.ok) {
            let errorMessage = data.error || 'API request failed';
            // Playability hard-block (tier-1): a 422 with a verdict means the
            // file won't actually play. Surface it prominently — a fleeting log
            // line is too easy to miss, leaving the KJ wondering why nothing
            // got added.
            if (response.status === 422 && data.verdict) {
                showPlayabilityToast(errorMessage);
            }
            // The library SSD dropped out — say so loudly, so the KJ replugs
            // it instead of trying version after version of a "bad" file.
            if (response.status === 503 && data.error === 'library_drive_offline') {
                errorMessage = data.message || 'Library drive is offline — replug the SSD';
                showPlayabilityToast(errorMessage);
                if (data.alert) updateSsdAlertBanner(data.alert);
            }
            if (data.vlc_status) {
                errorMessage += ` | VLC Status: ${JSON.stringify(data.vlc_status)}`;
            }
            throw new Error(errorMessage);
        }
        return data;
    } catch (error) {
        log(`API Error: ${error.message}`, 'error');
        return null;
    }
}

// Wraps apiCall() for rotation mutations: on success, updates rotationData
// from data.entries and re-renders. Returns true on success, false on any
// error (HTTP, network, or JSON parse). apiCall() already logs the error.
async function rotationMutate(endpoint, body) {
    const data = await apiCall(endpoint, body);
    if (data === null) return false;
    if (data.entries) {
        // Pre-seed the queue snapshot for any newly-tracked download.
        // Without this, a freshly-created entry's row briefly renders as
        // "failed" — effectiveDownloadStatus treats a missing entry in
        // lastRotationDownloads as "queue item gone" — for ~2s until the
        // next /status poll catches up. Visible as a "failed" flash on
        // every DL & Link click.
        for (const e of data.entries) {
            const id = String(e.id);
            const stored = e.download_status;
            if (e.download_id
                && (stored === 'queued' || stored === 'downloading')
                && !lastRotationDownloads[id]) {
                lastRotationDownloads[id] = { status: stored, file_path: e.file_path };
            }
        }
        rotationData = data.entries;
        renderRotation(rotationData);
    }
    return true;
}


// --- Download Queue ---

const _handledDownloads = new Set();

async function downloadSong() {
    const urlInput = document.getElementById('youtube-url');
    const url = urlInput.value;
    if (!url) {
        log('Please enter a YouTube URL.', 'error');
        return;
    }
    log(`Queuing download: ${url}`);
    const data = await apiCall('/download', { url });
    if (data && data.success) {
        urlInput.value = '';
    }
}

async function uploadFile(input) {
    const file = input.files[0];
    if (!file) return;
    const label = document.getElementById('upload-label');
    const labelText = document.getElementById('upload-label-text');
    const progress = document.getElementById('upload-progress');
    label.classList.add('uploading');
    labelText.textContent = 'Uploading: ' + file.name;
    progress.innerHTML = '<div class="dl-queue-item dl-queue-downloading"><span class="download-spinner"></span><span class="dl-queue-label">' + file.name + '</span></div>';

    const formData = new FormData();
    formData.append('file', file);

    try {
        const resp = await fetch('/upload', { method: 'POST', body: formData });
        const data = await resp.json();
        if (resp.ok && data.success) {
            progress.innerHTML = '<div class="dl-queue-item dl-queue-completed"><span class="dl-queue-icon">✅</span><span class="dl-queue-label">' + (data.filename || file.name) + '</span></div>';
            log('Uploaded: ' + (data.filename || file.name));
            await refreshMediaData();
            // Surface the just-uploaded file without wiping an in-progress search.
            refreshLibraryAfterAdd();
        } else {
            progress.innerHTML = '<div class="dl-queue-item dl-queue-error"><span class="dl-queue-icon">❌</span><span class="dl-queue-label">' + (data.error || 'Upload failed') + '</span></div>';
            // Playability hard-block: also surface prominently so it can't be missed.
            if (resp.status === 422 && data.verdict) {
                showPlayabilityToast(data.error || 'Upload rejected — file won’t play');
            }
        }
    } catch (e) {
        progress.innerHTML = '<div class="dl-queue-item dl-queue-error"><span class="dl-queue-icon">❌</span><span class="dl-queue-label">Upload failed</span></div>';
    }
    label.classList.remove('uploading');
    labelText.textContent = 'Choose file to upload...';
    input.value = '';
    setTimeout(() => { progress.innerHTML = ''; }, 5000);
}

// Map a queue item's (source, source_detail) into a short badge label + class.
// The KJ glances at this to know whether the download is hitting the fast
// GCS community mirror, slow Google Drive, or YouTube via yt-dlp.
function downloadSourceBadge(item) {
    if (item.source === 'divebar') {
        if (item.source_detail === 'gcs') return { label: 'GCS', cls: 'dl-source-gcs',
            title: 'Downloading from the GCS community mirror (fast)' };
        if (item.source_detail === 'drive') return { label: 'DRIVE', cls: 'dl-source-drive',
            title: 'Downloading from Google Drive (slower — no GCS mirror yet)' };
        return { label: 'DIVEBAR', cls: 'dl-source-divebar',
            title: 'Downloading from Divebar' };
    }
    if (item.source === 'youtube') return { label: 'YT', cls: 'dl-source-yt',
        title: 'Downloading from YouTube via yt-dlp' };
    return null;
}

function renderDownloadQueue(items) {
    const container = document.getElementById('download-queue');
    if (!items || items.length === 0) {
        container.innerHTML = '';
        return;
    }
    const icons = { downloading: '⏳', queued: '⏳', completed: '✅', error: '❌' };
    container.innerHTML = items.map(item => {
        const icon = icons[item.status] || '';
        const label = item.title || item.url;
        const spinner = item.status === 'downloading' ? '<span class="download-spinner"></span>' : '';
        const badge = downloadSourceBadge(item);
        const badgeHtml = badge
            ? `<span class="dl-source-badge ${badge.cls}" title="${escapeHtml(badge.title)}">${badge.label}</span>`
            : '';
        let action = '';
        if (item.status === 'queued') {
            action = `<button class="dl-queue-action" onclick="cancelQueueItem('${item.id}')">Cancel</button>`;
        } else if (item.status === 'error') {
            action = `<button class="dl-queue-action" onclick="ackQueueItem('${item.id}')">Dismiss</button>`;
        }
        return `<div class="dl-queue-item dl-queue-${item.status}">${spinner}${badgeHtml}<span class="dl-queue-icon">${icon}</span><span class="dl-queue-label" title="${escapeHtml(item.url || '')}">${escapeHtml(label || '')}</span>${action}</div>`;
    }).join('');
}

async function handleDownloadQueue(items) {
    if (!items) return;

    renderDownloadQueue(items);

    for (const item of items) {
        if (item.status === 'completed' && !_handledDownloads.has(item.id)) {
            _handledDownloads.add(item.id);
            log(`Downloaded "${item.title}" successfully!`, 'success');

            await refreshMediaData();
            // Surface the just-downloaded file without wiping an in-progress search.
            refreshLibraryAfterAdd();
            expandDownloadsFolder();

            // Auto-dismiss after 3s
            setTimeout(() => ackQueueItem(item.id), 3000);
        }
        if (item.status === 'error' && !_handledDownloads.has(item.id)) {
            _handledDownloads.add(item.id);
            log(`Download failed: ${item.error || 'Unknown error'}`, 'error');
        }
    }
}

async function cancelQueueItem(id) {
    await apiCall('/download/cancel', { id });
}

async function ackQueueItem(id) {
    await fetch('/download/ack', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id }),
    });
}

// --- Playback ---

let currentPlayingPath = null;

async function playMedia(filePath, entryId) {
    if (!filePath) {
        log('Cannot play: file path is missing.', 'error');
        return;
    }
    const filename = filePath.split('/').pop();
    log(`Playing: ${filename}`);
    await apiCall('/play', entryId != null ? { file_path: filePath, entry_id: entryId }
                                            : { file_path: filePath });
}

async function deleteMedia(filePath, displayName) {
    // Prevent deletion of currently-playing song (#6). The Delete button itself
    // arms a two-click confirmation (armButtonConfirm), so there's no separate
    // confirm() dialog here.
    if (filePath === currentPlayingPath) {
        log('Cannot delete the currently playing song. Stop it first.', 'error');
        return;
    }
    log(`Deleting: ${displayName}`);
    const data = await apiCall('/delete', { file_path: filePath });
    if (data && data.success) {
        log(`Successfully deleted "${displayName}"`, 'success');
        await updateMediaList();
    }
}

async function rescanMedia() {
    const btn = document.getElementById('rescan-btn');
    btn.disabled = true;
    btn.textContent = 'Scanning...';
    log('Rescanning media folders...');
    const data = await apiCall('/rescan', {});
    btn.disabled = false;
    btn.textContent = 'Rescan Media';
    if (data && data.success) {
        log(`Rescan complete: ${data.count} files found.`, 'success');
        await refreshMediaData();
        if (searchActive) {
            const query = document.getElementById('catalog-search').value.trim();
            if (query) catalogSearch(query);
        } else {
            renderLibraryDefault();
        }
    }
}

// Pull just-published NOMAD master tracks from the cloud on demand, instead of
// waiting for the ~1-minute auto-sync timer. The backend runs the gcloud rsync in
// a background thread; we poll /master-sync/status until it finishes, then refresh
// the library so the new track is immediately searchable/linkable.
async function syncMasters() {
    const btn = document.getElementById('sync-masters-btn');
    if (btn && btn.dataset.busy === '1') return;
    if (btn) {
        btn.dataset.busy = '1';
        btn.disabled = true;
        btn.dataset.label = btn.textContent;
        btn.textContent = 'Syncing…';
    }
    log('Syncing master catalog from cloud…');
    const start = await apiCall('/master-sync/run', {});

    const finish = () => {
        if (btn) {
            btn.dataset.busy = '0';
            btn.disabled = false;
            btn.textContent = btn.dataset.label || 'Sync Masters';
        }
    };
    if (!start || (!start.started && !start.running)) { finish(); return; }

    const poll = async () => {
        let s = null;
        try {
            const resp = await fetch('/master-sync/status');
            s = await resp.json();
        } catch (e) { s = null; }
        if (!s) { setTimeout(poll, 2000); return; }
        if (s.running) { setTimeout(poll, 2000); return; }

        finish();
        const res = s.result || {};
        if (res.error) {
            // 'disabled' (master_sync_enabled=false) and 'busy' are informational —
            // no sync ran, so don't claim success or refresh the library.
            const busy = res.error === 'busy';
            const disabled = res.error === 'disabled';
            log(disabled
                ? 'Master sync is disabled in config.json.'
                : busy
                    ? 'Master sync already running — try again in a moment.'
                    : `Master sync failed: ${res.error}`,
                (busy || disabled) ? 'info' : 'error');
            return;
        }
        const n = res.copied || 0;
        log(n
            ? `Master sync: ${n} new track(s) downloaded and ready to link.`
            : 'Master sync: already up to date.', 'success');
        await refreshMediaData();
        if (searchActive) {
            const query = document.getElementById('catalog-search').value.trim();
            if (query) catalogSearch(query);
        }
    };
    setTimeout(poll, 1500);
}

async function fixAudio() {
    log('Restarting VLC instances to fix audio...');
    const data = await apiCall('/fix_audio', {});
    if (data && data.success) {
        log('Audio fix applied - VLC instances restarted.', 'success');
    }
}

// --- External SSD disconnect banner (driven by /status.external_media_alert)
// Not dismissable — it reflects a live condition (the drive is still
// unreachable), not a one-off event, so it only clears when the health
// check on the backend actually passes again.
let _lastLoggedSsdAlertSince = 0;
let _lastSsdAlertMessage = '';

function updateSsdAlertBanner(alert) {
    const banner = document.getElementById('ssd-alert-banner');
    if (!banner) return;
    if (!alert) {
        banner.style.display = 'none';
        _lastLoggedSsdAlertSince = 0;
        _lastSsdAlertMessage = '';
        return;
    }
    if (alert.since && alert.since !== _lastLoggedSsdAlertSince) {
        _lastLoggedSsdAlertSince = alert.since;
        log(`External media drive unreachable (${alert.mount}).`, 'error');
    }
    // Only touch textContent when the message actually changes (the automatic
    // power-cycle moves it from "restarting" to "replug it") — role="alert"
    // re-announces on every mutation, so updating it on every 2s poll would
    // repeat the same announcement to screen-reader users indefinitely.
    if (alert.message !== _lastSsdAlertMessage) {
        _lastSsdAlertMessage = alert.message;
        log(alert.message, 'error');
        document.getElementById('ssd-alert-msg').textContent = alert.message;
    }
    banner.style.display = 'block';
}

// --- Library SSD restart (driven by /status.ssd_power) ----------------------
// ssd_power is null on a box without the power-switching USB hub, so the
// System panel section and the banner button only appear where it works.
let _ssdPower = null;

function _ssdResultReason(line) {
    // "ssd-power-cycle: RESULT failed: drive did not come back..." -> the reason
    const m = /RESULT failed: (.*)$/.exec(line || '');
    return m ? m[1] : (line || 'unknown error');
}

function updateSsdPower(power, alert) {
    _ssdPower = power;
    const section = document.getElementById('ssd-power-section');
    const btn = document.getElementById('ssd-restart-btn');
    const bannerBtn = document.getElementById('ssd-alert-restart');
    const statusEl = document.getElementById('ssd-power-status');
    if (section) section.style.display = power ? '' : 'none';
    const running = !!(power && power.state === 'running');
    if (btn && !btn.dataset.armed) {
        btn.disabled = running;
        btn.textContent = running ? 'Restarting...' : 'Restart SSD';
    }
    // On the banner only once the automatic restart isn't in progress.
    if (bannerBtn) {
        bannerBtn.style.display = (power && alert && !running) ? '' : 'none';
        if (!bannerBtn.dataset.armed && !running) {
            bannerBtn.disabled = false;
            bannerBtn.textContent = 'Restart SSD';
        }
    }
    if (!statusEl) return;
    let text = '';
    if (running) {
        text = 'Restarting the SSD, back in about 30 seconds.';
    } else if (power && power.last_finished && power.last_ok === false) {
        text = `Last restart failed: ${_ssdResultReason(power.last_result)}`;
    } else if (power && power.last_finished && power.last_ok) {
        const at = new Date(power.last_finished * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
        text = `Restarted at ${at}.`;
    }
    statusEl.textContent = text;
    statusEl.classList.toggle('hidden', !text);
}

function restartSsd(btn) {
    armButtonConfirm(btn, {
        label: 'Restart SSD',
        onConfirm: async () => {
            btn.disabled = true;
            btn.textContent = 'Restarting...';
            try {
                const resp = await fetch('/system/ssd-restart', {method: 'POST'});
                const data = await resp.json();
                if (data.started) {
                    log('Restarting the library SSD, back in about 30 seconds.', 'info');
                    updateSsdPower(data.ssd_power, null);
                } else if (data.error === 'running') {
                    log('The SSD is already restarting.', 'info');
                } else {
                    const why = {
                        sleep_mode: 'sleep mode is on',
                        unavailable: "this box can't switch the SSD's power",
                    }[data.error] || data.error;
                    log(`Could not restart the SSD: ${why}`, 'error');
                    btn.disabled = false;
                    btn.textContent = 'Restart SSD';
                }
            } catch (e) {
                log(`Could not restart the SSD: ${e}`, 'error');
                btn.disabled = false;
                btn.textContent = 'Restart SSD';
            }
        },
    });
}

// --- Video-player crash banner (driven by /status.player_alert) -----------
let _lastLoggedCrashId = 0;

function updatePlayerCrashBanner(alert) {
    const banner = document.getElementById('player-crash-banner');
    if (!banner) return;
    if (!alert) { banner.style.display = 'none'; return; }

    const engine = (alert.engine || 'video').toUpperCase();
    const escalated = alert.outcome === 'escalated';
    // The restart guard counts crashes across all songs, so escalated text must
    // not imply the same song; `song` may also be null on an idle-time crash.
    const on = alert.song ? ` on "${alert.song}"` : '';
    const mostRecent = alert.song ? ` (most recently on "${alert.song}")` : '';

    // Log each distinct crash once, so the System log keeps a history.
    if (alert.id > _lastLoggedCrashId) {
        _lastLoggedCrashId = alert.id;
        log(escalated
            ? `${engine} player keeps crashing${mostRecent} — NOT auto-restarted. Switch engine.`
            : `${engine} player crashed${on} — auto-restarted.`, 'error');
    }

    document.getElementById('player-crash-msg').textContent = escalated
        ? `The ${engine} player keeps crashing${mostRecent} and was not restarted — switch to the other engine.`
        : `${engine} player crashed${on} and was auto-restarted. Retry the song, or switch engine if it keeps happening.`;

    // Retry only makes sense when we know the file AND it hasn't escalated
    // (retrying the same song on the same engine after repeated crashes is
    // futile — the operator should switch engine instead).
    const retryBtn = document.getElementById('player-crash-retry');
    retryBtn.style.display = (alert.file_path && !escalated) ? '' : 'none';
    banner.dataset.alertId = alert.id;
    banner.dataset.filePath = alert.file_path || '';
    banner.style.display = 'block';
}

async function ackPlayerCrash() {
    const banner = document.getElementById('player-crash-banner');
    const id = parseInt(banner.dataset.alertId || '0', 10);
    banner.style.display = 'none';
    await apiCall('/player-crash/ack', { id });
}

function dismissPlayerCrash() {
    ackPlayerCrash();
}

async function retryCrashedSong() {
    const banner = document.getElementById('player-crash-banner');
    const filePath = banner.dataset.filePath;
    if (!filePath) { await ackPlayerCrash(); return; }
    log('Retrying crashed song...');
    const res = await apiCall('/play', { file_path: filePath });
    if (res && res.success) {
        await ackPlayerCrash();          // dismiss only once the retry actually started
    } else {
        // Keep the banner up so the operator can switch engine / dismiss.
        log('Retry failed — song not restarted. Try switching engine.', 'error');
    }
}

async function controlPlayback(action) {
    log(`Sending control: ${action}`);
    await apiCall('/control', { action });
}

// --- Try Another (swap to a different local version mid-song) --------------
// When a singer says the version that just started is a bad one, the KJ opens
// this picker to swap in a different LOCAL version of the same song instantly.
// Alternates come from a fast local-only search (no Karaoke Nerds scrape).

function _tryAnotherEsc(e) { if (e.key === 'Escape') _closeTryAnother(); }

function _closeTryAnother() {
    document.removeEventListener('keydown', _tryAnotherEsc);
    document.querySelectorAll('.try-another-modal').forEach(m => m.remove());
}

async function tryAnother() {
    _closeTryAnother();
    const modal = document.createElement('div');
    modal.className = 'modal-backdrop try-another-modal';
    modal.onclick = (e) => { if (e.target === modal) _closeTryAnother(); };
    modal.innerHTML = '<div class="modal-content"><div class="ta-loading">'
        + 'Finding other versions…</div></div>';
    document.body.appendChild(modal);
    document.addEventListener('keydown', _tryAnotherEsc);

    let d;
    try {
        const resp = await fetch('/playback/alternates');
        d = await resp.json();
        if (!resp.ok) throw new Error(d && d.error ? d.error : 'HTTP ' + resp.status);
    } catch (err) {
        const c = modal.querySelector('.modal-content');
        if (c) { c.innerHTML = '<div class="ta-error"></div>';
                 c.querySelector('.ta-error').textContent =
                     'Could not load other versions: ' + err.message; }
        return;
    }
    // Guard against a close/re-open racing the fetch.
    if (!document.body.contains(modal)) return;
    modal.querySelector('.modal-content').replaceWith(_renderTryAnother(d));
}

function _renderTryAnother(d) {
    const content = document.createElement('div');
    content.className = 'modal-content';

    const header = document.createElement('div');
    header.className = 'modal-header';
    const h3 = document.createElement('h3');
    h3.textContent = d.song ? ('Try another: ' + d.song) : 'Try another version';
    const close = document.createElement('button');
    close.className = 'modal-close';
    close.innerHTML = '&times;';
    close.onclick = _closeTryAnother;
    header.appendChild(h3);
    header.appendChild(close);
    content.appendChild(header);

    if (!d.playing) {
        const p = document.createElement('p');
        p.className = 'ta-empty';
        p.textContent = 'Nothing is playing right now.';
        content.appendChild(p);
        return content;
    }

    const alts = d.alternates || [];
    if (!alts.length) {
        const p = document.createElement('p');
        p.className = 'ta-empty';
        p.textContent = 'No other local versions of this song were found. Use the '
            + '🔗 Link button on the rotation entry to search online versions.';
        content.appendChild(p);
        return content;
    }

    const hint = document.createElement('p');
    hint.className = 'ta-hint';
    hint.textContent = 'Tap a version to swap it in instantly — best match first.';
    content.appendChild(hint);

    const list = document.createElement('div');
    list.className = 'ta-list';
    alts.forEach((v, i) => list.appendChild(_renderTaRow(v, d.entry_id, i === 0)));
    content.appendChild(list);
    return content;
}

function _renderTaRow(v, entryId, isBest) {
    const row = document.createElement('div');
    row.className = 'ta-row';
    const title = (v.title || '').trim();
    const artist = (v.artist || '').trim();
    const basename = (v.filename || v.path || '').split('/').pop();
    const label = (title && artist) ? `${title} — ${artist}`
        : (title || artist || basename);

    const info = document.createElement('div');
    info.className = 'ta-row-info';
    const nameEl = document.createElement('div');
    nameEl.className = 'ta-row-name';
    nameEl.textContent = label;
    if (isBest) {
        const star = document.createElement('span');
        star.className = 'ta-best';
        star.textContent = '⭐ ';
        nameEl.prepend(star);
    }
    const meta = document.createElement('div');
    meta.className = 'ta-row-meta';
    meta.textContent = [(v.format || '').toUpperCase(), basename]
        .filter(Boolean).join(' · ');
    info.appendChild(nameEl);
    info.appendChild(meta);

    const btn = document.createElement('button');
    btn.className = 'btn-primary ta-play';
    btn.textContent = 'Play this →';
    btn.onclick = () => swapToVersion(entryId, v.path, btn);

    row.appendChild(info);
    row.appendChild(btn);
    return row;
}

async function swapToVersion(entryId, filePath, btn) {
    if (!filePath) return;
    if (btn) { btn.disabled = true; btn.textContent = 'Swapping…'; }
    // Relink the rotation entry FIRST (runs the playability gate + makes Restart
    // reuse the new version), then hot-swap live playback. If the gate rejects
    // the file, apiCall surfaces a toast and returns null — keep the current
    // song playing rather than swap to something broken.
    const linked = await apiCall('/rotation/link', { id: entryId, file_path: filePath });
    if (!linked) {
        if (btn) { btn.disabled = false; btn.textContent = 'Play this →'; }
        return;
    }
    log(`Swapping to another version: ${filePath.split('/').pop()}`, 'success');
    await playMedia(filePath, entryId);
    _closeTryAnother();
}

// --- Pitch Control ---

let _currentPitch = 0;

async function changePitch(delta) {
    // delta: +1 or -1 for relative, 0 for reset
    const newPitch = delta === 0 ? 0 : Math.max(-6, Math.min(6, _currentPitch + delta));
    if (newPitch === _currentPitch && delta !== 0) return;
    const resp = await apiCall('/pitch', { semitones: newPitch });
    if (resp && resp.pitch_semitones !== undefined) {
        _currentPitch = resp.pitch_semitones;
        updatePitchDisplay(_currentPitch);
    }
}

function updatePitchDisplay(semitones) {
    _currentPitch = semitones;
    const el = document.getElementById('np-pitch');
    if (!el) return;
    el.textContent = semitones > 0 ? '+' + semitones : String(semitones);
    el.className = 'np-pitch-display' + (semitones !== 0 ? ' np-pitch-active' : '');
    const downBtn = document.getElementById('np-pitch-down');
    const upBtn = document.getElementById('np-pitch-up');
    if (downBtn) downBtn.disabled = semitones <= -6;
    if (upBtn) upBtn.disabled = semitones >= 6;
}

let _fadingOut = false;
let _fadeResetTimer = null;

function fadeButtons() {
    return Array.from(document.querySelectorAll('.fade-preset'));
}

// Fade the karaoke out over `seconds`, then let the coordinator stop it. The engine
// (mpv or VLC) honours the duration identically. Disabling is driven by
// current_playing_path clearing once the song stops (see updatePlaybackButtons); the
// _fadingOut flag just gives immediate feedback and blocks double-triggers.
async function fadeOut(seconds, sourceEl) {
    seconds = Number(seconds);
    if (!Number.isFinite(seconds) || seconds <= 0) return;
    if (_fadingOut) return;
    _fadingOut = true;
    fadeButtons().forEach(b => { b.disabled = true; });

    // Show "Fading…" on the control that actually triggered the fade (passed in as
    // sourceEl), falling back to the matching preset button. Restore afterwards.
    let feedbackEl = sourceEl
        || document.querySelector('.fade-preset[data-seconds="' + seconds + '"]');
    const savedLabel = feedbackEl ? feedbackEl.textContent : null;
    if (feedbackEl) feedbackEl.textContent = 'Fading…';

    log('Fading out karaoke over ' + seconds + 's...');
    await apiCall('/control', { action: 'fadeout', duration_s: seconds });

    // Clear the flag AFTER the fade completes — scaled to the chosen length, not a
    // fixed 3.5s — so the buttons don't re-enable mid-fade on a long (10s/20s) fade.
    if (_fadeResetTimer) clearTimeout(_fadeResetTimer);
    _fadeResetTimer = setTimeout(() => {
        _fadingOut = false;
        if (feedbackEl && savedLabel !== null) feedbackEl.textContent = savedLabel;
    }, seconds * 1000 + 800);
}

// --- Volume & Seek (#2 volume labels) ---

function volumePercent(val) {
    return Math.round(val / 256 * 100) + '%';
}

const _volumeTimers = {};

function debouncedSetVolume(target, level) {
    if (_volumeTimers[target]) clearTimeout(_volumeTimers[target]);
    _volumeTimers[target] = setTimeout(() => setVolume(target, level), 150);
}

function updateKaraokeVolume(value) {
    document.getElementById('karaoke-volume-label').textContent = volumePercent(value);
    debouncedSetVolume('karaoke', value);
}

function updateFillerVolume(value) {
    document.getElementById('filler-volume-label').textContent = volumePercent(value);
    debouncedSetVolume('filler', value);
}

function updateVocalsVolume(value) {
    document.getElementById('vocals-volume-label').textContent = volumePercent(value);
    debouncedSetVolume('vocals', value);
}

async function setVolume(target, level) {
    await apiCall('/volume', { target, level: parseInt(level) });
}


let totalVideoLength = 0;
let isSeeking = false;

function updateSeekLabel(position) {
    if (totalVideoLength > 0) {
        const seekTime = parseFloat(position) * totalVideoLength;
        document.getElementById('seek-value').textContent = formatTime(seekTime);
    }
}

async function seekVideo(position) {
    if (totalVideoLength > 0) {
        const seekTime = parseFloat(position) * totalVideoLength;
        log(`Seeking to ${formatTime(seekTime)}`);
        await apiCall('/seek', { time: seekTime });
    }
}

async function setFillerMusic(trackName) {
    log(`Setting filler music to: ${trackName}`);
    const data = await apiCall('/filler_music', { track_name: trackName });
    if (data) {
        flashElement(document.getElementById('filler-selector'), 'success');
    }
}

async function updateFillerMusicList() {
    try {
        const selector = document.getElementById('filler-selector');
        const previous = selector.value;
        let tracks;
        try {
            const lib = await (await fetch('/filler_music/library')).json();
            tracks = lib.tracks.map(t => ({ name: t.name, label: t.label }));
            if (lib.current && !previous) selector.dataset.current = lib.current;
        } catch (e) {
            // Older backend without the library endpoint: plain filenames.
            tracks = (await (await fetch('/filler_music')).json()).map(n => ({ name: n, label: n }));
        }
        selector.innerHTML = '';
        tracks.forEach(track => {
            const option = document.createElement('option');
            option.value = track.name;
            option.textContent = track.label;
            selector.appendChild(option);
        });
        const want = previous || selector.dataset.current;
        if (want && tracks.some(t => t.name === want)) selector.value = want;
    } catch (error) {
        log('Could not update filler music list.', 'error');
    }
}

// --- Media List ---

let localMediaItems = [];
// Media format filter: 'all' | 'mp4' | 'cdg'
const MEDIA_FILTERS = ['all', 'mp4', 'cdg'];
const MEDIA_FILTER_LABELS = { all: 'All Formats', mp4: 'MP4 Only', cdg: 'CDG/ZIP Only' };
let mediaFilter = localStorage.getItem('kj-media-filter') || 'all';
let mediaReviewOnly = localStorage.getItem('kj-media-review-only') === 'true';
// Migrate old boolean setting
if (mediaFilter === 'true' || localStorage.getItem('kj-mp4-only') === 'true') {
    mediaFilter = 'mp4';
    localStorage.setItem('kj-media-filter', mediaFilter);
    localStorage.removeItem('kj-mp4-only');
}

function applyMediaFilter(items) {
    let out = mediaReviewOnly ? items.filter(item => item.needs_review) : items;
    if (mediaFilter === 'all') return out;
    return out.filter(item => {
        const ext = item.filename.split('.').pop().toLowerCase();
        const isCdgZip = ext === 'zip' || ext === 'cdg';
        return mediaFilter === 'mp4' ? !isCdgZip : isCdgZip;
    });
}

function toggleReviewFilter() {
    mediaReviewOnly = !mediaReviewOnly;
    localStorage.setItem('kj-media-review-only', mediaReviewOnly ? 'true' : 'false');
    updateReviewFilterBtn();
    if (searchActive) {
        const query = document.getElementById('catalog-search').value.trim();
        if (query) catalogSearch(query);
    } else {
        renderLibraryDefault();
    }
}

function updateReviewFilterBtn() {
    const btn = document.getElementById('media-review-btn');
    if (!btn) return;
    btn.classList.toggle('active', mediaReviewOnly);
}

function cycleMediaFilter() {
    const idx = MEDIA_FILTERS.indexOf(mediaFilter);
    mediaFilter = MEDIA_FILTERS[(idx + 1) % MEDIA_FILTERS.length];
    localStorage.setItem('kj-media-filter', mediaFilter);
    updateMediaFilterBtn();
    if (searchActive) {
        const query = document.getElementById('catalog-search').value.trim();
        if (query) catalogSearch(query);
    } else {
        renderLibraryDefault();
    }
}

function updateMediaFilterBtn() {
    const btn = document.getElementById('media-filter-btn');
    if (!btn) return;
    btn.textContent = MEDIA_FILTER_LABELS[mediaFilter];
    btn.classList.toggle('active', mediaFilter !== 'all');
}

function loadFolderStates() {
    try {
        return JSON.parse(localStorage.getItem('kj-folder-state') || '{}');
    } catch { return {}; }
}

function saveFolderStates(states) {
    localStorage.setItem('kj-folder-state', JSON.stringify(states));
}

function toggleFolder(folderName) {
    const escapedName = CSS.escape(folderName);
    const container = document.getElementById('folder-' + escapedName);
    const chevron = document.getElementById('chevron-' + escapedName);
    if (!container) return;
    const isCollapsed = container.classList.toggle('collapsed');
    chevron.classList.toggle('expanded', !isCollapsed);
    const states = loadFolderStates();
    states[folderName] = !isCollapsed;
    saveFolderStates(states);
}

function expandAll() {
    document.querySelectorAll('.folder-items').forEach(el => el.classList.remove('collapsed'));
    document.querySelectorAll('.folder-chevron').forEach(el => el.classList.add('expanded'));
    const states = {};
    document.querySelectorAll('.folder-items').forEach(el => {
        states[el.dataset.folder] = true;
    });
    saveFolderStates(states);
}

function collapseAll() {
    document.querySelectorAll('.folder-items').forEach(el => el.classList.add('collapsed'));
    document.querySelectorAll('.folder-chevron').forEach(el => el.classList.remove('expanded'));
    const states = {};
    document.querySelectorAll('.folder-items').forEach(el => {
        states[el.dataset.folder] = false;
    });
    saveFolderStates(states);
}

function expandDownloadsFolder() {
    // Find the downloads folder by checking is_download items
    const dlItem = localMediaItems.find(i => i.is_download);
    if (!dlItem) return;
    const folderName = dlItem.folder_name;
    const escapedName = CSS.escape(folderName);
    const container = document.getElementById('folder-' + escapedName);
    const chevron = document.getElementById('chevron-' + escapedName);
    if (container) container.classList.remove('collapsed');
    if (chevron) chevron.classList.add('expanded');
    const states = loadFolderStates();
    states[folderName] = true;
    saveFolderStates(states);
}

async function editMediaMetadata(item, li) {
    // Inline Artist/Title editor for an Available Songs row. Saves via
    // POST /media/metadata (marks the media_library row user-confirmed).
    li.classList.add('media-editing');
    li.onclick = null;
    li.innerHTML = '';

    const form = document.createElement('span');
    form.className = 'media-edit-form';
    const aIn = document.createElement('input');
    aIn.type = 'text'; aIn.value = item.artist || ''; aIn.placeholder = 'Artist';
    aIn.className = 'media-edit-input';
    const tIn = document.createElement('input');
    tIn.type = 'text'; tIn.value = item.title || ''; tIn.placeholder = 'Title';
    tIn.className = 'media-edit-input';
    const saveBtn = document.createElement('button');
    saveBtn.type = 'button'; saveBtn.textContent = 'Save'; saveBtn.className = 'media-edit-save';
    const cancelBtn = document.createElement('button');
    cancelBtn.type = 'button'; cancelBtn.textContent = 'Cancel'; cancelBtn.className = 'media-edit-cancel';

    // Restore this single row in place from the (possibly updated) item. This
    // works in every view — folder listing *and* search results — whereas
    // updateMediaList() early-returns while a search is active, which is why
    // Cancel/Save used to appear to "do nothing" in the search view.
    const restore = () => { li.replaceWith(createMediaItemLi(item)); };

    const doSave = async () => {
        const artist = aIn.value.trim();
        const title = tIn.value.trim();
        if (!artist && !title) { log('Enter an artist or title', 'error'); return; }
        saveBtn.disabled = true;
        try {
            const resp = await fetch('/media/metadata', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ media_id: item.media_id, artist, title })
            });
            if (!resp.ok) {
                const d = await resp.json().catch(() => ({}));
                log('Save failed: ' + (d.error || resp.status), 'error');
                saveBtn.disabled = false;
                return;
            }
            log('Saved "' + [artist, title].filter(Boolean).join(' - ') + '"', 'success');
            // Reflect the edit locally so the restored row shows it immediately.
            item.artist = artist;
            item.title = title;
            item.display_name = [artist, title].filter(Boolean).join(' - ');
            item.needs_review = false;
            restore();
        } catch (err) {
            log('Save failed: ' + err, 'error');
            saveBtn.disabled = false;
        }
    };
    saveBtn.onclick = (e) => { e.stopPropagation(); doSave(); };
    cancelBtn.onclick = (e) => { e.stopPropagation(); restore(); };
    aIn.onclick = tIn.onclick = (e) => e.stopPropagation();
    aIn.onkeydown = tIn.onkeydown = (e) => {
        if (e.key === 'Enter') { e.preventDefault(); doSave(); }
        else if (e.key === 'Escape') { e.preventDefault(); restore(); }
    };

    form.appendChild(aIn);
    form.appendChild(document.createTextNode(' — '));
    form.appendChild(tIn);
    form.appendChild(saveBtn);
    form.appendChild(cancelBtn);
    li.appendChild(form);
    aIn.focus();
}

function createMediaItemLi(item) {
    const li = document.createElement('li');
    li.classList.add('media-file-row');

    // .media-title is a column: a title row (name + tags) plus an optional
    // folder/path line shown for every source (internal + external catalog).
    const titleSpan = document.createElement('span');
    titleSpan.className = 'media-title';
    const titleRow = document.createElement('span');
    titleRow.className = 'media-title-row';

    // Clickable name — click copies the exact display name (like rotation rows).
    const nameSpan = document.createElement('span');
    nameSpan.className = 'media-name rotation-copyable';
    nameSpan.textContent = item.display_name;
    nameSpan.title = 'Click to copy name';
    nameSpan.onclick = (e) => { e.stopPropagation(); copyRotationText(nameSpan); };
    titleRow.appendChild(nameSpan);

    if (item.channel) {
        const channelSpan = document.createElement('span');
        channelSpan.className = 'channel-tag';
        channelSpan.textContent = ` (${item.channel})`;
        titleRow.appendChild(channelSpan);
    }

    // (The colorised format pill used to sit here in the title row; it now lives
    // in the .media-actions cluster on the right, grouped with the buttons.)
    if (item.cdg_no_audio) {
        const warn = document.createElement('span');
        warn.className = 'media-no-audio-tag';
        warn.textContent = 'no audio';
        warn.title = 'Graphics-only .cdg — no audio track';
        titleRow.appendChild(document.createTextNode(' '));
        titleRow.appendChild(warn);
    }
    if (item.needs_review && item.media_id) {
        const rev = document.createElement('span');
        rev.className = 'media-review-tag';
        rev.textContent = 'review';
        rev.title = 'Auto-parsed name — click ✎ to confirm or correct the Artist / Title';
        titleRow.appendChild(document.createTextNode(' '));
        titleRow.appendChild(rev);
    }
    titleSpan.appendChild(titleRow);

    // Folder/path line (shown for all rows). Full path in the tooltip; a
    // trimmed version on screen so common mount prefixes don't dominate.
    // Prefer the file's ACTUAL containing directory (dirname of file_path):
    // for local library items item.folder is the media-root (e.g.
    // /opt/nomad/downloads), so youtube/ and NOMAD-720p/ copies would otherwise
    // look identical. dirname distinguishes them.
    const folderPath = (item.file_path && item.file_path.lastIndexOf('/') > 0)
        ? item.file_path.slice(0, item.file_path.lastIndexOf('/'))
        : (item.folder || '');
    if (folderPath) {
        const folderEl = document.createElement('div');
        folderEl.className = 'media-folder';
        folderEl.textContent = prettyFolder(folderPath);
        folderEl.title = folderPath;
        titleSpan.appendChild(folderEl);
    }

    // Action buttons — one .media-actions cluster, all the same height. Order,
    // left → right: format pill, preview (pink), edit, delete, PLAY (green).
    // Play is deliberately the right-most, well away from the pink preview, so a
    // stray click can't fire live playback during another singer's slot.
    const actions = document.createElement('span');
    actions.className = 'media-actions';

    // Format pill (moved out of the title row) — click for technical details.
    if (item.media_kind) actions.appendChild(mediaFormatBadge(item));

    if (item.file_path && !item.cdg_no_audio) {
        // Preview (pink) — audition in the browser; never touches the live screen.
        const previewBtn = document.createElement('button');
        previewBtn.type = 'button';
        previewBtn.className = 'media-btn-preview';
        previewBtn.textContent = String.fromCharCode(0x25B6);  // ▶
        previewBtn.title = 'Preview in the browser (does not affect the live screen)';
        previewBtn.onclick = (e) => {
            e.stopPropagation();
            e.preventDefault();
            openPreview({ source: 'local', file_path: item.file_path, title: item.display_name });
        };
        actions.appendChild(previewBtn);
    }

    if (item.media_id) {
        const editBtn = document.createElement('button');
        editBtn.type = 'button';
        editBtn.textContent = '✎';
        editBtn.className = 'media-btn-edit';
        editBtn.title = 'Edit Artist / Title';
        editBtn.onclick = (e) => {
            e.stopPropagation();
            e.preventDefault();
            editMediaMetadata(item, li);
        };
        actions.appendChild(editBtn);
    }

    if (item.is_download) {
        // Trash icon that stays small until clicked, then arms ("Confirm?").
        const deleteBtn = document.createElement('button');
        deleteBtn.type = 'button';
        deleteBtn.textContent = '🗑';
        deleteBtn.className = 'media-btn-delete media-btn-icon';
        deleteBtn.title = 'Delete this downloaded file (click, then confirm)';
        deleteBtn.onclick = (e) => {
            e.stopPropagation();
            if (item.file_path === currentPlayingPath) {
                log('Cannot delete the currently playing song. Stop it first.', 'error');
                return;
            }
            armButtonConfirm(deleteBtn, {
                label: '🗑',
                armedClass: 'media-btn-armed',
                onConfirm: () => deleteMedia(item.file_path, item.display_name),
            });
        };
        actions.appendChild(deleteBtn);
    }

    if (item.is_catalog && item.file_path) {
        // Master-drive song: "remove from library" moves it to the archive
        // folder with a typed reason (nothing is deleted). Opens a dialog, so
        // no two-click arming here.
        const archiveBtn = document.createElement('button');
        archiveBtn.type = 'button';
        archiveBtn.textContent = '🗑';
        archiveBtn.className = 'media-btn-delete media-btn-icon';
        archiveBtn.title = 'Remove from library (the file is kept in the archive)';
        archiveBtn.onclick = (e) => {
            e.stopPropagation();
            e.preventDefault();
            openArchiveModal(item);
        };
        actions.appendChild(archiveBtn);
    }

    if (item.file_path && !item.cdg_no_audio) {
        // Play (green, labelled) — plays on the main screen. Right-most on purpose.
        const playBtn = document.createElement('button');
        playBtn.type = 'button';
        playBtn.className = 'media-btn-play';
        playBtn.textContent = String.fromCharCode(0x25B6) + ' Play';  // ▶ Play
        playBtn.title = 'Play on the main screen';
        playBtn.onclick = (e) => {
            e.stopPropagation();
            document.querySelectorAll('#media-list li').forEach(el => el.classList.remove('playing'));
            li.classList.add('playing');
            playMedia(item.file_path);
        };
        actions.appendChild(playBtn);
    }

    li.appendChild(titleSpan);
    li.appendChild(actions);

    if (item.cdg_no_audio) {
        // A bare .cdg is silent on the main screen — mark it. No play/preview
        // button is offered (above); the row is otherwise inert.
        li.classList.add('media-no-audio');
        li.title = 'Graphics-only .cdg — no audio track. Use the CDG+MP3 zip version instead.';
    }
    return li;
}

function renderFolderView(items) {
    const mediaList = document.getElementById('media-list');
    const mediaCount = document.getElementById('media-count');
    const folderControls = document.getElementById('folder-controls');
    mediaList.innerHTML = '';

    if (items.length === 0) {
        const li = document.createElement('li');
        li.textContent = 'No media files found. Try downloading a song or clicking Rescan.';
        li.style.cursor = 'default';
        mediaList.appendChild(li);
        mediaCount.textContent = '';
        folderControls.classList.add('hidden');
        return;
    }

    mediaCount.textContent = `(${items.length})`;

    const groups = {};
    items.forEach(item => {
        const folder = item.folder_name || 'Unknown';
        if (!groups[folder]) groups[folder] = [];
        groups[folder].push(item);
    });

    // Sort folder names alphabetically, but pin the download folder to the top
    const downloadFolderName = items.find(i => i.is_download)?.folder_name;
    const folderNames = Object.keys(groups).sort((a, b) => {
        if (a === downloadFolderName) return -1;
        if (b === downloadFolderName) return 1;
        return a.localeCompare(b);
    });
    const showHeaders = folderNames.length > 1;
    folderControls.classList.toggle('hidden', !showHeaders);

    const savedStates = loadFolderStates();

    folderNames.forEach(folderName => {
        if (showHeaders) {
            const isExpanded = savedStates[folderName] !== undefined ? savedStates[folderName] : false;

            const header = document.createElement('li');
            header.className = 'folder-header';
            header.onclick = () => toggleFolder(folderName);

            const chevron = document.createElement('span');
            chevron.className = 'folder-chevron' + (isExpanded ? ' expanded' : '');
            chevron.id = 'chevron-' + CSS.escape(folderName);
            chevron.textContent = '\u25B6';

            header.appendChild(chevron);
            header.appendChild(document.createTextNode(`${folderName} (${groups[folderName].length})`));
            mediaList.appendChild(header);

            const wrapper = document.createElement('li');
            wrapper.style.cssText = 'padding:0; border-bottom:none; display:block;';
            const container = document.createElement('ul');
            container.style.cssText = 'list-style:none; padding:0; margin:0;';
            container.className = 'folder-items' + (isExpanded ? '' : ' collapsed');
            container.id = 'folder-' + CSS.escape(folderName);
            container.dataset.folder = folderName;

            groups[folderName].forEach(item => {
                container.appendChild(createMediaItemLi(item));
            });
            wrapper.appendChild(container);
            mediaList.appendChild(wrapper);
        } else {
            groups[folderName].forEach(item => {
                mediaList.appendChild(createMediaItemLi(item));
            });
        }
    });
}

// How many "newest" files the * shortcut surfaces.
const NEWEST_LIBRARY_COUNT = 10;

// What the Library shows when the KJ has NOT typed a real search term. The
// library holds thousands of files, so a permanent full listing is just noise —
// instead we keep it empty (with a hint) until they search. Typing "*" surfaces
// the most-recently-added files; the "Needs review" filter still shows its
// curated subset on its own.
function renderLibraryDefault() {
    if (mediaReviewOnly) {
        renderFolderView(applyMediaFilter(localMediaItems));
        return;
    }
    const query = document.getElementById('catalog-search').value.trim();
    if (query === '*') {
        renderNewestLibraryItems();
        return;
    }
    renderLibraryEmptyState();
}

// Empty Library state: no rows, just a hint. The header count still reflects
// the whole library so the KJ can see how many files they have.
function renderLibraryEmptyState() {
    const mediaList = document.getElementById('media-list');
    const mediaCount = document.getElementById('media-count');
    const folderControls = document.getElementById('folder-controls');
    const searchMeta = document.getElementById('search-meta');
    mediaList.innerHTML = '';
    folderControls.classList.add('hidden');
    if (searchMeta) searchMeta.classList.add('hidden');

    const li = document.createElement('li');
    li.className = 'library-empty-hint';
    li.style.cursor = 'default';
    if (localMediaItems.length === 0) {
        li.textContent = 'No media files found. Try downloading a song or clicking Rescan.';
        mediaCount.textContent = '';
    } else {
        li.textContent = 'Type to search your library and catalog — or type * to see your newest files.';
        mediaCount.textContent = `(${localMediaItems.length})`;
    }
    mediaList.appendChild(li);
}

// The "*" view: the most-recently-added library files (already sorted
// newest-first by the /media backend), as a flat list.
function renderNewestLibraryItems() {
    const mediaList = document.getElementById('media-list');
    const mediaCount = document.getElementById('media-count');
    const folderControls = document.getElementById('folder-controls');
    const searchMeta = document.getElementById('search-meta');
    mediaList.innerHTML = '';
    folderControls.classList.add('hidden');

    const newest = applyMediaFilter(localMediaItems).slice(0, NEWEST_LIBRARY_COUNT);
    if (newest.length === 0) {
        renderLibraryEmptyState();
        return;
    }
    searchMeta.classList.remove('hidden');
    searchMeta.innerHTML = `Showing your ${newest.length} newest file${newest.length !== 1 ? 's' : ''} <a onclick="clearSearch()">Clear</a>`;
    mediaCount.textContent = `(${newest.length})`;
    newest.forEach(item => mediaList.appendChild(createMediaItemLi(item)));
}

// Surface the freshly-added file(s) after a download/upload without forcing the
// KJ to type: switch the box to the "*" newest view (self-consistent, and
// discoverable — the × clears it back to empty).
function showNewestLibrary() {
    const search = document.getElementById('catalog-search');
    search.value = '*';
    document.getElementById('search-clear').classList.remove('hidden');
    searchActive = false;
    renderNewestLibraryItems();
}

// Refresh the Library after a download/upload adds a file, WITHOUT disturbing an
// in-progress search. If the KJ is actively searching, re-run their query in
// place (never wipe what they typed); if the box is empty, surface the new file
// via the "*" newest view; if they're mid-typing a short (<2 char) query, leave
// it untouched. Called from the background download poll + the upload handler.
function refreshLibraryAfterAdd() {
    const boxVal = document.getElementById('catalog-search').value.trim();
    if (searchActive) {
        if (boxVal) catalogSearch(boxVal); else clearSearch();
    } else if (boxVal === '') {
        showNewestLibrary();
    } else {
        renderLibraryDefault();
    }
}

async function refreshMediaData() {
    const response = await fetch('/media');
    localMediaItems = await response.json();
}

async function updateMediaList() {
    if (searchActive) return;
    try {
        await refreshMediaData();
        renderLibraryDefault();
    } catch (error) {
        log('Could not update media list.', 'error');
    }
}

// --- Status (#1 now-playing, #3 button states) ---

function formatTime(seconds) {
    if (isNaN(seconds) || seconds < 0) return "0:00";
    const min = Math.floor(seconds / 60);
    const sec = Math.floor(seconds % 60).toString().padStart(2, '0');
    return `${min}:${sec}`;
}

// --- Technical details modal (opened by clicking a format pill) -----------
// Shared by the now-playing pill and Library/Catalog rows. Lazily fetches
// ffprobe details from /media/info on open; a monotonically-increasing request
// id guards against a slow response landing after a newer click (or a close).

function formatBytes(bytes) {
    if (!bytes || bytes < 0) return null;
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let i = 0, n = bytes;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return (i === 0 ? String(n) : n.toFixed(n < 10 ? 2 : 1)) + ' ' + units[i];
}

function formatBitrate(bps) {
    if (!bps || bps < 0) return null;
    if (bps >= 1e6) return (bps / 1e6).toFixed(1) + ' Mbps';
    if (bps >= 1e3) return Math.round(bps / 1e3) + ' kbps';
    return bps + ' bps';
}

let _mediaInfoReqId = 0;

function openMediaInfoModal(filePath, displayName) {
    if (!filePath) { log('No file to inspect.', 'error'); return; }
    const modal = document.getElementById('mediainfo-modal');
    const nameEl = document.getElementById('mediainfo-name');
    const pathEl = document.getElementById('mediainfo-path');
    const loading = document.getElementById('mediainfo-loading');
    const body = document.getElementById('mediainfo-body');
    if (!modal) return;
    nameEl.textContent = displayName || filePath.split('/').pop();
    if (pathEl) pathEl.textContent = filePath;  // full path so you can tell copies apart
    loading.classList.remove('hidden');
    body.classList.add('hidden');
    body.innerHTML = '';
    modal.classList.remove('hidden');

    const reqId = ++_mediaInfoReqId;
    const done = (info) => {
        if (reqId !== _mediaInfoReqId) return;  // superseded by a newer open/close
        loading.classList.add('hidden');
        body.classList.remove('hidden');
        body.innerHTML = renderMediaInfoHtml(info);
    };
    // Direct fetch (not apiCall) so the endpoint's own {ok:false,error} message
    // is shown inside the modal rather than swallowed into a fleeting toast.
    fetch('/media/info', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ file_path: filePath }),
    }).then(r => r.json().catch(() => ({ ok: false, error: 'Bad response' })))
      .then(done)
      .catch(() => done({ ok: false, error: 'Network error' }));
}

function closeMediaInfoModal() {
    _mediaInfoReqId++;  // invalidate any in-flight request
    const modal = document.getElementById('mediainfo-modal');
    if (modal) modal.classList.add('hidden');
}

function renderMediaInfoHtml(info) {
    if (!info || info.ok === false) {
        const msg = (info && info.error) ? info.error : 'Could not read technical details.';
        return `<p class="mediainfo-error">${escapeHtml(msg)}</p>`;
    }
    const rows = [];
    const add = (label, value) => { if (value) rows.push([label, value]); };

    add('Container', info.container);
    if (info.note) add('Type', info.note);
    if (info.video) {
        const v = info.video;
        const res = (v.width && v.height) ? `${v.width}×${v.height}` : null;
        const fps = v.fps ? `${Math.round(v.fps * 100) / 100} fps` : null;
        add('Video', [(v.codec || '').toUpperCase(), res, fps, v.profile].filter(Boolean).join(' · '));
        add('Pixel format', v.pix_fmt);
    }
    if (info.audio) {
        const a = info.audio;
        const sr = a.sample_rate ? `${a.sample_rate / 1000} kHz` : null;
        const ch = a.channel_layout || (a.channels ? `${a.channels}ch` : null);
        add('Audio', [(a.codec || '').toUpperCase(), sr, ch, formatBitrate(a.bit_rate)].filter(Boolean).join(' · '));
    }
    add('Overall bitrate', formatBitrate(info.bit_rate));
    add('Duration', (info.duration != null) ? formatTime(info.duration) : null);
    add('File size', formatBytes(info.size_bytes));

    return '<dl class="mediainfo-list">' + rows.map(([l, v]) =>
        `<dt>${escapeHtml(l)}</dt><dd>${escapeHtml(String(v))}</dd>`).join('') + '</dl>';
}

// Turn a filename into a friendly file-type label for the now-playing block.
// e.g. "SDK - ABBA - Dancing Queen.zip" -> "cdg+mp3 (zip)", "foo.mp4" -> "mp4".
function describeFileType(filename) {
    if (!filename || filename.indexOf('.') === -1) return '';
    const ext = filename.split('.').pop().toLowerCase();
    const LABELS = {
        zip: 'cdg+mp3 (zip)',
        cdg: 'cdg',
        mp4: 'mp4', mkv: 'mkv', webm: 'webm', avi: 'avi', mov: 'mov', m4v: 'm4v',
        mp3: 'mp3', m4a: 'm4a', flac: 'flac', wav: 'wav', ogg: 'ogg',
    };
    return LABELS[ext] || ext;
}

// Now-playing details live inside the Playback Controls section (the old fixed
// top bar was removed). Shows song name + filename + file type + engine + time,
// and the pitch control (shown in both simple and advanced modes; its runtime
// visibility is gated only by whether the active renderer supports pitch).
function updateNowPlaying(data) {
    const info = document.getElementById('np-info');
    const npState = document.getElementById('np-state');
    const npTitle = document.getElementById('np-title');
    const npFilename = document.getElementById('np-filename');
    const npFiletype = document.getElementById('np-filetype');
    const npTime = document.getElementById('np-time');
    const npLength = document.getElementById('np-length');
    const npFillerRow = document.getElementById('np-filler-row');
    const npFillerTrack = document.getElementById('np-filler-track');
    if (!info) return;

    const state = data.state || 'stopped';
    const isActive = state === 'playing' || state === 'paused';

    // Filler indicator: the background music that plays between songs. Shown
    // only in the idle (stopped) state via CSS; hidden during karaoke playback.
    if (npFillerRow && npFillerTrack) {
        const track = data.current_filler_track;
        if (track && track !== 'None') {
            npFillerTrack.textContent = track;
            npFillerRow.classList.remove('hidden');
        } else {
            npFillerTrack.textContent = '';
            npFillerRow.classList.add('hidden');
        }
    }

    // Renderer-aware UI: hide pitch controls on engines that don't support it,
    // show a small badge so the KJ knows which engine is active (mpv / VLC).
    const renderer = data.renderer || null;
    if (renderer) {
        const pitchGroup = document.getElementById('np-pitch-group');
        if (pitchGroup) {
            pitchGroup.style.display = renderer.supports_pitch ? '' : 'none';
        }
        const badge = document.getElementById('np-renderer-badge');
        if (badge) {
            badge.textContent = renderer.mode === 'mpv' ? 'mpv' : 'VLC';
            badge.className = 'np-renderer-badge np-renderer-' + renderer.mode;
        }
    }

    if (isActive && data.current_playing) {
        info.classList.add('np-info--playing');
        npTitle.textContent = data.current_playing;
        npState.textContent = state === 'playing' ? 'Playing' : 'Paused';
        npState.className = 'np-state ' + (state === 'playing' ? 'state-playing' : 'state-paused');

        const path = data.current_playing_path || '';
        const fname = path ? path.split('/').pop() : '';
        npFilename.textContent = fname;
        npFiletype.textContent = describeFileType(fname);
        // The format pill is clickable to reveal technical details for the file
        // currently on screen. Only wire it when we actually know the path.
        if (path) {
            npFiletype.classList.add('np-filetype-clickable');
            npFiletype.title = 'Click for technical details';
            npFiletype.onclick = () => openMediaInfoModal(path, data.current_playing);
        } else {
            npFiletype.classList.remove('np-filetype-clickable');
            npFiletype.title = 'File type';
            npFiletype.onclick = null;
        }

        npTime.textContent = formatTime(data.time);
        npLength.textContent = formatTime(data.length);

        // Two singers can queue the same file: prefer the one singing now
        // (slot 1 of rotationData), not just the first path match.
        const samePath = path ? (rotationData || []).filter(e => e.file_path === path) : [];
        const npEntry = samePath.find(e => /singing/i.test(e.status || ''))
            || (samePath.includes((rotationData || [])[0]) ? rotationData[0] : samePath[0]);
        setNowPlayingVersionWarning(npTitle, npEntry || null);

        if (data.pitch_semitones !== undefined) {
            updatePitchDisplay(data.pitch_semitones);
        }
    } else {
        info.classList.remove('np-info--playing');
        npTitle.textContent = 'Nothing playing';
        setNowPlayingVersionWarning(npTitle, null);
        npState.textContent = 'Stopped';
        npState.className = 'np-state state-stopped';
        npFiletype.classList.remove('np-filetype-clickable');
        npFiletype.onclick = null;
    }
}

function updatePlaybackButtons(state) {
    const btnPause = document.getElementById('btn-pause');
    const btnRestart = document.getElementById('btn-restart');
    const btnStop = document.getElementById('btn-stop');
    const fadeBtns = fadeButtons();

    // Pause label follows the live state, but stays enabled so the KJ can always try.
    if (state === 'paused') {
        btnPause.textContent = 'Resume';
    } else if (state === 'playing') {
        btnPause.textContent = 'Pause';
    } else {
        btnPause.textContent = 'Pause / Resume';
    }
    btnPause.disabled = false;

    // Restart / Stop / Fade act on the currently loaded song. Gate them on whether a
    // song is actually loaded (current_playing_path) rather than the live player state.
    // That state flickers to 'stopped' transiently on the VLC renderer (and briefly on
    // mpv under IPC contention), which used to grey out Fade Out mid-song. The loaded
    // signal is renderer-agnostic and stable, so these controls stay reliably clickable.
    const songLoaded = !!currentPlayingPath;
    btnRestart.disabled = !songLoaded;
    btnStop.disabled = !songLoaded;
    const btnTryAnother = document.getElementById('btn-try-another');
    if (btnTryAnother) btnTryAnother.disabled = !songLoaded;
    const fadeEnabled = songLoaded && !_fadingOut;
    fadeBtns.forEach(b => { b.disabled = !fadeEnabled; });
}

async function updateStatus() {
    try {
        const response = await fetch('/status');
        const data = await response.json();
        if (response.ok) {
            const state = data.state || 'stopped';
            // VNC auto-pause: driven from this always-on 2s poll so it works even
            // when the perf panel is collapsed (the default).
            perfMaybeAutoPauseVnc(state === 'playing');
            // Simple KJ Mode — apply body class first so subsequent renders
            // see the right CSS state. /status carries the authoritative flag.
            if (typeof data.simple_mode === 'boolean') {
                applySimpleMode(data.simple_mode);
            }
            const audioWarning = document.getElementById('audio-warning');
            audioWarning.style.display = data.audio_error ? 'block' : 'none';

            updatePlayerCrashBanner(data.player_alert);
            updateSsdAlertBanner(data.external_media_alert);
            updateSsdPower(data.ssd_power, data.external_media_alert);

            if (data.current_filler_track) {
                const fillerSelect = document.getElementById('filler-selector');
                if (fillerSelect.value !== data.current_filler_track) {
                    fillerSelect.value = data.current_filler_track;
                }
            }

            // Track current playing path for delete protection (#6)
            currentPlayingPath = data.current_playing_path || null;
            updateNoLyricsButton();

            totalVideoLength = data.length || 0;
            const seekSlider = document.getElementById('seek-slider');
            if (!isSeeking) {
                if (totalVideoLength > 0) {
                    seekSlider.value = data.time / totalVideoLength;
                    updateSeekLabel(seekSlider.value);
                } else {
                    seekSlider.value = 0;
                    updateSeekLabel(0);
                }
            }

            // Update now-playing bar (#1) and button states (#3)
            updateNowPlaying(data);
            updatePlaybackButtons(state);

            // Sync volume sliders from server (don't fight active drag)
            if (data.karaoke_volume !== undefined) {
                const kSlider = document.getElementById('karaoke-volume');
                if (document.activeElement !== kSlider) {
                    kSlider.value = data.karaoke_volume;
                    document.getElementById('karaoke-volume-label').textContent = volumePercent(data.karaoke_volume);
                }
            }
            if (data.filler_volume !== undefined) {
                const fSlider = document.getElementById('filler-volume');
                if (document.activeElement !== fSlider) {
                    fSlider.value = data.filler_volume;
                    document.getElementById('filler-volume-label').textContent = volumePercent(data.filler_volume);
                }
            }
            // Original-vocals guide: show the slider only when the current master
            // has a resolvable guide (backend already gates on mpv), and sync its
            // level without fighting an active drag.
            const vRow = document.getElementById('vocals-volume-row');
            if (vRow) {
                vRow.style.display = data.has_vocals_track ? '' : 'none';
                if (data.original_vocals_volume !== undefined) {
                    const vSlider = document.getElementById('vocals-volume');
                    if (vSlider && document.activeElement !== vSlider) {
                        vSlider.value = data.original_vocals_volume;
                        document.getElementById('vocals-volume-label').textContent = volumePercent(data.original_vocals_volume);
                    }
                }
            }

            // Track download queue progress
            await handleDownloadQueue(data.download_queue);

            // Reconcile rotation downloads. Any change in the rotation-linked
            // queue slice (new entry, status change, or removal) triggers a
            // rotation refetch so the stored download_status catches up. The
            // immediate re-render uses effectiveDownloadStatus() to unlock
            // action buttons before the refetch completes.
            const nextRotDls = data.rotation_downloads || {};
            const rotDlsChanged = rotationDownloadsDiffer(lastRotationDownloads, nextRotDls);
            lastRotationDownloads = nextRotDls;
            if (rotDlsChanged) {
                fetchRotation();
                renderRotation(rotationData);
            }

            // Poll gen job statuses periodically (every 30s via counter)
            if (!window._genPollCounter) window._genPollCounter = 0;
            window._genPollCounter++;
            if (window._genPollCounter >= 15) {  // 15 * 2s = 30s
                window._genPollCounter = 0;
                pollGenStatuses();
            }

            // Browser mode status
            updateBrowserModeUI(data.browser_mode);
        }
    } catch (error) {
        // Don't log periodic status check errors to avoid clutter
    }
}

async function pollGenStatuses() {
    try {
        const resp = await fetch('/rotation/gen-status');
        if (!resp.ok) return;
        const data = await resp.json();
        if (data.gen_entries && data.gen_entries.length > 0) {
            // Refresh rotation to pick up badge changes
            fetchRotation();
        }
    } catch (e) {
        // Best-effort
    }
}

// --- AV Output Modal ---

async function openAvModal() {
    document.getElementById('av-modal').classList.remove('hidden');
    await avRefresh();
}

function closeAvModal() {
    document.getElementById('av-modal').classList.add('hidden');
}

async function avRefresh() {
    document.getElementById('av-loading').classList.remove('hidden');
    document.getElementById('av-content').classList.add('hidden');
    try {
        // Fetch AV status and renderer state in parallel
        const [avResp, rendererResp] = await Promise.all([
            fetch('/av/status'),
            fetch('/renderer'),
        ]);
        if (!avResp.ok) throw new Error('AV status fetch failed');
        const data = await avResp.json();
        const rendererData = rendererResp.ok ? await rendererResp.json() : null;
        renderAvModal(data, rendererData);
    } catch (e) {
        const errEl = document.getElementById('av-loading');
        errEl.textContent = '';
        const span = document.createElement('span');
        span.style.color = '#ef4444';
        span.textContent = `Error loading AV status: ${e.message}`;
        errEl.appendChild(span);
    }
}

function renderAvModal(data, rendererData) {
    renderAvHealthBar(data.health);
    renderAvRendererSection(rendererData);
    renderAvVideoSection(data.video);
    renderAvAudioSection(data.audio);
    renderAvBrowserAudioSection(data.audio);
    populateAvResolutionSelect(data.video);
    populateAvHdmiPcmSelect(data.audio);
    populateAvVlcDeviceSelect(data.audio);
    populateAvBrowserAudioSelect(data.audio);
    renderAvMonitorSection(data.audio_monitor);
    document.getElementById('av-loading').classList.add('hidden');
    document.getElementById('av-content').classList.remove('hidden');
}

function renderAvRendererSection(rendererData) {
    if (!rendererData) return;
    // Mark the active radio; other branches handled by the name="av-renderer" group
    const radios = document.querySelectorAll('input[name="av-renderer"]');
    radios.forEach(r => {
        r.checked = (r.value === rendererData.mode);
    });
}

async function avSetRenderer(mode) {
    try {
        const resp = await fetch('/renderer', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ mode }),
        });
        if (resp.status === 409) {
            const err = await resp.json();
            alert(err.message || 'Stop playback before switching renderer.');
            // Revert the radio selection to the actual active mode
            avRefresh();
            return;
        }
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({}));
            alert(err.message || 'Renderer switch failed.');
            avRefresh();
            return;
        }
        const data = await resp.json();
        // Brief visual confirmation; subsequent /status polls will refresh the badge
        console.log(`Renderer switched to ${data.mode}.`);
    } catch (e) {
        alert(`Renderer switch error: ${e.message}`);
    }
}

function avDot(cls) {
    return `<span class="av-dot ${cls}"></span>`;
}

function renderAvHealthBar(health) {
    const items = [
        { key: 'video_ok',              label: 'Video' },
        { key: 'audio_ok',              label: 'Audio' },
        { key: 'asound_matches_active_jack', label: 'ALSA jack' },
        { key: 'iec958_ok',             label: 'IEC958' },
        { key: 'pipewire_profile_ok',   label: 'PipeWire' },
    ];
    const bar = document.getElementById('av-health-bar');
    bar.innerHTML = items.map(({ key, label }) => {
        const ok = health[key];
        const cls = ok ? 'av-health-ok' : 'av-health-error';
        const dotCls = ok ? 'av-dot-ok' : 'av-dot-error';
        return `<span class="av-health-item ${cls}">${avDot(dotCls)} ${label}</span>`;
    }).join('');
}

function renderAvVideoSection(video) {
    const list = document.getElementById('av-video-connectors');
    list.innerHTML = '';
    const connectors = video.connectors || {};
    if (Object.keys(connectors).length === 0) {
        list.innerHTML = '<div style="color:#555;font-size:0.82em;">No display connectors found (xrandr not available)</div>';
        return;
    }
    for (const [name, info] of Object.entries(connectors)) {
        const div = document.createElement('div');
        div.className = 'av-connector' + (info.connected ? '' : ' av-connector-disconnected');

        const dotCls = info.connected ? (name === video.active_output ? 'av-dot-ok' : 'av-dot-warn') : 'av-dot-off';
        let html = `${avDot(dotCls)} <span class="av-connector-name">${escapeHtml(name)}</span>`;

        if (info.connected) {
            if (info.current_resolution) {
                html += ` <span class="av-connector-resolution">${escapeHtml(info.current_resolution)}</span>`;
                if (info.current_refresh) {
                    html += ` <span class="av-connector-refresh">@ ${escapeHtml(info.current_refresh)}Hz</span>`;
                }
            } else {
                html += ` <span style="color:#555;font-size:0.85em;">(no mode set)</span>`;
            }
            if (name === video.active_output) {
                html += ` <span class="av-connector-active-badge">active</span>`;
            }
            if (info.edid_name) {
                html += ` <span class="av-connector-edid" title="Monitor name from EDID">${escapeHtml(info.edid_name)}</span>`;
            }
        } else {
            html += ` <span style="color:#444;font-size:0.82em;">disconnected</span>`;
        }

        div.innerHTML = html;
        list.appendChild(div);
    }
}

function renderAvAudioSection(audio) {
    const infoEl = document.getElementById('av-audio-info');
    const vlcDotCls = audio.vlc_device === 'hdmiout' || audio.vlc_device === audio.asound_hw ? 'av-dot-ok' : 'av-dot-warn';
    const asDotCls = audio.asound_hw ? 'av-dot-ok' : 'av-dot-warn';
    const pwDotCls = audio.pipewire_ok ? 'av-dot-ok' : 'av-dot-error';

    let html = `
        <div class="av-info-row">
            <span class="av-info-label">VLC device</span>
            ${avDot(vlcDotCls)}
            <span class="av-info-value">${escapeHtml(audio.vlc_device || '—')}</span>
        </div>
        <div class="av-info-row">
            <span class="av-info-label">hdmiout alias</span>
            ${avDot(asDotCls)}
            <span class="av-info-value">${escapeHtml(audio.asound_hw || '(not set)')}</span>
        </div>`;

    if (audio.eld_names && audio.eld_names.length > 0) {
        html += `<div class="av-eld-names">Connected display audio: ${audio.eld_names.map(escapeHtml).join(', ')}</div>`;
    }

    html += `
        <div class="av-info-row" style="margin-top:4px;">
            <span class="av-info-label">PipeWire profile</span>
            ${avDot(pwDotCls)}
            <span class="av-info-value" style="font-size:0.8em;">${escapeHtml(audio.pipewire_profile || '(unknown)')}</span>
        </div>`;

    if (!audio.pipewire_ok && audio.pipewire_profile) {
        html += `<div class="av-info-warn">PipeWire may be locking the HDMI device. Reset All will fix this.</div>`;
    }

    infoEl.innerHTML = html;

    // PCM table
    const tbody = document.getElementById('av-pcm-tbody');
    tbody.innerHTML = '';
    for (const [hwId, info] of Object.entries(audio.hdmi_pcms || {})) {
        const isAlias = hwId === audio.asound_hw;
        const tr = document.createElement('tr');
        if (isAlias) tr.className = 'av-pcm-active';

        const jackDot = info.connected ? avDot('av-dot-ok') : avDot('av-dot-off');
        const iec958Dot = info.iec958 ? avDot('av-dot-ok') : avDot('av-dot-error');

        tr.innerHTML = `
            <td>${escapeHtml(hwId)}${isAlias ? '<span class="av-alias-badge">hdmiout</span>' : ''}</td>
            <td>${escapeHtml(info.name)}</td>
            <td>${jackDot} ${info.connected ? 'on' : 'off'}</td>
            <td>${iec958Dot} ${info.iec958 ? 'on' : 'off'}</td>`;
        tbody.appendChild(tr);
    }
}

function populateAvResolutionSelect(video) {
    const sel = document.getElementById('av-resolution-select');
    sel.innerHTML = '';
    const activeConn = video.connectors && video.active_output
        ? video.connectors[video.active_output]
        : null;
    const modes = activeConn ? activeConn.available_modes : [];
    const current = activeConn ? activeConn.current_resolution : null;

    if (modes.length === 0) {
        sel.innerHTML = '<option disabled>N/A</option>';
        return;
    }
    modes.forEach(mode => {
        const opt = document.createElement('option');
        opt.value = mode;
        opt.textContent = mode;
        if (mode === current) opt.selected = true;
        sel.appendChild(opt);
    });
}

function populateAvHdmiPcmSelect(audio) {
    const sel = document.getElementById('av-hdmi-pcm-select');
    sel.innerHTML = '';
    for (const [hwId, info] of Object.entries(audio.hdmi_pcms || {})) {
        const opt = document.createElement('option');
        opt.value = hwId;
        const jackLabel = info.connected ? ' [connected]' : '';
        opt.textContent = `${hwId} — ${info.name}${jackLabel}`;
        if (hwId === audio.asound_hw) opt.selected = true;
        sel.appendChild(opt);
    }
}

function populateAvVlcDeviceSelect(audio) {
    const sel = document.getElementById('av-vlc-device-select');
    sel.innerHTML = '';

    const devices = [
        { value: 'hdmiout', label: 'hdmiout — ALSA alias (normal operation)' },
    ];
    // Add individual HDMI PCM devices
    for (const [hwId, info] of Object.entries(audio.hdmi_pcms || {})) {
        const jackLabel = info.connected ? ' [connected]' : '';
        devices.push({ value: hwId, label: `${hwId} — ${info.name}${jackLabel}` });
    }
    // Analog / 3.5mm jack
    devices.push({ value: 'hw:0,0', label: 'hw:0,0 — Analog / 3.5mm jack' });
    // USB mixer if configured
    devices.push({ value: 'usbmixer', label: 'usbmixer — USB Mixer' });

    devices.forEach(({ value, label }) => {
        const opt = document.createElement('option');
        opt.value = value;
        opt.textContent = label;
        if (value === audio.vlc_device) opt.selected = true;
        sel.appendChild(opt);
    });
}

function renderAvBrowserAudioSection(audio) {
    const infoEl = document.getElementById('av-browser-audio-info');
    const ba = audio.browser_audio || {};
    const isSame = ba.setting === 'same';
    const dotCls = 'av-dot-ok';

    let label;
    if (isSame) {
        label = `Same as VLC → ${ba.resolved_profile || '(unknown)'}`;
    } else {
        label = ba.setting || '(unknown)';
    }

    infoEl.innerHTML = `
        <div class="av-info-row">
            <span class="av-info-label">Browser device</span>
            ${avDot(dotCls)}
            <span class="av-info-value" style="font-size:0.8em;">${escapeHtml(label)}</span>
        </div>`;
}

function populateAvBrowserAudioSelect(audio) {
    const sel = document.getElementById('av-browser-audio-select');
    sel.innerHTML = '';
    const ba = audio.browser_audio || {};
    const currentSetting = ba.setting || 'same';

    // "Same as VLC" option
    const sameOpt = document.createElement('option');
    sameOpt.value = 'same';
    sameOpt.textContent = `Same as VLC (${ba.resolved_profile || 'auto'})`;
    if (currentSetting === 'same') sameOpt.selected = true;
    sel.appendChild(sameOpt);

    // Individual PipeWire profiles
    const profiles = ba.available_profiles || {};
    const profileLabels = {
        'hdmi': 'HDMI — audio via HDMI display/splitter',
        'analog': 'Analog — 3.5mm headphone jack',
    };
    for (const [key, profileStr] of Object.entries(profiles)) {
        const opt = document.createElement('option');
        opt.value = profileStr;
        opt.textContent = profileLabels[key] || `${key} — ${profileStr}`;
        if (currentSetting === profileStr) opt.selected = true;
        sel.appendChild(opt);
    }
}

async function avSetBrowserAudio(device) {
    if (!device) return;
    log(`Setting browser audio to ${device === 'same' ? 'Same as VLC' : device}...`);
    const data = await apiCall('/av/browser-audio', { device });
    if (data && data.success) {
        log(`Browser audio set to ${data.device}`, 'success');
        setTimeout(avRefresh, 500);
    }
}

async function avSetResolution(resolution) {
    if (!resolution) return;
    log(`Setting display resolution to ${resolution}...`);
    const data = await apiCall('/display/resolution', { resolution });
    if (data && data.success) {
        log(data.message, 'success');
        setTimeout(avRefresh, 1000);
    }
}

async function avSwitchHdmiPcm(device) {
    if (!device) return;
    log(`Switching hdmiout alias to ${device}...`);
    const data = await apiCall('/audio/switch-hdmi', { device });
    if (data && data.success) {
        log(data.message, 'success');
        setTimeout(avRefresh, 3500);
    }
}

async function avSetVlcDevice(device) {
    if (!device) return;
    log(`Setting playback audio device to ${device}...`);
    const data = await apiCall('/av/vlc-device', { device });
    if (data && data.success) {
        log(data.message, 'success');
        setTimeout(avRefresh, 3500);
    }
}

async function avReset() {
    const btn = document.getElementById('av-reset-btn');
    btn.disabled = true;
    btn.textContent = 'Resetting…';
    log('Running AV reset (fix-hdmi-audio.sh + display + PipeWire + VLC)…');
    const data = await apiCall('/av/reset', {});
    btn.disabled = false;
    btn.textContent = 'Reset All to Known-Good State';
    if (data && data.success) {
        log('AV reset complete.', 'success');
        setTimeout(avRefresh, 4500);
    }
}

// --- Audio Monitor ---

function renderAvMonitorSection(monitorData) {
    const info = document.getElementById('av-monitor-info');
    const btn = document.getElementById('av-monitor-btn');
    const listenDiv = document.getElementById('av-monitor-listen');
    const urlEl = document.getElementById('av-monitor-url');

    if (!monitorData || !monitorData.active) {
        info.innerHTML = `
            <div class="av-info-row">
                <span class="av-info-label">Status</span>
                <span class="av-dot av-dot-off"></span>
                <span class="av-info-value">Off</span>
            </div>`;
        btn.textContent = 'Start Monitor';
        btn.onclick = () => toggleAudioMonitor(true);
        btn.disabled = false;
        listenDiv.classList.add('hidden');
    } else {
        info.innerHTML = `
            <div class="av-info-row">
                <span class="av-info-label">Status</span>
                <span class="av-dot av-dot-ok"></span>
                <span class="av-info-value">Streaming (PipeWire HDMI)</span>
            </div>`;
        btn.textContent = 'Stop Monitor';
        btn.onclick = () => toggleAudioMonitor(false);
        btn.disabled = false;
        const host = location.hostname || 'nomadpc.local';
        const port = location.port || (location.protocol === 'https:' ? '443' : '80');
        const proto = location.protocol;
        urlEl.textContent = `ffplay ${proto}//${host}:${port}/audio-monitor/stream`;
        listenDiv.classList.remove('hidden');
    }
}

async function toggleAudioMonitor(start) {
    const btn = document.getElementById('av-monitor-btn');
    btn.disabled = true;
    btn.textContent = start ? 'Starting…' : 'Stopping…';
    const endpoint = start ? '/audio-monitor/start' : '/audio-monitor/stop';
    log(start ? 'Starting audio monitor (switching to PipeWire)…' : 'Stopping audio monitor (restoring ALSA)…');
    const data = await apiCall(endpoint, {});
    if (data && data.success) {
        log(start ? 'Audio monitor started.' : 'Audio monitor stopped.', 'success');
        setTimeout(avRefresh, start ? 5000 : 4000);
    } else {
        btn.disabled = false;
        btn.textContent = start ? 'Start Monitor' : 'Stop Monitor';
    }
}

// --- YouTube Settings Modal ---

async function openYtModal() {
    document.getElementById('yt-modal').classList.remove('hidden');
    await ytSettingsRefresh();
}

function closeYtModal() {
    document.getElementById('yt-modal').classList.add('hidden');
}

async function ytSettingsRefresh() {
    document.getElementById('yt-loading').classList.remove('hidden');
    document.getElementById('yt-content').classList.add('hidden');
    try {
        const response = await fetch('/youtube/status');
        if (!response.ok) throw new Error('YouTube status fetch failed');
        const data = await response.json();
        renderYtSettings(data);
        updateYtHealthDot(data);
    } catch (e) {
        const errEl = document.getElementById('yt-loading');
        errEl.textContent = '';
        const span = document.createElement('span');
        span.style.color = '#ef4444';
        span.textContent = `Error loading YouTube status: ${e.message}`;
        errEl.appendChild(span);
    }
}

function renderYtSettings(data) {
    // Health bar
    const bar = document.getElementById('yt-health-bar');
    const ytdlpOk = !!data.ytdlp_version && !data.ytdlp_outdated;
    const items = [
        { label: 'yt-dlp', ok: ytdlpOk, warn: !!data.ytdlp_version && !ytdlpOk },
        { label: 'EJS', ok: data.ejs_installed },
        { label: 'Deno', ok: data.deno_available },
        { label: 'Cookies', ok: data.cookies_present && data.cookies_valid },
        { label: 'Downloads', ok: !(data.breaker && data.breaker.open) },
    ];
    bar.innerHTML = items.map(({ label, ok, warn }) => {
        const cls = ok ? 'av-health-ok' : (warn || label === 'Cookies' ? 'av-health-warn' : 'av-health-error');
        const dotCls = ok ? 'av-dot-ok' : (warn || label === 'Cookies' ? 'av-dot-warn' : 'av-dot-error');
        return `<span class="av-health-item ${cls}">${avDot(dotCls)} ${label}</span>`;
    }).join('');

    // Engine info
    const engineEl = document.getElementById('yt-engine-info');
    const ytdlpOutdated = data.ytdlp_outdated;
    const ytdlpDotCls = !data.ytdlp_version ? 'av-dot-error' : (ytdlpOutdated ? 'av-dot-warn' : 'av-dot-ok');
    const ytdlpExtra = ytdlpOutdated
        ? ` <span class="yt-outdated">(latest: ${escapeHtml(data.ytdlp_latest)})</span> <button class="system-btn yt-upgrade-btn" onclick="upgradeYtdlp(this)">Update</button>`
        : '';
    // Breaker open = a singer's YouTube download kept failing, so singers
    // aren't offered YouTube-only versions until a probe download works.
    const br = data.breaker || {};
    const breakerRow = br.open ? `
        <div class="av-info-row">
            <span class="av-info-label">Singer YouTube</span>
            ${avDot('av-dot-error')}
            <span class="av-info-value">Hidden from singers since ${escapeHtml(new Date(br.opened_at * 1000).toLocaleTimeString())}
                (retries ${escapeHtml(new Date(br.next_probe_at * 1000).toLocaleTimeString())})
                <button class="system-btn" onclick="probeYtBreaker(this)">Retry now</button></span>
        </div>` : '';
    engineEl.innerHTML = breakerRow + `
        <div class="av-info-row">
            <span class="av-info-label">yt-dlp</span>
            ${avDot(ytdlpDotCls)}
            <span class="av-info-value">${escapeHtml(data.ytdlp_version || 'not installed')}${ytdlpExtra}</span>
        </div>
        <div class="av-info-row">
            <span class="av-info-label">EJS solver</span>
            ${avDot(data.ejs_installed ? 'av-dot-ok' : 'av-dot-warn')}
            <span class="av-info-value">${data.ejs_installed ? escapeHtml(data.ejs_version || 'installed') : 'not installed'}</span>
        </div>
        <div class="av-info-row">
            <span class="av-info-label">Deno runtime</span>
            ${avDot(data.deno_available ? 'av-dot-ok' : 'av-dot-warn')}
            <span class="av-info-value">${data.deno_available ? escapeHtml(data.deno_version) : 'not installed'}</span>
        </div>`;

    // Cookie status
    const cookieEl = document.getElementById('yt-cookie-status');
    if (data.cookies_present) {
        const validDot = data.cookies_valid ? 'av-dot-ok' : 'av-dot-error';
        const validLabel = data.cookies_valid ? 'valid' : 'invalid format';
        let updated = '';
        if (data.cookies_last_updated) {
            const d = new Date(data.cookies_last_updated * 1000);
            updated = ` (updated ${d.toLocaleDateString()} ${d.toLocaleTimeString()})`;
        }
        cookieEl.innerHTML = `
            <div class="av-info-row">
                <span class="av-info-label">Status</span>
                ${avDot(validDot)}
                <span class="av-info-value">${escapeHtml(validLabel)}${escapeHtml(updated)}</span>
            </div>`;
    } else {
        cookieEl.innerHTML = `
            <div class="av-info-row">
                <span class="av-info-label">Status</span>
                ${avDot('av-dot-warn')}
                <span class="av-info-value">no cookies file</span>
            </div>`;
    }

    document.getElementById('yt-loading').classList.add('hidden');
    document.getElementById('yt-content').classList.remove('hidden');
}

function updateYtHealthDot(data) {
    const dot = document.getElementById('yt-health-dot');
    if (!dot) return;
    // Green: yt-dlp works + cookies present
    // Yellow: yt-dlp works but missing EJS or cookies
    // Red: yt-dlp broken
    dot.className = 'yt-health-dot';
    if (!data.ytdlp_version || (data.breaker && data.breaker.open)) {
        dot.classList.add('yt-dot-error');
    } else if (!data.ejs_installed || !data.cookies_present || !data.cookies_valid
               || data.ytdlp_outdated) {
        dot.classList.add('yt-dot-warn');
    } else {
        dot.classList.add('yt-dot-ok');
    }
}

async function probeYtBreaker(btn) {
    btn.disabled = true;
    btn.textContent = 'Trying…';
    try {
        const r = await fetch('/youtube/breaker/probe', { method: 'POST' });
        const data = await r.json();
        btn.textContent = data.ok ? 'Working again' : 'Still failing';
    } catch (e) {
        btn.textContent = 'Error';
    }
    ytSettingsRefresh();
}

async function uploadYtCookies() {
    const textarea = document.getElementById('yt-cookie-textarea');
    const content = textarea.value.trim();
    if (!content) {
        log('Paste cookie content first.', 'error');
        return;
    }
    const btn = document.getElementById('yt-upload-btn');
    btn.disabled = true;
    btn.textContent = 'Uploading…';
    try {
        const data = await apiCall('/youtube/cookies', { content });
        if (data && data.success) {
            log('YouTube cookies uploaded: ' + data.message, 'success');
            textarea.value = '';
            await ytSettingsRefresh();
        }
    } finally {
        btn.disabled = false;
        btn.textContent = 'Upload Cookies';
    }
}

async function deleteYtCookies() {
    if (!confirm('Delete YouTube cookies? Downloads may start failing if rate-limited.')) return;
    try {
        const resp = await fetch('/youtube/cookies', { method: 'DELETE' });
        const data = await resp.json();
        if (data.success) {
            log('YouTube cookies deleted.', 'success');
            await ytSettingsRefresh();
        } else {
            log('Error: ' + (data.error || 'Unknown'), 'error');
        }
    } catch (e) {
        log('Error deleting cookies: ' + e.message, 'error');
    }
}

async function upgradeYtdlp(btn) {
    if (!confirm('Update yt-dlp to the latest version?\n\nThis will restart the service.')) return;
    btn.disabled = true;
    btn.textContent = 'Updating...';

    // Show restart overlay in modal
    const contentEl = document.getElementById('yt-content');
    const loadingEl = document.getElementById('yt-loading');
    function showOverlay(msg) {
        contentEl.classList.add('hidden');
        loadingEl.innerHTML = `<span class="download-spinner"></span> ${escapeHtml(msg)}`;
        loadingEl.classList.remove('hidden');
    }

    try {
        showOverlay('Upgrading yt-dlp...');
        const response = await fetch('/youtube/upgrade-ytdlp', { method: 'POST' });
        const data = await response.json();
        if (!response.ok) {
            log('yt-dlp upgrade failed: ' + (data.error || 'Unknown error'), 'error');
            await ytSettingsRefresh();
            return;
        }
        log(data.message, 'success');
        if (data.restarting) {
            showOverlay('Restarting service, please wait...');
            await waitForRestart();
            log('Service restarted.', 'success');
        }
        await ytSettingsRefresh();
    } catch (e) {
        log('yt-dlp upgrade failed: ' + e.message, 'error');
        await ytSettingsRefresh();
    }
}

async function waitForRestart(maxSeconds = 30) {
    // Wait a moment for the service to actually stop
    await new Promise(r => setTimeout(r, 2000));
    // Poll until backend responds again
    for (let i = 0; i < maxSeconds; i++) {
        try {
            const r = await fetch('/status', { signal: AbortSignal.timeout(2000) });
            if (r.ok) return;
        } catch (e) { /* still restarting */ }
        await new Promise(r => setTimeout(r, 1000));
    }
}

// Fetch YouTube health dot on page load
fetch('/youtube/status').then(r => r.json()).then(updateYtHealthDot).catch(() => {});

// --- Catalog Search ---

let searchActive = false;
let searchDebounceTimer = null;
let librarySearchAbort = null;

function getFormatBadgeClass(format) {
    if (format === 'cdg+mp3') return 'zip';
    if (format === 'mp4') return 'mp4';
    return 'other';
}

// Display label for a format pill: short + capitalised so pills sit in a tidy
// fixed-width column ('cdg+mp3' -> 'CDG', 'mp4' -> 'MP4', else the ext upper-cased).
// Keep passing the raw lowercase format to getFormatBadgeClass for the colour.
function formatPillLabel(format) {
    if (!format) return '';
    if (format === 'cdg+mp3') return 'CDG';
    return format.toUpperCase();
}

// Colorised format pill for a library (local) item, using the SAME palette as
// the catalog results so both sections read consistently. The library carries
// a friendly `media_kind` (e.g. "cdg-zip", "mp4", "mp3"); normalise the CDG zip
// label to "cdg+mp3" so it matches the catalog wording (and its yellow badge).
// Trim common mount prefixes off a folder path for on-screen display (the full
// path stays in the row's tooltip). Shared by internal and catalog rows.
function prettyFolder(path) {
    if (!path) return '';
    return path
        .replace(/^\/mnt\/[^/]+\//, '')
        .replace(/^\/media\/[^/]+\//, '')
        .replace(/^\/Volumes\/[^/]+\//, '')
        // Drop the long SSD master-library prefix — it's noise on every row.
        .replace(/(^|\/)Nomad4TBOne\/HyperMule\/Master Karaoke Folder\//, '$1');
}

function mediaFormatBadge(item) {
    const kind = (item.media_kind || '').toLowerCase();
    const fmt = kind === 'cdg-zip' ? 'cdg+mp3' : kind;
    const badge = document.createElement('span');
    badge.className = 'format-badge ' + getFormatBadgeClass(fmt);
    badge.textContent = formatPillLabel(fmt) || (item.ext || '').replace('.', '').toUpperCase() || 'FILE';
    // Click the pill for technical details (container/codec/resolution/audio).
    const fp = item.file_path || item.path;
    if (fp) {
        badge.classList.add('format-badge-clickable');
        badge.title = 'Click for technical details';
        badge.onclick = (e) => {
            e.stopPropagation();
            openMediaInfoModal(fp, item.display_name);
        };
    }
    return badge;
}

// Shared normalizer (mirror of text_normalize.py); see static/text_normalize.js
const _normalizer = TextNormalize.makeNormalizer(window.KJ_CONFIG);

function normalizeForSearch(str) {
    return _normalizer.normalize(str || '');
}

function filterLocalMedia(query) {
    const terms = normalizeForSearch(query.toLowerCase()).split(/\s+/).filter(t => t);
    return applyMediaFilter(localMediaItems).filter(item => {
        // Index-side text: normalized + joined word pairs ("overthinking"
        // matches "(Over)Thinking"); see text_normalize.index_text.
        const text = _normalizer.indexText(((item.display_name || '') + ' ' + (item.channel || '')).toLowerCase());
        return terms.every(term => text.includes(term));
    });
}

function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

function renderUnifiedResults(localResults, catalogResults, query) {
    const mediaList = document.getElementById('media-list');
    const mediaCount = document.getElementById('media-count');
    const searchMeta = document.getElementById('search-meta');
    const folderControls = document.getElementById('folder-controls');
    mediaList.innerHTML = '';
    folderControls.classList.add('hidden');

    const safeQuery = escapeHtml(query);
    const totalCount = localResults.length + catalogResults.length;
    searchMeta.classList.remove('hidden');
    if (totalCount === 0) {
        searchMeta.innerHTML = `No results for "<strong>${safeQuery}</strong>". <a onclick="clearSearch()">Clear search</a>`;
        mediaCount.textContent = '';
        return;
    }

    const parts = [];
    if (localResults.length > 0) parts.push(`${localResults.length} local`);
    if (catalogResults.length > 0) parts.push(`${catalogResults.length} catalog`);
    searchMeta.innerHTML = `${parts.join(' + ')} result${totalCount !== 1 ? 's' : ''} for "<strong>${safeQuery}</strong>" <a onclick="clearSearch()">Clear</a>`;
    mediaCount.textContent = `(${totalCount})`;

    if (localResults.length > 0) {
        if (catalogResults.length > 0) {
            const sectionHeader = document.createElement('li');
            sectionHeader.className = 'section-header';
            sectionHeader.textContent = `Your Library (${localResults.length})`;
            mediaList.appendChild(sectionHeader);
        }
        localResults.forEach(item => {
            mediaList.appendChild(createMediaItemLi(item));
        });
    }

    if (catalogResults.length > 0) {
        if (localResults.length > 0) {
            const sectionHeader = document.createElement('li');
            sectionHeader.className = 'section-header';
            sectionHeader.textContent = `Catalog (${catalogResults.length})`;
            mediaList.appendChild(sectionHeader);
        }
        // Catalog (external SSD) rows go through the SAME renderer as internal
        // rows — same clickable name, format pill (→ tech details), Preview and
        // Play. Edit/Delete fall away automatically (createMediaItemLi gates them
        // on media_id / is_download, which catalog entries lack). Map the catalog
        // shape onto the shared item shape.
        catalogResults.forEach(item => {
            mediaList.appendChild(createMediaItemLi(catalogItemToMediaItem(item)));
        });
    }
}

// Normalize an external-catalog search result into the shared media-item shape
// consumed by createMediaItemLi. Catalog entries carry (path, filename, folder,
// format) — no media_id/is_download, so the shared renderer omits Edit/Delete.
function catalogItemToMediaItem(item) {
    const fmt = (item.format || '').toLowerCase();
    const ext = item.filename && item.filename.includes('.')
        ? '.' + item.filename.split('.').pop().toLowerCase() : '';
    return {
        // Strip a trailing " [yt-<id>]"-style media_id token: a media-index
        // row can land here when localMediaItems is stale (fresh page load,
        // download just finished) and its raw filename carries the token.
        display_name: (item.filename || '')
            .replace(/\.\w+$/, '')
            .replace(/\s*\[[a-z]+-[^\]\s]+\]\s*$/, ''),
        file_path: item.path,
        folder: item.folder,
        // mediaFormatBadge maps 'cdg-zip' -> the yellow "cdg+mp3" pill; other
        // formats (mp4, mp3, …) pass through unchanged.
        media_kind: fmt === 'cdg+mp3' ? 'cdg-zip' : fmt,
        ext: ext,
        is_catalog: true,
    };
}

// --- Remove from library (archive a master-drive song with a reason) ---

let archiveTarget = null;

function openArchiveModal(item) {
    if (item.file_path === currentPlayingPath) {
        log('Cannot remove the currently playing song. Stop it first.', 'error');
        return;
    }
    archiveTarget = item;
    document.getElementById('archive-song-name').textContent = item.display_name || '';
    document.getElementById('archive-song-path').textContent = item.file_path || '';
    document.getElementById('archive-reason').value = '';
    document.getElementById('archive-status').textContent = '';
    const btn = document.getElementById('archive-confirm-btn');
    btn.disabled = false;
    btn.textContent = 'Remove from library';
    document.getElementById('archive-modal').classList.remove('hidden');
    document.getElementById('archive-reason').focus();
}

function closeArchiveModal() {
    archiveTarget = null;
    document.getElementById('archive-modal').classList.add('hidden');
}

async function confirmArchiveSong() {
    const item = archiveTarget;
    if (!item) return;
    const reasonEl = document.getElementById('archive-reason');
    const status = document.getElementById('archive-status');
    const reason = reasonEl.value.trim();
    if (!reason) {
        status.textContent = 'Please say why it is being removed.';
        reasonEl.focus();
        return;
    }
    const btn = document.getElementById('archive-confirm-btn');
    btn.disabled = true;
    btn.textContent = 'Removing...';
    status.textContent = '';
    try {
        const resp = await fetch('/library/archive', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ file_path: item.file_path, reason }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.success) {
            status.textContent = data.error || `Could not remove it (HTTP ${resp.status}).`;
            btn.disabled = false;
            btn.textContent = 'Remove from library';
            return;
        }
        closeArchiveModal();
        log(`Removed "${item.display_name}" from the library (kept in the archive).`, 'success');
        const query = document.getElementById('catalog-search').value.trim();
        if (searchActive && query) catalogSearch(query);
    } catch (err) {
        status.textContent = `Could not remove it: ${err}`;
        btn.disabled = false;
        btn.textContent = 'Remove from library';
    }
}

async function catalogSearch(query) {
    // "*" is a local shortcut for "show my newest files" — not a catalog query.
    if (query === '*') {
        searchActive = false;
        document.getElementById('search-clear').classList.remove('hidden');
        renderNewestLibraryItems();
        return;
    }
    if (!query || query.length < 2) {
        // Too short to search: fall back to the default (empty) Library view
        // without wiping what the KJ has typed so far.
        searchActive = false;
        document.getElementById('search-meta').classList.add('hidden');
        document.getElementById('search-clear').classList.toggle('hidden', query.length === 0);
        renderLibraryDefault();
        return;
    }
    searchActive = true;
    document.getElementById('search-clear').classList.remove('hidden');

    // Instant first paint from the client-side filter (also the offline
    // fallback); the server pass below then replaces it with the shared
    // search engine's results — same typo tolerance as rotation search.
    const clientMatches = filterLocalMedia(query);
    renderUnifiedResults(clientMatches, [], query);

    // Abort the superseded request so the box doesn't keep running full
    // catalog+media scans for keystrokes the KJ has already typed past.
    if (librarySearchAbort) librarySearchAbort.abort();
    librarySearchAbort = new AbortController();
    try {
        const response = await fetch(
            `/library/search?q=${encodeURIComponent(query)}&limit=50`,
            { signal: librarySearchAbort.signal });
        if (!response.ok) return;
        const data = await response.json();
        // Partition server rows: paths we hold in the media index render as
        // full library items (edit/delete, format toolbar respected); the
        // rest are external-catalog rows.
        const byPath = new Map(localMediaItems.map(i => [i.file_path, i]));
        const libraryItems = [];
        const catalogResults = [];
        (data.results || []).forEach(r => {
            const item = byPath.get(r.path);
            if (item) libraryItems.push(item);
            else catalogResults.push(r);
        });
        // Union in client-only matches (e.g. a query hitting the YouTube
        // channel name, which the server haystack doesn't index) so the
        // server pass never loses something the first paint showed.
        const seen = new Set(libraryItems.map(i => i.file_path));
        clientMatches.forEach(i => {
            if (!seen.has(i.file_path)) libraryItems.push(i);
        });
        if (searchActive && document.getElementById('catalog-search').value.trim() === query) {
            renderUnifiedResults(applyMediaFilter(libraryItems), catalogResults, query);
        }
    } catch (error) {
        // Server unavailable — the client-filtered first paint stands.
    }
}

function clearSearch() {
    searchActive = false;
    document.getElementById('catalog-search').value = '';
    document.getElementById('search-clear').classList.add('hidden');
    document.getElementById('search-meta').classList.add('hidden');
    renderLibraryDefault();
}

async function checkCatalogAvailability() {
    try {
        const response = await fetch('/catalog/stats');
        const data = await response.json();
        const searchInput = document.getElementById('catalog-search');
        let placeholder;
        if (data.available) {
            placeholder = `Search your library + ${data.total.toLocaleString()} catalog songs (or * for newest)...`;
        } else {
            placeholder = 'Search your library (or * for newest)...';
        }
        searchInput.placeholder = placeholder;
    } catch (error) {
        // Catalog not available - local search still works
    }
}

// --- Overlays (modal #10) ---

const OVERLAY_TYPE_LABELS = {
    ticker: 'Ticker',
    static_text: 'Text',
    image: 'Image',
    countdown: 'Timer',
    qr_code: 'QR',
    rotation_list: 'Rotation',
};

async function addScanToSingQR() {
    try {
        const resp = await fetch('/overlays/presets/scan-to-sing', { method: 'POST' });
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({}));
            alert(`Failed to add Scan-to-Sing QR: ${err.error || resp.statusText}`);
            return;
        }
        await loadOverlays();
    } catch (e) {
        alert(`Failed to add Scan-to-Sing QR: ${e.message || e}`);
    }
}

async function backupOverlays() {
    try {
        const response = await fetch('/overlays');
        const overlays = await response.json();
        const blob = new Blob([JSON.stringify(overlays, null, 2)], { type: 'application/json' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = 'overlays-backup.json';
        a.click();
        URL.revokeObjectURL(url);
        log('Overlay config downloaded.', 'success');
    } catch (e) {
        log('Failed to backup overlays: ' + e.message, 'error');
    }
}

function restoreOverlays() {
    document.getElementById('overlay-restore-input').click();
}

async function handleOverlayRestore(input) {
    const file = input.files[0];
    input.value = '';
    if (!file) return;
    try {
        const text = await file.text();
        const data = JSON.parse(text);
        if (!Array.isArray(data)) {
            log('Invalid overlay backup file — expected a JSON array.', 'error');
            return;
        }
        if (!confirm(`Restore ${data.length} overlay(s)? This will replace all current overlays.`)) return;
        const response = await fetch('/overlays/import', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data),
        });
        const result = await response.json();
        if (!response.ok) {
            log('Restore failed: ' + (result.error || 'Unknown error'), 'error');
            return;
        }
        log(`Restored ${result.count} overlay(s).`, 'success');
        await loadOverlays();
    } catch (e) {
        log('Failed to restore overlays: ' + e.message, 'error');
    }
}

async function loadOverlays() {
    try {
        const response = await fetch('/overlays');
        const overlays = await response.json();
        renderOverlayList(overlays);
    } catch (error) {
        // Overlay API not available
    }
}

function renderOverlayList(overlays) {
    const list = document.getElementById('overlay-list');
    list.innerHTML = '';
    overlays.forEach(overlay => {
        const item = document.createElement('div');
        item.className = 'overlay-item';

        // Toggle switch
        const toggle = document.createElement('label');
        toggle.className = 'overlay-toggle';
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.checked = overlay.enabled;
        checkbox.onchange = () => toggleOverlayEnabled(overlay.id);
        const slider = document.createElement('span');
        slider.className = 'slider';
        toggle.appendChild(checkbox);
        toggle.appendChild(slider);

        // Info
        const info = document.createElement('div');
        info.className = 'overlay-item-info';
        const name = document.createElement('div');
        name.className = 'overlay-item-name';
        name.textContent = overlay.name || '(unnamed)';
        if (overlay.show_over_video) {
            const icon = document.createElement('span');
            icon.className = 'overlay-video-icon';
            icon.textContent = '\u25B6';
            icon.title = 'Visible over video';
            name.appendChild(icon);
        }
        const meta = document.createElement('div');
        meta.className = 'overlay-item-meta';
        const badge = document.createElement('span');
        badge.className = 'overlay-type-badge';
        badge.textContent = OVERLAY_TYPE_LABELS[overlay.type] || overlay.type;
        meta.appendChild(badge);
        // Show preview text for text-based overlays
        const previewText = overlay.config?.text || overlay.config?.url || overlay.config?.label || '';
        if (previewText) {
            const preview = document.createTextNode(' ' + (previewText.length > 40 ? previewText.slice(0, 40) + '...' : previewText));
            meta.appendChild(preview);
        }
        info.appendChild(name);
        info.appendChild(meta);

        // Actions
        const actions = document.createElement('div');
        actions.className = 'overlay-item-actions';
        const editBtn = document.createElement('button');
        editBtn.className = 'overlay-edit-btn';
        editBtn.textContent = 'Edit';
        editBtn.onclick = () => editOverlay(overlay);
        const deleteBtn = document.createElement('button');
        deleteBtn.className = 'overlay-delete-btn';
        deleteBtn.textContent = '\u00D7';
        deleteBtn.onclick = () => deleteOverlay(overlay.id, overlay.name);
        actions.appendChild(editBtn);
        actions.appendChild(deleteBtn);

        item.appendChild(toggle);
        item.appendChild(info);
        item.appendChild(actions);
        list.appendChild(item);
    });
}

function onOverlayTypeChange() {
    const type = document.getElementById('overlay-type').value;
    const source = document.getElementById('overlay-source')?.value || 'static';
    document.querySelectorAll('.overlay-field').forEach(el => {
        const types = el.dataset.types.split(',');
        const sourceFilter = el.dataset.source;
        let visible = types.includes(type);
        if (visible && sourceFilter) {
            visible = (type === 'ticker' && source === sourceFilter);
        }
        el.classList.toggle('hidden', !visible);
    });
    // Set sensible default position based on type (and source for ticker)
    const posSelect = document.getElementById('overlay-position');
    if (type === 'ticker') {
        posSelect.value = (source === 'rotation') ? 'top' : 'bottom';
    } else if (type === 'qr_code') {
        posSelect.value = 'bottom-right';
    } else if (type === 'countdown') {
        posSelect.value = 'top-center';
    } else if (type === 'static_text') {
        posSelect.value = 'top-right';
    } else if (type === 'image') {
        posSelect.value = 'top-right';
    } else if (type === 'rotation_list') {
        posSelect.value = 'top-left';
    }
}

function onOverlayTickerSourceChange() {
    onOverlayTypeChange();
}

function onOverlayPositionChange() {
    const pos = document.getElementById('overlay-position').value;
    document.getElementById('overlay-custom-pos').classList.toggle('hidden', pos !== 'custom');
}

function onOverlayMaxWidthChange() {
    const maxWidth = parseInt(document.getElementById('overlay-max-width').value) || 0;
    const alignRow = document.getElementById('overlay-text-align-row');
    if (alignRow) alignRow.classList.toggle('hidden', maxWidth <= 0);
}

function showOverlayForm(overlay) {
    const modal = document.getElementById('overlay-modal');
    const title = document.getElementById('overlay-modal-title');
    modal.classList.remove('hidden');
    title.textContent = overlay ? 'Edit Overlay' : 'Add Overlay';

    // Reset form
    document.getElementById('overlay-edit-id').value = overlay ? overlay.id : '';
    document.getElementById('overlay-name').value = overlay ? overlay.name : '';
    document.getElementById('overlay-type').value = overlay ? overlay.type : 'ticker';
    document.getElementById('overlay-type').disabled = !!overlay;  // Can't change type when editing
    document.getElementById('overlay-enabled').checked = overlay ? overlay.enabled : true;
    document.getElementById('overlay-show-video').checked = overlay ? overlay.show_over_video : false;

    const cfg = overlay ? overlay.config : {};
    document.getElementById('overlay-text').value = cfg.text || '';
    document.getElementById('overlay-speed').value = cfg.speed || 2;
    document.getElementById('overlay-speed-label').textContent = (cfg.speed || 2) + 'x';
    document.getElementById('overlay-position').value = cfg.position || 'bottom';
    document.getElementById('overlay-custom-x').value = cfg.custom_x || '';
    document.getElementById('overlay-custom-y').value = cfg.custom_y || '';
    document.getElementById('overlay-font-size').value = cfg.font_size || 28;
    document.getElementById('overlay-font-family').value = cfg.font_family || 'sans';
    document.getElementById('overlay-bold').checked = cfg.bold != null ? cfg.bold : true;
    document.getElementById('overlay-italic').checked = cfg.italic || false;
    document.getElementById('overlay-max-width').value = cfg.max_width || 0;
    document.getElementById('overlay-text-align').value = cfg.text_align || 'left';
    document.getElementById('overlay-text-color').value = cfg.text_color || '#FFFFFF';
    document.getElementById('overlay-bg-color').value = cfg.bg_color || '#000000';
    document.getElementById('overlay-bg-opacity').value = cfg.bg_opacity != null ? cfg.bg_opacity : 0.85;
    document.getElementById('overlay-opacity-label').textContent = Math.round((cfg.bg_opacity != null ? cfg.bg_opacity : 0.85) * 100) + '%';
    document.getElementById('overlay-padding').value = cfg.padding != null ? cfg.padding : 12;
    document.getElementById('overlay-image-path').value = cfg.image_path || '';
    document.getElementById('overlay-image-width').value = cfg.width || 150;
    document.getElementById('overlay-target-time').value = cfg.target_time || '';
    document.getElementById('overlay-countdown-label').value = cfg.label || 'Time remaining';
    document.getElementById('overlay-expired-text').value = cfg.expired_text || 'TIME!';
    document.getElementById('overlay-qr-url').value = cfg.url || '';
    document.getElementById('overlay-qr-follow').checked = !!cfg.follow_event_url;
    onOverlayQrFollowChange();
    document.getElementById('overlay-qr-label').value = cfg.label || '';
    document.getElementById('overlay-qr-size').value = cfg.size || 180;

    document.getElementById('overlay-source').value = cfg.source || 'static';
    document.getElementById('overlay-prefix').value = cfg.prefix != null ? cfg.prefix : 'Up next: ';
    document.getElementById('overlay-count').value = cfg.count != null ? cfg.count : 5;
    document.getElementById('overlay-separator').value = cfg.separator != null ? cfg.separator : '   ';
    document.getElementById('overlay-empty-text').value = cfg.empty_text != null ? cfg.empty_text : 'Sign up at the booth!';
    document.getElementById('overlay-loop-separator').value = cfg.loop_separator != null ? cfg.loop_separator : '   ♪   ';

    onOverlayTypeChange();
    onOverlayPositionChange();
    onOverlayMaxWidthChange();
}

function hideOverlayForm() {
    document.getElementById('overlay-modal').classList.add('hidden');
}

function editOverlay(overlay) {
    showOverlayForm(overlay);
}

function buildOverlayConfig() {
    const type = document.getElementById('overlay-type').value;
    const config = {
        position: document.getElementById('overlay-position').value,
    };

    if (config.position === 'custom') {
        config.custom_x = parseInt(document.getElementById('overlay-custom-x').value) || 0;
        config.custom_y = parseInt(document.getElementById('overlay-custom-y').value) || 0;
    }

    if (type === 'static_text') {
        config.text = document.getElementById('overlay-text').value;
    }
    if (type === 'ticker') {
        const source = document.getElementById('overlay-source').value;
        config.source = source;
        config.speed = parseFloat(document.getElementById('overlay-speed').value);
        config.loop_separator = document.getElementById('overlay-loop-separator').value;
        if (source === 'rotation') {
            config.prefix = document.getElementById('overlay-prefix').value;
            config.count = parseInt(document.getElementById('overlay-count').value, 10) || 5;
            config.separator = document.getElementById('overlay-separator').value;
            config.empty_text = document.getElementById('overlay-empty-text').value;
            // text is derived by the backend on save (rotation_ticker_sync.refresh)
            config.text = '';
        } else {
            config.text = document.getElementById('overlay-text').value;
        }
    }
    if (type === 'ticker' || type === 'static_text' || type === 'countdown') {
        config.font_size = parseInt(document.getElementById('overlay-font-size').value) || 28;
        config.text_color = document.getElementById('overlay-text-color').value;
        config.bg_color = document.getElementById('overlay-bg-color').value;
        config.bg_opacity = parseFloat(document.getElementById('overlay-bg-opacity').value);
        config.padding = 12;
    }
    if (type === 'static_text') {
        config.font_family = document.getElementById('overlay-font-family').value;
        config.bold = document.getElementById('overlay-bold').checked;
        config.italic = document.getElementById('overlay-italic').checked;
        config.max_width = parseInt(document.getElementById('overlay-max-width').value) || 0;
        config.text_align = document.getElementById('overlay-text-align').value;
        config.padding = parseInt(document.getElementById('overlay-padding').value) || 12;
    }
    if (type === 'image') {
        config.image_path = document.getElementById('overlay-image-path').value;
        config.width = parseInt(document.getElementById('overlay-image-width').value) || 150;
    }
    if (type === 'countdown') {
        config.target_time = document.getElementById('overlay-target-time').value;
        config.label = document.getElementById('overlay-countdown-label').value;
        config.expired_text = document.getElementById('overlay-expired-text').value;
    }
    if (type === 'qr_code') {
        config.url = document.getElementById('overlay-qr-url').value;
        // Must round-trip: the config is rebuilt from the form, and dropping this
        // flag silently froze the QR on an old event code.
        config.follow_event_url = document.getElementById('overlay-qr-follow').checked;
        config.label = document.getElementById('overlay-qr-label').value;
        config.size = parseInt(document.getElementById('overlay-qr-size').value) || 180;
        config.padding = 10;
    }

    return config;
}

// A following QR's URL is owned by the server (rewritten on every event-code
// change), so lock the field rather than let an edit be silently overwritten.
function onOverlayQrFollowChange() {
    const follow = document.getElementById('overlay-qr-follow').checked;
    document.getElementById('overlay-qr-url').readOnly = follow;
}

async function saveOverlay() {
    const editId = document.getElementById('overlay-edit-id').value;
    const data = {
        type: document.getElementById('overlay-type').value,
        name: document.getElementById('overlay-name').value,
        enabled: document.getElementById('overlay-enabled').checked,
        show_over_video: document.getElementById('overlay-show-video').checked,
        config: buildOverlayConfig(),
    };

    let result;
    if (editId) {
        // Update existing
        try {
            const response = await fetch(`/overlays/${editId}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(data),
            });
            result = await response.json();
            if (response.ok) {
                log(`Overlay "${data.name}" updated.`, 'success');
            } else {
                log(`Error updating overlay: ${result.error}`, 'error');
                return;
            }
        } catch (error) {
            log(`Error updating overlay: ${error.message}`, 'error');
            return;
        }
    } else {
        // Create new
        result = await apiCall('/overlays', data);
        if (result && !result.error) {
            log(`Overlay "${data.name}" created.`, 'success');
        }
    }

    hideOverlayForm();
    await loadOverlays();
}

async function deleteOverlay(id, name) {
    if (!confirm(`Delete overlay "${name || id}"?`)) return;
    try {
        const response = await fetch(`/overlays/${id}`, { method: 'DELETE' });
        if (response.ok) {
            log(`Overlay "${name}" deleted.`, 'success');
        }
    } catch (error) {
        log(`Error deleting overlay: ${error.message}`, 'error');
    }
    await loadOverlays();
}

async function toggleOverlayEnabled(id) {
    await apiCall(`/overlays/${id}/toggle`, {});
    await loadOverlays();
}

// --- Manage Filler Music modal ---

let fillerSource = 'youtube';
let fillerPollTimer = null;
let fillerPreviewName = null;

function fillerStatus(msg, kind) {
    const el = document.getElementById('filler-status');
    el.textContent = msg || '';
    el.className = 'filler-status' + (kind ? ' ' + kind : '');
}

function fillerFmtSize(bytes) {
    return bytes >= 1048576 ? (bytes / 1048576).toFixed(1) + ' MB' : Math.round(bytes / 1024) + ' KB';
}

function fillerFmtDur(sec) {
    if (sec == null) return '?';
    sec = Math.round(sec);
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    return h ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}` : `${m}:${String(s).padStart(2, '0')}`;
}

function openFillerModal() {
    document.getElementById('filler-modal').classList.remove('hidden');
    fillerStatus('');
    loadFillerLibrary();
}

function closeFillerModal() {
    document.getElementById('filler-preview-audio').pause();
    fillerPreviewName = null;
    document.getElementById('filler-modal').classList.add('hidden');
    updateFillerMusicList();
}

async function loadFillerLibrary() {
    const list = document.getElementById('filler-track-list');
    try {
        const lib = await (await fetch('/filler_music/library')).json();
        list.innerHTML = '';
        if (!lib.tracks.length) {
            list.innerHTML = '<div class="filler-muted">No filler tracks yet - add one below.</div>';
        }
        lib.tracks.forEach(t => list.appendChild(fillerTrackRow(t)));
        const free = document.getElementById('filler-free-space');
        free.textContent = lib.free_bytes != null ? `· ${(lib.free_bytes / 1073741824).toFixed(1)} GB free` : '';
    } catch (e) {
        list.textContent = 'Could not load filler music.';
    }
}

function fillerTrackRow(t) {
    const row = document.createElement('div');
    row.className = 'filler-track' + (t.current ? ' current' : '');

    const preview = document.createElement('button');
    preview.className = 'system-btn';
    preview.textContent = fillerPreviewName === t.name ? '■' : '▶';
    preview.title = 'Preview in this browser (does not touch the venue speakers)';
    preview.onclick = () => fillerTogglePreview(t.name);

    const main = document.createElement('div');
    main.className = 'filler-track-main';
    const label = document.createElement('input');
    label.className = 'filler-track-label';
    label.value = t.label;
    label.maxLength = 120;
    label.title = 'Click to rename';
    label.onchange = () => fillerRename(t.name, label.value);
    label.onkeydown = e => { if (e.key === 'Enter') label.blur(); };
    const meta = document.createElement('div');
    meta.className = 'filler-track-meta';
    meta.textContent = `${fillerFmtDur(t.duration)} · ${fillerFmtSize(t.size)} · ${t.name}`;
    main.append(label, meta);

    row.append(preview, main);

    if (t.current) {
        const now = document.createElement('span');
        now.className = 'filler-now';
        now.textContent = '♪ Playing';
        row.appendChild(now);
    } else {
        const use = document.createElement('button');
        use.className = 'system-btn';
        use.textContent = 'Use';
        use.title = 'Make this the filler music';
        use.onclick = async () => {
            const data = await apiCall('/filler_music', { track_name: t.name });
            if (data) {
                document.getElementById('filler-selector').value = t.name;
                loadFillerLibrary();
            }
        };
        const del = document.createElement('button');
        del.className = 'system-btn system-btn-danger';
        del.textContent = '✕';
        del.title = 'Delete this track';
        del.onclick = () => fillerDelete(t);
        row.append(use, del);
    }
    const smooth = document.createElement('button');
    smooth.className = 'system-btn';
    smooth.textContent = 'Smooth loop';
    smooth.title = 'Save a copy whose end crossfades into its start, so it loops without a hard stop';
    smooth.onclick = async () => {
        const r = await fillerPost('/filler_music/smooth', { name: t.name });
        if (!r.ok) { fillerStatus(r.data.error || 'Failed', 'error'); return; }
        document.getElementById('filler-add-btn').disabled = true;
        fillerShowJob('Smoothing the loop', 0.2);
        fillerPollJob(r.data.job_id);
    };
    row.insertBefore(smooth, main.nextSibling);
    return row;
}

function fillerTogglePreview(name) {
    const audio = document.getElementById('filler-preview-audio');
    if (fillerPreviewName === name) {
        audio.pause();
        fillerPreviewName = null;
    } else {
        audio.src = '/filler_music/file/' + encodeURIComponent(name);
        audio.onended = () => { fillerPreviewName = null; loadFillerLibrary(); };
        audio.play().catch(() => fillerStatus('Could not play that preview.', 'error'));
        fillerPreviewName = name;
    }
    loadFillerLibrary();
}

async function fillerPost(url, body) {
    const resp = await fetch(url, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
    });
    return { ok: resp.ok, data: await resp.json() };
}

async function fillerRename(name, label) {
    const r = await fillerPost('/filler_music/rename', { name, label });
    if (!r.ok) fillerStatus(r.data.error || 'Rename failed', 'error');
    await loadFillerLibrary();
    updateFillerMusicList();
}

async function fillerDelete(t) {
    if (!confirm(`Delete "${t.label}"? This can't be undone.`)) return;
    const r = await fillerPost('/filler_music/delete', { name: t.name });
    fillerStatus(r.ok ? 'Deleted.' : r.data.error, r.ok ? 'ok' : 'error');
    loadFillerLibrary();
    updateFillerMusicList();
}

function fillerSetSource(source) {
    fillerSource = source;
    document.getElementById('filler-tab-youtube').classList.toggle('active', source === 'youtube');
    document.getElementById('filler-tab-file').classList.toggle('active', source === 'file');
    document.getElementById('filler-youtube-row').classList.toggle('hidden', source !== 'youtube');
    document.getElementById('filler-file-row').classList.toggle('hidden', source !== 'file');
    // YouTube defaults to the first 5 minutes; uploads default to the whole file.
    document.getElementById('filler-clip-length').placeholder = source === 'youtube' ? '5:00' : 'whole file';
}

async function fillerFetchInfo() {
    const url = document.getElementById('filler-yt-url').value.trim();
    const info = document.getElementById('filler-yt-info');
    if (!url) { info.textContent = ''; return; }
    info.textContent = 'Looking up video...';
    try {
        const r = await fillerPost('/filler_music/youtube-info', { url });
        if (!r.ok) { info.textContent = r.data.error; return; }
        info.textContent = `${r.data.title} (${fillerFmtDur(r.data.duration)})`;
        const name = document.getElementById('filler-new-label');
        if (!name.value) name.value = r.data.title;
    } catch (e) {
        info.textContent = 'Could not look up that video.';
    }
}

function fillerFileChosen(input) {
    const f = input.files[0];
    const name = document.getElementById('filler-new-label');
    if (f && !name.value) name.value = f.name.replace(/\.[^.]+$/, '');
}

async function fillerAdd() {
    const btn = document.getElementById('filler-add-btn');
    const label = document.getElementById('filler-new-label').value.trim();
    const start = document.getElementById('filler-clip-start').value.trim();
    const duration = document.getElementById('filler-clip-length').value.trim();
    const normalize = document.getElementById('filler-normalize').checked;
    const smoothLoop = document.getElementById('filler-smooth-loop').checked;
    fillerStatus('');
    btn.disabled = true;
    try {
        let resp;
        if (fillerSource === 'youtube') {
            const url = document.getElementById('filler-yt-url').value.trim();
            if (!url) { fillerStatus('Paste a YouTube link first.', 'error'); btn.disabled = false; return; }
            resp = await fetch('/filler_music/import', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ url, label, start, duration, normalize, smooth_loop: smoothLoop })
            });
        } else {
            const file = document.getElementById('filler-file').files[0];
            if (!file) { fillerStatus('Choose a file first.', 'error'); btn.disabled = false; return; }
            const form = new FormData();
            form.append('file', file);
            form.append('label', label);
            form.append('start', start);
            form.append('duration', duration);
            form.append('normalize', normalize ? '1' : '');
            form.append('smooth_loop', smoothLoop ? '1' : '');
            fillerShowJob('Uploading...', 0.05);
            resp = await fetch('/filler_music/upload', { method: 'POST', body: form });
        }
        const data = await resp.json();
        if (!resp.ok) { fillerStatus(data.error || 'Failed', 'error'); fillerHideJob(); btn.disabled = false; return; }
        fillerPollJob(data.job_id);
    } catch (e) {
        fillerStatus('Request failed - is the connection OK?', 'error');
        fillerHideJob();
        btn.disabled = false;
    }
}

function fillerShowJob(stage, progress) {
    document.getElementById('filler-job').classList.remove('hidden');
    document.getElementById('filler-job-stage').textContent = stage;
    document.getElementById('filler-job-fill').style.width = Math.round(progress * 100) + '%';
}

function fillerHideJob() {
    document.getElementById('filler-job').classList.add('hidden');
}

function fillerPollJob(jobId) {
    clearTimeout(fillerPollTimer);
    const btn = document.getElementById('filler-add-btn');
    const tick = async () => {
        try {
            const job = await (await fetch('/filler_music/jobs/' + jobId)).json();
            if (job.state === 'running') {
                fillerShowJob(job.stage, job.progress);
                fillerPollTimer = setTimeout(tick, 1000);
                return;
            }
            fillerHideJob();
            btn.disabled = false;
            if (job.state === 'done') {
                fillerStatus('Added "' + job.name + '".', 'ok');
                ['filler-yt-url', 'filler-new-label', 'filler-clip-start', 'filler-clip-length', 'filler-file']
                    .forEach(id => { document.getElementById(id).value = ''; });
                document.getElementById('filler-yt-info').textContent = '';
                loadFillerLibrary();
                updateFillerMusicList();
            } else {
                fillerStatus(job.error || 'Import failed', 'error');
            }
        } catch (e) {
            fillerPollTimer = setTimeout(tick, 2000);  // transient (e.g. restart): keep trying
        }
    };
    tick();
}

// --- Wallpaper ---

function showWallpaperModal() {
    document.getElementById('wallpaper-modal').classList.remove('hidden');
    // Refresh preview with cache-bust
    const img = document.getElementById('wallpaper-preview');
    img.src = '/wallpaper?t=' + Date.now();
    document.getElementById('wallpaper-status').innerHTML = '';
    document.getElementById('wallpaper-file').value = '';
}

function hideWallpaperModal() {
    document.getElementById('wallpaper-modal').classList.add('hidden');
}

async function uploadWallpaper(input) {
    const file = input.files[0];
    if (!file) return;
    const status = document.getElementById('wallpaper-status');
    status.innerHTML = '<span style="color:#aaa">Uploading...</span>';

    const formData = new FormData();
    formData.append('file', file);

    try {
        const resp = await fetch('/wallpaper', { method: 'POST', body: formData });
        const data = await resp.json();
        if (resp.ok) {
            log('Wallpaper updated: ' + file.name, 'success');
            status.innerHTML = '<span style="color:#4caf50">Wallpaper updated!</span>';
            // Refresh preview
            document.getElementById('wallpaper-preview').src = '/wallpaper?t=' + Date.now();
        } else {
            status.innerHTML = '<span style="color:#f44336">' + (data.error || 'Upload failed') + '</span>';
        }
    } catch (e) {
        status.innerHTML = '<span style="color:#f44336">Upload failed</span>';
    }
    input.value = '';
}

// --- VNC Size Control ---

function hideVncPreview() {
    // Mark hidden first so disconnect event handlers don't re-show elements
    const container = document.getElementById('vnc-preview-container');
    container.dataset.hidden = 'true';
    localStorage.setItem('kj-vnc-hidden', '1');
    // Disconnect without forgetting password
    if (window.disconnectVnc) window.disconnectVnc();
    // Bring the interactive controls back out of the Max toolbars before hiding
    restoreVncControls();
    const screen = document.getElementById('vnc-screen');
    screen.style.top = '';
    screen.style.bottom = '';
    // Collapse everything
    container.querySelectorAll('#vnc-screen, #vnc-status, .vnc-password-form, #vnc-controls, #vnc-interactive-controls').forEach(
        el => el.classList.add('hidden')
    );
    document.getElementById('vnc-max-toolbar').classList.remove('visible');
    document.getElementById('vnc-max-toolbar-bottom').classList.remove('visible');
    document.querySelectorAll('.vnc-size-btn').forEach(btn => btn.classList.remove('vnc-size-active'));
    document.querySelector('.vnc-hide-btn').classList.add('vnc-size-active');
}

function showVncPreview() {
    const container = document.getElementById('vnc-preview-container');
    container.querySelectorAll('#vnc-screen, #vnc-status').forEach(
        el => el.classList.remove('hidden')
    );
    // Show password form or controls depending on whether we have a saved password
    const hasPw = !!localStorage.getItem('kj-vnc-password');
    document.getElementById('vnc-password-form').classList.toggle('hidden', hasPw);
    document.getElementById('vnc-controls').classList.toggle('hidden', !hasPw);
    delete container.dataset.hidden;
    document.querySelector('.vnc-hide-btn').classList.remove('vnc-size-active');
    localStorage.removeItem('kj-vnc-hidden');
    // Reconnect if we have a saved password
    if (hasPw && window.connectVnc) window.connectVnc(localStorage.getItem('kj-vnc-password'));
}

// In Max (fullscreen) mode the below-preview interactive controls are covered by
// the fullscreen canvas, so dock them into two fixed toolbars — top and bottom.
// Splitting them buffers the canvas from both screen edges: the bottom toolbar
// lets the cursor reach the very bottom row of the remote desktop (e.g. to
// trigger an auto-hide menu bar), which a canvas flush to the window edge can't.
// Top bar: size + connection buttons; bottom bar: the interactive keyboard/URL.
// Moving (not duplicating) keeps element IDs unique and event handlers intact.
function moveVncControlsToToolbar() {
    const top = document.getElementById('vnc-max-toolbar');
    const bottom = document.getElementById('vnc-max-toolbar-bottom');
    top.appendChild(document.getElementById('vnc-controls'));
    bottom.appendChild(document.getElementById('vnc-interactive-controls'));
    top.classList.add('vnc-max-toolbar-full');
    bottom.classList.add('vnc-max-toolbar-full');
}

function restoreVncControls() {
    const container = document.getElementById('vnc-preview-container');
    const top = document.getElementById('vnc-max-toolbar');
    const bottom = document.getElementById('vnc-max-toolbar-bottom');
    const controls = document.getElementById('vnc-controls');
    const interactive = document.getElementById('vnc-interactive-controls');
    // container order (controls before interactive) matches the original markup
    if (controls.parentElement === top) container.appendChild(controls);
    if (interactive.parentElement === bottom) container.appendChild(interactive);
    top.classList.remove('vnc-max-toolbar-full');
    bottom.classList.remove('vnc-max-toolbar-full');
}

// Keep the fullscreen canvas inset between the two toolbars. Their heights can
// change as controls dock/undock or the interactive keyboard row shows/hides.
function syncVncMaxOffsets() {
    const el = document.getElementById('vnc-screen');
    if (!el || !el.classList.contains('vnc-max')) return;
    const top = document.getElementById('vnc-max-toolbar');
    const bottom = document.getElementById('vnc-max-toolbar-bottom');
    el.style.top = top.offsetHeight + 'px';
    el.style.bottom = bottom.offsetHeight + 'px';
}
if ('ResizeObserver' in window) {
    const _vncToolbarObserver = new ResizeObserver(syncVncMaxOffsets);
    ['vnc-max-toolbar', 'vnc-max-toolbar-bottom'].forEach(id => {
        const tb = document.getElementById(id);
        if (tb) _vncToolbarObserver.observe(tb);
    });
}

function setVncSize(size) {
    // Un-hide if hidden
    const container = document.getElementById('vnc-preview-container');
    if (container.dataset.hidden) showVncPreview();

    const el = document.getElementById('vnc-screen');
    el.classList.remove('vnc-fixed', 'vnc-fixed-400', 'vnc-fit', 'vnc-max');

    const topToolbar = document.getElementById('vnc-max-toolbar');
    const bottomToolbar = document.getElementById('vnc-max-toolbar-bottom');

    if (size === 'max') {
        el.classList.add('vnc-max');
        topToolbar.classList.add('visible');
        bottomToolbar.classList.add('visible');
        moveVncControlsToToolbar();
        // Initial offsets; the ResizeObserver keeps them in sync afterwards.
        syncVncMaxOffsets();
    } else {
        restoreVncControls();
        topToolbar.classList.remove('visible');
        bottomToolbar.classList.remove('visible');
        el.style.top = '';
        el.style.bottom = '';
        if (size === '200px') {
            el.classList.add('vnc-fixed');
        } else if (size === '400px') {
            el.classList.add('vnc-fixed-400');
        } else {
            el.classList.add('vnc-fit');
        }
    }

    // Update active button (both inline and max toolbar buttons)
    document.querySelectorAll('.vnc-size-btn').forEach(btn => {
        btn.classList.toggle('vnc-size-active', btn.textContent.trim() === (size === 'fit' ? 'Fit' : size === 'max' ? 'Max' : size));
    });

    localStorage.setItem('kj-vnc-size', size);
}

// --- Column resizer (drag the line between #col1 and #col2) ---
// The KJ widens the left/main column to read long song titles in the rotation.
// Stored as col1's share of the two columns (0..1) so it scales with the window;
// applied through --kj-col1 / --kj-col2 fr values on .main-layout.

const COL_SHARE_DEFAULT = 2 / 3;
const COL1_MIN_PX = 520;
const COL2_MIN_PX = 260;

function clampColShare(share, total) {
    const lo = total > 0 ? COL1_MIN_PX / total : 0.3;
    const hi = total > 0 ? 1 - COL2_MIN_PX / total : 0.85;
    if (lo >= hi) return COL_SHARE_DEFAULT;
    return Math.min(hi, Math.max(lo, share));
}

function applyColShare(share) {
    const layout = document.querySelector('.main-layout');
    const resizer = document.getElementById('column-resizer');
    if (!layout) return;
    if (share == null) {
        layout.style.removeProperty('--kj-col1');
        layout.style.removeProperty('--kj-col2');
        share = COL_SHARE_DEFAULT;
    } else {
        layout.style.setProperty('--kj-col1', share.toFixed(4) + 'fr');
        layout.style.setProperty('--kj-col2', (1 - share).toFixed(4) + 'fr');
    }
    if (resizer) resizer.setAttribute('aria-valuenow', String(Math.round(share * 100)));
}

function columnsWidth() {
    const layout = document.querySelector('.main-layout');
    const resizer = document.getElementById('column-resizer');
    if (!layout || !resizer) return 0;
    return layout.getBoundingClientRect().width - resizer.getBoundingClientRect().width;
}

function saveColShare(share) {
    try {
        if (share == null) localStorage.removeItem('kj-col1-share');
        else localStorage.setItem('kj-col1-share', share.toFixed(4));
    } catch (e) { /* private mode */ }
}

function initColumnResizer() {
    const layout = document.querySelector('.main-layout');
    const resizer = document.getElementById('column-resizer');
    if (!layout || !resizer) return;

    // The saved preference is kept as-is; what's applied is re-clamped to the
    // current width (on load and on window resize) so neither column drops
    // below its minimum when the window narrows.
    let preferred = null;
    try { preferred = parseFloat(localStorage.getItem('kj-col1-share')); } catch (e) { /* private mode */ }
    if (!(preferred > 0 && preferred < 1)) preferred = null;
    const applyPreferred = () => {
        if (preferred == null) return;
        const total = columnsWidth();
        if (total > 0) applyColShare(clampColShare(preferred, total));
    };
    applyPreferred();
    window.addEventListener('resize', applyPreferred);

    resizer.addEventListener('pointerdown', (e) => {
        if (e.button !== 0) return;
        if (e.target.closest('#column-toggle') || isCol2Collapsed()) return;
        e.preventDefault();
        resizer.setPointerCapture(e.pointerId);
        document.body.classList.add('col-resizing');
        const left = layout.getBoundingClientRect().left;
        const half = resizer.getBoundingClientRect().width / 2;
        let share = null;
        const onMove = (ev) => {
            const total = columnsWidth();
            if (total <= 0) return;
            share = clampColShare((ev.clientX - left - half) / total, total);
            applyColShare(share);
        };
        const onUp = () => {
            resizer.removeEventListener('pointermove', onMove);
            resizer.removeEventListener('pointerup', onUp);
            resizer.removeEventListener('pointercancel', onUp);
            document.body.classList.remove('col-resizing');
            if (share != null) { preferred = share; saveColShare(share); }
        };
        resizer.addEventListener('pointermove', onMove);
        resizer.addEventListener('pointerup', onUp);
        resizer.addEventListener('pointercancel', onUp);
    });

    resizer.addEventListener('dblclick', (e) => {
        if (e.target.closest('#column-toggle') || isCol2Collapsed()) return;
        preferred = null;
        applyColShare(null);
        saveColShare(null);
    });

    resizer.addEventListener('keydown', (e) => {
        if (e.target !== resizer || isCol2Collapsed()) return;
        if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
        e.preventDefault();
        const total = columnsWidth();
        const current = parseFloat(resizer.getAttribute('aria-valuenow')) / 100 || COL_SHARE_DEFAULT;
        const share = clampColShare(current + (e.key === 'ArrowRight' ? 0.02 : -0.02), total);
        applyColShare(share);
        preferred = share;
        saveColShare(share);
    });
}

// --- Collapse/expand the right column (#col2) so #col1 gets the full width ---

function isCol2Collapsed() {
    const layout = document.querySelector('.main-layout');
    return !!layout && layout.classList.contains('col2-collapsed');
}

function setCol2Collapsed(collapsed) {
    const layout = document.querySelector('.main-layout');
    const toggle = document.getElementById('column-toggle');
    if (!layout) return;
    layout.classList.toggle('col2-collapsed', collapsed);
    if (toggle) {
        const label = collapsed ? 'Show side panel' : 'Hide side panel (use the full width)';
        toggle.innerHTML = collapsed ? '&lsaquo;' : '&rsaquo;';
        toggle.title = label;
        toggle.setAttribute('aria-label', label);
        toggle.setAttribute('aria-expanded', String(!collapsed));
    }
    try {
        if (collapsed) localStorage.setItem('kj-col2-collapsed', '1');
        else localStorage.removeItem('kj-col2-collapsed');
    } catch (e) { /* private mode */ }
    // Width-dependent widgets (VNC fit, toolbars) re-measure on resize.
    window.dispatchEvent(new Event('resize'));
}

function initColumnToggle() {
    const toggle = document.getElementById('column-toggle');
    if (!toggle) return;
    let saved = false;
    try { saved = localStorage.getItem('kj-col2-collapsed') === '1'; } catch (e) { /* private mode */ }
    if (saved) setCol2Collapsed(true);
    toggle.addEventListener('click', (e) => {
        e.stopPropagation();
        setCol2Collapsed(!isCol2Collapsed());
    });
}

document.addEventListener('DOMContentLoaded', initColumnResizer);
document.addEventListener('DOMContentLoaded', initColumnToggle);

// --- System Control (#4 dangerous action protection) ---

function showSystemOverlay(msg) {
    const el = document.getElementById('system-overlay');
    const msgEl = document.getElementById('system-overlay-msg');
    el.classList.remove('hidden', 'success');
    el.querySelector('.download-spinner').style.display = '';
    msgEl.textContent = msg;
}

function showSystemSuccess(msg) {
    const el = document.getElementById('system-overlay');
    const msgEl = document.getElementById('system-overlay-msg');
    el.classList.remove('hidden');
    el.classList.add('success');
    el.querySelector('.download-spinner').style.display = 'none';
    msgEl.textContent = msg;
    setTimeout(() => el.classList.add('hidden'), 4000);
}

function hideSystemOverlay() {
    document.getElementById('system-overlay').classList.add('hidden');
}

function dangerousAction(btn, action, label, extraWarning) {
    if (btn.dataset.armed) {
        // Second click — execute
        clearInterval(btn._confirmTimer);
        delete btn.dataset.armed;
        btn.textContent = label;
        btn.classList.remove('system-btn-armed');
        executeDangerousAction(action, label);
        return;
    }
    // First click — arm the button
    btn.dataset.armed = 'true';
    btn.classList.add('system-btn-armed');
    let remaining = 3;
    btn.textContent = `Confirm? (${remaining}s)`;
    btn._confirmTimer = setInterval(() => {
        remaining--;
        if (remaining <= 0) {
            clearInterval(btn._confirmTimer);
            delete btn.dataset.armed;
            btn.textContent = label;
            btn.classList.remove('system-btn-armed');
        } else {
            btn.textContent = `Confirm? (${remaining}s)`;
        }
    }, 1000);
}

// Generic two-click confirmation for a destructive button (same UX as the
// System section's dangerousAction, but decoupled from the /system endpoints).
// First click arms the button — swaps its label to "Confirm? (Ns)" and adds
// `armedClass` for the pulse — and a second click within the countdown runs
// `onConfirm`. Auto-disarms when the countdown elapses.
function armButtonConfirm(btn, opts) {
    const label = opts.label != null ? opts.label : btn.textContent;
    const armedClass = opts.armedClass || 'system-btn-armed';
    if (btn.dataset.armed) {
        // Second click — execute.
        clearInterval(btn._confirmTimer);
        delete btn.dataset.armed;
        btn.textContent = label;
        btn.classList.remove(armedClass);
        opts.onConfirm();
        return;
    }
    // First click — arm.
    btn.dataset.armed = 'true';
    btn.classList.add(armedClass);
    let remaining = opts.seconds || 3;
    btn.textContent = `Confirm? (${remaining}s)`;
    btn._confirmTimer = setInterval(() => {
        remaining--;
        if (remaining <= 0) {
            clearInterval(btn._confirmTimer);
            delete btn.dataset.armed;
            btn.textContent = label;
            btn.classList.remove(armedClass);
        } else {
            btn.textContent = `Confirm? (${remaining}s)`;
        }
    }, 1000);
}

async function executeDangerousAction(action, label) {
    showSystemOverlay(`${label}ing...`);
    const data = await apiCall(`/system/${action}`, {});
    if (data && data.success) {
        if (action === 'shutdown') {
            showSystemOverlay('System is shutting down...');
            return;
        }
        // Reboot — wait for it to come back
        showSystemOverlay('Waiting for system to come back online...');
        await waitForRestart(60);
        showSystemSuccess('System is back online.');
    } else {
        hideSystemOverlay();
    }
}

async function fetchAutoDeployStatus() {
    try {
        const response = await fetch('/system/autodeploy');
        const data = await response.json();
        document.getElementById('autodeploy-switch').checked = data.active;
    } catch (e) { /* ignore */ }
}

async function toggleAutoDeploy(active) {
    try {
        const response = await fetch('/system/autodeploy', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ active })
        });
        const data = await response.json();
        document.getElementById('autodeploy-switch').checked = data.active;
        log(`Auto-deploy ${data.active ? 'enabled' : 'disabled'}`, 'success');
    } catch (e) {
        log('Failed to toggle auto-deploy', 'error');
        fetchAutoDeployStatus(); // revert switch to actual state
    }
}

// --- KJ Mode (Simple / Advanced) ---

// Overlays a stand-in show should have running, matched by name
// (case-insensitive) against whatever exists on this device.
const STANDIN_OVERLAY_NAMES = ['scan to sing', 'rotation ticker', 'rotation list'];

// Sequence counter so out-of-order POST responses can't override the latest
// user intent (rare, but possible if the KJ spam-switches).
let _simpleModeReqSeq = 0;

// Switch between Simple (stand-in) and Advanced mode.
//
// Switching TO simple applies a one-time "stand-in setup" so the system is
// ready for a novice: public requests ON, "make it" requests OFF, and the
// Scan-to-Sing / Rotation-ticker / Rotation-list overlays enabled. Switching
// back to Advanced only clears simple mode — it deliberately does NOT revert
// those settings (the advanced KJ manages them by hand).
async function setKjMode(mode) {
    const simple = mode === 'simple';
    const reqSeq = ++_simpleModeReqSeq;
    // Optimistic UI first so the toggle feels instant; /status reconciles in <=2s.
    applySimpleMode(simple);
    try {
        const body = simple
            ? { simple_mode: true, enabled: true, accept_make_requests: false }
            : { simple_mode: false };
        const resp = await fetch('/rotation/requests/config', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        // A newer switch fired while this POST was in flight — let its handler
        // win and skip our side effects (otherwise a quick Simple→Advanced could
        // still re-enable the overlays after landing back in Advanced).
        if (reqSeq !== _simpleModeReqSeq) return;
        if (simple) {
            await applyStandinOverlays();
            // Reflect the overlay changes in the Overlays panel if it's on screen.
            if (typeof loadOverlays === 'function') loadOverlays();
        }
    } catch (e) {
        if (reqSeq !== _simpleModeReqSeq) return;
        console.error('setKjMode failed:', e);
        alert('Could not change mode. Please try again.');
        // The next /status poll reconciles the toggle to real server state.
    }
}

// Enable the standard stand-in overlays by name — idempotent: only PUTs the
// ones that exist and aren't already on. Never throws; missing overlays are
// simply skipped (e.g. a device without a "Rotation ticker" overlay).
async function applyStandinOverlays() {
    try {
        const resp = await fetch('/overlays');
        if (!resp.ok) return;
        const overlays = await resp.json();
        const targets = (Array.isArray(overlays) ? overlays : []).filter(o =>
            STANDIN_OVERLAY_NAMES.includes((o.name || '').trim().toLowerCase()) && !o.enabled);
        await Promise.all(targets.map(o =>
            fetch(`/overlays/${o.id}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ enabled: true }),
            }).catch(() => {})));
    } catch (e) {
        console.warn('applyStandinOverlays failed:', e);
    }
}

// Reflect the current mode in the body class and the Simple/Advanced segmented
// control. Called on switch and on every /status poll, so it must be cheap and
// idempotent.
function applySimpleMode(on) {
    document.body.classList.toggle('simple-mode', !!on);
    const segSimple = document.getElementById('mode-seg-simple');
    const segAdvanced = document.getElementById('mode-seg-advanced');
    if (segSimple && segAdvanced) {
        segSimple.classList.toggle('mode-seg-active', !!on);
        segAdvanced.classList.toggle('mode-seg-active', !on);
        segSimple.setAttribute('aria-pressed', on ? 'true' : 'false');
        segAdvanced.setAttribute('aria-pressed', on ? 'false' : 'true');
    }
}

// --- Sleep Mode ---

let _sleepModeActive = false;

async function fetchSleepModeStatus() {
    try {
        const response = await fetch('/system/sleep-mode');
        const data = await response.json();
        _sleepModeActive = data.active;
        const sw = document.getElementById('sleep-mode-switch');
        if (sw) sw.checked = data.active;
        updateSleepModeUI(data);
    } catch (e) { /* ignore */ }
}

function updateSleepModeUI(data) {
    const statusEl = document.getElementById('sleep-mode-status');
    const section = document.getElementById('sleep-mode-section');
    if (!statusEl || !section) return;

    if (data.active) {
        section.classList.add('sleep-mode-active');
        const entered = data.state && data.state.entered_at
            ? new Date(data.state.entered_at).toLocaleString()
            : 'unknown';
        statusEl.textContent = `Sleeping since ${entered}. Services stopped, SSD unmounted, power-saver mode.`;
        statusEl.classList.remove('hidden');
    } else if (data.entering) {
        section.classList.add('sleep-mode-active');
        statusEl.textContent = 'Entering sleep mode...';
        statusEl.classList.remove('hidden');
    } else if (data.exiting) {
        section.classList.remove('sleep-mode-active');
        statusEl.textContent = 'Waking up...';
        statusEl.classList.remove('hidden');
    } else {
        section.classList.remove('sleep-mode-active');
        statusEl.classList.add('hidden');
    }
}

async function toggleSleepMode(active) {
    const sw = document.getElementById('sleep-mode-switch');

    if (active) {
        // Entering sleep — confirm first
        const ok = confirm(
            'Enter Sleep Mode?\n\n' +
            'This will:\n' +
            '- Stop VLC, overlays, rotation display, VNC\n' +
            '- Unmount the library SSD and switch it off\n' +
            '- Switch to power-saver mode\n' +
            '- Stop Dropbox and other services\n\n' +
            'The web UI will remain accessible to wake the system.'
        );
        if (!ok) {
            if (sw) sw.checked = false;
            return;
        }
    }

    const statusEl = document.getElementById('sleep-mode-status');
    if (statusEl) {
        statusEl.textContent = active ? 'Entering sleep mode...' : 'Waking up...';
        statusEl.classList.remove('hidden');
    }

    try {
        const response = await fetch('/system/sleep-mode', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ active })
        });
        const data = await response.json();
        _sleepModeActive = data.active;
        if (sw) sw.checked = data.active;

        if (data.active) {
            log('Sleep mode activated', 'success');
            updateSleepModeUI(data);
        } else {
            log('System awake', 'success');
            updateSleepModeUI({ active: false });
        }

        if (data.errors && data.errors.length > 0) {
            log(`Sleep mode warnings: ${data.errors.join('; ')}`, 'warn');
        }
    } catch (e) {
        log('Failed to toggle sleep mode', 'error');
        fetchSleepModeStatus(); // revert switch to actual state
    }
}

async function rebuildCatalog() {
    log('Rebuilding catalog...');
    const data = await apiCall('/catalog/build', {});
    if (data && data.success) {
        log(`Catalog rebuilt: ${data.count} entries indexed.`, 'success');
    }
}

async function restartApp() {
    if (!confirm('Restart KJ Controller?\n\nThe web UI will be briefly unavailable while the service restarts.')) return;
    showSystemOverlay('Restarting service...');
    const data = await apiCall('/system/restart-app', {});
    if (data && data.success) {
        showSystemOverlay('Waiting for service to restart...');
        await waitForRestart();
        showSystemSuccess('Service restarted successfully.');
    } else {
        hideSystemOverlay();
    }
}

async function updateApp() {
    if (!confirm('Update & Restart KJ Controller?\n\nPulls latest code and restarts Flask.\nVLC keeps playing — safe mid-song.\nWeb UI will be unavailable for ~2 seconds.')) return;
    showSystemOverlay('Pulling latest code from GitHub...');
    const data = await apiCall('/system/update', {});
    if (data && data.success) {
        log(data.message, 'success');
        showSystemOverlay('Code updated. Restarting service...\nVLC keeps playing — no interruption.');
        await waitForRestart();
        location.reload();
    } else {
        hideSystemOverlay();
    }
}

// --- Karaoke Nerds Search ---

function extractYouTubeId(url) {
    // Null-safe: disc-only KN tracks (commercial releases) have youtube_url null.
    if (!url) return null;
    const m = url.match(/(?:youtube\.com\/watch\?.*v=|youtu\.be\/)([a-zA-Z0-9_-]{11})/);
    return m ? m[1] : null;
}

async function searchKaraokeNerds() {
    const input = document.getElementById('kn-query');
    const btn = document.getElementById('kn-search-btn');
    const status = document.getElementById('kn-status');
    const query = input.value.trim();
    if (!query || query.length < 2) {
        log('Enter at least 2 characters to search.', 'error');
        return;
    }
    log(`Searching Karaoke Nerds: ${query}`);
    btn.disabled = true;
    status.classList.remove('hidden');
    document.getElementById('kn-stage').textContent = 'Searching KaraokeNerds mirror...';

    const data = await apiCall('/karaoke-nerds/search', { query });

    btn.disabled = false;
    status.classList.add('hidden');
    if (!data) return;
    if (data.error) {
        log(`Search error: ${data.error}`, 'error');
        return;
    }
    // Server-composed, song-grouped payload — the same grouping singer search
    // gets: one group per song holding its library files, KN tracks (with
    // local_path / divebar mirror xref) and standalone GCS-mirror files,
    // ranked best-first. No client-side matching.
    const groups = data.songs || [];
    if (groups.length === 0) {
        knLastGroups = [];
        log('No results found on Karaoke Nerds.', 'error');
        document.getElementById('kn-results').innerHTML =
            '<div class="kn-no-results">No results found.</div>';
        return;
    }
    log(`Found ${groups.length} song${groups.length !== 1 ? 's' : ''}.`, 'success');
    renderKNResults(groups);
}

function clearKNResults() {
    knLastGroups = [];
    document.getElementById('kn-results').innerHTML = '';
    document.getElementById('kn-query').value = '';
}

// Client-side re-sort of the last result set (no re-search). 'best' keeps the
// server's relevance order (_group_relevance: title match → in library →
// version count capped at 12 → catalog order); every other mode falls back to
// that order for ties, so equal rows never shuffle.
const KN_SORT_MODES = ['best', 'versions', 'library', 'title', 'artist'];
let knSortMode = localStorage.getItem('kj-kn-sort') || 'best';
if (!KN_SORT_MODES.includes(knSortMode)) knSortMode = 'best';
let knLastGroups = [];
document.addEventListener('DOMContentLoaded', () => {
    const sel = document.getElementById('kn-sort');
    if (sel) sel.value = knSortMode;
});

// Variant versions (short version, parody, live…), labelled the same way the
// singer page labels them. Server fields: group/version .variant.
const KJ_VARIANT_LABELS = {
    parody: '🎭 Parody', short: '✂️ Short version', long: '⏱ Extended', live: '🎤 Live',
    acoustic: '🪕 Acoustic', cover: '🎸 Cover', remix: '🔀 Remix', partial: '👥 One vocal part',
    key: '🎚 Key changed', lyrics: '📝 Lyrics may be off', superseded: '♻️ Older upload',
};

function kjVariantBadge(kind) {
    if (!kind || !Object.hasOwn(KJ_VARIANT_LABELS, kind)) return null;
    const badge = document.createElement('span');
    badge.className = 'kj-variant-badge';
    badge.textContent = KJ_VARIANT_LABELS[kind];
    return badge;
}

function kjVariantBadgeHtml(kind) {
    return (kind && Object.hasOwn(KJ_VARIANT_LABELS, kind))
        ? ` <span class="kj-variant-badge">${escapeHtml(KJ_VARIANT_LABELS[kind])}</span>` : '';
}

function knLocalCount(group) {
    return (group.versions || []).filter(v => v.source === 'local').length;
}

function sortKNGroups(groups, mode) {
    const text = s => (s || '').toLocaleLowerCase();
    const cmp = {
        versions: (a, b) => (b.versions || []).length - (a.versions || []).length,
        library: (a, b) => knLocalCount(b) - knLocalCount(a)
            || (b.versions || []).length - (a.versions || []).length,
        title: (a, b) => text(a.title).localeCompare(text(b.title))
            || text(a.artist).localeCompare(text(b.artist)),
        artist: (a, b) => text(a.artist).localeCompare(text(b.artist))
            || text(a.title).localeCompare(text(b.title)),
    }[mode];
    if (!cmp) return groups.slice();
    // Array.prototype.sort is stable, so ties keep the server's best-match order.
    return groups.slice().sort(cmp);
}

function setKNSort(mode) {
    knSortMode = KN_SORT_MODES.includes(mode) ? mode : 'best';
    localStorage.setItem('kj-kn-sort', knSortMode);
    if (knLastGroups.length) renderKNResults(knLastGroups);
}

function renderKNResults(groups) {
    const container = document.getElementById('kn-results');
    container.innerHTML = '';
    knLastGroups = groups;
    groups = sortKNGroups(groups, knSortMode);

    groups.forEach((group, idx) => {
        const songId = `kn-song-${idx}`;
        const versions = group.versions || [];
        // The top-ranked song opens by default; the rest start collapsed.
        const expanded = idx === 0;

        const header = document.createElement('div');
        header.className = 'kn-song-header';
        header.onclick = () => toggleKNSong(songId);

        const chevron = document.createElement('span');
        chevron.className = 'folder-chevron' + (expanded ? ' expanded' : '');
        chevron.id = 'kn-chevron-' + idx;
        chevron.textContent = '▶';

        const titleText = document.createElement('span');
        titleText.className = 'kn-song-title';
        titleText.textContent = `${group.title} — ${group.artist}`;

        header.appendChild(chevron);
        header.appendChild(titleText);
        const groupVariant = kjVariantBadge(group.variant);
        if (groupVariant) header.appendChild(groupVariant);

        const localCount = versions.filter(v => v.source === 'local').length;
        if (localCount > 0) {
            const lib = document.createElement('span');
            lib.className = 'kn-downloaded-badge';
            lib.textContent = `${localCount} in library`;
            header.appendChild(lib);
        }

        header.appendChild(createCopyBtn(`${group.artist} - ${group.title}`));

        const count = document.createElement('span');
        count.className = 'kn-track-count';
        count.textContent = `${versions.length} version${versions.length !== 1 ? 's' : ''}`;
        header.appendChild(count);
        container.appendChild(header);

        const trackList = document.createElement('div');
        trackList.className = 'kn-track-list' + (expanded ? '' : ' collapsed');
        trackList.id = songId;

        // Backend has sorted versions by priority_rank already.
        versions.forEach(v => {
            trackList.appendChild(v.source === 'local'
                ? renderKnLocalVersion(v)
                : renderKnTrackVersion(group, v));
        });

        container.appendChild(trackList);
    });
}

// Brand name + code (+ Community / preferred badge) — the left-hand identity
// shared by every version row in the KN panel.
function knVersionInfo(brandName, brandCode, v, isCommunity) {
    const info = document.createElement('span');
    info.className = 'kn-track-info';

    const brandSpan = document.createElement('span');
    brandSpan.className = 'kn-brand-name';
    brandSpan.textContent = brandName;
    info.appendChild(brandSpan);

    if (brandCode && brandCode !== brandName) {
        const codeSpan = document.createElement('span');
        codeSpan.className = 'kn-brand-code';
        codeSpan.textContent = brandCode;
        info.appendChild(codeSpan);
    }

    const isPreferred = v.priority_class === 'community'
        && (v.priority_rank ?? 9999) < 1000;
    if (isCommunity) {
        const badge = document.createElement('span');
        badge.className = 'kn-community-badge';
        badge.textContent = 'Community';
        info.appendChild(badge);
    } else if (isPreferred) {
        const badge = document.createElement('span');
        badge.className = 'kn-preferred-badge';
        badge.textContent = '★';
        badge.title = 'Preferred brand';
        info.appendChild(badge);
    }
    const variant = kjVariantBadge(v.variant);
    if (variant) info.appendChild(variant);
    return info;
}

function knVersionRow(v, isCommunity) {
    const isPreferred = v.priority_class === 'community'
        && (v.priority_rank ?? 9999) < 1000;
    const row = document.createElement('div');
    row.className = 'kn-track' +
        (isCommunity ? ' community' : '') +
        (isPreferred ? ' preferred' : '');
    return row;
}

function knPlayBtn(path) {
    const playBtn = document.createElement('button');
    playBtn.className = 'kn-play-btn';
    playBtn.textContent = 'Play';
    playBtn.onclick = (e) => {
        e.stopPropagation();
        playMedia(path);
    };
    return playBtn;
}

// A file in the local library: brand + disc id, colorised format pill (click
// for technical details), folder subline, Play.
function renderKnLocalVersion(v) {
    const r = v.local || {};
    const row = knVersionRow(v, false);
    row.classList.add('kn-local-version');

    const main = document.createElement('div');
    main.className = 'kn-version-main';
    const info = knVersionInfo(v.priority_display || 'Library file',
        r.disc_id || '', v, v.priority_class === 'community');
    if (r.format) {
        info.appendChild(mediaFormatBadge({
            media_kind: r.format === 'cdg+mp3' ? 'cdg-zip' : r.format,
            file_path: r.path,
            display_name: [r.artist, r.title].filter(Boolean).join(' - '),
        }));
    }
    main.appendChild(info);

    const folder = r.folder || (r.path || '').replace(/\/[^/]*$/, '');
    if (folder) {
        const sub = document.createElement('div');
        sub.className = 'catalog-folder';
        sub.textContent = prettyFolder(folder);
        sub.title = r.path || folder;
        main.appendChild(sub);
    }
    row.appendChild(main);

    const actions = document.createElement('span');
    actions.className = 'kn-track-actions';
    if (r.path) {
        actions.appendChild(knPreviewBtn({ source: 'local', file_path: r.path,
            title: [r.artist, r.title].filter(Boolean).join(' - ') }));
    }
    actions.appendChild(knPlayBtn(r.path));
    row.appendChild(actions);
    return row;
}

// A KaraokeNerds track (or a standalone GCS-mirror file, which the server
// folds in with the same shape: kn.divebar set, no YouTube URL).
function renderKnTrackVersion(group, v) {
    const track = v.kn || {};
    const row = knVersionRow(v, track.is_community);
    row.appendChild(knVersionInfo(track.brand_name || track.brand_code || '',
        track.brand_code || '', v, track.is_community));

    const actions = document.createElement('span');
    actions.className = 'kn-track-actions';

    // Server-side join: track.local_path is set when this track's YouTube
    // video is already on disk.
    const songArtist = group.artist + ' - ' + group.title;
    if (track.local_path) {
        const badge = document.createElement('span');
        badge.className = 'kn-downloaded-badge';
        badge.textContent = '✓ Downloaded';
        actions.appendChild(badge);
        actions.appendChild(knPreviewBtn({ source: 'local', file_path: track.local_path,
            title: songArtist }));
        actions.appendChild(knPlayBtn(track.local_path));
    } else if (track.divebar && track.divebar.file_id) {
        // Same-brand file in the Divebar GCS mirror (server xref) —
        // download from there instead of YouTube (canonical file).
        actions.appendChild(knPreviewBtn({ source: 'divebar', file_id: track.divebar.file_id,
            format: track.divebar.format, title: songArtist,
            artist: group.artist, song_title: group.title, brand_code: track.brand_code }));
        actions.appendChild(makeDivebarDownloadBtn({
            file_id: track.divebar.file_id,
            artist: group.artist,
            title: group.title,
            brand_code: track.brand_code,
            format: track.divebar.format,
        }, track.mirror_only ? 'From the GCS mirror'
                             : 'From the GCS mirror (not YouTube)'));
    } else if (track.youtube_url) {
        actions.appendChild(knPreviewBtn({ source: 'youtube', youtube_url: track.youtube_url,
            title: songArtist }));
        const dlBtn = knSourceDownloadBtn('youtube', 'From YouTube');
        dlBtn.onclick = (e) => {
            e.stopPropagation();
            downloadKNTrack(track.youtube_url);
        };
        actions.appendChild(dlBtn);
    } else {
        // Full-catalog (commercial disc) release — exists on KN but has
        // no web version, so there is nothing to download or play.
        const badge = document.createElement('span');
        badge.className = 'kn-disc-only-badge';
        badge.textContent = 'Disc only';
        badge.title = 'Commercial release with no web version';
        actions.appendChild(badge);
    }

    row.appendChild(actions);
    return row;
}

// Download-from-GCS-mirror button (same payload the Divebar panel sends).
function makeDivebarDownloadBtn(payload, title) {
    const dlBtn = knSourceDownloadBtn('mirror', title);
    dlBtn.onclick = (e) => {
        e.stopPropagation();
        downloadDivebarTrack(payload);
        dlBtn.disabled = true;
        dlBtn.querySelector('.rs-dl-txt').textContent = 'Queued';
    };
    return dlBtn;
}

// Download button colour-coded by source, same as the rotation-search rows
// (rotDownloadBtn): mirror = Drive icon + green, YouTube = YT icon + red.
function knSourceDownloadBtn(source, title) {
    const isMirror = source === 'mirror';
    const dlBtn = document.createElement('button');
    dlBtn.className = 'kn-download-btn ' + (isMirror ? 'dl-mirror' : 'dl-youtube');
    dlBtn.title = title;
    dlBtn.innerHTML = (isMirror ? RS_ICON_DRIVE : RS_ICON_YT)
        + '<span class="rs-dl-txt">Download</span>';
    return dlBtn;
}

// ▶ Preview — the shared browser-audition button (preview.js), as in the
// rotation-search rows.
function knPreviewBtn(descriptor) {
    const tmp = document.createElement('span');
    tmp.innerHTML = previewButtonHtml(descriptor);
    return tmp.firstChild;
}

function toggleKNSong(songId) {
    const el = document.getElementById(songId);
    if (!el) return;
    const isCollapsed = el.classList.toggle('collapsed');
    // Find chevron by matching index
    const idx = songId.replace('kn-song-', '');
    const chevron = document.getElementById('kn-chevron-' + idx);
    if (chevron) chevron.classList.toggle('expanded', !isCollapsed);
}

function downloadKNTrack(youtubeUrl) {
    clearKNResults();
    log(`Queuing download: ${youtubeUrl}`);
    apiCall('/download', { url: youtubeUrl });
}

// --- KN brand-priority preferences (two ranked lists + alias hints) ---
let knPriorityCommunity = [];
let knPriorityCommercial = [];
let knAliases = {};

async function fetchKnPrefs() {
    try {
        const resp = await fetch('/karaoke-nerds/config');
        if (!resp.ok) return;
        const data = await resp.json();
        knPriorityCommunity = data.priority_community || [];
        knPriorityCommercial = data.priority_commercial || [];
        knAliases = data.aliases || {};
    } catch (_) { /* leave empty */ }
}

function renderKnAliasHints(canonicals, containerId) {
    const el = document.getElementById(containerId);
    if (!el) return;
    const hints = canonicals
        .filter(c => (knAliases[c] || []).some(a => a.toUpperCase() !== c.toUpperCase()))
        .slice(0, 6)
        .map(c => {
            const extra = (knAliases[c] || [])
                .filter(a => a.toUpperCase() !== c.toUpperCase());
            return `${c} → ${extra.join(', ')}`;
        });
    el.textContent = hints.length
        ? 'Aliases recognized: ' + hints.join('; ')
        : '';
}

async function toggleKNPrefs() {
    const panel = document.getElementById('kn-prefs-panel');
    panel.classList.toggle('hidden');
    if (!panel.classList.contains('hidden')) {
        await fetchKnPrefs();
        document.getElementById('kn-prefs-community-input').value =
            knPriorityCommunity.join(', ');
        document.getElementById('kn-prefs-commercial-input').value =
            knPriorityCommercial.join(', ');
        renderKnAliasHints(knPriorityCommunity, 'kn-prefs-community-aliases');
        renderKnAliasHints(knPriorityCommercial, 'kn-prefs-commercial-aliases');
    }
}

async function saveKNPrefs() {
    const community = document.getElementById('kn-prefs-community-input').value
        .split(',').map(s => s.trim().toUpperCase()).filter(Boolean);
    const commercial = document.getElementById('kn-prefs-commercial-input').value
        .split(',').map(s => s.trim().toUpperCase()).filter(Boolean);

    const resp = await fetch('/karaoke-nerds/config', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
            priority_community: community,
            priority_commercial: commercial,
        }),
    });
    const data = await resp.json();
    if (!resp.ok) {
        log(`Save failed: ${data.error || resp.statusText}`, 'error');
        return;
    }
    knPriorityCommunity = data.priority_community;
    knPriorityCommercial = data.priority_commercial;
    log('Updated brand priorities', 'success');
    // Re-trigger a search if one is currently rendered so the new order applies.
    const results = document.getElementById('kn-results');
    if (results && results.children.length > 0) searchKaraokeNerds();
}

async function resetKNPrefs() {
    if (!confirm('Reset brand priorities to defaults?')) return;
    // Clear backend config first so GET returns defaults, then read + re-save
    // so the persisted config matches what the UI shows.
    try {
        await fetch('/karaoke-nerds/config', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({priority_community: [], priority_commercial: []}),
        });
    } catch (_) { /* ignore — GET defaults still works */ }
    const resp = await fetch('/karaoke-nerds/config');
    const data = await resp.json();
    const saveResp = await fetch('/karaoke-nerds/config', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
            priority_community: data.priority_community,
            priority_commercial: data.priority_commercial,
        }),
    });
    if (saveResp.ok) {
        knPriorityCommunity = data.priority_community;
        knPriorityCommercial = data.priority_commercial;
        document.getElementById('kn-prefs-community-input').value =
            knPriorityCommunity.join(', ');
        document.getElementById('kn-prefs-commercial-input').value =
            knPriorityCommercial.join(', ');
        renderKnAliasHints(knPriorityCommunity, 'kn-prefs-community-aliases');
        renderKnAliasHints(knPriorityCommercial, 'kn-prefs-commercial-aliases');
        log('Reset brand priorities to defaults', 'success');
        // Refresh any currently-rendered KN results to reflect the new order.
        const results = document.getElementById('kn-results');
        if (results && results.children.length > 0) searchKaraokeNerds();
    }
}

// --- YouTube Search ---

async function searchYouTube() {
    const input = document.getElementById('yt-query');
    const btn = document.getElementById('yt-search-btn');
    const status = document.getElementById('yt-status');
    let query = input.value.trim();
    if (!query || query.length < 2) {
        log('Enter at least 2 characters to search.', 'error');
        return;
    }
    const karaokePrefix = document.getElementById('yt-karaoke-prefix').checked;
    if (karaokePrefix) query = 'karaoke ' + query;

    log(`Searching YouTube: ${query}`);
    btn.disabled = true;
    status.classList.remove('hidden');
    document.getElementById('yt-stage').textContent = 'Searching YouTube...';

    const data = await apiCall('/youtube/search', { query });

    btn.disabled = false;
    status.classList.add('hidden');
    if (data) {
        if (Array.isArray(data) && data.length === 0) {
            log('No results found on YouTube.', 'error');
            document.getElementById('yt-results').innerHTML =
                '<div class="yt-no-results">No results found.</div>';
        } else if (data.error) {
            log(`Search error: ${data.error}`, 'error');
        } else {
            log(`Found ${data.length} result${data.length !== 1 ? 's' : ''} on YouTube.`, 'success');
            renderYTResults(data);
        }
    }
}

function clearYTResults() {
    document.getElementById('yt-results').innerHTML = '';
    document.getElementById('yt-query').value = '';
}

function renderYTResults(results) {
    const container = document.getElementById('yt-results');
    container.innerHTML = '';

    results.forEach(r => {
        const row = document.createElement('div');
        row.className = 'yt-result';

        const info = document.createElement('div');
        info.className = 'yt-result-info';

        const title = document.createElement('div');
        title.className = 'yt-result-title';
        title.textContent = r.title;
        info.appendChild(title);

        const meta = document.createElement('div');
        meta.className = 'yt-result-meta';
        const parts = [];
        if (r.channel) parts.push(r.channel);
        if (r.duration_str) parts.push(r.duration_str);
        if (r.view_count_str) parts.push(r.view_count_str + ' views');
        meta.textContent = parts.join(' · ');
        info.appendChild(meta);

        const dlBtn = document.createElement('button');
        dlBtn.className = 'yt-download-btn';
        dlBtn.textContent = 'Download';
        dlBtn.onclick = () => downloadYTTrack(r.url);

        row.appendChild(info);
        row.appendChild(createCopyBtn(r.title));
        row.appendChild(dlBtn);
        container.appendChild(row);
    });
}

function downloadYTTrack(url) {
    clearYTResults();
    log(`Queuing download: ${url}`);
    apiCall('/download', { url });
}

function saveYTKaraokeToggle() {
    const checked = document.getElementById('yt-karaoke-prefix').checked;
    localStorage.setItem('ytKaraokePrefix', checked ? '1' : '0');
}

function loadYTKaraokeToggle() {
    const saved = localStorage.getItem('ytKaraokePrefix');
    document.getElementById('yt-karaoke-prefix').checked = saved === '1';
}

// --- Divebar Search ---

async function searchDivebar() {
    const input = document.getElementById('db-query');
    const btn = document.getElementById('db-search-btn');
    const status = document.getElementById('db-status');
    const query = input.value.trim();
    if (!query || query.length < 2) {
        log('Enter at least 2 characters to search.', 'error');
        return;
    }
    log(`Searching Divebar: ${query}`);
    btn.disabled = true;
    status.classList.remove('hidden');
    document.getElementById('db-stage').textContent = 'Searching Divebar catalog...';

    const data = await apiCall('/divebar/search', { query });

    btn.disabled = false;
    status.classList.add('hidden');
    if (data) {
        if (Array.isArray(data) && data.length === 0) {
            log('No results found in Divebar.', 'error');
            document.getElementById('db-results').innerHTML =
                '<div class="kn-no-results">No results found in Divebar catalog.</div>';
        } else if (data.error) {
            log(`Divebar search error: ${data.error}`, 'error');
        } else {
            const totalTracks = data.reduce((sum, s) => sum + (s.tracks ? s.tracks.length : 0), 0);
            log(`Found ${data.length} song${data.length !== 1 ? 's' : ''} (${totalTracks} tracks) in Divebar.`, 'success');
            renderDBResults(data);
        }
    }
}

function clearDBResults() {
    document.getElementById('db-results').innerHTML = '';
    document.getElementById('db-query').value = '';
}

function renderDBResults(songs) {
    const container = document.getElementById('db-results');
    container.innerHTML = '';

    songs.forEach((song, idx) => {
        const songId = `db-song-${idx}`;
        const trackCount = song.tracks ? song.tracks.length : 0;

        // Song header
        const header = document.createElement('div');
        header.className = 'kn-song-header db-song-header';
        header.onclick = () => {
            const el = document.getElementById(songId);
            if (el) {
                const collapsed = el.classList.toggle('collapsed');
                const chev = document.getElementById('db-chevron-' + idx);
                if (chev) chev.classList.toggle('expanded', !collapsed);
            }
        };

        const chevron = document.createElement('span');
        chevron.className = 'folder-chevron';
        chevron.id = 'db-chevron-' + idx;
        chevron.textContent = '\u25B6';

        const titleText = document.createElement('span');
        titleText.className = 'kn-song-title';
        titleText.textContent = `${song.title || 'Unknown'} \u2014 ${song.artist || 'Unknown'}`;

        const count = document.createElement('span');
        count.className = 'kn-track-count';
        count.textContent = `${trackCount} track${trackCount !== 1 ? 's' : ''}`;

        header.appendChild(chevron);
        header.appendChild(titleText);
        if (song.artist && song.title) {
            header.appendChild(createCopyBtn(`${song.artist} - ${song.title}`));
        }
        header.appendChild(count);
        container.appendChild(header);

        // Track list (collapsed by default)
        const trackList = document.createElement('div');
        trackList.className = 'kn-track-list collapsed';
        trackList.id = songId;

        if (song.tracks) {
            song.tracks.forEach(track => {
                const trackEl = document.createElement('div');
                trackEl.className = 'kn-track db-track';

                const info = document.createElement('span');
                info.className = 'kn-track-info';

                const brandSpan = document.createElement('span');
                brandSpan.className = 'kn-brand-name';
                brandSpan.textContent = track.brand || 'Unknown';
                info.appendChild(brandSpan);

                // Format + quality badge (e.g. "MP4 720p", "MP4 HD", "ZIP CDG")
                const fmtBadge = document.createElement('span');
                fmtBadge.className = 'format-badge db-format-badge';
                const fmt = (track.format || 'unknown').toUpperCase();
                const quality = track.quality || '';
                fmtBadge.textContent = quality ? `${fmt} ${quality}` : fmt;
                info.appendChild(fmtBadge);

                // File size
                if (track.file_size) {
                    const sizeSpan = document.createElement('span');
                    sizeSpan.className = 'db-file-size';
                    sizeSpan.textContent = formatFileSize(track.file_size);
                    info.appendChild(sizeSpan);
                }

                // Source badge (GCS = fast mirror, or Divebar = Google Drive)
                const badge = document.createElement('span');
                badge.className = 'kn-community-badge db-badge';
                if (track.in_gcs) {
                    badge.textContent = 'GCS';
                    badge.title = 'Download from GCS mirror (fast)';
                    badge.classList.add('db-gcs-badge');
                } else {
                    badge.textContent = 'Drive';
                    badge.title = 'Download from Google Drive';
                }
                info.appendChild(badge);

                const actions = document.createElement('span');
                actions.className = 'kn-track-actions';

                const dlBtn = document.createElement('button');
                dlBtn.className = 'kn-download-btn db-download-btn';
                dlBtn.textContent = 'Download';
                dlBtn.onclick = (e) => {
                    e.stopPropagation();
                    downloadDivebarTrack({
                        file_id: track.file_id,
                        artist: song.artist,
                        title: song.title,
                        brand_code: track.brand_code,
                        format: track.format,
                    });
                    dlBtn.disabled = true;
                    dlBtn.textContent = 'Queued';
                };
                actions.appendChild(dlBtn);

                trackEl.appendChild(info);
                trackEl.appendChild(actions);
                trackList.appendChild(trackEl);
            });
        }

        container.appendChild(trackList);
    });
}

function downloadDivebarTrack(payload) {
    const label = [payload.artist, payload.title].filter(Boolean).join(' - ') || payload.file_id;
    log(`Queuing Divebar download: ${label}`);
    apiCall('/divebar/download', payload);
}

function formatFileSize(bytes) {
    if (!bytes) return '';
    if (bytes < 1024 * 1024) return Math.round(bytes / 1024) + ' KB';
    return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
}


// --- Divebar Status ---

let dbStatusCache = null;

async function fetchDbStatus() {
    try {
        const resp = await fetch('/divebar/status');
        if (!resp.ok) return null;
        return await resp.json();
    } catch (_) { return null; }
}

async function updateDbHealthDot() {
    const dot = document.getElementById('db-health-dot');
    if (!dot) return;
    const data = await fetchDbStatus();
    dbStatusCache = data;
    if (!data || !data.configured) {
        dot.className = 'yt-health-dot yt-dot-error';
        dot.title = 'Divebar not configured';
    } else if (data.gcs_mirror && data.gcs_mirror.percent >= 95) {
        dot.className = 'yt-health-dot yt-dot-ok';
        dot.title = `GCS mirror ${data.gcs_mirror.percent}% synced`;
    } else if (data.gcs_mirror && data.gcs_mirror.percent > 0) {
        dot.className = 'yt-health-dot yt-dot-warn';
        dot.title = `GCS mirror ${data.gcs_mirror.percent}% synced (${data.gcs_mirror.synced}/${data.catalog.total_files})`;
    } else {
        dot.className = 'yt-health-dot yt-dot-warn';
        dot.title = 'GCS mirror sync starting...';
    }
}

function openDbStatusModal() {
    document.getElementById('db-modal').classList.remove('hidden');
    document.getElementById('db-modal-loading').classList.remove('hidden');
    document.getElementById('db-modal-body').classList.add('hidden');
    loadDbStatusModal();
}

function closeDbStatusModal() {
    document.getElementById('db-modal').classList.add('hidden');
}

let _noteModalMediaId = null;

async function openNoteModal(mediaId) {
    _noteModalMediaId = mediaId;
    const cur = rotVersionNotes[mediaId] || { note: '', label: '' };
    document.getElementById('noteText').value = cur.note || '';
    document.getElementById('noteLabel').value = cur.label || '';
    document.getElementById('note-modal').classList.remove('hidden');
    try {
        const labels = (await (await fetch('/media/note-labels')).json()).labels || [];
        document.getElementById('noteLabelList').innerHTML =
            labels.map(l => '<option value="' + escAttr(l) + '">').join('');
    } catch (e) { /* non-fatal — label autocomplete is a nice-to-have */ }
}

function closeNoteModal() {
    document.getElementById('note-modal').classList.add('hidden');
    _noteModalMediaId = null;
}

async function saveNote() {
    if (!_noteModalMediaId) return;
    const mediaId = _noteModalMediaId;
    const note = document.getElementById('noteText').value;
    const label = document.getElementById('noteLabel').value.trim();
    try {
        const resp = await fetch('/media/note', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ media_id: mediaId, note, label }),
        });
        if (!resp.ok) {
            const data = await resp.json().catch(() => ({}));
            throw new Error(data.error || ('HTTP ' + resp.status));
        }
    } catch (e) {
        log('Could not save note: ' + e.message, 'error');
        return;   // keep modal open so the KJ can retry
    }
    closeNoteModal();
    // Refresh the dropdown so the new note/label badges show immediately: re-run
    // the same search the row came from, using the current search box value.
    const songInput = document.getElementById('rotation-song');
    const query = songInput ? songInput.value.trim() : '';
    if (query.length >= 3) doRotationSearch(query);
}

// ===== Song Stats section =====
const songStats = { view: 'top-songs', since: null, singer: '', cache: {}, loaded: false };

function statsQS(extra) {
    const p = new URLSearchParams();
    if (songStats.since) p.set('since', songStats.since);
    Object.entries(extra || {}).forEach(([k, v]) => { if (v) p.set(k, v); });
    const s = p.toString();
    return s ? '?' + s : '';
}

async function statsFetch(path) {
    try {
        const r = await fetch(path);
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return await r.json();
    } catch (e) {
        return null;  // graceful — caller shows empty/error state
    }
}

function statsDate10(ts) { return (ts || '').slice(0, 10); }

async function renderStatsOverview() {
    const data = await statsFetch('/stats/overview' + statsQS());
    const o = (data && data.overview) || {};
    const span = (o.first_played && o.last_played)
        ? statsDate10(o.first_played) + ' – ' + statsDate10(o.last_played) : '—';
    const cards = [
        ['Plays', o.total_plays || 0], ['Songs', o.distinct_songs || 0],
        ['Singers', o.distinct_singers || 0], ['Artists', o.distinct_artists || 0],
        ['Span', span], ['Last 30d', o.plays_last_30d || 0],
    ];
    document.getElementById('statsOverview').innerHTML = cards.map(([label, val]) =>
        '<div class="stat-card"><div class="stat-card-val">' + escHtml(String(val)) +
        '</div><div class="stat-card-label">' + escHtml(label) + '</div></div>').join('');
}

async function switchStatsView(view) {
    songStats.view = view;
    document.querySelectorAll('#statsViewSwitch .stats-seg-btn').forEach(b =>
        b.classList.toggle('stats-seg-active', b.dataset.view === view));
    document.getElementById('statsBody').innerHTML = '<div class="stats-muted">Loading&hellip;</div>';
    if (view === 'top-songs') return renderTopSongs();
    if (view === 'top-singers') return renderTopSingers();
    if (view === 'top-artists') return renderTopArtists();
    if (view === 'nights') return renderNights();
}

async function refreshSongStats() {
    songStats.loaded = true;
    songStats.cache = {};
    // Refresh implies "show me the numbers": reveal if the section is collapsed
    // so the click isn't a silent no-op.
    const section = document.getElementById('song-stats');
    if (section && section.classList.contains('collapsed')) setSongStatsCollapsed(false);
    await renderStatsOverview();
    // Also seed the singer-filter datalist. Refresh sets loaded=true, so
    // maybeLoadSongStats() would otherwise short-circuit and never populate it
    // when the KJ refreshes a section that was still collapsed.
    populateSingerDatalist();
    await switchStatsView(songStats.view);
}

// Lazy first load — fetch the stats only once, the first time the section is
// actually shown (expanded + scrolled into view, or via the Refresh button).
function maybeLoadSongStats() {
    if (songStats.loaded) return;
    songStats.loaded = true;
    renderStatsOverview();
    populateSingerDatalist();
    switchStatsView(songStats.view);
}

function setSongStatsCollapsed(collapsed) {
    const section = document.getElementById('song-stats');
    if (!section) return;
    section.classList.toggle('collapsed', collapsed);
    const header = section.querySelector('.song-stats-header');
    if (header) header.setAttribute('aria-expanded', String(!collapsed));
    try { localStorage.setItem('kjbox.songStatsCollapsed', collapsed ? '1' : '0'); } catch (e) { /* private mode */ }
    if (!collapsed) maybeLoadSongStats();
}

function toggleSongStats() {
    const section = document.getElementById('song-stats');
    if (!section) return;
    setSongStatsCollapsed(!section.classList.contains('collapsed'));
}

// Toggle a .stats-drill sibling right after anchorEl. `ds` is the element's dataset.
// Drill kinds: song | singer | singersong | artist | night.
async function toggleDrill(anchorEl, ds) {
    const next = anchorEl.nextElementSibling;
    if (next && next.classList.contains('stats-drill')) { next.remove(); return; }
    const drill = document.createElement('div');
    drill.className = 'stats-drill';
    drill.innerHTML = '<div class="stats-muted">Loading&hellip;</div>';
    anchorEl.after(drill);
    let items = [], render = null;
    if (ds.drill === 'song') {
        const d = await statsFetch('/stats/song-history' + statsQS({ song_key: ds.key, limit: 200 }));
        items = (d && d.history) || [];
        render = h => '<div class="stats-subrow"><span>' + escHtml(h.singer || '—') + '</span>' +
            '<span>' + escHtml(statsDate10(h.played_at || h.night_date)) + '</span></div>';
    } else if (ds.drill === 'singer') {
        const d = await statsFetch('/stats/singer-songs?singer=' + encodeURIComponent(ds.singer) +
            (songStats.since ? '&since=' + encodeURIComponent(songStats.since) : '') + '&limit=100');
        items = (d && d.songs) || [];
        render = s => {
            const label = (s.artist ? escHtml(s.artist) + ' – ' : '') + escHtml(s.title || s.song_key);
            return '<div class="stats-subrow" data-drill="singersong" data-singer="' + escAttr(ds.singer) +
                '" data-song-key="' + escAttr(s.song_key) + '"><span>' + label + '</span>' +
                '<span>▶ ' + s.plays + '</span><span>' + escHtml(statsDate10(s.last_sung)) + '</span></div>';
        };
    } else if (ds.drill === 'singersong') {
        const d = await statsFetch('/stats/singer-song-history?singer=' + encodeURIComponent(ds.singer) +
            '&song_key=' + encodeURIComponent(ds.songKey));
        items = (d && d.history) || [];
        render = h => '<div class="stats-subrow"><span>' +
            escHtml(statsDate10(h.played_at || h.night_date)) + '</span></div>';
    } else if (ds.drill === 'artist') {
        const d = await statsFetch('/stats/artist-songs?artist=' + encodeURIComponent(ds.artist) +
            (songStats.since ? '&since=' + encodeURIComponent(songStats.since) : '') + '&limit=100');
        items = (d && d.songs) || [];
        render = s => '<div class="stats-subrow"><span>' + escHtml(s.title || s.song_key) + '</span>' +
            '<span>▶ ' + s.plays + '</span><span>' + (s.distinct_singers || 0) + ' singers</span></div>';
    } else if (ds.drill === 'night') {
        const d = await statsFetch('/stats/night-setlist?night_date=' + encodeURIComponent(ds.night) + '&limit=200');
        items = (d && d.setlist) || [];
        render = x => {
            const label = (x.artist ? escHtml(x.artist) + ' – ' : '') + escHtml(x.title || x.song_key || '');
            return '<div class="stats-subrow"><span>' + escHtml(x.singer || '—') + '</span>' +
                '<span>' + label + '</span></div>';
        };
    }
    drill.innerHTML = (items.length && render) ? items.map(render).join('')
        : '<div class="stats-muted">No detail.</div>';
}

async function renderTopSongs() {
    const key = 'top-songs|' + (songStats.since || '') + '|' + songStats.singer;
    let songs = songStats.cache[key];
    if (!songs) {
        const data = await statsFetch('/stats/top-songs' + statsQS({ singer: songStats.singer, limit: 25 }));
        songs = (data && data.songs) || [];
        songStats.cache[key] = songs;
    }
    const body = document.getElementById('statsBody');
    if (!songs.length) { body.innerHTML = '<div class="stats-muted">No plays recorded yet.</div>'; return; }
    body.innerHTML = songs.map((s, i) => {
        const label = (s.artist ? escHtml(s.artist) + ' – ' : '') + escHtml(s.title || s.song_key);
        return '<div class="stats-row" data-drill="song" data-key="' + escAttr(s.song_key) + '">' +
            '<span class="stats-row-rank">' + (i + 1) + '</span>' +
            '<span class="stats-row-main">' + label + '</span>' +
            '<span class="stats-row-count">▶ ' + (s.plays || 0) + '</span></div>';
    }).join('');
}

async function renderTopSingers() {
    const key = 'top-singers|' + (songStats.since || '');
    let payload = songStats.cache[key];
    if (!payload) {
        const [sData, rData] = await Promise.all([
            statsFetch('/stats/singers' + statsQS({ limit: 50 })),
            statsFetch('/stats/most-repeated' + statsQS({ limit: 1 })),
        ]);
        payload = { singers: (sData && sData.singers) || [], repeated: (rData && rData.repeated) || [] };
        songStats.cache[key] = payload;
    }
    const body = document.getElementById('statsBody');
    let html = '';
    if (payload.repeated.length) {
        const t = payload.repeated[0];
        const song = (t.artist ? escHtml(t.artist) + ' – ' : '') + escHtml(t.title || t.song_key);
        html += '<div class="stats-fun">🔁 Most repeated: ' + escHtml(t.singer) +
                ' × ' + song + ' (' + t.plays + '×)</div>';
    }
    if (!payload.singers.length) { body.innerHTML = html + '<div class="stats-muted">No plays recorded yet.</div>'; return; }
    html += payload.singers.map((s, i) => {
        const variety = s.plays ? (s.distinct_songs / s.plays) : 0;
        return '<div class="stats-row" data-drill="singer" data-singer="' + escAttr(s.singer) + '">' +
            '<span class="stats-row-rank">' + (i + 1) + '</span>' +
            '<span class="stats-row-main">' + escHtml(s.singer) + '</span>' +
            '<span class="stats-row-count">▶ ' + s.plays + ' · ' + s.distinct_songs +
            ' songs · variety ' + variety.toFixed(2) + '</span></div>';
    }).join('');
    body.innerHTML = html;
}

async function renderTopArtists() {
    const key = 'top-artists|' + (songStats.since || '');
    let artists = songStats.cache[key];
    if (!artists) {
        const data = await statsFetch('/stats/top-artists' + statsQS({ limit: 50 }));
        artists = (data && data.artists) || [];
        songStats.cache[key] = artists;
    }
    const body = document.getElementById('statsBody');
    if (!artists.length) { body.innerHTML = '<div class="stats-muted">No plays recorded yet.</div>'; return; }
    body.innerHTML = artists.map((a, i) =>
        '<div class="stats-row" data-drill="artist" data-artist="' + escAttr(a.artist) + '">' +
        '<span class="stats-row-rank">' + (i + 1) + '</span>' +
        '<span class="stats-row-main">' + escHtml(a.artist) + '</span>' +
        '<span class="stats-row-count">▶ ' + a.plays + ' · ' + a.distinct_songs + ' songs</span></div>'
    ).join('');
}

async function renderNights() {
    const key = 'nights';  // nights is whole-history by design — ignores the `since` filter
    let nights = songStats.cache[key];
    if (!nights) {
        const data = await statsFetch('/stats/nights?limit=50');
        nights = (data && data.nights) || [];
        songStats.cache[key] = nights;
    }
    const body = document.getElementById('statsBody');
    if (!nights.length) { body.innerHTML = '<div class="stats-muted">No plays recorded yet.</div>'; return; }
    body.innerHTML = nights.map((n, i) =>
        '<div class="stats-row" data-drill="night" data-night="' + escAttr(n.night_date) + '">' +
        '<span class="stats-row-rank">' + (i + 1) + '</span>' +
        '<span class="stats-row-main">' + escHtml(n.night_date) +
        (i === 0 ? '<span class="stats-badge-busy">🔥 busiest</span>' : '') + '</span>' +
        '<span class="stats-row-count">▶ ' + n.plays + ' · ' + n.distinct_singers +
        ' singers · ' + n.distinct_songs + ' songs</span></div>'
    ).join('');
}

function applyStatsRange(range) {
    const since = document.getElementById('statsSince');
    if (range === 'all') { songStats.since = null; since.classList.add('hidden'); }
    else if (range === '30d') {
        const d = new Date(); d.setDate(d.getDate() - 30);
        songStats.since = d.toISOString().slice(0, 10); since.classList.add('hidden');
    } else if (range === 'year') {
        songStats.since = new Date().getFullYear() + '-01-01'; since.classList.add('hidden');
    } else if (range === 'custom') {
        since.classList.remove('hidden');
        songStats.since = since.value || null;
    }
    songStats.cache = {};
    renderStatsOverview();
    switchStatsView(songStats.view);
}

async function populateSingerDatalist() {
    const data = await statsFetch('/stats/singers' + statsQS({ limit: 200 }));
    const singers = (data && data.singers) || [];
    document.getElementById('statsSingerList').innerHTML =
        singers.map(s => '<option value="' + escAttr(s.singer) + '">').join('');
}

function initSongStats() {
    const section = document.getElementById('song-stats');
    if (!section) return;

    // Collapsed by default in advanced mode; remember the KJ's last choice for
    // this browser so an expanded panel stays expanded across refreshes.
    let collapsed = true;
    try { collapsed = localStorage.getItem('kjbox.songStatsCollapsed') !== '0'; } catch (e) { /* private mode */ }
    setSongStatsCollapsed(collapsed);

    const header = section.querySelector('.song-stats-header');
    if (header) {
        header.addEventListener('click', (e) => {
            if (e.target.closest('.header-actions')) return;  // let Refresh do its own thing
            toggleSongStats();
        });
        header.addEventListener('keydown', (e) => {
            if (e.key !== 'Enter' && e.key !== ' ') return;
            if (e.target.closest('.header-actions')) return;
            e.preventDefault();
            toggleSongStats();
        });
    }

    document.getElementById('statsViewSwitch').addEventListener('click', (e) => {
        const btn = e.target.closest('.stats-seg-btn');
        if (btn) switchStatsView(btn.dataset.view);
    });
    document.getElementById('statsBody').addEventListener('click', (e) => {
        const sub = e.target.closest('.stats-subrow[data-drill]');
        if (sub) { toggleDrill(sub, sub.dataset); return; }
        const row = e.target.closest('.stats-row');
        if (row) { toggleDrill(row, row.dataset); }
    });
    document.getElementById('statsRange').addEventListener('click', (e) => {
        const btn = e.target.closest('.stats-range-btn');
        if (!btn) return;
        document.querySelectorAll('#statsRange .stats-range-btn').forEach(b =>
            b.classList.toggle('stats-range-active', b === btn));
        applyStatsRange(btn.dataset.range);
    });
    document.getElementById('statsSince').addEventListener('change', () => {
        songStats.since = document.getElementById('statsSince').value || null;
        songStats.cache = {}; renderStatsOverview(); switchStatsView(songStats.view);
    });
    document.getElementById('statsSingerFilter').addEventListener('change', (e) => {
        songStats.singer = e.target.value.trim();
        if (songStats.view === 'top-songs') switchStatsView('top-songs');
    });
    // Lazy first load: only fetch when the section is expanded AND in view.
    // Collapsed-by-default means we don't spend a fetch until the KJ opens it.
    const io = new IntersectionObserver((entries) => {
        if (entries.some(en => en.isIntersecting) && !section.classList.contains('collapsed')) {
            maybeLoadSongStats();
            if (songStats.loaded) io.disconnect();
        }
    }, { rootMargin: '200px' });
    io.observe(section);
}

document.addEventListener('DOMContentLoaded', initSongStats);

// ===== Night Log section (review any past night — night_log.py) =====
const nightLog = { nights: [], night: null, entries: [] };

function nlTime(ts) {
    // 'YYYY-MM-DD HH:MM:SS' (device local) -> '9:04 PM'
    const m = /\d{4}-\d{2}-\d{2}[ T](\d{2}):(\d{2})/.exec(ts || '');
    if (!m) return '';
    const h = parseInt(m[1], 10);
    return ((h % 12) || 12) + ':' + m[2] + (h < 12 ? ' AM' : ' PM');
}

function nlNightLabel(n) {
    const d = new Date(n.night + 'T12:00:00');
    const day = isNaN(d) ? n.night
        : d.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' });
    return day + ' · ' + n.sung + ' sung · ' + n.singers + ' singers' + (n.live ? ' · tonight' : '');
}

function nlWaitMinutes(e) {
    if (!e.sung_at || !e.added_at) return null;
    const a = new Date(e.added_at.replace(' ', 'T')), b = new Date(e.sung_at.replace(' ', 'T'));
    const mins = Math.round((b - a) / 60000);
    return (isNaN(mins) || mins < 0) ? null : mins;
}

function nlAddedBy(e) {
    const a = e.added_by || {};
    if (a.by === 'singer') {
        return { text: 'Singer · ' + (a.source_label || a.source_type || ''),
                 detail: a.requested_at ? 'requested ' + nlTime(a.requested_at) : '' };
    }
    return { text: 'KJ', detail: a.inferred ? 'no singer request found' : '' };
}

function nlMedia(e) {
    const m = e.media || {};
    let text = m.label || m.kind || '';
    if (m.fetched_tonight) text += m.gen_job_id ? ' · made tonight' : ' · fetched tonight';
    return { text, detail: m.file || '' };
}

async function loadNightLogNights() {
    const min = parseInt(document.getElementById('nightLogMinSongs').value, 10);
    const data = await statsFetch('/history/nights?min_songs=' + (isNaN(min) ? 10 : Math.max(0, min)));
    nightLog.nights = (data && data.nights) || [];
    const sel = document.getElementById('nightLogSelect');
    sel.innerHTML = nightLog.nights.map(n =>
        '<option value="' + escAttr(n.night) + '">' + escHtml(nlNightLabel(n)) + '</option>').join('');
    if (!nightLog.nights.length) {
        nightLog.night = null; nightLog.entries = [];
        document.getElementById('nightLogSummary').innerHTML = '';
        document.getElementById('nightLogBody').innerHTML =
            '<div class="stats-muted">' + (data ? 'No nights with that many songs sung.' : "Couldn't load nights.") + '</div>';
        return;
    }
    const keep = nightLog.nights.some(n => n.night === nightLog.night);
    nightLog.night = keep ? nightLog.night : nightLog.nights[0].night;
    sel.value = nightLog.night;
    await loadNightLogNight(nightLog.night);
}

async function loadNightLogNight(night) {
    nightLog.night = night;
    const body = document.getElementById('nightLogBody');
    body.innerHTML = '<div class="stats-muted">Loading&hellip;</div>';
    const data = await statsFetch('/history/night?night=' + encodeURIComponent(night));
    if (nightLog.night !== night) return;  // a newer pick won the race
    nightLog.entries = (data && data.entries) || [];
    if (!data) body.innerHTML = '<div class="stats-muted">Couldn\'t load that night.</div>';
    else renderNightLog();
}

function renderNightLog() {
    const showUnsung = document.getElementById('nightLogShowUnsung').checked;
    const all = nightLog.entries;
    const sung = all.filter(e => e.sung);
    const rows = showUnsung ? all : sung;
    const singers = new Set(sung.map(e => (e.singer || '').trim().toLowerCase()));
    const fromSingers = sung.filter(e => e.added_by && e.added_by.by === 'singer').length;
    const fetched = sung.filter(e => e.media && e.media.fetched_tonight).length;
    const times = sung.map(e => e.sung_at).filter(Boolean).sort();
    const span = times.length ? nlTime(times[0]) + ' – ' + nlTime(times[times.length - 1]) : '—';
    const waits = sung.map(nlWaitMinutes).filter(w => w !== null).sort((a, b) => a - b);
    const medianWait = waits.length ? waits[Math.floor(waits.length / 2)] + 'm' : '—';
    const cards = [
        ['Sung', sung.length], ['Singers', singers.size], ['From phones', fromSingers],
        ['KJ added', sung.length - fromSingers], ['Fetched', fetched],
        ['Not sung', all.length - sung.length], ['Median wait', medianWait], ['Span', span],
    ];
    document.getElementById('nightLogSummary').innerHTML = cards.map(([label, val]) =>
        '<div class="stat-card"><div class="stat-card-val">' + escHtml(String(val)) +
        '</div><div class="stat-card-label">' + escHtml(label) + '</div></div>').join('');

    const body = document.getElementById('nightLogBody');
    if (!rows.length) { body.innerHTML = '<div class="stats-muted">Nothing recorded for this night.</div>'; return; }
    let n = 0;
    const tag = (cls, text, title) => '<span class="nl-tag ' + cls + '"' +
        (title ? ' title="' + escAttr(title) + '"' : '') + '>' + escHtml(text) + '</span>';
    body.innerHTML = '<table class="nl-table"><thead><tr>' +
        '<th>#</th><th>Sung</th><th>Added</th><th>Wait</th><th>Singer</th><th>Song</th>' +
        '<th>Added by</th><th>Media</th><th>File</th>' +
        '</tr></thead><tbody>' + rows.map(e => {
            const ab = nlAddedBy(e), md = nlMedia(e), m = e.media || {};
            const wait = nlWaitMinutes(e);
            const singer = (e.singers && e.singers.length > 1) ? e.singers.join(' & ') : (e.singer || '');
            const asked = e.added_by && e.added_by.requested_as;
            const fromSinger = e.added_by && e.added_by.by === 'singer';
            return '<tr class="' + (e.sung ? '' : 'nl-unsung') + '">' +
                '<td class="nl-num">' + (e.sung ? ++n : '') + '</td>' +
                '<td class="nl-time" data-label="Sung">' + escHtml(e.sung_at ? nlTime(e.sung_at) : (e.sung ? '—' : 'not sung')) + '</td>' +
                '<td class="nl-time" data-label="Added">' + escHtml(nlTime(e.added_at)) + '</td>' +
                '<td class="nl-time" data-label="Wait">' + (wait === null ? '' : escHtml(wait + 'm')) + '</td>' +
                '<td class="nl-singer">' + escHtml(singer) + (e.paid ? ' ' + tag('', 'paid') : '') + '</td>' +
                '<td>' + escHtml(e.song || '') +
                    (e.sung ? '' : ' ' + tag('nl-tag-status', e.status || 'not sung')) +
                    (asked && !nlSameSong(asked, e.song) ? '<span class="nl-sub">asked for “' + escHtml(asked) + '”</span>' : '') +
                    (e.notes ? '<span class="nl-sub">' + escHtml(e.notes) + '</span>' : '') + '</td>' +
                '<td>' + tag(fromSinger ? 'nl-tag-singer' : 'nl-tag-kj', ab.text) +
                    (ab.detail ? '<span class="nl-sub">' + escHtml(ab.detail) + '</span>' : '') + '</td>' +
                '<td>' + tag(m.fetched_tonight ? 'nl-tag-fetched' : '', md.text) + '</td>' +
                '<td class="nl-file" title="' + escAttr(m.file_path || '') + '">' + escHtml(md.detail) + '</td>' +
                '</tr>';
        }).join('') + '</tbody></table>';
}

// "Artist - Title" vs "Title - Artist" (or different punctuation) is the same ask.
function nlSameSong(a, b) {
    const words = x => (x || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim().split(' ').filter(Boolean).sort().join(' ');
    return words(a) === words(b);
}

function nightLogCsv() {
    if (!nightLog.entries.length) return;
    const showUnsung = document.getElementById('nightLogShowUnsung').checked;
    const rows = showUnsung ? nightLog.entries : nightLog.entries.filter(e => e.sung);
    const head = ['sung_at', 'added_at', 'status', 'singer', 'song', 'added_by', 'request_source',
                  'requested_at', 'requested_as', 'media', 'fetched_tonight', 'file', 'wait_minutes', 'notes'];
    // Singer-typed text (names, songs) must not run as a spreadsheet formula.
    const q = v => {
        let t = String(v === null || v === undefined ? '' : v);
        if (/^[=+\-@\t\r]/.test(t)) t = "'" + t;
        return '"' + t.replace(/"/g, '""') + '"';
    };
    const lines = [head.join(',')].concat(rows.map(e => {
        const a = e.added_by || {}, m = e.media || {};
        return [e.sung_at, e.added_at, e.status,
                (e.singers && e.singers.length > 1) ? e.singers.join(' & ') : e.singer,
                e.song, a.by, a.source_label || '', a.requested_at || '', a.requested_as || '',
                m.label, m.fetched_tonight ? 'yes' : 'no', m.file || '', nlWaitMinutes(e), e.notes]
            .map(q).join(',');
    }));
    const blob = new Blob([lines.join('\n') + '\n'], { type: 'text/csv' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'karaoke-night-' + nightLog.night + '.csv';
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

function openNightLog() {
    document.getElementById('night-log-modal').classList.remove('hidden');
    // Always refetch on open: tonight's log changes while the show runs.
    loadNightLogNights();
}

function closeNightLog() {
    document.getElementById('night-log-modal').classList.add('hidden');
}

function initNightLog() {
    if (!document.getElementById('night-log-modal')) return;
    try {
        const min = localStorage.getItem('kjbox.nightLogMinSongs');
        if (min !== null && min !== '') document.getElementById('nightLogMinSongs').value = min;
        document.getElementById('nightLogShowUnsung').checked = localStorage.getItem('kjbox.nightLogShowUnsung') === '1';
    } catch (e) { /* private mode */ }
    document.getElementById('nightLogSelect').addEventListener('change', (e) => loadNightLogNight(e.target.value));
    document.getElementById('nightLogMinSongs').addEventListener('change', (e) => {
        try { localStorage.setItem('kjbox.nightLogMinSongs', e.target.value); } catch (err) { /* private mode */ }
        loadNightLogNights();
    });
    document.getElementById('nightLogShowUnsung').addEventListener('change', (e) => {
        try { localStorage.setItem('kjbox.nightLogShowUnsung', e.target.checked ? '1' : '0'); } catch (err) { /* private mode */ }
        renderNightLog();
    });
    document.getElementById('nightLogCsv').addEventListener('click', nightLogCsv);
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && !document.getElementById('night-log-modal').classList.contains('hidden')) closeNightLog();
    });
}

document.addEventListener('DOMContentLoaded', initNightLog);

async function loadDbStatusModal() {
    const data = dbStatusCache || await fetchDbStatus();
    dbStatusCache = data;

    const loading = document.getElementById('db-modal-loading');
    const body = document.getElementById('db-modal-body');
    loading.classList.add('hidden');
    body.classList.remove('hidden');

    if (!data || data.error) {
        body.innerHTML = `<div class="av-section"><p style="color:#f87171">${data?.error || 'Could not connect to Divebar API'}</p></div>`;
        return;
    }

    const c = data.catalog || {};
    const g = data.gcs_mirror || {};
    const f = data.formats || {};
    const x = data.cross_reference || {};
    const kn = data.karaoke_nerds || {};

    const lastSync = c.last_index_sync ? new Date(c.last_index_sync).toLocaleString() : 'Never';
    const lastXref = x.last_rebuild ? new Date(x.last_rebuild).toLocaleString() : 'Never';

    const mirrorColor = g.percent >= 95 ? '#22c55e' : g.percent > 0 ? '#eab308' : '#f87171';
    const mirrorLabel = g.percent >= 100 ? 'Fully synced' : `${g.percent}% synced`;

    // Format breakdown
    let fmtRows = '';
    for (const [fmt, info] of Object.entries(f)) {
        const pct = info.count > 0 ? Math.round(info.in_gcs / info.count * 100) : 0;
        fmtRows += `<tr><td>${fmt.toUpperCase()}</td><td>${info.count.toLocaleString()}</td><td>${info.gb} GB</td><td>${info.in_gcs.toLocaleString()} (${pct}%)</td></tr>`;
    }

    body.innerHTML = `
        <div class="av-section">
            <div class="av-section-title">Refresh Now</div>
            <p class="db-refresh-hint">Just published a track to the Nomad Drive (e.g. via gen.nomadkaraoke.com)? Trigger the Drive&rarr;catalog index, GCS file sync, and cross-reference rebuild now instead of waiting for the nightly runs. New tracks appear a few minutes after the index completes.</p>
            <button id="db-refresh-btn" class="btn-primary" onclick="refreshDivebarCatalog()">Refresh catalog</button>
            <span id="db-refresh-result" class="db-refresh-result"></span>
        </div>
        <div class="av-section">
            <div class="av-section-title">Catalog Index</div>
            <div class="av-grid">
                <span class="av-label">Total files</span><span class="av-value">${c.total_files?.toLocaleString() || 0}</span>
                <span class="av-label">Brands</span><span class="av-value">${c.total_brands || 0}</span>
                <span class="av-label">With metadata</span><span class="av-value">${c.with_metadata?.toLocaleString() || 0}</span>
                <span class="av-label">Total size</span><span class="av-value">${c.total_gb || 0} GB</span>
                <span class="av-label">Last index sync</span><span class="av-value">${lastSync}</span>
            </div>
        </div>
        <div class="av-section">
            <div class="av-section-title">GCS Mirror</div>
            <div class="db-progress-bar">
                <div class="db-progress-fill" style="width:${Math.min(g.percent || 0, 100)}%; background:${mirrorColor}"></div>
            </div>
            <div class="av-grid">
                <span class="av-label">Status</span><span class="av-value" style="color:${mirrorColor}">${mirrorLabel}</span>
                <span class="av-label">Files synced</span><span class="av-value">${g.synced?.toLocaleString() || 0} / ${c.total_files?.toLocaleString() || 0}</span>
                <span class="av-label">Data synced</span><span class="av-value">${g.synced_gb || 0} / ${c.total_gb || 0} GB</span>
                <span class="av-label">Pending</span><span class="av-value">${g.pending?.toLocaleString() || 0} files (${g.pending_gb || 0} GB)</span>
            </div>
        </div>
        <div class="av-section">
            <div class="av-section-title">Formats</div>
            <table class="db-format-table">
                <thead><tr><th>Format</th><th>Files</th><th>Size</th><th>In GCS</th></tr></thead>
                <tbody>${fmtRows}</tbody>
            </table>
        </div>
        <div class="av-section">
            <div class="av-section-title">KaraokeNerds Data</div>
            <div class="av-grid">
                <span class="av-label">Song catalog</span><span class="av-value">${kn.songs?.toLocaleString() || 0} songs</span>
                <span class="av-label">Community tracks</span><span class="av-value">${kn.community_tracks?.toLocaleString() || 0} tracks</span>
                <span class="av-label">KN cross-references</span><span class="av-value">${x.total_matches?.toLocaleString() || 0} matches</span>
                <span class="av-label">Last xref rebuild</span><span class="av-value">${lastXref}</span>
            </div>
        </div>
    `;
}

async function refreshDivebarCatalog() {
    const btn = document.getElementById('db-refresh-btn');
    const result = document.getElementById('db-refresh-result');
    if (!btn || !result) return;

    btn.disabled = true;
    btn.textContent = 'Refreshing…';
    result.textContent = '';
    result.className = 'db-refresh-result';

    try {
        const resp = await fetch('/divebar/refresh', { method: 'POST' });
        const data = await resp.json().catch(() => ({}));
        if (resp.ok && data.status === 'ok') {
            const n = (data.triggered || []).length;
            result.textContent = `✓ Triggered ${n} job${n === 1 ? '' : 's'}. New tracks appear in a few minutes.`;
            result.classList.add('db-refresh-ok');
        } else {
            result.textContent = `✗ ${data.error || data.message || 'Refresh failed'}`;
            result.classList.add('db-refresh-err');
        }
    } catch (e) {
        result.textContent = `✗ ${e.message || 'Network error'}`;
        result.classList.add('db-refresh-err');
    } finally {
        btn.disabled = false;
        btn.textContent = 'Refresh catalog';
    }
}

// --- Initialization ---

document.addEventListener('DOMContentLoaded', () => {
    const seekSlider = document.getElementById('seek-slider');
    seekSlider.addEventListener('mousedown', () => { isSeeking = true; });
    seekSlider.addEventListener('mouseup', () => { isSeeking = false; });
    seekSlider.addEventListener('touchstart', () => { isSeeking = true; });
    seekSlider.addEventListener('touchend', () => { isSeeking = false; });

    const searchInput = document.getElementById('catalog-search');
    searchInput.addEventListener('input', () => {
        clearTimeout(searchDebounceTimer);
        searchDebounceTimer = setTimeout(() => {
            catalogSearch(searchInput.value.trim());
        }, 300);
    });
    searchInput.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') clearSearch();
    });

    // Keyboard shortcut: '/' to focus search (#8)
    document.addEventListener('keydown', (e) => {
        if (e.key === '/' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName)) {
            e.preventDefault();
            document.getElementById('catalog-search').focus();
        }
        // Escape closes modals
        if (e.key === 'Escape') {
            if (!document.getElementById('overlay-modal').classList.contains('hidden')) {
                hideOverlayForm();
            }
            if (!document.getElementById('av-modal').classList.contains('hidden')) {
                closeAvModal();
            }
        }
    });

    // Overlay slider labels
    const speedSlider = document.getElementById('overlay-speed');
    if (speedSlider) {
        speedSlider.addEventListener('input', () => {
            document.getElementById('overlay-speed-label').textContent = speedSlider.value + 'x';
        });
    }
    const opacitySlider = document.getElementById('overlay-bg-opacity');
    if (opacitySlider) {
        opacitySlider.addEventListener('input', () => {
            document.getElementById('overlay-opacity-label').textContent = Math.round(opacitySlider.value * 100) + '%';
        });
    }

    // Initialize volume labels (#2)
    document.getElementById('karaoke-volume-label').textContent = volumePercent(document.getElementById('karaoke-volume').value);
    document.getElementById('filler-volume-label').textContent = volumePercent(document.getElementById('filler-volume').value);

    // Restore VNC size preference and hidden state
    if (localStorage.getItem('kj-vnc-hidden') === '1') {
        hideVncPreview();
    } else {
        const savedVncSize = localStorage.getItem('kj-vnc-size');
        if (savedVncSize) setVncSize(savedVncSize);
    }

    updateMediaFilterBtn();
    updateReviewFilterBtn();

    loadYTKaraokeToggle();
    updateDbHealthDot();
    updateStatus();
    updateMediaList();
    updateFillerMusicList();
    loadOverlays();
    checkCatalogAvailability();
    fetchRotation();
    fetchAutoDeployStatus();
    fetchSleepModeStatus();
    log('Nomad KJ Control initialized.');

    if (localStorage.getItem('kj-sliders-hidden') === '1') setSlidersHidden(true);

    if (localStorage.getItem('kj-singer-stats-hidden') === '1') {
        const statsList = document.getElementById('singer-stats-list');
        const statsBtn = document.querySelector('.singer-stats-toggle');
        if (statsList) statsList.classList.add('hidden');
        if (statsBtn) statsBtn.textContent = 'Show';
    }

    // Singer pill input keydown handlers
    const singerInput = document.getElementById('rotation-singer');
    if (singerInput) {
        attachSingerSuggest(singerInput, {
            onPick: (name) => singerPillInput.addPill(name),
            getExcluded: () => singerPillInput.pills,
        });
        singerInput.addEventListener('keydown', (e) => {
            const val = singerInput.value;

            // Tab, comma, or & with text -> create pill
            if ((e.key === 'Tab' || e.key === ',' || e.key === '&') && val.trim()) {
                e.preventDefault();
                singerPillInput.addPill(val);
                singerInput.value = '';
                return;
            }

            // Backspace on empty input -> remove last pill
            if (e.key === 'Backspace' && !val && singerPillInput.pills.length > 0) {
                singerPillInput.removePill(singerPillInput.pills.length - 1);
                return;
            }

            // Enter -> move focus to song field
            if (e.key === 'Enter') {
                e.preventDefault();
                document.getElementById('rotation-song').focus();
            }
        });
    }
});

setInterval(updateStatus, 2000);
setInterval(fetchRotation, 10000);

// --- System Stats ---

const SPARK_MAX = 30;
const cpuHistory = [];
const memHistory = [];
const ambientHistory = [];

// Temperature thresholds (Celsius) for coloring the graph. Ambient is a
// motherboard/room proxy. (The 4TB USB SSD temp graph was removed in v0.95.0:
// the smartctl polling behind it hung the drive's USB bridge firmware.)
const TEMP_SCALE = {
    ambient: { min: 15, max: 55, warn: 40, crit: 50 },
};

async function fetchSystemStats() {
    try {
        const resp = await fetch('/system/stats');
        if (!resp.ok) return;
        const d = await resp.json();

        // Update bars
        const cpuBar = document.getElementById('stat-cpu-bar');
        const memBar = document.getElementById('stat-mem-bar');
        const diskBar = document.getElementById('stat-disk-bar');
        if (cpuBar) cpuBar.style.width = d.cpu_percent + '%';
        if (memBar) memBar.style.width = d.mem_percent + '%';
        if (diskBar) diskBar.style.width = d.disk_percent + '%';

        // Warn/crit colors
        [cpuBar, memBar, diskBar].forEach((bar, i) => {
            if (!bar) return;
            const val = [d.cpu_percent, d.mem_percent, d.disk_percent][i];
            bar.classList.toggle('stat-warn', val >= 75 && val < 90);
            bar.classList.toggle('stat-crit', val >= 90);
        });

        // Update values
        const cpuVal = document.getElementById('stat-cpu-val');
        const memVal = document.getElementById('stat-mem-val');
        const diskVal = document.getElementById('stat-disk-val');
        if (cpuVal) cpuVal.textContent = Math.round(d.cpu_percent) + '%';
        if (memVal) memVal.textContent = d.mem_used_gb + '/' + d.mem_total_gb + ' GB';
        if (diskVal) diskVal.textContent = d.disk_used_gb + '/' + d.disk_total_gb + ' GB';

        // Sparklines (CPU + MEM only)
        cpuHistory.push(d.cpu_percent);
        memHistory.push(d.mem_percent);
        if (cpuHistory.length > SPARK_MAX) cpuHistory.shift();
        if (memHistory.length > SPARK_MAX) memHistory.shift();
        renderSparkline('stat-cpu-spark', cpuHistory, '');
        renderSparkline('stat-mem-spark', memHistory, 'spark-mem');

        // Ambient temperature graph. Row hides when the sensor isn't present.
        updateTempRow('ambient', 'stat-ambient', ambientHistory, d.ambient_temp_c);
    } catch (_) {}
}

// Update one temperature row: value text (colored by threshold), history, graph.
function updateTempRow(kind, prefix, history, temp) {
    const wrap = document.getElementById(prefix + '-wrap');
    const valEl = document.getElementById(prefix + '-val');
    if (temp === undefined || temp === null) {
        if (wrap) wrap.style.display = 'none';   // sensor absent — hide the row
        history.length = 0;   // drop stale history so a reconnect starts fresh
        return;
    }
    if (wrap) wrap.style.display = '';
    const sc = TEMP_SCALE[kind];
    if (valEl) {
        valEl.textContent = Math.round(temp) + '°C';
        valEl.classList.toggle('temp-warm', temp >= sc.warn && temp < sc.crit);
        valEl.classList.toggle('temp-hot', temp >= sc.crit);
    }
    history.push(temp);
    if (history.length > SPARK_MAX) history.shift();
    renderTempSparkline(prefix + '-spark', history, sc);
}

// Sparkline scaled to a fixed temperature range, bars colored per reading.
function renderTempSparkline(id, data, sc) {
    const el = document.getElementById(id);
    if (!el) return;
    while (el.children.length > data.length) el.removeChild(el.lastChild);
    while (el.children.length < data.length) {
        el.appendChild(document.createElement('div'));
    }
    const span = Math.max(1, sc.max - sc.min);
    data.forEach((val, i) => {
        const bar = el.children[i];
        bar.className = 'sys-stat-spark-bar'
            + (val >= sc.crit ? ' temp-hot' : val >= sc.warn ? ' temp-warm' : '');
        const frac = Math.min(1, Math.max(0, (val - sc.min) / span));
        bar.style.height = Math.max(1, frac * 20) + 'px';
        const ago = (data.length - 1 - i) * 5;
        bar.title = Math.round(val) + '°C (' + (ago === 0 ? 'now' : ago + 's ago') + ')';
    });
}

function renderSparkline(id, data, cls) {
    const el = document.getElementById(id);
    if (!el) return;
    // Reuse existing bars or create new ones
    while (el.children.length > data.length) el.removeChild(el.lastChild);
    while (el.children.length < data.length) {
        const bar = document.createElement('div');
        bar.className = 'sys-stat-spark-bar' + (cls ? ' ' + cls : '');
        el.appendChild(bar);
    }
    const unit = cls === 'spark-mem' ? ' GB' : '%';
    data.forEach((val, i) => {
        const bar = el.children[i];
        bar.style.height = Math.max(1, val / 100 * 20) + 'px';
        const ago = (data.length - 1 - i) * 5;
        const timeLabel = ago === 0 ? 'now' : ago + 's ago';
        bar.title = Math.round(val) + unit + ' (' + timeLabel + ')';
    });
}

fetchSystemStats();
setInterval(fetchSystemStats, 5000);

// --- Performance Monitor ---
// Collapsible panel near System Stats. Polls GET /perf/stream (~1s) ONLY while
// expanded; the interval is cleared on collapse so a closed panel does zero work.
// Mirrors fetchSystemStats: quiet fetch, direct DOM writes, no framework.

let perfInterval = null;          // setInterval handle while expanded (null = closed)
let perfPrevPlaying = null;       // last observed now.playing, for edge detection
let perfVncAutoPaused = false;    // true when WE disconnected VNC for auto-pause

// Per-process CPU rows we surface, in display order. Keys match now.cpu.*.
const PERF_CPU_KEYS = ['mpv', 'vlc', 'Xorg', 'xfwm4', 'overlay_engine', 'x11vnc', 'flask_app', 'sampler'];
const PERF_CPU_LABELS = {
    mpv: 'mpv', vlc: 'vlc', Xorg: 'Xorg', xfwm4: 'xfwm4',
    overlay_engine: 'overlay', x11vnc: 'x11vnc', flask_app: 'flask', sampler: 'sampler'
};

function perfFmt(n, digits) {
    if (n === null || n === undefined || (typeof n === 'number' && isNaN(n))) return '—';
    return (typeof n === 'number') ? n.toFixed(digits === undefined ? 0 : digits) : String(n);
}

// Draw a tiny sparkline into a <canvas>. values: number[] (oldest first).
// opts: { color, max } — max fixes the y-scale (e.g. 100 for %); omit to autoscale.
function perfDrawSparkline(canvas, values, opts) {
    if (!canvas || !canvas.getContext) return;
    opts = opts || {};
    const ctx = canvas.getContext('2d');
    const w = canvas.width, h = canvas.height;
    ctx.clearRect(0, 0, w, h);
    const nums = (values || []).filter(v => typeof v === 'number' && !isNaN(v));
    if (nums.length < 2) return;
    let max = opts.max;
    if (max === undefined) { max = Math.max.apply(null, nums); }
    if (!max || max <= 0) max = 1;
    const n = values.length;
    const stepX = n > 1 ? w / (n - 1) : w;
    const pad = 2;                       // keep the line off the top/bottom edge
    const usable = h - pad * 2;
    const yOf = v => {
        const clamped = Math.max(0, Math.min(max, (typeof v === 'number' && !isNaN(v)) ? v : 0));
        return h - pad - (clamped / max) * usable;
    };
    // Filled area under the curve for legibility at tiny sizes.
    ctx.beginPath();
    ctx.moveTo(0, h);
    for (let i = 0; i < n; i++) ctx.lineTo(i * stepX, yOf(values[i]));
    ctx.lineTo((n - 1) * stepX, h);
    ctx.closePath();
    ctx.fillStyle = opts.fill || 'rgba(139,92,246,0.18)';
    ctx.fill();
    // Line on top.
    ctx.beginPath();
    for (let i = 0; i < n; i++) {
        const x = i * stepX, y = yOf(values[i]);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }
    ctx.lineWidth = 1;
    ctx.strokeStyle = opts.color || '#8b5cf6';
    ctx.stroke();
}

// Sum the tracked per-process CPU values in a sample (guards missing cpu{}).
function perfTotalCpu(sample) {
    if (!sample || !sample.cpu) return null;
    let total = 0, seen = false;
    for (const k of PERF_CPU_KEYS) {
        const v = sample.cpu[k];
        if (typeof v === 'number' && !isNaN(v)) { total += v; seen = true; }
    }
    return seen ? total : null;
}

function perfSetToggleBtn(btn, label, on) {
    if (!btn) return;
    btn.textContent = label + ': ' + (on ? 'ON' : 'OFF');
    btn.classList.toggle('perf-tgl-on', !!on);
}

function perfRender(data) {
    const now = (data && data.now) || {};
    const samples = (data && data.samples) || [];
    const controls = (data && data.controls) || {};

    // --- Health dot + one-line summary ---
    const dot = document.getElementById('perf-health-dot');
    if (dot) {
        dot.className = 'yt-health-dot';
        if (now.health === 'green') dot.classList.add('yt-dot-ok');
        else if (now.health === 'amber') dot.classList.add('yt-dot-warn');
        else if (now.health === 'red') dot.classList.add('yt-dot-error');
    }
    const gpuBusy = now.gpu ? now.gpu.busy_pct : null;
    // Only surface a drop rate when the drops are meaningful (a CDG source over-
    // drives a 60Hz display, so its vo-drops are benign decimation, not skips).
    const meaningful = now.drops_meaningful !== false;
    const dropsPerS = (now.drops_delta && meaningful) ? now.drops_delta.vo : null;
    const summaryParts = [];
    if (gpuBusy !== null && gpuBusy !== undefined) summaryParts.push('GPU ' + perfFmt(gpuBusy, 0) + '%');
    if (now.render_fps !== null && now.render_fps !== undefined) summaryParts.push(perfFmt(now.render_fps, 1) + 'fps');
    if (dropsPerS) summaryParts.push(perfFmt(dropsPerS, 0) + ' drops/s');
    if (now.temp_c !== null && now.temp_c !== undefined) summaryParts.push(perfFmt(now.temp_c, 0) + '°C');
    const summaryEl = document.getElementById('perf-summary');
    if (summaryEl) summaryEl.textContent = summaryParts.length ? summaryParts.join(' · ') : 'idle';

    // --- Current readouts ---
    const engineEl = document.getElementById('perf-engine');
    if (engineEl) {
        if (!now.engine) {
            engineEl.textContent = 'idle';
        } else {
            const hw = (now.video && now.video.hwdec) ? now.video.hwdec : 'sw';
            let txt = now.engine + ' · ' + hw;
            if (now.video && now.video.codec) {
                txt += ' · ' + now.video.codec;
                if (now.video.w && now.video.h) txt += ' ' + now.video.w + '×' + now.video.h;
            }
            engineEl.textContent = txt;
        }
    }

    const rf = document.getElementById('perf-render-fps');
    if (rf) {
        // Compare against the DISPLAY-capped target, not the raw container fps
        // (a CDG track declares ~300 container fps but can only show ~60).
        const target = (typeof now.fps_target === 'number') ? now.fps_target : null;
        const cfps = (now.video && now.video.container_fps) ? now.video.container_fps : null;
        let txt = perfFmt(now.render_fps, 1) + ' / ' + perfFmt(target, 0) + ' fps';
        if (cfps && target && cfps > target + 1) txt += ' (' + perfFmt(cfps, 0) + ' container)';
        rf.textContent = txt;
        const low = (typeof now.render_fps === 'number' && typeof target === 'number' && target > 0 && now.render_fps < 0.92 * target);
        rf.classList.toggle('perf-v-warn', !!(now.playing && low));
    }

    const dropsEl = document.getElementById('perf-drops');
    if (dropsEl) {
        const d = now.drops || {};
        const dd = now.drops_delta || {};
        const parts = [
            'vo ' + perfFmt(d.vo, 0) + ' (+' + perfFmt(dd.vo, 0) + '/s)',
            'dec ' + perfFmt(d.decoder, 0),
            'del ' + perfFmt(d.delayed, 0)
        ];
        if (d.vlc_lost !== null && d.vlc_lost !== undefined) parts.push('lost ' + perfFmt(d.vlc_lost, 0));
        let txt = parts.join(' · ');
        if (now.playing && now.drops_meaningful === false) txt += '  (benign — source over-drives display)';
        dropsEl.textContent = txt;
        // Warn only on REAL drops: meaningful vo-drops, or any decoder drop.
        const realDrop = (now.drops_meaningful !== false && typeof dd.vo === 'number' && dd.vo > 0)
                       || (typeof dd.decoder === 'number' && dd.decoder > 0);
        dropsEl.classList.toggle('perf-v-warn', !!realDrop);
    }

    const gpuEl = document.getElementById('perf-gpu');
    if (gpuEl) {
        const g = now.gpu || {};
        let txt = perfFmt(g.busy_pct, 0) + '% · ' + perfFmt(g.act_mhz, 0) + '/' + perfFmt(g.max_mhz, 0) + ' MHz';
        if (g.pinned) txt += ' · pinned';
        gpuEl.textContent = txt;
        // Highlight when clocks are throttled (act<max) while the GPU is busy.
        const throttled = (typeof g.act_mhz === 'number' && typeof g.max_mhz === 'number' &&
                           g.act_mhz < g.max_mhz && typeof g.busy_pct === 'number' && g.busy_pct >= 80);
        gpuEl.classList.toggle('perf-v-warn', !!throttled);
    }

    const ovEl = document.getElementById('perf-overlay');
    if (ovEl) {
        if (now.overlay) {
            ovEl.textContent = perfFmt(now.overlay.fps, 1) + ' fps · ' + perfFmt(now.overlay.raster_ms, 1) + ' ms' +
                (now.overlay.active ? '' : ' · inactive');
        } else {
            ovEl.textContent = 'off';
        }
    }

    const vncEl = document.getElementById('perf-vnc');
    if (vncEl) vncEl.textContent = now.vnc_connected ? 'connected' : 'not connected';

    const tempEl = document.getElementById('perf-temp');
    if (tempEl) tempEl.textContent = (now.temp_c === null || now.temp_c === undefined) ? '—' : perfFmt(now.temp_c, 0) + '°C';

    const latEl = document.getElementById('perf-latency');
    if (latEl) latEl.textContent = (now.status_latency_ms === null || now.status_latency_ms === undefined) ? '—' : perfFmt(now.status_latency_ms, 0) + ' ms';

    // --- Per-process CPU rows ---
    const cpuList = document.getElementById('perf-cpu-list');
    if (cpuList) {
        const cpu = now.cpu || {};
        const rows = [];
        for (const k of PERF_CPU_KEYS) {
            const v = cpu[k];
            if (v === null || v === undefined) continue;
            const pct = (typeof v === 'number') ? v : 0;
            const barW = Math.max(0, Math.min(100, pct));
            rows.push(
                '<div class="perf-cpu-row">' +
                    '<span class="perf-cpu-name">' + (PERF_CPU_LABELS[k] || k) + '</span>' +
                    '<span class="perf-cpu-bar"><span class="perf-cpu-fill" style="width:' + barW + '%"></span></span>' +
                    '<span class="perf-cpu-pct">' + perfFmt(pct, 0) + '%</span>' +
                '</div>'
            );
        }
        cpuList.innerHTML = rows.join('') || '<div class="perf-cpu-row perf-cpu-empty">no data</div>';
    }

    // --- Sparklines (last ~5 min) ---
    perfDrawSparkline(document.getElementById('perf-spark-drops'),
        samples.map(s => (s.drops_delta && typeof s.drops_delta.vo === 'number') ? s.drops_delta.vo : 0),
        { color: '#ef4444', fill: 'rgba(239,68,68,0.18)' });
    perfDrawSparkline(document.getElementById('perf-spark-gpu'),
        samples.map(s => (s.gpu && typeof s.gpu.busy_pct === 'number') ? s.gpu.busy_pct : 0),
        { color: '#8b5cf6', fill: 'rgba(139,92,246,0.18)', max: 100 });
    perfDrawSparkline(document.getElementById('perf-spark-cpu'),
        samples.map(s => { const t = perfTotalCpu(s); return t === null ? 0 : t; }),
        { color: '#22c55e', fill: 'rgba(34,197,94,0.18)' });
    const sdVal = document.getElementById('perf-spark-drops-val');
    if (sdVal) sdVal.textContent = (dropsPerS === null || dropsPerS === undefined) ? '—' : perfFmt(dropsPerS, 0) + '/s';
    const sgVal = document.getElementById('perf-spark-gpu-val');
    if (sgVal) sgVal.textContent = (gpuBusy === null || gpuBusy === undefined) ? '—' : perfFmt(gpuBusy, 0) + '%';
    const scVal = document.getElementById('perf-spark-cpu-val');
    const tot = perfTotalCpu(now);
    if (scVal) scVal.textContent = (tot === null) ? '—' : perfFmt(tot, 0) + '%';

    // --- Toggle button states (reflect controls{}/now) ---
    perfSetToggleBtn(document.getElementById('perf-toggle-overlay'), 'Overlay',
        controls.overlay !== undefined ? controls.overlay : (now.overlay && now.overlay.active));
    perfSetToggleBtn(document.getElementById('perf-toggle-compositor'), 'Compositor', controls.compositor);
    perfSetToggleBtn(document.getElementById('perf-toggle-gpuclock'), 'GPU max-clock',
        controls.gpu_pinned !== undefined ? controls.gpu_pinned : (now.gpu && now.gpu.pinned));
    perfSetToggleBtn(document.getElementById('perf-toggle-vnc'), 'VNC preview', now.vnc_connected);

}

// VNC auto-pause runs off the ALWAYS-ON /status poll (see updateStatus), not the
// perf panel — otherwise it would only work while the panel is open (it's
// collapsed by default). Acts only on playing edges so we don't fight the user.
function perfMaybeAutoPauseVnc(playing) {
    playing = !!playing;
    const enabled = localStorage.getItem('kj-vnc-autopause') !== '0'; // default ON
    if (perfPrevPlaying === null) { perfPrevPlaying = playing; return; } // seed, no action on first sample
    if (enabled && playing && !perfPrevPlaying) {
        // Playback started: pause the preview if the user has it showing.
        if (localStorage.getItem('kj-vnc-hidden') !== '1' && window.disconnectVnc) {
            window.disconnectVnc();
            perfVncAutoPaused = true;
        }
    } else if (enabled && !playing && perfPrevPlaying) {
        // Playback stopped: restore only if WE paused it and the user hasn't
        // manually hidden the preview (respect their explicit Hide).
        if (perfVncAutoPaused && localStorage.getItem('kj-vnc-hidden') !== '1' && window.connectVnc) {
            const pw = localStorage.getItem('kj-vnc-password');
            if (pw) window.connectVnc(pw);
        }
        perfVncAutoPaused = false;
    }
    perfPrevPlaying = playing;
}

let perfFetchInFlight = false;
async function fetchPerfStream() {
    if (perfFetchInFlight) return;   // don't queue overlapping polls if /perf/stream slows
    perfFetchInFlight = true;
    try {
        const resp = await fetch('/perf/stream');
        if (!resp.ok) return;
        const data = await resp.json();
        perfRender(data);
        // While recording, tick the elapsed client-side each poll and refresh the
        // list (sample count) every ~5s.
        if (perfRecActive) {
            perfUpdateRecStatus();
            if ((++perfRecPollTick % 5) === 0) perfRefreshRecordings();
        }
    } catch (e) {
        // Swallow quietly — match fetchSystemStats.
    } finally {
        perfFetchInFlight = false;
    }
}

async function perfToggle(control, btn) {
    // control ∈ overlay | compositor | gpu-clock
    const currentlyOn = btn && btn.classList.contains('perf-tgl-on');
    const want = !currentlyOn;
    if (btn) btn.disabled = true;
    try {
        const resp = await fetch('/perf/toggle/' + control, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ on: want })
        });
        if (resp.ok) {
            const d = await resp.json();
            const label = btn ? btn.textContent.split(':')[0] : control;
            perfSetToggleBtn(btn, label, d.on);
        }
    } catch (e) {
        // Ignore; next poll will re-reflect real state.
    } finally {
        if (btn) btn.disabled = false;
        fetchPerfStream(); // refresh readouts promptly
    }
}

// VNC toggle has no backend — reuse the existing client-side connect/disconnect.
function perfToggleVnc(btn) {
    const on = btn && btn.classList.contains('perf-tgl-on');
    if (on) {
        if (window.disconnectVnc) window.disconnectVnc();
    } else {
        const pw = localStorage.getItem('kj-vnc-password');
        if (pw && window.connectVnc) window.connectVnc(pw);
        else if (typeof showVncPreview === 'function') showVncPreview();
    }
    // A manual VNC action is intentional; drop the auto-pause bookkeeping.
    perfVncAutoPaused = false;
    setTimeout(fetchPerfStream, 300);
}

function perfSetAutoPause(on) {
    localStorage.setItem('kj-vnc-autopause', on ? '1' : '0');
    if (!on) perfVncAutoPaused = false;
}

// --- Perf recording: persist a labeled session to disk for before/after analysis ---
let perfRecActive = false;
let perfRecStartMs = null;
let perfRecLabel = null;
let perfRecPollTick = 0;

async function perfToggleRecord() {
    try {
        if (perfRecActive) {
            await fetch('/perf/record/stop', { method: 'POST' });
        } else {
            const el = document.getElementById('perf-rec-label');
            const label = (el && el.value) ? el.value : 'session';
            await fetch('/perf/record/start', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ label })
            });
        }
    } catch (e) { /* ignore */ }
    perfRefreshRecordings();
}

async function perfRefreshRecordings() {
    try {
        const resp = await fetch('/perf/record/list');
        if (!resp.ok) return;
        const data = await resp.json();
        const st = data.status || {};
        perfRecActive = !!st.recording;
        perfRecStartMs = (perfRecActive && st.started) ? st.started * 1000 : null;
        perfRecLabel = st.label || null;
        const btn = document.getElementById('perf-rec-btn');
        if (btn) {
            btn.innerHTML = perfRecActive ? '&#9632; Stop' : '&#9679; Record';
            btn.classList.toggle('perf-rec-on', perfRecActive);
        }
        perfUpdateRecStatus(st.sample_count);
        perfRenderRecordings(data.recordings || []);
    } catch (e) { /* ignore */ }
}

function perfUpdateRecStatus(count) {
    const s = document.getElementById('perf-rec-status');
    if (!s) return;
    if (perfRecActive) {
        const secs = perfRecStartMs ? Math.round((Date.now() - perfRecStartMs) / 1000) : 0;
        s.textContent = '● recording "' + (perfRecLabel || '') + '" — ' + secs + 's'
            + (typeof count === 'number' ? ' · ' + count + ' samples' : '');
        s.classList.add('perf-rec-live');
    } else {
        s.textContent = '';
        s.classList.remove('perf-rec-live');
    }
}

function perfRenderRecordings(list) {
    const el = document.getElementById('perf-rec-list');
    if (!el) return;
    if (!list.length) { el.innerHTML = '<div class="perf-tgl-note">no recordings yet</div>'; return; }
    el.innerHTML = '';
    list.slice(0, 12).forEach(function (r) {
        const row = document.createElement('div');
        row.className = 'perf-rec-item';
        const kb = r.size ? Math.max(1, Math.round(r.size / 1024)) : 0;
        const name = document.createElement('span');
        name.className = 'perf-rec-name';
        name.textContent = r.label + (r.active ? ' ●' : '');
        const meta = document.createElement('span');
        meta.className = 'perf-tgl-note';
        meta.textContent = kb + ' KB';
        const sum = document.createElement('button');
        sum.className = 'perf-rec-mini';
        sum.textContent = 'summary';
        sum.onclick = function () { perfShowSummary(r.id, row); };
        const dl = document.createElement('a');
        dl.className = 'perf-rec-mini';
        dl.textContent = 'download';
        dl.href = '/perf/record/' + encodeURIComponent(r.id) + '/download';
        row.appendChild(name); row.appendChild(meta); row.appendChild(sum); row.appendChild(dl);
        el.appendChild(row);
    });
}

async function perfShowSummary(id, row) {
    const existing = row.nextElementSibling;
    if (existing && existing.classList.contains('perf-rec-summary')) { existing.remove(); return; }
    try {
        const resp = await fetch('/perf/record/' + encodeURIComponent(id) + '/summary');
        if (!resp.ok) return;
        const s = await resp.json();
        const drops = s.drops || {};
        const fps = s.render_fps || {};
        const gpu = s.gpu_busy || {};
        const benignVo = (drops.vo_total || 0) - (drops.vo_real || 0);
        const box = document.createElement('div');
        box.className = 'perf-rec-summary';
        box.innerHTML =
            '<div>' + (s.duration_s || 0) + 's · ' + (s.samples || 0) + ' samples · '
            + ((s.engines || []).join('/') || '—')
            + (s.hwdec && s.hwdec.length ? ' · hwdec ' + s.hwdec.join('/') : '') + '</div>'
            + '<div>render fps: min ' + perfFmt(fps.min, 1) + ' / avg ' + perfFmt(fps.avg, 1)
            + ' · on-target ' + perfFmt(s.fps_ok_pct, 0) + '%</div>'
            + '<div>real drops: ' + (drops.vo_real || 0) + ' (' + perfFmt(s.drops_real_per_min, 1)
            + '/min) · decoder ' + (drops.decoder || 0) + ' · benign ' + benignVo + '</div>'
            + '<div>GPU avg ' + perfFmt(gpu.avg, 0) + '% / max ' + perfFmt(gpu.max, 0)
            + '% · temp max ' + perfFmt(s.temp_max, 0) + '°C</div>'
            + '<div>health: ' + (s.health ? (s.health.green + 'g / ' + s.health.amber + 'a / ' + s.health.red + 'r') : '—') + '</div>';
        row.after(box);
    } catch (e) { /* ignore */ }
}

function perfStartPolling() {
    if (perfInterval) return;
    perfPrevPlaying = null; // re-seed so re-opening doesn't fire a stale transition
    fetchPerfStream();
    perfInterval = setInterval(fetchPerfStream, 1000);
}

function perfStopPolling() {
    if (perfInterval) { clearInterval(perfInterval); perfInterval = null; }
}

function perfSetOpen(open) {
    const body = document.getElementById('perf-body');
    const caret = document.getElementById('perf-caret');
    const header = document.getElementById('perf-toggle');
    if (body) body.classList.toggle('hidden', !open);
    if (caret) caret.innerHTML = open ? '&#9660;' : '&#9654;'; // ▼ / ▶
    if (header) header.setAttribute('aria-expanded', open ? 'true' : 'false');
    localStorage.setItem('kj-perf-open', open ? '1' : '0');
    if (open) { perfStartPolling(); perfRefreshRecordings(); } else perfStopPolling();
}

function togglePerfPanel() {
    const body = document.getElementById('perf-body');
    const isOpen = body && !body.classList.contains('hidden');
    perfSetOpen(!isOpen);
}

// Init: restore checkbox + open/closed state (collapsed by default).
(function initPerfPanel() {
    const cb = document.getElementById('perf-autopause');
    if (cb) cb.checked = localStorage.getItem('kj-vnc-autopause') !== '0'; // default ON
    perfSetOpen(localStorage.getItem('kj-perf-open') === '1');
})();

// --- Overlays panel collapse (hide/show the overlays list) ---
function toggleOverlaysPanel() {
    const list = document.getElementById('overlay-list');
    const btn = document.getElementById('overlays-collapse-btn');
    if (!list) return;
    const hidden = list.classList.toggle('hidden');
    if (btn) btn.textContent = hidden ? 'Show' : 'Hide';
    localStorage.setItem('kj-overlays-hidden', hidden ? '1' : '0');
}

(function initOverlaysCollapse() {
    const list = document.getElementById('overlay-list');
    const btn = document.getElementById('overlays-collapse-btn');
    if (list && localStorage.getItem('kj-overlays-hidden') === '1') {
        list.classList.add('hidden');
        if (btn) btn.textContent = 'Show';
    }
})();

// Move the Performance section to the top of the System column so playback /
// GPU / CPU info sits high on screen (reparent it just under the System <h2>).
(function movePerfToTop() {
    const perf = document.getElementById('perf-section');
    const sys = perf ? perf.closest('.system-controls') : null;
    if (!perf || !sys) return;
    const h2 = sys.querySelector('h2');
    if (h2 && h2.nextSibling) sys.insertBefore(perf, h2.nextSibling);
    else sys.insertBefore(perf, sys.firstChild);
})();

// --- Rotation (SQLite primary) ---

let rotationData = [];
// Tonight's Done/Left entries (rotation order) — only fetched while the KJ has
// the header "Done" toggle on. Mutation responses carry just the live queue, so
// a render that isn't fed by fetchRotation schedules a quick refetch to pick up
// whatever just moved in/out of Done.
let rotationDoneData = [];
let _rotationDoneFresh = false;
let _rotationDoneRefreshTimer = null;
let singerStatsData = [];
// Map of rotation entry id (as string) → {status, progress, file_path}, mirroring
// download_queue items that are linked to rotation entries. Refreshed by the
// status poll. Used to reconcile stale entry.download_status when the worker or
// user action has already removed/errored the underlying queue item.
let lastRotationDownloads = {};

// Compute the *effective* download_status for a rotation entry, reconciling
// the rotation row's stored status against the live download queue. This
// protects the UI from stale 'queued'/'downloading' rows whose backing queue
// item has vanished or errored — without it the row's action buttons stay
// hidden forever, blocking cancel/retry.
function effectiveDownloadStatus(entry) {
    const stored = entry.download_status;
    if (!stored || stored === 'complete' || stored === 'failed') return stored;
    // stored is 'queued' or 'downloading' — live queue is the source of truth.
    const dl = lastRotationDownloads[String(entry.id)];
    if (!dl) return 'failed';  // Queue item gone (cancelled/dismissed)
    switch (dl.status) {
        case 'queued':      return 'queued';
        case 'downloading': return 'downloading';
        case 'error':       return 'failed';
        case 'completed':   return 'complete';
        default:            return stored;
    }
}

// Shallow compare two rotation_downloads snapshots by entry id + status, to
// detect transitions that warrant a rotation refetch (progress %, ignored).
function rotationDownloadsDiffer(a, b) {
    const aKeys = Object.keys(a || {});
    const bKeys = Object.keys(b || {});
    if (aKeys.length !== bKeys.length) return true;
    for (const k of aKeys) {
        if (!(k in b)) return true;
        if ((a[k] && a[k].status) !== (b[k] && b[k].status)) return true;
    }
    return false;
}

async function fetchRotation() {
    try {
        const response = await fetch(rotationShowDone() ? '/rotation?include_done=1' : '/rotation');
        if (!response.ok) {
            if (response.status === 503) {
                const panel = document.querySelector('.rotation-panel');
                if (panel) panel.style.display = 'none';
                return;
            }
            throw new Error('Failed to fetch rotation');
        }
        const data = await response.json();
        rotationData = data.entries || [];
        rotationDoneData = data.done_entries || [];
        _rotationDoneFresh = true;
        try { renderRotation(rotationData); } finally { _rotationDoneFresh = false; }
        if (data.singer_stats) { renderSingerStats(data.singer_stats); }
        rotationHistory.updateButtons(data.history);
    } catch (e) {
        const list = document.getElementById('rotation-list');
        if (list) list.innerHTML = '<div class="rotation-empty">Could not load rotation</div>';
    }
}

// Compact "time since last sang" for the rotation pill, e.g. "0m", "22m",
// "1h5m", "2h". Input is whole minutes (computed server-side).
function formatMinsAgo(mins) {
    const m = Math.max(0, Math.round(mins));
    if (m < 60) return m + 'm';
    const h = Math.floor(m / 60);
    const rem = m % 60;
    return rem ? (h + 'h' + rem + 'm') : (h + 'h');
}

// Colour tier for the sing-count pill. More songs sung = happier singer, so
// green = good: <2 sung = red (barely/never sung), 2–4 = yellow, ≥5 = green.
function singCountClass(sung) {
    if (sung < 2) return 'pill-bad';
    if (sung < 5) return 'pill-warn';
    return 'pill-good';
}

// Colour tier for the wait-time pill. Longer since they last sang (or since a
// new singer joined) = less happy: ≤20m = green, 21–45m = yellow, >45m or
// unknown (∞) = red.
function waitClass(mins) {
    if (mins == null || mins > 45) return 'pill-bad';
    if (mins > 20) return 'pill-warn';
    return 'pill-good';
}

// Verbose form for tooltips, e.g. "22 minutes", "1 hour 5 minutes".
function formatMinsAgoLong(mins) {
    const m = Math.max(0, Math.round(mins));
    if (m < 1) return 'less than a minute';
    const h = Math.floor(m / 60);
    const rem = m % 60;
    const parts = [];
    if (h) parts.push(h + (h === 1 ? ' hour' : ' hours'));
    if (rem) parts.push(rem + (rem === 1 ? ' minute' : ' minutes'));
    return parts.join(' ');
}

// Singer-cancelled rows are shown briefly (a red pulse) then auto-removed so the
// KJ never has to click Dismiss. Each cancelled row gets a one-shot countdown
// timer on first appearance; removal fires a fixed delay later regardless of the
// (up-to-10s) rotation poll cadence, then a short leave animation + server delete.
const CANCELLED_AUTO_REMOVE_MS = 4000;   // pulse window before the row leaves
const CANCELLED_LEAVE_MS = 450;          // fade/collapse animation duration
const cancelledTimers = new Map();       // entry id -> pending countdown timeout handle
const cancelledDismissing = new Set();   // entry ids already leaving / being deleted

// Arm the auto-remove countdown for a freshly-rendered cancelled row. Idempotent
// across the poll re-renders: one timer per entry until it leaves or is restored.
function maybeAutoRemoveCancelled(entry, row) {
    const id = entry.id;
    if (cancelledDismissing.has(id)) {
        // Mid-flight: a poll re-rendered the list before the delete landed. Keep
        // the fresh node in its leaving state rather than resetting the animation.
        row.classList.add('rotation-cancelled-leaving');
        return;
    }
    if (!cancelledTimers.has(id)) {
        cancelledTimers.set(id, setTimeout(() => beginCancelledLeave(id), CANCELLED_AUTO_REMOVE_MS));
    }
}

// Countdown elapsed: play the leave animation on the live row (the DOM node has
// likely been rebuilt by polls since we armed the timer, so re-query by id) then
// delete server-side. The leave class also blocks re-renders during the fade.
function beginCancelledLeave(id) {
    cancelledTimers.delete(id);
    if (cancelledDismissing.has(id)) return;
    // Bail if it's no longer cancelled (the KJ restored it to Waiting in time).
    const current = (rotationData || []).find(e => e.id === id);
    if (!current || (current.status || '').toLowerCase() !== 'cancelled') return;

    cancelledDismissing.add(id);
    const liveRow = document.querySelector(`.rotation-entry[data-entry-id="${id}"]`);
    if (liveRow) liveRow.classList.add('rotation-cancelled-leaving');
    setTimeout(() => autoRemoveCancelledEntry(id), CANCELLED_LEAVE_MS);
}

async function autoRemoveCancelledEntry(entryId) {
    try {
        const response = await fetch('/rotation/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: entryId })
        });
        const data = await response.json();
        if (response.ok && data.entries) rotationData = data.entries;
        // On failure we leave rotationData as-is; the next poll refreshes it and,
        // if the row is still cancelled, a later render re-schedules the removal.
    } catch (e) {
        // Network blip — same self-healing path as above via the next poll.
    } finally {
        cancelledDismissing.delete(entryId);
        // Clear leave state so the guarded re-render below isn't skipped. If the
        // delete failed the entry is still cancelled in rotationData, and the
        // re-render re-arms a fresh countdown (self-healing retry).
        document.querySelectorAll('.rotation-cancelled-leaving')
            .forEach(el => el.classList.remove('rotation-cancelled-leaving'));
        renderRotation(rotationData);
    }
}

// Social-media photo/video consent marker beside a singer's name. The singer
// chooses on their phone (or the KJ sets it here). No answer = NO consent, but
// unknown gets its own look (📷 with an amber "?" badge, no strike) so it can't be
// mistaken for an explicit no. A per-song override ("not THIS song", from the
// singer's phone or the KJ) wins over the night choice and adds a ♪ badge.
// Click opens a menu: night-wide OK/no, or OK/no for this song only. Rows in the
// Singers panel have no single song, so they pass an entry without an id and get
// just the night-wide choices.
// "private" (KJ only) = they asked to be filmed and sent the clips, not posted. It
// beats every other choice and is spelled out, as it's the KJ's reminder to film.
function photoConsentMarker(entry, singerName) {
    const night = (entry.photo_consent || {})[singerName] || '';
    const songMap = entry.song_consent || {};
    const isPrivate = night === 'private';
    const songVal = isPrivate ? '' : (songMap[singerName] || songMap['*'] || '');
    const consent = songVal || night;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'rotation-photo-consent photo-consent-' + (consent || 'unknown')
        + (songVal ? ' photo-consent-song' : '');
    btn.dataset.consent = consent || 'unknown';
    btn.textContent = '\ud83d\udcf7';   // 📷 ('no' is struck through, 'unknown' gets a ? badge, in CSS)
    if (isPrivate) {
        const label = document.createElement('span');
        label.className = 'photo-consent-label';
        label.textContent = 'Film privately';
        btn.appendChild(label);
    }
    btn.title = isPrivate
        ? 'Film ' + singerName + ' and send them the clips. Do NOT post them (click to change)'
        : songVal
        ? (songVal === 'yes'
            ? singerName + ' is OK with photos/videos of THIS song being posted (song override; click to change)'
            : singerName + ' does NOT want photos/videos of THIS song posted (song override; click to change)')
        : consent === 'yes'
            ? singerName + ' is happy to appear in photos/videos on social media (click to change)'
            : consent === 'no'
                ? singerName + ' does NOT want photos/videos of them posted on social media (click to change)'
                : singerName + ' hasn\u2019t given photo/video consent \u2014 assume NO photos (click if they say yes)';
    btn.setAttribute('aria-label', btn.title);
    btn.onclick = (ev) => {
        ev.stopPropagation();
        openPhotoConsentMenu(btn, entry, singerName, night, isPrivate ? null : songMap[singerName] ? singerName : (songMap['*'] ? '*' : null));
    };
    return btn;
}

function closePhotoConsentMenu() {
    document.querySelectorAll('.photo-consent-menu').forEach(m => m.remove());
    document.removeEventListener('click', closePhotoConsentMenu);
}

function openPhotoConsentMenu(anchor, entry, singerName, night, songKey) {
    closePhotoConsentMenu();
    const menu = document.createElement('div');
    menu.className = 'photo-consent-menu';
    menu.setAttribute('role', 'menu');
    const item = (label, fn, current) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.setAttribute('role', 'menuitem');
        b.textContent = (current ? '\u2713 ' : '') + label;
        b.onclick = (ev) => { ev.stopPropagation(); closePhotoConsentMenu(); fn(); };
        menu.appendChild(b);
    };
    const head = document.createElement('div');
    head.className = 'photo-consent-menu-head';
    head.textContent = singerName;
    menu.appendChild(head);
    item('OK all night', () => setSingerPhotoConsent(singerName, 'yes'), night === 'yes');
    item('No photos all night', () => setSingerPhotoConsent(singerName, 'no'), night === 'no');
    item('Film privately, don\u2019t post', () => setSingerPhotoConsent(singerName, 'private'), night === 'private');
    if (entry.id != null && night !== 'private') {
        const song = (entry.song_consent || {})[singerName] || '';
        item('OK for this song only', () => setEntryMediaConsent(entry.id, singerName, 'yes'), song === 'yes');
        item('Don\u2019t post THIS song', () => setEntryMediaConsent(entry.id, singerName, 'no'), song === 'no');
    }
    if (songKey) {
        item('Clear song override', () => setEntryMediaConsent(entry.id, songKey, null), false);
    }
    document.body.appendChild(menu);
    const r = anchor.getBoundingClientRect();
    menu.style.top = (window.scrollY + r.bottom + 4) + 'px';
    menu.style.left = Math.max(4, Math.min(window.scrollX + r.left,
        window.scrollX + document.documentElement.clientWidth - menu.offsetWidth - 4)) + 'px';
    setTimeout(() => document.addEventListener('click', closePhotoConsentMenu), 0);
}

async function setEntryMediaConsent(entryId, name, consent) {
    showRotationIndicator('spin');
    try {
        const response = await fetch('/rotation/entry/media-consent', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ entry_id: entryId, name, consent }),
        });
        const data = await response.json();
        if (data.entries) { rotationData = data.entries; renderRotation(rotationData); }
        showRotationIndicator(response.ok ? 'success' : 'error');
    } catch (e) {
        showRotationIndicator('error');
    }
}

async function setSingerPhotoConsent(singer, consent) {
    showRotationIndicator('spin');
    try {
        const response = await fetch('/rotation/singer/photo-consent', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ singer, consent }),
        });
        const data = await response.json();
        if (data.entries) { rotationData = data.entries; renderRotation(rotationData); }
        if (data.singer_stats) renderSingerStats(data.singer_stats);
        showRotationIndicator(response.ok ? 'success' : 'error');
    } catch (e) {
        showRotationIndicator('error');
    }
}

// Link a make-it entry's quick (draft) version from the ⚡ QUICK READY badge.
async function useQuickVersion(entry) {
    const who = entry.singer || 'this singer';
    if (!confirm('Link the quick draft version for ' + who + ' now?\n\n'
        + 'It has scrolling lyrics (no word highlighting). The full NOMAD version will replace it '
        + 'automatically if it arrives before they sing.')) return;
    try {
        const resp = await fetch('/rotation/use-quick', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ id: entry.id }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || resp.statusText);
        if (data.entries) { rotationData = data.entries; renderRotation(rotationData); }
        showRotationIndicator('success');
    } catch (err) {
        showRotationIndicator('error');
        alert('Could not link the quick version: ' + err.message);
    }
}

// --- Quick version lyrics (gen found none → KJ searches LRCLIB or pastes) ---

let _qlEntry = null;          // rotation entry the modal is fixing
let _qlVideoDuration = null;  // seconds, of the quick video
let _qlFilePath = null;
const QL_TIMING_TOLERANCE_S = 4;

function quickHasNoLyrics(entry) {
    const q = entry && entry.quick;
    return !!(q && q.lyrics_tier === 'none' && (q.state === 'ready' || q.state === 'chosen'));
}

function _playingNoLyricsEntry() {
    if (!currentPlayingPath || !Array.isArray(rotationData)) return null;
    return rotationData.find(e => e.file_path === currentPlayingPath && quickHasNoLyrics(e)) || null;
}

function updateNoLyricsButton() {
    const btn = document.getElementById('np-no-lyrics-btn');
    if (btn) btn.classList.toggle('hidden', !_playingNoLyricsEntry());
}

function openQuickLyricsForPlaying() {
    const entry = _playingNoLyricsEntry();
    if (entry) openQuickLyricsModal(entry);
}

function _qlFmt(sec) {
    if (sec == null || isNaN(sec)) return '?';
    const s = Math.round(sec);
    return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
}

function _qlStatus(text, kind) {
    const el = document.getElementById('ql-status');
    el.textContent = text || '';
    el.className = 'ql-status' + (kind ? ' ql-status-' + kind : '');
}

function openQuickLyricsModal(entry) {
    _qlEntry = entry;
    _qlVideoDuration = null;
    _qlFilePath = null;
    document.getElementById('ql-intro').textContent =
        'gen couldn’t find lyrics for ' + (entry.song_artist || 'this song')
        + ', so its quick version only says “lyrics unavailable”. Search for lyrics or paste them in, '
        + 'and the box re-renders the video in a few seconds (the audio stays the same).';
    document.getElementById('ql-query').value = '';
    document.getElementById('ql-results').innerHTML = '';
    document.getElementById('ql-text').value = '';
    document.getElementById('ql-timing-note').textContent = '';
    document.getElementById('ql-use-timing').dataset.touched = '';
    document.getElementById('ql-replay-btn').classList.add('hidden');
    document.getElementById('ql-apply-btn').disabled = false;
    document.getElementById('ql-close-btn').textContent = 'Cancel';
    quickLyricsTextChanged();
    _qlStatus('');
    document.getElementById('quick-lyrics-modal').classList.remove('hidden');
    quickLyricsSearch(true);
}

function closeQuickLyricsModal() {
    document.getElementById('quick-lyrics-modal').classList.add('hidden');
    _qlEntry = null;
}

async function quickLyricsSearch(initial) {
    if (!_qlEntry) return;
    const entryId = _qlEntry.id;
    const q = initial ? '' : document.getElementById('ql-query').value.trim();
    const box = document.getElementById('ql-results');
    box.innerHTML = '<div class="ql-empty">Searching LRCLIB…</div>';
    try {
        const resp = await fetch('/rotation/quick-lyrics/search?id=' + encodeURIComponent(entryId)
            + (q ? '&q=' + encodeURIComponent(q) : ''));
        const data = await resp.json();
        if (!_qlEntry || _qlEntry.id !== entryId) return;  // modal closed/reopened meanwhile
        if (!resp.ok) throw new Error(data.error || resp.statusText);
        _qlVideoDuration = data.video_duration;
        _qlFilePath = data.file_path;
        if (initial) document.getElementById('ql-query').value = data.query || '';
        renderQuickLyricsResults(data.results || [], data.error);
    } catch (err) {
        box.innerHTML = '';
        const div = document.createElement('div');
        div.className = 'ql-empty';
        div.textContent = 'Search failed: ' + err.message + ' — you can still paste lyrics below.';
        box.appendChild(div);
    }
}

function renderQuickLyricsResults(results, error) {
    const box = document.getElementById('ql-results');
    box.innerHTML = '';
    if (error || !results.length) {
        const div = document.createElement('div');
        div.className = 'ql-empty';
        div.textContent = error || 'No lyrics found. Try a different search (e.g. just the song title), or paste lyrics below.';
        box.appendChild(div);
        return;
    }
    results.forEach(r => {
        const row = document.createElement('button');
        row.type = 'button';
        row.className = 'ql-result';
        const diff = (r.duration != null && _qlVideoDuration != null) ? Math.abs(r.duration - _qlVideoDuration) : null;
        const head = document.createElement('div');
        head.className = 'ql-result-head';
        head.textContent = (r.artist || '?') + ' — ' + (r.title || '?');
        const meta = document.createElement('div');
        meta.className = 'ql-result-meta';
        let m = (r.synced ? 'Synced' : 'Plain text') + ' · ' + _qlFmt(r.duration);
        if (r.synced && diff != null) {
            m += diff <= QL_TIMING_TOLERANCE_S ? ' (matches this video)' : ' (this video is ' + _qlFmt(_qlVideoDuration) + ')';
        }
        if (r.album && r.album !== r.title) m += ' · ' + r.album;
        meta.textContent = m;
        const prev = document.createElement('div');
        prev.className = 'ql-result-preview';
        prev.textContent = r.preview || '';
        row.append(head, meta, prev);
        row.onclick = () => pickQuickLyricsResult(r, row);
        box.appendChild(row);
    });
}

function pickQuickLyricsResult(r, row) {
    document.querySelectorAll('#ql-results .ql-result').forEach(el => el.classList.remove('ql-result-picked'));
    row.classList.add('ql-result-picked');
    document.getElementById('ql-text').value = r.lyrics || '';
    const diff = (r.duration != null && _qlVideoDuration != null) ? Math.abs(r.duration - _qlVideoDuration) : null;
    quickLyricsTextChanged(r.synced ? (diff != null && diff <= QL_TIMING_TOLERANCE_S) : false, r, diff);
}

// Re-evaluate the timing checkbox for the current text. ``defaultOn`` is
// only passed when a search result was picked.
function quickLyricsTextChanged(defaultOn, picked, diff) {
    const text = document.getElementById('ql-text').value;
    const timed = /\[\d+:\d+(?:\.\d+)?\]/.test(text);
    const cb = document.getElementById('ql-use-timing');
    const note = document.getElementById('ql-timing-note');
    cb.disabled = !timed;
    if (!timed) {
        cb.checked = false;
        note.textContent = text.trim() ? 'No timestamps, so the lyrics will scroll at a steady pace through the song.' : '';
        return;
    }
    if (defaultOn !== undefined) { cb.checked = !!defaultOn; cb.dataset.touched = ''; }
    else if (!picked && cb.dataset.touched !== '1') cb.checked = true;
    if (picked && diff != null && diff > QL_TIMING_TOLERANCE_S) {
        note.textContent = 'This timing is from a ' + _qlFmt(picked.duration) + ' recording but this video is '
            + _qlFmt(_qlVideoDuration) + ', so it’s off by default (it would drift). Tick it if it’s the same performance.';
    } else {
        note.textContent = '';
    }
}

async function quickLyricsApply() {
    if (!_qlEntry) return;
    const text = document.getElementById('ql-text').value.trim();
    if (!text) { _qlStatus('Pick a search result or paste lyrics first.', 'error'); return; }
    const btn = document.getElementById('ql-apply-btn');
    btn.disabled = true;
    _qlStatus('Re-rendering the video…', 'busy');
    const entryId = _qlEntry.id;
    try {
        const resp = await fetch('/rotation/quick-lyrics', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ id: entryId, lyrics: text,
                                   use_timing: document.getElementById('ql-use-timing').checked }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || resp.statusText);
        if (data.entries) { rotationData = data.entries; renderRotation(rotationData); }
        _qlFilePath = data.file_path || _qlFilePath;
        const how = data.lyrics_tier === 'synced' ? 'scrolling in time' : 'scrolling at a steady pace';
        const playing = currentPlayingPath && currentPlayingPath === _qlFilePath;
        _qlStatus('Done — ' + data.line_count + ' lines, ' + how + '.'
            + (playing ? ' It’s playing now: play it again to see the lyrics.' : ''), 'ok');
        document.getElementById('ql-replay-btn').classList.toggle('hidden', !playing);
        document.getElementById('ql-close-btn').textContent = 'Close';
        updateNoLyricsButton();
    } catch (err) {
        _qlStatus('Couldn’t add the lyrics: ' + err.message, 'error');
    } finally {
        btn.disabled = false;
    }
}

async function quickLyricsReplay() {
    const entryId = _qlEntry ? _qlEntry.id : null;
    if (!_qlFilePath) return;
    await playMedia(_qlFilePath, entryId);
    closeQuickLyricsModal();
}

function renderRotation(entries) {
    const list = document.getElementById('rotation-list');
    if (!list) return;

    // Don't re-render while a row is being edited — would destroy the edit inputs.
    // Also hold while the SMS details modal is open: it closes over its row's DOM
    // node for the Resend handoff, and a background poll rebuilding the list would
    // detach that node (Resend would then throw and silently do nothing).
    // Also hold while a cancelled row is playing its leave animation so the poll
    // doesn't rip the node out mid-fade.
    if (document.querySelector('.rotation-editing, .sms-details-modal, .rotation-cancelled-leaving')) return;

    // Cancel any armed auto-remove countdown for entries that are no longer
    // cancelled (e.g. the KJ restored one to Waiting in time) so a later
    // re-cancel starts a fresh window rather than removing it immediately.
    const cancelledIds = new Set(
        entries.filter(e => (e.status || '').toLowerCase() === 'cancelled').map(e => e.id)
    );
    for (const [id, handle] of cancelledTimers) {
        if (!cancelledIds.has(id)) {
            clearTimeout(handle);
            cancelledTimers.delete(id);
        }
    }

    if (rotationShowDone() && !_rotationDoneFresh) scheduleRotationDoneRefresh();

    list.innerHTML = '';
    renderRotationDoneSection(list);

    if (!entries.length) {
        list.insertAdjacentHTML('beforeend', '<div class="rotation-empty">No singers in queue</div>');
        return;
    }

    entries.forEach((entry, idx) => {
        const row = document.createElement('div');
        row.className = 'rotation-entry';
        row.dataset.entryId = entry.id;   // lets async handlers re-find this row after poll re-renders
        const statusLower = (entry.status || '').toLowerCase();
        if (statusLower.includes('singing') || statusLower === 'now singing') {
            row.classList.add('rotation-singing');
        } else if (statusLower.includes('next')) {
            row.classList.add('rotation-next');
        } else if (statusLower.includes('on hold') || statusLower.includes('brb')) {
            row.classList.add('rotation-onhold');
        } else if (statusLower === 'skipped') {
            row.classList.add('rotation-skipped');
        } else if (statusLower === 'cancelled') {
            row.classList.add('rotation-cancelled');
            maybeAutoRemoveCancelled(entry, row);
        }

        // Shift+hover: show edit indicator
        row.addEventListener('mouseenter', (e) => {
            if (e.shiftKey) row.classList.add('rotation-edit-hover');
        });
        row.addEventListener('mouseleave', () => {
            row.classList.remove('rotation-edit-hover');
        });

        // Row click: Shift=edit. Shift-clicking the song text lands the cursor
        // in the song field; shift-clicking a singer name lands it in the
        // singer field. (Deletion is done from the Delete button in edit mode —
        // there is deliberately no click-to-delete gesture.)
        row.addEventListener('click', (e) => {
            // Don't intercept clicks on buttons/inputs or during editing
            if (e.target.closest('button, input') || row.classList.contains('rotation-editing')) return;
            if (e.shiftKey) {
                e.preventDefault();
                const focusTarget = e.target.closest('.rotation-song') ? 'song' : 'singer';
                enterRotationEditMode(row, entry, focusTarget);
            }
        });

        // Drag handle
        const handle = document.createElement('span');
        handle.className = 'rotation-drag-handle';
        handle.textContent = '\u2807';  // ⠇ braille 6-dot grip
        handle.title = 'Drag to reorder this entry in the queue';
        handle.draggable = true;
        handle.addEventListener('dragstart', (e) => {
            row.classList.add('dragging');
            e.dataTransfer.effectAllowed = 'move';
            e.dataTransfer.setData('text/plain', String(idx));
            e.dataTransfer.setDragImage(row, 0, 0);
        });
        handle.addEventListener('dragend', () => {
            row.classList.remove('dragging');
            list.querySelectorAll('.drag-over').forEach(el => el.classList.remove('drag-over'));
        });

        row.addEventListener('dragover', (e) => {
            e.preventDefault();
            e.dataTransfer.dropEffect = 'move';
            list.querySelectorAll('.drag-over').forEach(el => el.classList.remove('drag-over'));
            row.classList.add('drag-over');
        });
        row.addEventListener('dragleave', () => {
            row.classList.remove('drag-over');
        });
        row.addEventListener('drop', (e) => {
            e.preventDefault();
            row.classList.remove('drag-over');
            const fromIdx = parseInt(e.dataTransfer.getData('text/plain'), 10);
            const toIdx = idx;
            if (fromIdx !== toIdx) {
                moveRotationEntry(entries[fromIdx].id, entries[toIdx].position);
            }
        });

        const info = document.createElement('div');
        info.className = 'rotation-info';

        const num = document.createElement('span');
        num.className = 'rotation-num';
        num.textContent = (idx + 1) + '.';

        // Singer name(s)
        let singers_parsed = null;
        if (entry.singers_json) {
            try { singers_parsed = JSON.parse(entry.singers_json); } catch (e) { /* ignore */ }
        }

        const song = document.createElement('span');
        song.className = 'rotation-song rotation-copyable';
        song.textContent = entry.song_artist || '';
        song.title = 'Click to copy \u2022 Shift+click to edit';
        song.onclick = (e) => { if (!e.shiftKey) copyRotationText(song); };

        row.appendChild(handle);
        info.appendChild(num);

        if (singers_parsed && singers_parsed.length > 1) {
            // Multi-singer: individual pills in a width-capped grid of exactly
            // two rows, so a duet/group plus a long title
            // doesn't push the song and badges onto extra lines. Each name
            // stays on the same line as its camera marker.
            const group = document.createElement('span');
            group.className = 'rotation-singers';
            group.title = singers_parsed.join(', ');
            // Fill two rows: 2 singers stack, 3-4 make a 2x2, 5-6 a 3x2...
            group.style.gridTemplateColumns =
                'repeat(' + Math.ceil(singers_parsed.length / 2) + ', minmax(0, max-content))';
            singers_parsed.forEach((s) => {
                const pair = document.createElement('span');
                pair.className = 'rotation-singer-item';
                const sp = document.createElement('span');
                sp.className = 'rotation-singer-pill rotation-copyable';
                sp.textContent = s;
                sp.title = 'Click to copy \u2022 Shift+click to edit';
                sp.onclick = (ev) => { if (!ev.shiftKey) copyRotationText(sp); };
                pair.appendChild(sp);
                pair.appendChild(photoConsentMarker(entry, s));
                group.appendChild(pair);
            });
            info.appendChild(group);
        } else {
            // Single singer or legacy: plain text (unchanged)
            const name = document.createElement('span');
            name.className = 'rotation-name rotation-copyable';
            name.textContent = entry.singer;
            name.title = 'Click to copy \u2022 Shift+click to edit';
            name.onclick = (ev) => { if (!ev.shiftKey) copyRotationText(name); };
            info.appendChild(name);
            info.appendChild(photoConsentMarker(entry, entry.singer));
        }
        // Two compact "singer happiness" pills. Colours consistently mean
        // green = good / red = bad from the SINGER's perspective (how content
        // they're likely feeling) \u2014 NOT KJ prioritisation. Pill 1 = how many
        // songs they've sung; pill 2 = how long they've been waiting.
        const sung = entry.songs_sung || 0;
        // Extra-loud flag when someone hasn't sung at all yet tonight (0\u00d7):
        // a warning icon to the left of the count pill so the KJ can spot
        // never-sung singers at a glance.
        if (sung === 0) {
            const notYet = document.createElement('span');
            notYet.className = 'rotation-notsung-warn';
            notYet.textContent = '\u26a0\ufe0f';
            notYet.title = 'Hasn\u2019t sung yet tonight';
            info.appendChild(notYet);
        }
        const countPill = document.createElement('span');
        countPill.className = 'rotation-pill ' + singCountClass(sung);
        countPill.textContent = '\u00d7' + sung;
        countPill.title = (sung === 0 ? 'Hasn\u2019t sung yet tonight'
            : (sung === 1 ? '1 song' : sung + ' songs') + ' sung tonight');
        info.appendChild(countPill);

        const waitPill = document.createElement('span');
        const wait = entry.wait_minutes;
        waitPill.className = 'rotation-pill ' + waitClass(wait);
        if (wait == null) {
            waitPill.textContent = '\u221e';   // no timing info yet
            waitPill.title = 'No timing info yet';
        } else {
            waitPill.textContent = formatMinsAgo(wait);
            waitPill.title = (sung > 0
                ? 'Last sang ' + formatMinsAgoLong(wait) + ' ago'
                : 'Waiting ' + formatMinsAgoLong(wait) + ' \u2014 hasn\u2019t sung yet');
        }
        info.appendChild(waitPill);
        if (entry.paid) {
            const heart = document.createElement('span');
            heart.className = 'rotation-paid-heart';
            heart.textContent = ' ♥';
            heart.title = 'This singer tipped tonight \u2014 paid priority';
            info.appendChild(heart);
        }
        if (entry.priority_bias > 0 || entry.priority_bias < 0) {
            const up = entry.priority_bias > 0;
            const badge = document.createElement('span');
            badge.className = 'rotation-priority-badge ' + (up ? 'up' : 'down');
            badge.textContent = up ? ' \u2b06' : ' \u2b07';
            badge.title = up
                ? 'Bumped up in Auto Order'
                : 'Bumped down in Auto Order';
            info.appendChild(badge);
        }
        if (entry.song_artist) info.appendChild(song);

        // Tier-2 render-verification flag: the linked file passed the inline
        // gate but the active renderer couldn't actually render its video.
        // Glanceable ⚠️ next to the song; click for the full reason.
        if (entry.playability_warning) {
            const warn = document.createElement('span');
            warn.className = 'rotation-playability-warning';
            warn.textContent = '⚠';
            warn.title = 'May not play: ' + entry.playability_warning;
            warn.onclick = (ev) => {
                ev.stopPropagation();
                showPlayabilityToast('⚠ This linked file may not play — ' + entry.playability_warning);
            };
            info.appendChild(warn);
        }

        // Variant flag: the linked YouTube video's own title says it's a
        // parody / shortened / live… version the song text didn't ask for.
        const versionWarning = parseVersionWarning(entry);
        if (versionWarning) info.appendChild(buildVersionWarningChip(entry, versionWarning));

        if (entry.duration) {
            const dur = document.createElement('span');
            dur.className = 'rotation-duration';
            const mins = Math.floor(entry.duration / 60);
            const secs = entry.duration % 60;
            dur.textContent = mins + ':' + String(secs).padStart(2, '0');
            info.appendChild(dur);
        }

        if (entry.estimated_time) {
            const est = document.createElement('span');
            est.className = 'rotation-estimate';
            est.textContent = '~' + entry.estimated_time;
            est.title = 'Estimated time this singer will perform (based on songs ahead in queue)';
            info.appendChild(est);
        }

        const badge = document.createElement('span');
        badge.className = 'rotation-badge';
        if (statusLower.includes('singing') || statusLower === 'now singing') {
            badge.textContent = 'NOW';
            badge.classList.add('badge-now');
            badge.title = 'Currently singing';
        } else if (statusLower.includes('next')) {
            badge.textContent = 'NEXT';
            badge.classList.add('badge-next');
            badge.title = 'Up next \u2014 get ready!';
        } else if (statusLower === 'waiting') {
            badge.textContent = 'WAITING';
            badge.classList.add('badge-waiting');
            badge.title = 'Waiting in queue';
        } else if (statusLower.includes('being made')) {
            badge.textContent = 'MAKING';
            badge.classList.add('badge-wip');
            badge.title = 'Karaoke video being generated';
        } else if (statusLower.includes('on hold') || statusLower.includes('brb')) {
            badge.textContent = 'BRB';
            badge.classList.add('badge-onhold');
            badge.title = 'Singer stepped away \u2014 will be skipped until they return';
        } else if (statusLower === 'skipped') {
            badge.textContent = 'SKIP';
            badge.classList.add('badge-skipped');
            badge.title = 'Skipped this round';
        } else if (statusLower === 'cancelled') {
            badge.textContent = 'CANCELLED';
            badge.classList.add('badge-cancelled');
            badge.title = 'Cancelled by the singer — removing automatically; set Waiting to restore';
        }
        if (badge.textContent) info.appendChild(badge);

        // Preparation status badge
        const prepBadge = document.createElement('span');
        prepBadge.className = 'rotation-prep-badge';
        const effDlStatus = effectiveDownloadStatus(entry);
        const quick = entry.quick || null;
        if (entry.file_path && quick && quick.state === 'chosen') {
            prepBadge.textContent = '\u26A1 QUICK';
            prepBadge.classList.add('prep-quick');
            prepBadge.title = 'Quick draft version linked (scrolling lyrics, no word highlighting). '
                + 'The full NOMAD version replaces it automatically if it arrives before they sing.';
        } else if (entry.file_path) {
            prepBadge.textContent = 'READY';
            prepBadge.classList.add('prep-ready');
            prepBadge.title = 'Song file linked and ready to play';
        } else if (effDlStatus === 'queued' || effDlStatus === 'downloading') {
            // Pull source detail from the in-flight queue snapshot so the KJ
            // can tell at a glance whether this is hitting the fast GCS
            // community mirror or slower Drive/YouTube. Falls back to
            // entry.download_source when the live snapshot is missing.
            const dl = lastRotationDownloads[String(entry.id)] || {};
            const source = dl.source || entry.download_source;
            const detail = dl.source_detail;
            const prefix = effDlStatus === 'queued' ? 'QUEUED ' : '';
            let label, cls, title;
            if (source === 'divebar' && detail === 'gcs') {
                label = 'GCS DL'; cls = 'prep-downloading-gcs';
                title = 'Downloading from the GCS community mirror (fast)';
            } else if (source === 'divebar' && detail === 'drive') {
                label = 'DRIVE DL'; cls = 'prep-downloading-drive';
                title = 'Downloading from Google Drive (slower \u2014 no GCS mirror yet)';
            } else if (source === 'youtube') {
                label = 'YT DL'; cls = 'prep-downloading-orange';
                title = 'Downloading from YouTube via yt-dlp';
            } else {
                // Divebar pre-classification (rotation entry from before this
                // change) or unknown source \u2014 generic green badge.
                label = 'DOWNLOADING'; cls = 'prep-downloading-green';
                title = 'Song is downloading from ' + (source || 'source') + ' \u2014 will be ready soon';
            }
            prepBadge.textContent = prefix + label;
            prepBadge.classList.add(cls);
            prepBadge.title = title;
        } else if (effDlStatus === 'failed') {
            prepBadge.textContent = 'FAILED';
            prepBadge.classList.add('prep-failed');
            prepBadge.title = 'Download failed \u2014 click the link button to try again';
        } else if (entry.url_fallback) {
            prepBadge.textContent = 'URL';
            prepBadge.classList.add('prep-url');
            prepBadge.title = 'Will play via browser mode (no local file)';
        } else if (entry.gen_status === 'processing') {
            prepBadge.textContent = 'MAKING';
            prepBadge.classList.add('prep-making');
            prepBadge.title = 'Custom karaoke video being generated \u2014 check back soon';
        } else if (entry.gen_status === 'awaiting_review') {
            prepBadge.textContent = 'NEEDS REVIEW';
            prepBadge.classList.add('prep-review');
            prepBadge.style.cursor = 'pointer';
            prepBadge.title = 'Click to review lyrics';
            prepBadge.onclick = (e) => {
                e.stopPropagation();
                window.open('https://gen.nomadkaraoke.com/app/jobs#/' + entry.gen_job_id + '/review', '_blank');
            };
        } else if (entry.gen_status === 'in_review' || entry.gen_status === 'host_review') {
            // Lyrics review already opened — by the singer (in_review) or by
            // the KJ (host_review). Still clickable: either can finish it.
            prepBadge.textContent = 'IN REVIEW';
            prepBadge.classList.add('prep-review');
            prepBadge.style.cursor = 'pointer';
            prepBadge.title = entry.gen_status === 'host_review'
                ? 'You started the lyrics review \u2014 click to continue'
                : 'The singer is reviewing the lyrics \u2014 click to open the review';
            prepBadge.onclick = (e) => {
                e.stopPropagation();
                window.open('https://gen.nomadkaraoke.com/app/jobs#/' + entry.gen_job_id + '/review', '_blank');
            };
        } else if (entry.gen_status === 'needs_input') {
            prepBadge.textContent = 'NEEDS INPUT';
            prepBadge.classList.add('prep-review');
            prepBadge.style.cursor = 'pointer';
            prepBadge.title = 'Gen needs a decision (audio pick / trim) \u2014 click to open the job';
            prepBadge.onclick = (e) => {
                e.stopPropagation();
                window.open('https://gen.nomadkaraoke.com/app/jobs#/' + entry.gen_job_id, '_blank');
            };
        } else if (entry.gen_status === 'rendering') {
            prepBadge.textContent = 'RENDERING';
            prepBadge.classList.add('prep-rendering');
            prepBadge.title = 'Karaoke video rendering \u2014 almost ready';
        } else if (entry.gen_status === 'syncing') {
            prepBadge.textContent = 'SYNCING';
            prepBadge.classList.add('prep-rendering');
            prepBadge.title = 'Video finished \u2014 waiting for master-sync to pull the NOMAD master onto the box (auto-links + moves to Waiting)';
        } else {
            prepBadge.textContent = 'UNLINKED';
            prepBadge.classList.add('prep-unlinked');
            prepBadge.title = 'No song file linked \u2014 use the link button to search and attach a song';
        }
        info.appendChild(prepBadge);
        if (quickHasNoLyrics(entry)) {
            // gen found no lyrics for the quick draft — it would only show
            // "(lyrics unavailable)". Let the KJ search or paste some in.
            const lyrBtn = document.createElement('button');
            lyrBtn.type = 'button';
            lyrBtn.className = 'rotation-prep-badge prep-quick-nolyrics';
            lyrBtn.textContent = '\u26A0 NO LYRICS';
            lyrBtn.title = 'gen couldn\u2019t find lyrics for this quick version, so the screen only says '
                + '\u201Clyrics unavailable\u201D. Click to search for lyrics or paste them in.';
            lyrBtn.onclick = (e) => { e.stopPropagation(); openQuickLyricsModal(entry); };
            info.appendChild(lyrBtn);
        }
        if (!entry.file_path && quick && quick.state === 'ready') {
            // gen's quick draft is on the box — the KJ can put it in now
            // (the singer is offered the same choice on their phone).
            const quickBadge = document.createElement('button');
            quickBadge.type = 'button';
            quickBadge.className = 'rotation-prep-badge prep-quick prep-quick-ready';
            quickBadge.textContent = '\u26A1 QUICK READY';
            quickBadge.title = 'A quick draft version (scrolling lyrics) is ready \u2014 click to link it now. '
                + 'The full version still replaces it automatically if it lands before they sing.';
            quickBadge.style.cursor = 'pointer';
            quickBadge.onclick = (e) => {
                e.stopPropagation();
                useQuickVersion(entry);
            };
            info.appendChild(quickBadge);
        }

        const actions = document.createElement('div');
        actions.className = 'rotation-actions';

        if (entry.file_path) {
            // Preview (pink) — audition the linked file in the browser without
            // touching the live player. Sits to the left of the green play btn.
            const previewBtn = document.createElement('button');
            previewBtn.className = 'rotation-btn rotation-btn-preview';
            previewBtn.textContent = String.fromCharCode(0x25B6);  // ▶
            previewBtn.title = 'Preview this song in the browser (does not affect the live screen)';
            previewBtn.onclick = (e) => {
                e.stopPropagation();
                openPreview({ source: 'local', file_path: entry.file_path, title: entry.song_artist || entry.singer });
            };
            actions.appendChild(previewBtn);

            const playBtn = document.createElement('button');
            playBtn.className = 'rotation-btn rotation-btn-play';
            playBtn.textContent = '\u25B6';  // ▶
            playBtn.title = 'Play this song';
            playBtn.onclick = () => playAndAdvanceRotation(entry, idx, entries);
            actions.appendChild(playBtn);
        } else if (entry.url_fallback) {
            const playBtn = document.createElement('button');
            playBtn.className = 'rotation-btn rotation-btn-play';
            playBtn.textContent = '\u25B6';  // ▶
            playBtn.title = 'Play via browser mode';
            playBtn.onclick = () => { enableBrowserMode(entry.url_fallback); advanceRotationStatus(entry, idx, entries); };
            actions.appendChild(playBtn);
        } else if (effDlStatus !== 'queued' && effDlStatus !== 'downloading') {
            // No playable source and no in-flight download — offer link.
            // Covers the stale-'complete' case after unlinking a prior
            // successful download (download_status lingers on the row).
            const linkBtn = document.createElement('button');
            linkBtn.className = 'rotation-btn rotation-btn-link';
            linkBtn.textContent = '\uD83D\uDD17';  // 🔗
            linkBtn.title = effDlStatus === 'failed'
                ? 'Download failed \u2014 search again and link a different file'
                : 'Search for a matching song file and link it to this entry';
            linkBtn.onclick = () => openLinkSearch(entry.id, entry.song_artist);
            actions.appendChild(linkBtn);
        } else if (effDlStatus === 'queued' && entry.download_id) {
            // Cancel button for queued-but-not-yet-active downloads. Can't
            // cancel 'downloading' — worker has the file open. The backend
            // will clear the rotation entry's download fields after cancel.
            const cancelBtn = document.createElement('button');
            cancelBtn.className = 'rotation-btn rotation-btn-cancel';
            cancelBtn.textContent = '\u2715';  // ✕
            cancelBtn.title = 'Cancel this queued download';
            cancelBtn.onclick = async () => {
                try {
                    await apiCall('/download/cancel', { id: entry.download_id });
                    await fetchRotation();
                } catch (e) { showRotationIndicator('error'); }
            };
            actions.appendChild(cancelBtn);
        } else if (effDlStatus === 'queued' || effDlStatus === 'downloading') {
            // In-flight download with no cancel handle (active download, or a
            // queued one whose download_id hasn't been recorded yet). Render a
            // disabled placeholder so the primary-action slot stays occupied
            // and every button that follows keeps a stable position.
            const dlBtn = document.createElement('button');
            dlBtn.className = 'rotation-btn rotation-btn-play';
            dlBtn.textContent = '\u23f3';  // \u23f3
            dlBtn.disabled = true;
            dlBtn.title = effDlStatus === 'downloading' ? 'Downloading\u2026' : 'Queued for download\u2026';
            actions.appendChild(dlBtn);
        }

        // No row "Singing"/"Next" buttons: Andrew never used them (Play sets
        // Now Singing) and they're both in the "\u2026" status menu.
        const doneBtn = document.createElement('button');
        doneBtn.className = 'rotation-btn rotation-btn-done';
        doneBtn.textContent = 'Done';
        doneBtn.title = 'Song finished \u2014 mark as done and credit the singer';
        doneBtn.onclick = () => updateRotationStatus(entry.id, 'Done');
        actions.appendChild(doneBtn);

        // "..." more status options
        const moreBtn = document.createElement('button');
        moreBtn.className = 'rotation-btn rotation-btn-more';
        moreBtn.textContent = '\u2026';
        moreBtn.title = 'More status options';
        moreBtn.onclick = (e) => {
            e.stopPropagation();
            document.querySelectorAll('.rotation-dropdown').forEach(d => d.remove());
            const dropdown = document.createElement('div');
            dropdown.className = 'rotation-dropdown';
            const allStatuses = ['Now Singing', 'Up Next', 'Waiting', 'Done', 'Being Made (!)', 'On Hold (BRB)', 'Skipped'];
            allStatuses.forEach(s => {
                const item = document.createElement('button');
                item.className = 'rotation-dropdown-item';
                item.textContent = s;
                item.onclick = (ev) => {
                    ev.stopPropagation();
                    dropdown.remove();
                    updateRotationStatus(entry.id, s);
                };
                dropdown.appendChild(item);
            });
            // Add Unlink option if entry has a linked file
            if (entry.file_path || entry.url_fallback) {
                const sep = document.createElement('div');
                sep.className = 'rotation-dropdown-sep';
                dropdown.appendChild(sep);
                const unlinkItem = document.createElement('button');
                unlinkItem.className = 'rotation-dropdown-item rotation-dropdown-item-danger';
                unlinkItem.textContent = 'Unlink Song';
                unlinkItem.onclick = async (ev) => {
                    ev.stopPropagation();
                    dropdown.remove();
                    try {
                        const resp = await fetch('/rotation/unlink', {
                            method: 'POST',
                            headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({ id: entry.id }),
                        });
                        const data = await resp.json();
                        if (data.entries) { rotationData = data.entries; renderRotation(rotationData); }
                        showRotationIndicator('success');
                    } catch (err) {
                        showRotationIndicator('error');
                    }
                };
                dropdown.appendChild(unlinkItem);
            }
            // Add paid toggle
            const paidSep = document.createElement('div');
            paidSep.className = 'rotation-dropdown-sep';
            dropdown.appendChild(paidSep);
            const paidItem = document.createElement('button');
            paidItem.className = 'rotation-dropdown-item';
            paidItem.textContent = entry.paid ? 'Remove Paid ♥' : 'Mark as Paid ♥';
            paidItem.onclick = async (ev) => {
                ev.stopPropagation();
                dropdown.remove();
                try {
                    const resp = await fetch('/rotation/set-paid', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({ id: entry.id, paid: !entry.paid }),
                    });
                    if (!resp.ok) throw new Error('Failed to update paid status');
                    const data = await resp.json();
                    if (data.entries) { rotationData = data.entries; renderRotation(rotationData); }
                    showRotationIndicator('success');
                } catch (err) {
                    showRotationIndicator('error');
                }
            };
            dropdown.appendChild(paidItem);
            // Auto Order priority bump (tri-state): bump up / normal / bump down.
            const prioSep = document.createElement('div');
            prioSep.className = 'rotation-dropdown-sep';
            dropdown.appendChild(prioSep);
            const curBias = entry.priority_bias || 0;
            [
                { bias: 1, label: 'Bump Up ⬆' },
                { bias: 0, label: 'Normal' },
                { bias: -1, label: 'Bump Down ⬇' },
            ].forEach(opt => {
                const item = document.createElement('button');
                item.className = 'rotation-dropdown-item';
                item.textContent = (opt.bias === curBias ? '✓ ' : '') + opt.label;
                if (opt.bias === curBias) item.disabled = true;
                item.onclick = async (ev) => {
                    ev.stopPropagation();
                    dropdown.remove();
                    await setRotationPriority(entry.id, opt.bias);
                };
                dropdown.appendChild(item);
            });
            row.appendChild(dropdown);
            const close = () => { dropdown.remove(); document.removeEventListener('click', close); };
            setTimeout(() => document.addEventListener('click', close), 0);
        };
        actions.appendChild(moreBtn);

        // Singer-cancelled rows auto-remove after a brief red pulse (see
        // maybeAutoRemoveCancelled) — no manual Dismiss button needed. The KJ can
        // still catch it in the window and Restore via the "…" menu → Waiting.

        // Edit pencil button
        const editBtn = document.createElement('button');
        editBtn.className = 'rotation-btn rotation-btn-edit';
        editBtn.innerHTML = '&#9998;';
        editBtn.title = 'Edit singer name or song (Shift+click row for quick edit)';
        editBtn.onclick = (e) => {
            e.stopPropagation();
            enterRotationEditMode(row, entry);
        };
        actions.appendChild(editBtn);

        // SMS button — rendered on every row when the SMS feature is
        // configured, so rotation rows stay the same width. When no phone is
        // linked for this row (sms.available is false — e.g. rows the KJ added
        // by hand have no linked sing_request) the button is shown
        // disabled/greyed-out rather than omitted. When the feature isn't
        // configured at all (sms.configured false) the button is hidden.
        // Compact label ("SMS") in all states; the "sent 9:34 PM" marker
        // below conveys whether it's a fresh send or a re-send.
        const sms = entry.sms || {};
        if (sms.configured) {
            const smsAvailable = !!sms.available;
            const sent = smsAvailable && !!sms.last_sent_at;
            // Delivery state derived from the last log row. Send-time records
            // 'sent'/'failed'; the Telnyx delivery receipt later overwrites with
            // 'delivered'/'delivery_failed'. We must treat the DLR failure
            // states as failures too — the old code only matched 'failed', so a
            // carrier hard-reject (delivery_failed) rendered as a plain "sent"
            // marker and the bounce was invisible.
            const smsState = smsDeliveryState(sent ? sms.last_status : null);
            // Nudge: the up-next singer has a phone but no SMS has gone out yet.
            // Pulse the button so the KJ remembers to give them the heads-up.
            // Only for the not-yet-sent case — a failed send already shouts via
            // the red Retry styling, and a delivered/pending one needs no prompt.
            const smsNudge = smsAvailable && !sms.last_sent_at
                && statusLower.includes('next');
            const smsBtn = document.createElement('button');
            // Once sent, the button IS the status pill (icon + 24h time) so it
            // stays the same width as ✉ SMS and the action columns stay aligned
            // across rows — the old separate marker span pushed sent rows wider.
            smsBtn.className = 'rotation-btn rotation-btn-sms'
                + (sent ? ' rotation-btn-sms-' + smsState : '')
                + (smsNudge ? ' rotation-btn-sms-nudge' : '')
                + (smsAvailable ? '' : ' rotation-btn-sms-disabled');
            if (sent) {
                // Narrow glyphs so the fixed-width button stays minimal: ✓/✗ for
                // delivered/failed, a small bullet for the transient pending state
                // (was ⋯, which was the widest and drove the button wider).
                const icon = smsState === 'delivered' ? '✓'
                    : smsState === 'failed' ? '✗' : '•';
                smsBtn.textContent = icon + ' ' + format24h(sms.last_sent_at);
            } else {
                smsBtn.textContent = '✉ SMS';
            }
            if (smsAvailable) {
                if (sent) {
                    const label = smsState === 'delivered' ? 'Delivered'
                        : smsState === 'failed' ? 'Delivery failed' : 'Sent (awaiting receipt)';
                    smsBtn.title = label + ' — click for message + delivery details';
                    smsBtn.onclick = (e) => {
                        e.stopPropagation();
                        openSmsDetails(row, entry);
                    };
                } else {
                    smsBtn.title = 'Send the "you’re up" SMS to this singer';
                    smsBtn.onclick = (e) => {
                        e.stopPropagation();
                        openSmsPreview(row, entry);
                    };
                }
            } else {
                smsBtn.disabled = true;
                smsBtn.title = 'No phone number on file for this singer';
            }
            actions.appendChild(smsBtn);
        }

        row.appendChild(info);
        row.appendChild(actions);

        // File-path row (always rendered; visibility toggled by
        // .show-file-paths class on parent #rotation-list — see
        // toggleRotationFilePaths). Helps the KJ scan for entries
        // that need unlinking + re-linking with a better version.
        const pathRow = document.createElement('div');
        pathRow.className = 'rotation-file-path';
        if (entry.file_path) {
            const parts = entry.file_path.split('/');
            const basename = parts[parts.length - 1];
            const mm = entry.media_meta;
            const canonical = mm && (mm.artist || mm.title)
                ? [mm.artist, mm.title].filter(Boolean).join(' - ') : null;
            // Canonical identity first (SSD/commercial files often have opaque
            // disc filenames); keep the real basename so the KJ can still spot
            // files that need unlinking + re-linking with a better version.
            pathRow.textContent = canonical ? `${canonical} · ${basename}` : basename;
            pathRow.title = entry.file_path;
        } else {
            pathRow.classList.add('rotation-file-path-unlinked');
            pathRow.textContent = '(no file linked)';
        }
        row.appendChild(pathRow);

        list.appendChild(row);
    });
}

function toggleRotationFilePaths() {
    const list = document.getElementById('rotation-list');
    const btn = document.getElementById('rotation-paths-btn');
    if (!list) return;
    const showing = list.classList.toggle('show-file-paths');
    if (showing) {
        localStorage.setItem('kj-rotation-show-paths', '1');
        if (btn) btn.classList.add('rotation-paths-btn-active');
    } else {
        localStorage.removeItem('kj-rotation-show-paths');
        if (btn) btn.classList.remove('rotation-paths-btn-active');
    }
}

// Apply persisted file-paths toggle state once #rotation-list exists.
(function initRotationFilePathsToggle() {
    const apply = () => {
        const list = document.getElementById('rotation-list');
        const btn = document.getElementById('rotation-paths-btn');
        if (!list) return;
        if (localStorage.getItem('kj-rotation-show-paths') === '1') {
            list.classList.add('show-file-paths');
            if (btn) btn.classList.add('rotation-paths-btn-active');
        }
    };
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', apply);
    } else {
        apply();
    }
})();

// --- Show/hide Done entries ---
// Header "Done" toggle: lists tonight's completed entries (dimmed, in rotation
// order) above the live queue so the KJ can re-play one or restore an entry
// that was marked Done by accident. Remembered per device (localStorage).
function rotationShowDone() {
    const list = document.getElementById('rotation-list');
    return !!(list && list.classList.contains('show-done'));
}

function toggleRotationShowDone() {
    const list = document.getElementById('rotation-list');
    const btn = document.getElementById('rotation-done-btn');
    if (!list) return;
    const showing = list.classList.toggle('show-done');
    if (btn) btn.classList.toggle('rotation-done-toggle-btn-active', showing);
    try {
        if (showing) localStorage.setItem('kj-rotation-show-done', '1');
        else localStorage.removeItem('kj-rotation-show-done');
    } catch (e) { /* storage unavailable — toggle still works this session */ }
    if (showing) {
        fetchRotation();
    } else {
        rotationDoneData = [];
        renderRotation(rotationData);
    }
}

function scheduleRotationDoneRefresh() {
    if (_rotationDoneRefreshTimer) clearTimeout(_rotationDoneRefreshTimer);
    _rotationDoneRefreshTimer = setTimeout(() => {
        _rotationDoneRefreshTimer = null;
        if (rotationShowDone()) fetchRotation();
    }, 300);
}

// "9:47 pm" from a SQLite localtime stamp ("2026-10-16 21:47:03"), matching
// the queue's "~3:13 pm" estimates.
function formatDoneClock(ts) {
    const m = /(\d{2}):(\d{2})/.exec(ts || '');
    if (!m) return '';
    const h = parseInt(m[1], 10);
    return ((h % 12) || 12) + ':' + m[2] + (h < 12 ? ' am' : ' pm');
}

function renderRotationDoneSection(list) {
    if (!rotationShowDone()) return;
    const section = document.createElement('div');
    section.className = 'rotation-done-section';

    const header = document.createElement('div');
    header.className = 'rotation-done-header';
    header.textContent = rotationDoneData.length
        ? 'Done tonight (' + rotationDoneData.length + ')'
        : 'Nothing marked done yet tonight';
    section.appendChild(header);

    rotationDoneData.forEach((entry) => {
        const row = document.createElement('div');
        row.className = 'rotation-done-entry';
        row.dataset.doneEntryId = entry.id;

        const info = document.createElement('div');
        info.className = 'rotation-info';

        const statusLower = (entry.status || '').toLowerCase();
        const badge = document.createElement('span');
        badge.className = 'rotation-badge badge-done';
        badge.textContent = statusLower === 'left' ? 'LEFT' : 'DONE';
        const clock = formatDoneClock(entry.done_at);
        badge.title = statusLower === 'left' ? 'Singer left'
            : (clock ? 'Finished at ' + clock : 'Finished');
        info.appendChild(badge);

        let singers = null;
        if (entry.singers_json) {
            try { singers = JSON.parse(entry.singers_json); } catch (e) { /* ignore */ }
        }
        const name = document.createElement('span');
        name.className = 'rotation-name rotation-copyable';
        name.textContent = (singers && singers.length > 1) ? singers.join(' & ') : (entry.singer || '');
        name.title = 'Click to copy';
        name.onclick = () => copyRotationText(name);
        info.appendChild(name);

        const song = document.createElement('span');
        song.className = 'rotation-song rotation-copyable';
        const mm = entry.media_meta;
        song.textContent = entry.song_artist
            || (mm ? [mm.artist, mm.title].filter(Boolean).join(' - ') : '');
        song.title = 'Click to copy';
        song.onclick = () => copyRotationText(song);
        info.appendChild(song);

        if (clock) {
            const at = document.createElement('span');
            at.className = 'rotation-done-time';
            at.textContent = clock;
            info.appendChild(at);
        }
        row.appendChild(info);

        const actions = document.createElement('div');
        actions.className = 'rotation-actions';
        if (entry.file_path) {
            const previewBtn = document.createElement('button');
            previewBtn.className = 'rotation-btn rotation-btn-preview';
            previewBtn.textContent = '\u25B6';  // ▶
            previewBtn.title = 'Preview this song in the browser (does not affect the live screen)';
            previewBtn.onclick = (e) => {
                e.stopPropagation();
                openPreview({ source: 'local', file_path: entry.file_path, title: entry.song_artist || entry.singer });
            };
            actions.appendChild(previewBtn);

            const playBtn = document.createElement('button');
            playBtn.className = 'rotation-btn rotation-btn-play';
            playBtn.textContent = '\u25B6';  // ▶
            playBtn.title = 'Play this song again (leaves it marked Done)';
            playBtn.onclick = () => playMedia(entry.file_path, entry.id);
            actions.appendChild(playBtn);
        } else if (entry.url_fallback) {
            const playBtn = document.createElement('button');
            playBtn.className = 'rotation-btn rotation-btn-play';
            playBtn.textContent = '\u25B6';  // ▶
            playBtn.title = 'Play again via browser mode (leaves it marked Done)';
            playBtn.onclick = () => enableBrowserMode(entry.url_fallback);
            actions.appendChild(playBtn);
        }

        const restoreBtn = document.createElement('button');
        restoreBtn.className = 'rotation-btn rotation-btn-restore';
        restoreBtn.textContent = 'Restore';
        restoreBtn.title = 'Put this entry back in the queue as Waiting, at its original spot in the rotation';
        restoreBtn.onclick = () => updateRotationStatus(entry.id, 'Waiting');
        actions.appendChild(restoreBtn);

        row.appendChild(actions);
        section.appendChild(row);
    });

    list.appendChild(section);
}

// Apply persisted show-done toggle state once #rotation-list exists (before the
// first fetchRotation, so that fetch already asks for done entries).
(function initRotationShowDoneToggle() {
    const apply = () => {
        const list = document.getElementById('rotation-list');
        const btn = document.getElementById('rotation-done-btn');
        if (!list) return;
        let on = false;
        try { on = localStorage.getItem('kj-rotation-show-done') === '1'; } catch (e) { /* ignore */ }
        if (on) {
            list.classList.add('show-done');
            if (btn) btn.classList.add('rotation-done-toggle-btn-active');
        }
    };
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', apply);
    } else {
        apply();
    }
})();

// --- Playback sliders show/hide ---
// Volume/seek sliders are rarely touched mid-show and eat a lot of a phone
// screen, so the KJ can collapse them. Remembered per device (localStorage).

function setSlidersHidden(hidden) {
    const sliders = document.getElementById('pc-sliders');
    const btn = document.getElementById('pc-sliders-toggle');
    if (!sliders || !btn) return;
    sliders.classList.toggle('hidden', hidden);
    btn.textContent = hidden ? 'Show sliders' : 'Hide sliders';
    btn.setAttribute('aria-expanded', hidden ? 'false' : 'true');
    if (hidden) localStorage.setItem('kj-sliders-hidden', '1');
    else localStorage.removeItem('kj-sliders-hidden');
}

function toggleSliders() {
    const sliders = document.getElementById('pc-sliders');
    if (!sliders) return;
    setSlidersHidden(!sliders.classList.contains('hidden'));
}

// --- Singer Stats Panel ---

function toggleSingerStats() {
    const list = document.getElementById('singer-stats-list');
    const btn = document.querySelector('.singer-stats-toggle');
    if (!list || !btn) return;
    if (list.classList.contains('hidden')) {
        list.classList.remove('hidden');
        btn.textContent = 'Hide';
        localStorage.removeItem('kj-singer-stats-hidden');
    } else {
        list.classList.add('hidden');
        btn.textContent = 'Show';
        localStorage.setItem('kj-singer-stats-hidden', '1');
    }
}

function renderSingerStats(stats) {
    const list = document.getElementById('singer-stats-list');
    if (!list) return;
    if (list.querySelector('.singer-editing')) return;

    singerStatsData = stats || [];
    list.innerHTML = '';

    const sections = {
        active: [],
        done: [],
        gone: [],
    };
    for (const singer of singerStatsData) {
        if (singer.status === 'left') sections.gone.push(singer);
        else if (singer.status === 'done') sections.done.push(singer);
        else sections.active.push(singer);
    }

    renderSingerSection(list, 'active', 'Active', sections.active, false);
    renderSingerSection(list, 'done', 'Done', sections.done, true);
    renderSingerSection(list, 'gone', 'Gone', sections.gone, true);

    // Keep an open Songs modal live: refresh it from the freshly-polled stats so
    // it never goes stale and never disappears. Close it only if the singer has
    // vanished from the stats entirely.
    if (openSingerSongsName) {
        const s = singerStatsData.find(x => x.name === openSingerSongsName);
        if (s) renderSingerSongsModalBody(s);
        else closeSingerSongsModal();
    }
}

function renderSingerSection(container, key, label, singers, collapsedByDefault) {
    if (singers.length === 0) return;

    const storageKey = 'kj-singers-' + key + '-collapsed';
    const stored = localStorage.getItem(storageKey);
    const collapsed = stored === null ? collapsedByDefault : (stored === '1');

    const section = document.createElement('div');
    section.className = 'singer-section singer-section-' + key;
    if (collapsed) section.classList.add('collapsed');

    const header = document.createElement('div');
    header.className = 'singer-section-header';
    header.innerHTML = '<span class="singer-section-caret">\u25B8</span> '
        + '<span class="singer-section-label">' + label + '</span> '
        + '<span class="singer-section-count">(' + singers.length + ')</span>';
    header.onclick = () => {
        const isCollapsed = section.classList.toggle('collapsed');
        localStorage.setItem(storageKey, isCollapsed ? '1' : '0');
    };
    section.appendChild(header);

    const body = document.createElement('div');
    body.className = 'singer-section-body';
    for (const singer of singers) {
        body.appendChild(buildSingerRow(singer));
    }
    section.appendChild(body);
    container.appendChild(section);
}

function buildSingerRow(singer) {
    const row = document.createElement('div');
    row.className = 'singer-stats-row';
    if (singer.status === 'brb') row.classList.add('singer-brb');
    if (singer.status === 'left') row.classList.add('singer-left');

    const info = document.createElement('div');
    info.className = 'singer-stats-info';

    const name = document.createElement('span');
    name.className = 'singer-stats-name';
    name.textContent = singer.name;
    info.appendChild(name);

    // Photo/video consent for the whole night. Here as well as on rotation rows so
    // the KJ can still set it once the singer has nothing left in the queue.
    info.appendChild(photoConsentMarker(
        { photo_consent: { [singer.name]: singer.photo_consent } }, singer.name));

    // Device icon \u2014 only for singers with a real singer-UI device session, so
    // the KJ can tell them apart at a glance from duet-partner labels / KJ-added
    // entries. Click opens the captured device details.
    if (singer.session && singer.session.has_device) {
        const dev = document.createElement('button');
        dev.className = 'singer-device-icon';
        dev.textContent = '\uD83D\uDCF1'; // \uD83D\uDCF1
        const summary = singerDeviceSummary(singer.session);
        dev.title = 'Linked device session'
            + (summary ? ' \u2014 ' + summary : '') + ' (tap for details)';
        dev.onclick = (ev) => { ev.stopPropagation(); openSingerDeviceModal(singer); };
        info.appendChild(dev);
    }

    if (singer.has_tipped) {
        const tip = document.createElement('span');
        tip.className = 'singer-stats-tip';
        tip.textContent = '\u2764\uFE0F';
        info.appendChild(tip);
    }

    if (singer.first_added) {
        const joined = document.createElement('span');
        joined.className = 'singer-stats-label';
        const added = new Date(singer.first_added.replace(' ', 'T'));
        const mins = Math.round((Date.now() - added.getTime()) / 60000);
        const ago = mins < 60 ? mins + ' mins ago' : Math.floor(mins / 60) + 'h ' + (mins % 60) + 'm ago';
        joined.innerHTML = '<span class="singer-label-key">Joined:</span> ' + ago;
        info.appendChild(joined);
    }

    const sung = document.createElement('span');
    sung.className = 'singer-stats-label';
    const sungCount = singer.entries_sung;
    // Same happiness convention as the rotation-row count pill (green = happier
    // singer who's sung more) so a given count reads identically everywhere.
    const pillClass = singCountClass(sungCount);
    sung.innerHTML = '<span class="singer-label-key">Sung:</span> <span class="singer-sung-pill ' + pillClass + '">' + sungCount + '</span>';
    info.appendChild(sung);

    if (singer.last_sang_minutes != null) {
        const lastSang = document.createElement('span');
        lastSang.className = 'singer-stats-label';
        lastSang.title = 'Last sang ' + formatMinsAgoLong(singer.last_sang_minutes) + ' ago';
        lastSang.innerHTML = '<span class="singer-label-key">Last sang:</span> ' + formatMinsAgo(singer.last_sang_minutes) + ' ago';
        info.appendChild(lastSang);
    }

    if (singer.entries_waiting > 0) {
        const queued = document.createElement('span');
        queued.className = 'singer-stats-label';
        queued.innerHTML = '<span class="singer-label-key">Queued:</span> ' + singer.entries_waiting;
        info.appendChild(queued);
    }

    if (singer.entries_waiting > 0) {
        const singerLower = singer.name.toLowerCase();
        const nextEntry = rotationData.find(e => {
            if (e.singers_json) {
                try {
                    const names = JSON.parse(e.singers_json);
                    return names.some(n => n.trim().toLowerCase() === singerLower);
                } catch (err) { return false; }
            }
            return e.singer.toLowerCase() === singerLower;
        });
        if (nextEntry && nextEntry.estimated_time) {
            const est = document.createElement('span');
            est.className = 'singer-stats-label';
            est.innerHTML = '<span class="singer-label-key">Next:</span> ~' + nextEntry.estimated_time;
            info.appendChild(est);
        }
    }

    row.appendChild(info);

    const actions = document.createElement('div');
    actions.className = 'singer-stats-actions';
    buildSingerActions(actions, singer, row);
    row.appendChild(actions);

    return row;
}

function buildSingerActions(actions, singer, row) {
    const songsBtn = document.createElement('button');
    songsBtn.className = 'singer-stats-btn';
    songsBtn.textContent = 'Songs';
    songsBtn.title = 'Show all songs this singer has queued or sung tonight';
    songsBtn.onclick = () => openSingerSongsModal(singer);
    actions.appendChild(songsBtn);

    if (singer.status === 'left') {
        const restoreBtn = document.createElement('button');
        restoreBtn.className = 'singer-stats-btn';
        restoreBtn.textContent = 'Restore';
        restoreBtn.title = 'Bring this singer back \u2014 restore their songs to the queue';
        restoreBtn.onclick = () => singerAction('restore', { name: singer.name });
        actions.appendChild(restoreBtn);
        return;
    }

    // Edit + Merge + Split available on both active and done
    const editBtn = document.createElement('button');
    editBtn.className = 'singer-stats-btn';
    editBtn.textContent = 'Edit';
    editBtn.title = 'Rename this singer (fixes typos across all their entries)';
    editBtn.onclick = () => enterSingerEditMode(row, singer);
    actions.appendChild(editBtn);

    const mergeBtn = document.createElement('button');
    mergeBtn.className = 'singer-stats-btn';
    mergeBtn.textContent = 'Merge';
    mergeBtn.title = 'Merge this singer into another \u2014 use when the same person was added under two different names';
    mergeBtn.onclick = () => openMergeModal(singer);
    actions.appendChild(mergeBtn);

    const linkBtn = document.createElement('button');
    linkBtn.className = 'singer-stats-btn';
    linkBtn.textContent = 'Link phone';
    linkBtn.title = "Link a singer's phone to this singer \u2014 they read the code from My songs on their phone";
    linkBtn.onclick = () => linkSingerPhone(singer);
    actions.appendChild(linkBtn);

    const splitBtn = document.createElement('button');
    splitBtn.className = 'singer-stats-btn';
    splitBtn.textContent = 'Split';
    splitBtn.title = 'Split this singer \u2014 reassign some of their songs to a different name';
    splitBtn.onclick = () => openSplitModal(singer);
    actions.appendChild(splitBtn);

    // BRB only meaningful when there's an active queue
    if (singer.status !== 'done') {
        const brbBtn = document.createElement('button');
        brbBtn.className = 'singer-stats-btn';
        brbBtn.textContent = singer.status === 'brb' ? 'Back' : 'BRB';
        brbBtn.title = singer.status === 'brb'
            ? 'Singer is back \u2014 restore their songs to the active queue'
            : 'Singer stepped away \u2014 hold all their songs until they return';
        brbBtn.onclick = () => singerAction('brb', { name: singer.name, brb: singer.status !== 'brb' });
        actions.appendChild(brbBtn);

        // Priority bump: opens a tri-state menu that biases ALL this singer's
        // entries up/down and re-weaves Auto Order.
        const prioBtn = document.createElement('button');
        prioBtn.className = 'singer-stats-btn';
        prioBtn.textContent = 'Priority';
        prioBtn.title = 'Bump all this singer’s songs up or down in Auto Order';
        prioBtn.onclick = (e) => {
            e.stopPropagation();
            document.querySelectorAll('.rotation-dropdown').forEach(d => d.remove());
            const dropdown = document.createElement('div');
            dropdown.className = 'rotation-dropdown';
            [
                { bias: 1, label: 'Bump Up ⬆' },
                { bias: 0, label: 'Normal' },
                { bias: -1, label: 'Bump Down ⬇' },
            ].forEach(opt => {
                const item = document.createElement('button');
                item.className = 'rotation-dropdown-item';
                item.textContent = opt.label;
                item.onclick = (ev) => {
                    ev.stopPropagation();
                    dropdown.remove();
                    singerAction('priority', { name: singer.name, bias: opt.bias });
                };
                dropdown.appendChild(item);
            });
            row.appendChild(dropdown);
            const close = () => { dropdown.remove(); document.removeEventListener('click', close); };
            setTimeout(() => document.addEventListener('click', close), 0);
        };
        actions.appendChild(prioBtn);
    }

    const leftBtn = document.createElement('button');
    leftBtn.className = 'singer-stats-btn';
    leftBtn.textContent = 'Left';
    leftBtn.title = 'Mark this singer as having left \u2014 hides them from the active list (can be restored).';
    leftBtn.onclick = () => singerAction('remove', { name: singer.name });
    actions.appendChild(leftBtn);
}

// Name of the singer whose Songs modal is currently open (null = none). Used
// so the rotation poll can refresh the modal in place instead of the old inline
// panel, which the poll's re-render used to wipe out from under the KJ.
let openSingerSongsName = null;

// "Xm ago" / "Xh Ym ago" from a naive-local "YYYY-MM-DD HH:MM:SS" timestamp.
function relAgoFromTs(ts) {
    if (!ts) return null;
    const d = new Date(String(ts).replace(' ', 'T'));
    if (isNaN(d.getTime())) return null;
    const mins = Math.max(0, Math.round((Date.now() - d.getTime()) / 60000));
    return mins < 60 ? mins + 'm ago' : Math.floor(mins / 60) + 'h ' + (mins % 60) + 'm ago';
}
// Local clock time (e.g. "11:42 PM") from the same timestamp, for tooltips.
function clockFromTs(ts) {
    if (!ts) return '';
    const d = new Date(String(ts).replace(' ', 'T'));
    if (isNaN(d.getTime())) return '';
    return d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}

function singerSongsEscHandler(e) {
    if (e.key === 'Escape') closeSingerSongsModal();
}
function closeSingerSongsModal() {
    openSingerSongsName = null;
    document.querySelectorAll('.singer-songs-modal-backdrop').forEach(d => d.remove());
    document.removeEventListener('keydown', singerSongsEscHandler);
}

// Open (or toggle closed) the per-singer Songs modal. A modal — not an inline
// panel — so the 2s/10s rotation poll can't detach it; the poll refreshes its
// contents in place via renderSingerSongsModalBody().
function openSingerSongsModal(singer) {
    if (openSingerSongsName === singer.name
        && document.querySelector('.singer-songs-modal-backdrop')) {
        closeSingerSongsModal();
        return;
    }
    document.querySelectorAll('.singer-songs-modal-backdrop').forEach(d => d.remove());

    const backdrop = document.createElement('div');
    backdrop.className = 'singer-songs-modal-backdrop';
    backdrop.onclick = (ev) => { if (ev.target === backdrop) closeSingerSongsModal(); };

    const modal = document.createElement('div');
    modal.className = 'singer-songs-modal';

    const head = document.createElement('div');
    head.className = 'singer-songs-modal-head';
    const h = document.createElement('h3');
    h.textContent = singer.name + '’s songs';
    const close = document.createElement('button');
    close.className = 'singer-songs-modal-close';
    close.innerHTML = '&times;';
    close.title = 'Close';
    close.onclick = closeSingerSongsModal;
    head.appendChild(h);
    head.appendChild(close);
    modal.appendChild(head);

    const body = document.createElement('div');
    body.className = 'singer-songs-modal-body';
    modal.appendChild(body);

    backdrop.appendChild(modal);
    document.body.appendChild(backdrop);

    openSingerSongsName = singer.name;
    document.addEventListener('keydown', singerSongsEscHandler);
    renderSingerSongsModalBody(singer);
}

// Fill the open modal's body from a singer stat dict. Safe to call repeatedly
// (on open and on every poll) — it rebuilds the table each time.
function renderSingerSongsModalBody(singer) {
    const body = document.querySelector('.singer-songs-modal-body');
    if (!body) return;
    const entries = singer.entries || [];

    body.innerHTML = '';
    const summary = document.createElement('div');
    summary.className = 'singer-songs-modal-summary';
    const sung = entries.filter(e => (e.status || '').toLowerCase().includes('done')).length;
    const queued = entries.length - sung
        - entries.filter(e => (e.status || '').toLowerCase().includes('left')).length;
    summary.textContent = sung + ' sung · ' + Math.max(0, queued) + ' queued';
    body.appendChild(summary);

    if (entries.length === 0) {
        const empty = document.createElement('div');
        empty.className = 'singer-songs-empty';
        empty.textContent = 'No songs recorded for this singer.';
        body.appendChild(empty);
        return;
    }

    const table = document.createElement('table');
    table.className = 'singer-songs-table';
    const tbody = document.createElement('tbody');
    for (const entry of entries) {
        const tr = document.createElement('tr');

        const songCell = document.createElement('td');
        songCell.className = 'singer-songs-song';
        songCell.textContent = entry.song_artist || '(no song)';
        tr.appendChild(songCell);

        const statusCell = document.createElement('td');
        statusCell.className = 'singer-songs-status';
        const statusLower = (entry.status || '').toLowerCase();
        const pillClass = statusLower.includes('done') ? 'status-done'
            : statusLower.includes('left') ? 'status-left'
            : statusLower.includes('hold') ? 'status-brb'
            : statusLower.includes('now') ? 'status-singing'
            : statusLower.includes('next') ? 'status-next'
            : 'status-waiting';
        const pill = document.createElement('span');
        pill.className = 'singer-songs-status-pill ' + pillClass;
        pill.textContent = entry.status || 'Waiting';
        statusCell.appendChild(pill);
        tr.appendChild(statusCell);

        const timeCell = document.createElement('td');
        timeCell.className = 'singer-songs-time';
        if (statusLower.includes('done')) {
            // The actual sung / marked-done time. done_at is the dedicated
            // timestamp; fall back to updated_at/created_at for entries marked
            // done before done_at reached this device.
            const ts = entry.done_at || entry.updated_at || entry.created_at;
            const ago = relAgoFromTs(ts);
            if (ago) {
                timeCell.textContent = 'Sung ' + ago;
                timeCell.title = 'Sung at ' + clockFromTs(ts);
            }
        } else {
            // Not sung yet — show when it was added to the queue, clearly
            // labelled so it isn't mistaken for a sung time.
            const ago = relAgoFromTs(entry.created_at);
            if (ago) {
                timeCell.textContent = 'Added ' + ago;
                timeCell.classList.add('singer-songs-time-queued');
                timeCell.title = 'Added at ' + clockFromTs(entry.created_at);
            }
        }
        tr.appendChild(timeCell);

        tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    body.appendChild(table);
}
function openSplitModal(singer) {
    document.querySelectorAll('.singer-split-modal-backdrop').forEach(d => d.remove());

    const entries = singer.entries || [];
    if (entries.length === 0) {
        alert('This singer has no entries to split.');
        return;
    }

    const backdrop = document.createElement('div');
    backdrop.className = 'singer-split-modal-backdrop';
    backdrop.onclick = (ev) => { if (ev.target === backdrop) backdrop.remove(); };

    const modal = document.createElement('div');
    modal.className = 'singer-split-modal';

    const heading = document.createElement('h3');
    heading.textContent = 'Split "' + singer.name + '"';
    modal.appendChild(heading);

    const help = document.createElement('p');
    help.className = 'singer-split-help';
    help.textContent = 'Pick the entries that actually belong to a different person, then give that person a name.';
    modal.appendChild(help);

    // Entry checkboxes
    const listWrap = document.createElement('div');
    listWrap.className = 'singer-split-entries';
    for (const entry of entries) {
        const label = document.createElement('label');
        label.className = 'singer-split-entry';

        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.value = String(entry.id);
        label.appendChild(cb);

        const song = document.createElement('span');
        song.className = 'singer-split-entry-song';
        song.textContent = entry.song_artist || '(no song)';
        label.appendChild(song);

        const status = document.createElement('span');
        status.className = 'singer-split-entry-status';
        status.textContent = entry.status || 'Waiting';
        label.appendChild(status);

        listWrap.appendChild(label);
    }
    modal.appendChild(listWrap);

    // Reassign-to pick
    const formRow = document.createElement('div');
    formRow.className = 'singer-split-form-row';
    formRow.innerHTML = '<span class="singer-split-form-label">Reassign selected to:</span>';
    modal.appendChild(formRow);

    const modeWrap = document.createElement('div');
    modeWrap.className = 'singer-split-mode';

    const newLabel = document.createElement('label');
    const newRadio = document.createElement('input');
    newRadio.type = 'radio';
    newRadio.name = 'split-mode';
    newRadio.value = 'new';
    newRadio.checked = true;
    newLabel.appendChild(newRadio);
    newLabel.appendChild(document.createTextNode(' New name: '));
    const newInput = document.createElement('input');
    newInput.type = 'text';
    newInput.className = 'singer-split-new-input';
    newInput.placeholder = singer.name + ' P';
    newLabel.appendChild(newInput);
    modeWrap.appendChild(newLabel);

    const existingLabel = document.createElement('label');
    const existingRadio = document.createElement('input');
    existingRadio.type = 'radio';
    existingRadio.name = 'split-mode';
    existingRadio.value = 'existing';
    existingLabel.appendChild(existingRadio);
    existingLabel.appendChild(document.createTextNode(' Existing singer: '));
    const existingSelect = document.createElement('select');
    existingSelect.className = 'singer-split-existing-select';
    const others = (singerStatsData || [])
        .filter(s => s.name.toLowerCase() !== singer.name.toLowerCase())
        .map(s => s.name);
    if (others.length === 0) {
        existingRadio.disabled = true;
    }
    for (const other of others) {
        const opt = document.createElement('option');
        opt.value = other;
        opt.textContent = other;
        existingSelect.appendChild(opt);
    }
    existingLabel.appendChild(existingSelect);
    modeWrap.appendChild(existingLabel);

    modal.appendChild(modeWrap);

    // Buttons
    const buttons = document.createElement('div');
    buttons.className = 'singer-split-buttons';

    const cancelBtn = document.createElement('button');
    cancelBtn.className = 'singer-stats-btn';
    cancelBtn.textContent = 'Cancel';
    cancelBtn.onclick = () => backdrop.remove();
    buttons.appendChild(cancelBtn);

    const splitBtn = document.createElement('button');
    splitBtn.className = 'singer-stats-btn singer-split-confirm';
    splitBtn.textContent = 'Split';
    splitBtn.onclick = async () => {
        const checkedIds = Array.from(listWrap.querySelectorAll('input[type=checkbox]:checked'))
            .map(cb => parseInt(cb.value, 10));
        if (checkedIds.length === 0) {
            alert('Select at least one entry to reassign.');
            return;
        }
        const mode = modeWrap.querySelector('input[name=split-mode]:checked').value;
        const newName = mode === 'new' ? newInput.value.trim() : existingSelect.value;
        if (!newName) {
            alert('Enter a new name.');
            return;
        }
        if (newName.toLowerCase() === singer.name.toLowerCase()) {
            alert('New name must differ from the original.');
            return;
        }
        backdrop.remove();
        await singerAction('split', {
            source_name: singer.name,
            new_name: newName,
            entry_ids: checkedIds,
        });
    };
    buttons.appendChild(splitBtn);

    modal.appendChild(buttons);

    backdrop.appendChild(modal);
    document.body.appendChild(backdrop);
    newInput.focus();
}

// "Link phone": the singer reads the 4-digit code from My songs on their phone
// (any phone or tab, even one that never sent a song) and it becomes theirs.
async function linkSingerPhone(singer) {
    const code = (window.prompt('Phone code for ' + singer.name + '\n(the singer finds it at the bottom of My songs on their phone)') || '').replace(/\D/g, '');
    if (!code) return;
    showRotationIndicator('spin');
    try {
        const resp = await fetch('/rotation/singer/link-phone', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name: singer.name, code }),
        });
        const result = await resp.json().catch(() => ({}));
        if (!resp.ok) {
            showRotationIndicator('error');
            window.alert(result.message || result.error || 'Could not link that phone.');
            return;
        }
        if (result.entries) { rotationData = result.entries; renderRotation(rotationData); }
        if (result.singer_stats) { renderSingerStats(result.singer_stats); }
        showRotationIndicator('success');
        window.alert('Linked. ' + singer.name + "'s songs will show on that phone within a few seconds.");
    } catch (e) {
        showRotationIndicator('error');
    }
}

async function singerAction(action, data) {    showRotationIndicator('spin');
    try {
        const resp = await fetch('/rotation/singer/' + action, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data),
        });
        const result = await resp.json();
        if (!resp.ok) { showRotationIndicator('error'); return; }
        // Clear editing state so renderSingerStats doesn't skip the re-render
        const editingRow = document.querySelector('.singer-editing');
        if (editingRow) editingRow.classList.remove('singer-editing');
        if (result.entries) { rotationData = result.entries; renderRotation(rotationData); }
        if (result.singer_stats) { renderSingerStats(result.singer_stats); }
        // Some singer actions (e.g. priority bump) re-weave and return fresh undo/redo
        // state; refresh the buttons so Undo isn't stale until the next poll.
        if (result.history) rotationHistory.updateButtons(result.history);
        showRotationIndicator('success');
    } catch (e) {
        showRotationIndicator('error');
    }
}

function enterSingerEditMode(row, singer) {
    const info = row.querySelector('.singer-stats-info');
    const actions = row.querySelector('.singer-stats-actions');
    const origInfoHTML = info.innerHTML;
    const origActionsHTML = actions.innerHTML;

    row.classList.add('singer-editing');
    info.innerHTML = '';
    const input = document.createElement('input');
    input.type = 'text';
    input.value = singer.name;
    input.className = 'rotation-edit-input';
    input.style.flex = '1';
    info.appendChild(input);

    actions.innerHTML = '';
    const saveBtn = document.createElement('button');
    saveBtn.className = 'singer-stats-btn';
    saveBtn.textContent = 'Save';
    saveBtn.onclick = async () => {
        const newName = input.value.trim();
        if (!newName || newName === singer.name) {
            row.classList.remove('singer-editing');
            info.innerHTML = origInfoHTML;
            actions.innerHTML = origActionsHTML;
            return;
        }
        row.classList.remove('singer-editing');
        await singerAction('rename', { old_name: singer.name, new_name: newName });
    };
    const cancelBtn = document.createElement('button');
    cancelBtn.className = 'singer-stats-btn';
    cancelBtn.textContent = 'Cancel';
    cancelBtn.onclick = () => {
        row.classList.remove('singer-editing');
        info.innerHTML = origInfoHTML;
        actions.innerHTML = origActionsHTML;
    };
    actions.appendChild(saveBtn);
    actions.appendChild(cancelBtn);
    input.focus();
    input.select();
    input.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') saveBtn.click();
        if (e.key === 'Escape') cancelBtn.click();
    });
}

// One-line human summary of a singer.session's device, e.g.
// "iPhone · Safari · iOS 17.4". '' when nothing was captured.
function singerDeviceSummary(session) {
    const d = (session && session.device) || {};
    const parts = [];
    for (const x of [d.device, d.browser, d.os]) {
        if (x && parts.indexOf(x) === -1) parts.push(x);
    }
    return parts.join(' · ');
}

// Human label + css class for a singer's provenance origin.
function singerOriginMeta(session) {
    const origin = (session && session.origin) || null;
    if (origin === 'singer_ui') return { label: 'Linked device session', cls: 'origin-device' };
    if (origin === 'duet_partner') return { label: 'Duet-partner label (no own device)', cls: 'origin-duet' };
    if (origin === 'kj_added') return { label: 'Added by KJ (no device)', cls: 'origin-kj' };
    return { label: 'Unknown origin', cls: 'origin-unknown' };
}

let openSingerDeviceName = null;
function closeSingerDeviceModal() {
    openSingerDeviceName = null;
    document.querySelectorAll('.singer-device-modal-backdrop').forEach(d => d.remove());
    document.removeEventListener('keydown', singerDeviceEscHandler);
}
function singerDeviceEscHandler(e) { if (e.key === 'Escape') closeSingerDeviceModal(); }

// Popup showing whatever we captured about the device that created this singer.
function openSingerDeviceModal(singer) {
    if (openSingerDeviceName === singer.name
        && document.querySelector('.singer-device-modal-backdrop')) {
        closeSingerDeviceModal();
        return;
    }
    closeSingerDeviceModal();

    const s = singer.session || {};
    const d = s.device || {};
    const backdrop = document.createElement('div');
    backdrop.className = 'singer-device-modal-backdrop';
    backdrop.onclick = (ev) => { if (ev.target === backdrop) closeSingerDeviceModal(); };

    const origin = singerOriginMeta(s);
    const rows = [];
    const summary = singerDeviceSummary(s);
    if (summary) rows.push(['Device', summary]);
    if (d.device && !summary.startsWith(d.device)) rows.push(['Model', d.device]);
    if (s.phone) rows.push(['Phone on file', s.phone]);
    if (s.request_count) rows.push(['Songs submitted', String(s.request_count)]);
    if (s.sources && s.sources.length) rows.push(['Sources', s.sources.join(', ')]);
    if (s.first_request_at) {
        const dt = new Date(s.first_request_at.replace(' ', 'T'));
        rows.push(['First submitted', isNaN(dt) ? s.first_request_at : dt.toLocaleTimeString()]);
    }

    const rowsHtml = rows.map(([k, v]) =>
        '<div class="device-kv"><span class="device-k">' + escHtml(k) + '</span>'
        + '<span class="device-v">' + escHtml(v) + '</span></div>').join('');

    const rawHtml = d.raw
        ? '<div class="device-ua-label">Raw User-Agent</div>'
          + '<pre class="device-ua">' + escHtml(d.raw) + '</pre>'
        : '<div class="device-ua-label">No User-Agent captured for this singer’s device '
          + '(submitted before device capture shipped, or KJ-added).</div>';

    backdrop.innerHTML =
        '<div class="singer-device-modal">'
        + '<div class="singer-device-modal-head">'
        +   '<h3>' + escHtml(singer.name) + ' — device</h3>'
        +   '<button class="singer-device-modal-close" title="Close">&times;</button>'
        + '</div>'
        + '<div class="singer-device-modal-body">'
        +   '<div class="device-origin ' + origin.cls + '">' + escHtml(origin.label) + '</div>'
        +   (rowsHtml || '<div class="device-empty">No device details captured.</div>')
        +   rawHtml
        + '</div>'
        + '</div>';
    backdrop.querySelector('.singer-device-modal-close').onclick = closeSingerDeviceModal;

    document.body.appendChild(backdrop);
    openSingerDeviceName = singer.name;
    document.addEventListener('keydown', singerDeviceEscHandler);
}

// --- Merge modal ---------------------------------------------------------
// Replaces the old inline dropdown: a real modal with a searchable/scrollable
// singer list and an explicit confirm step that spells out exactly which singer
// is kept and what history moves.
let mergeModalState = null;
function closeMergeModal() {
    mergeModalState = null;
    document.querySelectorAll('.merge-modal-backdrop').forEach(d => d.remove());
    document.removeEventListener('keydown', mergeModalEscHandler);
}
function mergeModalEscHandler(e) { if (e.key === 'Escape') closeMergeModal(); }

function singerByName(name) {
    const lower = (name || '').toLowerCase();
    return (singerStatsData || []).find(s => s.name.toLowerCase() === lower) || null;
}

function openMergeModal(singer) {
    closeMergeModal();
    mergeModalState = { origin: singer.name, partner: null, keep: null, query: '' };

    const backdrop = document.createElement('div');
    backdrop.className = 'merge-modal-backdrop';
    backdrop.onclick = (ev) => { if (ev.target === backdrop) closeMergeModal(); };

    const modal = document.createElement('div');
    modal.className = 'merge-modal';
    backdrop.appendChild(modal);
    document.body.appendChild(backdrop);

    document.addEventListener('keydown', mergeModalEscHandler);
    renderMergeModal();
}

// Small badge string for a singer option/summary (device + counts + status).
function singerBadgesHtml(s) {
    if (!s) return '';
    const b = [];
    if (s.session && s.session.has_device) b.push('<span class="merge-badge merge-badge-device">📱 device</span>');
    else if (s.session && s.session.origin === 'duet_partner') b.push('<span class="merge-badge merge-badge-duet">duet label</span>');
    else b.push('<span class="merge-badge merge-badge-kj">KJ-added</span>');
    b.push('<span class="merge-badge">' + (s.entries_sung || 0) + ' sung</span>');
    b.push('<span class="merge-badge">' + (s.entries_waiting || 0) + ' queued</span>');
    if (s.status && s.status !== 'active') b.push('<span class="merge-badge merge-badge-status">' + escHtml(s.status) + '</span>');
    return b.join(' ');
}

// Fill the step-1 option list from the current search query, binding each
// option's click. Called on open and on every keystroke (list only — the
// search input keeps focus + caret position).
function renderMergeOptionList() {
    const modal = document.querySelector('.merge-modal');
    if (!modal || !mergeModalState) return;
    const st = mergeModalState;
    const origin = singerByName(st.origin);
    if (!origin) return;
    const list = modal.querySelector('.merge-option-list');
    if (!list) return;

    const q = st.query.trim().toLowerCase();
    const sim = (s) => singerNameSimilarity(st.origin, s.name);
    const others = (singerStatsData || [])
        .filter(s => s.name.toLowerCase() !== st.origin.toLowerCase())
        .filter(s => !q || s.name.toLowerCase().includes(q))
        // Likely duplicates of this name first ("Ashlee" → "Ashlee R"), then
        // real-device sessions (most likely merge intent), then by name.
        .sort((a, b) => {
            const as = sim(a), bs = sim(b);
            if (as !== bs) return bs - as;
            const ad = (a.session && a.session.has_device) ? 0 : 1;
            const bd = (b.session && b.session.has_device) ? 0 : 1;
            if (ad !== bd) return ad - bd;
            return a.name.localeCompare(b.name);
        });

    list.innerHTML = others.map((s, i) => {
        const likely = sim(s) > 0;
        return '<button class="merge-option' + (likely ? ' merge-option-likely' : '')
            + (i === 0 ? ' merge-option-top' : '') + '" data-name="' + escAttr(s.name) + '">'
            + '<span class="merge-option-name">' + escHtml(s.name) + '</span>'
            + '<span class="merge-option-badges">'
            + (likely ? '<span class="merge-badge merge-badge-likely">likely match</span> ' : '')
            + singerBadgesHtml(s) + '</span>'
            + '</button>';
    }).join('') || '<div class="merge-empty">No matching singers.</div>';

    list.querySelectorAll('.merge-option').forEach(btn => {
        btn.onclick = () => {
            st.partner = btn.getAttribute('data-name');
            // Default keeper: the phone-linked singer when exactly one has a
            // device (the KJ's stated preference); else the picked partner.
            const p = singerByName(st.partner);
            const oDev = !!(origin.session && origin.session.has_device);
            const pDev = !!(p && p.session && p.session.has_device);
            if (oDev && !pDev) st.keep = origin.name;
            else st.keep = st.partner;
            renderMergeModal();
        };
    });
}

function renderMergeModal() {
    const modal = document.querySelector('.merge-modal');
    if (!modal || !mergeModalState) return;
    const st = mergeModalState;
    const origin = singerByName(st.origin);
    if (!origin) { closeMergeModal(); return; }

    if (!st.partner) {
        // Step 1 — pick who to merge with. Static shell rendered once; only the
        // option list re-renders on search input so the caret never jumps.
        modal.innerHTML =
            '<div class="merge-modal-head">'
            +   '<h3>Merge “' + escHtml(origin.name) + '”</h3>'
            +   '<button class="merge-modal-close" title="Close">&times;</button>'
            + '</div>'
            + '<div class="merge-modal-sub">' + escHtml(origin.name) + ' ' + singerBadgesHtml(origin) + '</div>'
            + '<input class="merge-search" type="text" placeholder="Search singers…" value="' + escAttr(st.query) + '">'
            + '<div class="merge-option-list"></div>'
            + '<div class="merge-hint">Pick the singer this person should be combined with '
            +   '(likely matches are listed first — Enter picks the top one). '
            +   'You’ll confirm which name is kept next.</div>';

        modal.querySelector('.merge-modal-close').onclick = closeMergeModal;
        const search = modal.querySelector('.merge-search');
        search.oninput = () => { st.query = search.value; renderMergeOptionList(); };
        // Enter picks the top option — with a likely match ranked first, that's
        // usually the whole merge without typing anything.
        search.onkeydown = (e) => {
            if (e.key !== 'Enter') return;
            const top = modal.querySelector('.merge-option');
            if (top) { e.preventDefault(); top.click(); }
        };
        renderMergeOptionList();
        search.focus();
        return;
    }

    // Step 2 — confirm direction.
    const partner = singerByName(st.partner);
    if (!partner) { st.partner = null; st.keep = null; renderMergeModal(); return; }
    const keepName = st.keep;
    const removeName = (keepName.toLowerCase() === origin.name.toLowerCase()) ? partner.name : origin.name;
    const keep = singerByName(keepName);
    const remove = singerByName(removeName);

    // Post-merge totals from the UNION of both singers' entries deduped by id —
    // matches what the backend produces (merge reassigns entries; an entry both
    // singers were credited on, e.g. a shared duet, collapses to one). A naive
    // A+B sum would over-count that overlap case.
    const mergedById = {};
    for (const e of (remove.entries || [])) mergedById[e.id] = e;
    for (const e of (keep.entries || [])) mergedById[e.id] = e;
    const mergedEntries = Object.values(mergedById);
    const isDone = (e) => (e.status || '').toLowerCase().includes('done');
    const isLeft = (e) => (e.status || '').toLowerCase().includes('left');
    const combinedSung = mergedEntries.filter(isDone).length;
    const combinedQueued = mergedEntries.filter(e => !isDone(e) && !isLeft(e)).length;

    const keepDev = !!(keep.session && keep.session.has_device);
    const removeDev = !!(remove.session && remove.session.has_device);
    let warnHtml = '';
    if (removeDev && !keepDev) {
        warnHtml = '<div class="merge-warn">⚠️ You’re removing <strong>' + escHtml(remove.name)
            + '</strong>, who has a real phone session, and keeping <strong>' + escHtml(keep.name)
            + '</strong>, who doesn’t. You usually want to keep the phone-linked singer — use Swap.</div>';
    }
    let deviceNoteHtml = '';
    if (keepDev) {
        deviceNoteHtml = '<div class="merge-note">' + escHtml(keep.name)
            + ' has a linked phone session, so they’ll now see ' + escHtml(remove.name)
            + '’s songs in their history (and any SMS/notifications stay on their number).</div>';
    }

    modal.innerHTML =
        '<div class="merge-modal-head">'
        +   '<h3>Confirm merge</h3>'
        +   '<button class="merge-modal-close" title="Close">&times;</button>'
        + '</div>'
        + '<div class="merge-confirm">'
        +   '<div class="merge-side merge-keep">'
        +     '<div class="merge-side-tag">✓ KEEP</div>'
        +     '<div class="merge-side-name">' + escHtml(keep.name) + '</div>'
        +     '<div class="merge-side-badges">' + singerBadgesHtml(keep) + '</div>'
        +   '</div>'
        +   '<div class="merge-arrow">← merges in</div>'
        +   '<div class="merge-side merge-remove">'
        +     '<div class="merge-side-tag">✗ REMOVE</div>'
        +     '<div class="merge-side-name">' + escHtml(remove.name) + '</div>'
        +     '<div class="merge-side-badges">' + singerBadgesHtml(remove) + '</div>'
        +   '</div>'
        + '</div>'
        + warnHtml
        + '<div class="merge-summary">After merging, <strong>' + escHtml(keep.name)
        +   '</strong> will have <strong>' + combinedSung + ' sung</strong> and <strong>'
        +   combinedQueued + ' queued</strong>. The name “' + escHtml(remove.name)
        +   '” disappears from the list.</div>'
        + deviceNoteHtml
        + '<div class="merge-actions">'
        +   '<button class="merge-btn-back">← Back</button>'
        +   '<button class="merge-btn-swap">⇄ Swap (keep ' + escHtml(remove.name) + ')</button>'
        +   '<button class="merge-btn-confirm">Merge — keep ' + escHtml(keep.name) + '</button>'
        + '</div>';

    modal.querySelector('.merge-modal-close').onclick = closeMergeModal;
    modal.querySelector('.merge-btn-back').onclick = () => { st.partner = null; st.keep = null; renderMergeModal(); };
    modal.querySelector('.merge-btn-swap').onclick = () => { st.keep = remove.name; renderMergeModal(); };
    modal.querySelector('.merge-btn-confirm').onclick = () => {
        closeMergeModal();
        singerAction('merge', { source_name: remove.name, target_name: keep.name });
    };
}

function enterRotationEditMode(row, entry, focusTarget) {
    // Don't double-enter edit mode
    if (row.classList.contains('rotation-editing')) return;
    row.classList.add('rotation-editing');

    const info = row.querySelector('.rotation-info');
    const actions = row.querySelector('.rotation-actions');

    // Save original content for cancel
    const origInfoHTML = info.innerHTML;
    const origActionsHTML = actions.innerHTML;

    // --- Edit pill state (local to this edit session) ---
    let editPills = [];
    if (entry.singers_json) {
        try { editPills = JSON.parse(entry.singers_json); } catch (e) { editPills = [entry.singer]; }
    } else {
        editPills = [entry.singer];
    }

    function renderEditPills() {
        container.querySelectorAll('.singer-pill').forEach(el => el.remove());
        editPills.forEach((name, idx) => {
            const pill = document.createElement('span');
            pill.className = 'singer-pill';
            pill.textContent = name;
            const x = document.createElement('span');
            x.className = 'singer-pill-x';
            x.textContent = '\u00d7';
            x.onclick = (ev) => {
                ev.stopPropagation();
                editPills.splice(idx, 1);
                renderEditPills();
                singerInput.focus();
            };
            pill.appendChild(x);
            container.insertBefore(pill, singerInput);
        });
    }

    function getEditSingers() {
        const remaining = singerInput.value.trim();
        const all = [...editPills];
        if (remaining) all.push(remaining);
        return all;
    }

    // Replace info with pill input + song input
    info.innerHTML = '';
    const container = document.createElement('div');
    container.className = 'singer-input-container';
    container.onclick = () => singerInput.focus();

    const singerInput = document.createElement('input');
    singerInput.type = 'text';
    singerInput.className = 'rotation-edit-singer';
    singerInput.placeholder = 'Singer name';
    singerInput.autocomplete = 'off';
    container.appendChild(singerInput);

    // Clear pre-populated pills, render them inside container
    renderEditPills();
    attachSingerSuggest(singerInput, {
        onPick: (name) => { editPills.push(name); renderEditPills(); },
        getExcluded: () => editPills,
    });

    const songInput = document.createElement('input');
    songInput.type = 'text';
    songInput.className = 'rotation-edit-input rotation-edit-song';
    songInput.value = entry.song_artist || '';
    songInput.placeholder = 'Song & Artist';

    info.appendChild(container);
    info.appendChild(songInput);

    // Replace actions with save/cancel/delete
    actions.innerHTML = '';
    const saveBtn = document.createElement('button');
    saveBtn.className = 'rotation-btn rotation-btn-save';
    saveBtn.textContent = 'Save';
    saveBtn.onclick = (e) => {
        e.stopPropagation();
        const singers = getEditSingers();
        if (singers.length === 0) { singerInput.focus(); return; }
        const newSong = songInput.value.trim();
        saveRotationEdit(entry.id, singers, newSong);
    };

    const cancelBtn = document.createElement('button');
    cancelBtn.className = 'rotation-btn rotation-btn-cancel';
    cancelBtn.textContent = 'Cancel';
    cancelBtn.onclick = (e) => {
        e.stopPropagation();
        info.innerHTML = origInfoHTML;
        actions.innerHTML = origActionsHTML;
        row.classList.remove('rotation-editing');
        // Re-render to restore event listeners
        renderRotation(rotationData);
    };

    const delBtn = document.createElement('button');
    delBtn.className = 'rotation-btn rotation-btn-delete';
    delBtn.textContent = 'Delete';
    delBtn.onclick = (e) => {
        e.stopPropagation();
        deleteRotationEntry(entry.id, entry.singer);
    };

    actions.appendChild(saveBtn);
    actions.appendChild(cancelBtn);
    actions.appendChild(delBtn);

    // Land the cursor where the KJ clicked: the song field when they
    // shift-clicked the song text, otherwise the singer field.
    if (focusTarget === 'song') {
        songInput.focus();
        songInput.select();
    } else {
        singerInput.focus();
    }

    // Stop all events from bubbling out of edit inputs
    [singerInput, songInput].forEach(input => {
        input.addEventListener('click', (e) => e.stopPropagation());
        input.addEventListener('keyup', (e) => e.stopPropagation());
    });

    // Singer input: Tab/comma/& create pills, Backspace removes, Enter moves to song
    singerInput.addEventListener('keydown', (e) => {
        e.stopPropagation();
        const val = singerInput.value;
        if ((e.key === 'Tab' || e.key === ',' || e.key === '&') && val.trim()) {
            e.preventDefault();
            editPills.push(val.trim());
            singerInput.value = '';
            renderEditPills();
            return;
        }
        if (e.key === 'Backspace' && !val && editPills.length > 0) {
            editPills.pop();
            renderEditPills();
            return;
        }
        if (e.key === 'Enter') { e.preventDefault(); songInput.focus(); songInput.select(); }
        else if (e.key === 'Escape') { cancelBtn.click(); }
    });
    songInput.addEventListener('keydown', (e) => {
        e.stopPropagation();
        if (e.key === 'Enter') { saveBtn.click(); }
        else if (e.key === 'Escape') { cancelBtn.click(); }
    });
}

async function saveRotationEdit(entryId, singers, songArtist) {    showRotationIndicator('spin');
    try {
        const response = await fetch('/rotation/edit', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: entryId, singers, song_artist: songArtist })
        });
        const data = await response.json();
        if (!response.ok) {
            showRotationIndicator('error');
            return;
        }
        if (data.entries) {
            rotationData = data.entries;
            // Clear editing state so renderRotation doesn't skip the re-render
            const editingRow = document.querySelector('.rotation-editing');
            if (editingRow) editingRow.classList.remove('rotation-editing');
            renderRotation(rotationData);
        }
        showRotationIndicator('success');
    } catch (e) {
        showRotationIndicator('error');
    }
}

async function deleteRotationEntry(entryId, singerName) {
    if (!confirm(`Delete "${singerName}" from rotation?`)) return;    showRotationIndicator('spin');
    try {
        const response = await fetch('/rotation/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: entryId })
        });
        const data = await response.json();
        if (!response.ok) {
            showRotationIndicator('error');
            return;
        }
        if (data.entries) {
            rotationData = data.entries;
            // Clear editing state so renderRotation doesn't skip the re-render
            const editingRow = document.querySelector('.rotation-editing');
            if (editingRow) editingRow.classList.remove('rotation-editing');
            renderRotation(rotationData);
        }
        showRotationIndicator('success');
    } catch (e) {
        showRotationIndicator('error');
    }
}

function copyRotationText(el) {
    navigator.clipboard.writeText(el.textContent).then(() => {
        el.classList.add('rotation-copied');
        setTimeout(() => el.classList.remove('rotation-copied'), 600);
    });
}

// Prominent, auto-dismissing toast for playability problems — a tier-1 reject
// (file won't play, so it was NOT added/uploaded) or a click on a tier-2 ⚠️
// badge. The KJ needs to actually see WHY, not hunt the log panel. Click to
// dismiss; auto-hides after 7s.
// --- Variant warning (rotation entry version_warning) -----------------------
// Set server-side when a linked YouTube video's own title says it's a variant
// (KaraokeNerds can list a Simlish parody as the plain song). Warning only.
const VERSION_WARNING_LABELS = {
    parody: 'Parody?', short: 'Shortened?', long: 'Extended', live: 'Live',
    acoustic: 'Acoustic', cover: 'Cover', remix: 'Remix', partial: 'Part only',
    key: 'Key changed', lyrics: 'Lyrics unsure', superseded: 'Old upload',
};

function parseVersionWarning(entry) {
    if (!entry || !entry.version_warning) return null;
    try {
        const w = JSON.parse(entry.version_warning);
        return (w && VERSION_WARNING_LABELS[w.kind]) ? w : null;
    } catch (e) {
        return null;
    }
}

function versionWarningLabel(kind) {
    return VERSION_WARNING_LABELS[kind] || 'Variant?';
}

function buildVersionWarningChip(entry, w) {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'rotation-version-warning';
    chip.textContent = '⚠ ' + versionWarningLabel(w.kind);
    chip.title = 'YouTube calls this video: "' + w.youtube_title + '"';
    chip.onclick = (ev) => {
        ev.stopPropagation();
        showVersionWarning(entry, w);
    };
    return chip;
}

function setNowPlayingVersionWarning(npTitle, entry) {
    let slot = document.getElementById('np-version-warning');
    const w = parseVersionWarning(entry);
    if (!w) {
        if (slot) slot.remove();
        return;
    }
    if (!slot) {
        slot = document.createElement('span');
        slot.id = 'np-version-warning';
        npTitle.insertAdjacentElement('afterend', slot);
    }
    slot.replaceChildren(buildVersionWarningChip(entry, w));
}

function hideVersionWarning() {
    const panel = document.getElementById('version-warning-panel');
    if (panel) panel.classList.add('hidden');
}

function showVersionWarning(entry, w) {
    let panel = document.getElementById('version-warning-panel');
    if (!panel) {
        panel = document.createElement('div');
        panel.id = 'version-warning-panel';
        panel.className = 'version-warning-panel';
        panel.setAttribute('role', 'dialog');
        document.body.appendChild(panel);
    }
    const head = document.createElement('div');
    head.className = 'version-warning-head';
    const title = document.createElement('strong');
    title.textContent = '⚠ ' + versionWarningLabel(w.kind) + ' — ' + (entry.singer || '');
    const close = document.createElement('button');
    close.className = 'version-warning-close';
    close.setAttribute('aria-label', 'Close');
    close.textContent = '×';
    close.onclick = hideVersionWarning;
    head.append(title, close);
    const body = document.createElement('p');
    body.textContent = 'YouTube calls this video: "' + w.youtube_title + '"'
        + (w.channel ? ' (' + w.channel + ')' : '');
    const pick = document.createElement('button');
    pick.className = 'version-warning-pick';
    pick.textContent = 'Pick another version';
    pick.onclick = () => {
        hideVersionWarning();
        openLinkSearch(entry.id, entry.song_artist || '');
    };
    panel.replaceChildren(head, body, pick);
    panel.classList.remove('hidden');
}

function showPlayabilityToast(message) {
    let toast = document.getElementById('playability-toast');
    if (!toast) {
        toast = document.createElement('div');
        toast.id = 'playability-toast';
        toast.className = 'playability-toast';
        toast.onclick = () => toast.classList.add('hidden');
        document.body.appendChild(toast);
    }
    toast.textContent = message;
    toast.classList.remove('hidden');
    clearTimeout(toast._dismissTimer);
    toast._dismissTimer = setTimeout(() => toast.classList.add('hidden'), 7000);
}

function showRotationIndicator(state) {
    const el = document.getElementById('rotation-indicator');
    el.className = 'rotation-indicator';
    if (state === 'spin') {
        el.classList.add('spinning');
    } else if (state === 'success') {
        el.classList.add('success');
        setTimeout(() => el.classList.add('hidden'), 1500);
    } else if (state === 'error') {
        el.classList.add('error');
        setTimeout(() => el.classList.add('hidden'), 3000);
    } else {
        el.classList.add('hidden');
    }
}

async function playAndAdvanceRotation(entry, idx, entries) {
    playMedia(entry.file_path, entry.id);
    advanceRotationStatus(entry, idx, entries);
    // Auto-text the next singer: only when the KJ pressed play on the TOP
    // rotation entry (slot 1). Any earlier armed timer is cancelled first so a
    // fresh play never leaves a stale one running.
    if (idx === 0) armAutoTextNextSinger(entry.id, entry.file_path);
    else cancelAutoTextNextSinger();
}

// --- Auto-text-next-singer (opt-in via Requests settings) -------------------
//
// Mirrors what the KJ does by hand: press play on slot 1, wait to be sure the
// singer actually showed up, then text the slot-2 singer "you're up next". We
// arm a 20s timer on the slot-1 play; if the song is STILL playing when it
// fires we auto-send. If the KJ stopped it early (singer was a no-show) the
// still-playing guard fails and nothing is sent — no misleading text.
const AUTO_TEXT_NEXT_DELAY_MS = 20000;
let _autoTextTimer = null;

function cancelAutoTextNextSinger() {
    if (_autoTextTimer) { clearTimeout(_autoTextTimer); _autoTextTimer = null; }
}

function armAutoTextNextSinger(playedEntryId, playedPath) {
    cancelAutoTextNextSinger();
    if (playedEntryId == null || !playedPath) return;
    if (typeof SingRequests === 'undefined' ||
        !SingRequests.autoSmsNextEnabled || !SingRequests.autoSmsNextEnabled()) return;
    _autoTextTimer = setTimeout(() => {
        _autoTextTimer = null;
        maybeAutoTextNextSinger(playedEntryId, playedPath);
    }, AUTO_TEXT_NEXT_DELAY_MS);
}

async function maybeAutoTextNextSinger(playedEntryId, playedPath) {
    // Still-playing guard: the slot-1 song the KJ started must still be the one
    // loaded on screen. currentPlayingPath is the stable signal — it's cleared
    // by the /status poll the moment playback stops, so an early stop (no-show
    // singer) makes this fail and we send nothing. We deliberately don't also
    // gate on the live 'playing' state, which flickers transiently to 'stopped'
    // on VLC/mpv and would suppress a valid send (backend applies the same rule).
    if (currentPlayingPath !== playedPath) return;

    // Resolve the up-next singer at FIRE time (slot 2 = second rotation row),
    // not from the snapshot when the timer was armed — if the KJ reordered, the
    // person now in slot 2 is the one genuinely up next. rotationData excludes
    // done/left entries and is ordered by position, so [0]=slot 1, [1]=slot 2.
    if (!Array.isArray(rotationData)) return;
    // Only proceed if slot 1 is STILL the exact entry we started. Match on the
    // rotation entry ID (globally unique) — file_path is NOT unique (two singers
    // can queue the same karaoke file), so a same-file requeue could otherwise
    // slip past this guard and text the wrong "up next" singer.
    const cur = rotationData[0];
    if (!cur || cur.id !== playedEntryId || cur.file_path !== playedPath) return;
    const next = rotationData[1];
    if (!next) return;
    const sms = next.sms || {};
    // Only when SMS is configured, the singer has a phone on file, and no text
    // has gone out for this entry yet. The backend re-checks all of this too.
    if (!sms.configured || !sms.available || sms.last_sent_at) return;

    try {
        const resp = await fetch('/rotation/sms/auto-send', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ entry_id: next.id, playing_entry_id: cur.id }),
        });
        const data = await resp.json().catch(() => ({}));
        if (resp.ok && data.sent) {
            log('Auto-texted next singer: ' + (next.singer || '') + ' (you’re up next)', 'success');
            fetchRotation();
        } else if (!resp.ok) {
            // A real failure (e.g. Telnyx error / opt-out) — note it quietly.
            log('Auto-text to next singer not sent: ' + (data.error || ('HTTP ' + resp.status)), 'error');
        }
        // resp.ok but data.sent false (skipped: already_sent / no_target /
        // disabled) is an expected non-event — stay silent.
    } catch (e) {
        log('Auto-text to next singer failed: ' + e.message, 'error');
    }
}

async function advanceRotationStatus(entry, idx, entries) {
    // Mark current → Now Singing and next → Up Next in ONE request so the
    // advance is a single undo step (one server-side checkpoint), not two.
    const updates = [{ id: entry.id, status: 'Now Singing' }];
    const nextEntry = entries[idx + 1];
    if (nextEntry) updates.push({ id: nextEntry.id, status: 'Up Next' });
    showRotationIndicator('spin');
    try {
        const response = await fetch('/rotation/status', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ updates }),
        });
        const data = await response.json();
        if (data.entries) { rotationData = data.entries; renderRotation(rotationData); }
        showRotationIndicator(response.ok ? 'success' : 'error');
    } catch (e) {
        showRotationIndicator('error');
    }
}

// ---------------------------------------------------------------------------
// SMS preview + send (manual "you’re up" texts from the rotation row)
// ---------------------------------------------------------------------------

// Collapse a raw sms_log status into one of three UI states.
//   'delivered' — carrier confirmed delivery (green ✓)
//   'failed'    — send-time error OR delivery-receipt failure (red ✗ + Retry)
//   'pending'   — accepted by Telnyx, awaiting the DLR (amber ⋯). Default for
//                 'sent'/'queued'/'sending' and any unrecognised non-null status.
// Failure set must include the DLR statuses ('delivery_failed'), not just the
// send-time 'failed' — that omission is why bounces were silent.
function smsDeliveryState(status) {
    if (status === 'delivered') return 'delivered';
    if (status === 'failed' || status === 'delivery_failed' || status === 'sending_failed') {
        return 'failed';
    }
    return 'pending';
}

function formatSmsTimestamp(serverTs) {
    // Server returns "YYYY-MM-DD HH:MM:SS" in localtime. Format as H:MM AM/PM.
    if (!serverTs) return '';
    const m = serverTs.match(/(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})/);
    if (!m) return serverTs;
    const d = new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]);
    return d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}

function format24h(serverTs) {
    // Server returns "YYYY-MM-DD HH:MM:SS" in localtime. Format as 24-hour
    // "HH:MM" (leading zeros kept) — compact enough to live inside the SMS
    // button without widening it.
    if (!serverTs) return '';
    const m = String(serverTs).match(/(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})/);
    return m ? m[4] + ':' + m[5] : serverTs;
}

function closeAnySmsPanel() {
    document.querySelectorAll('.sms-preview-panel').forEach(p => p.remove());
}

function closeSmsDetails() {
    document.querySelectorAll('.sms-details-modal').forEach(m => m.remove());
    document.removeEventListener('keydown', _smsDetailsEsc);
}

function _smsDetailsEsc(e) {
    if (e.key === 'Escape') closeSmsDetails();
}

// Details modal for a row whose SMS has already been sent: exact message body,
// send time, delivery status, and an expandable technical-info section. A
// Resend button hands off to the normal compose/send panel.
async function openSmsDetails(row, entry) {
    closeSmsDetails();
    const modal = document.createElement('div');
    modal.className = 'modal-backdrop sms-details-modal';
    modal.onclick = (e) => { if (e.target === modal) closeSmsDetails(); };
    modal.innerHTML = '<div class="modal-content"><div class="sms-details-loading">'
        + 'Loading details…</div></div>';
    document.body.appendChild(modal);
    document.addEventListener('keydown', _smsDetailsEsc);

    let d;
    try {
        const resp = await fetch('/rotation/sms/detail', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ entry_id: entry.id }),
        });
        d = await resp.json();
        if (!resp.ok) throw new Error(d && d.error ? d.error : 'HTTP ' + resp.status);
    } catch (err) {
        modal.querySelector('.modal-content').innerHTML =
            '<div class="sms-preview-error"></div>';
        modal.querySelector('.sms-preview-error').textContent =
            'Could not load SMS details: ' + err.message;
        return;
    }

    const state = smsDeliveryState(d.status);
    const icon = state === 'delivered' ? '✓' : state === 'failed' ? '✗' : '⋯';
    const statusLabel = state === 'delivered' ? 'Delivered'
        : state === 'failed' ? 'Delivery failed' : 'Sent — awaiting delivery receipt';

    const content = document.createElement('div');
    content.className = 'modal-content';

    // Header
    const header = document.createElement('div');
    header.className = 'modal-header';
    const h3 = document.createElement('h3');
    h3.textContent = 'SMS to ' + (entry.singer || d.phone_e164 || 'singer');
    const close = document.createElement('button');
    close.className = 'modal-close';
    close.innerHTML = '&times;';
    close.onclick = closeSmsDetails;
    header.appendChild(h3);
    header.appendChild(close);
    content.appendChild(header);

    // Status + recipient line
    const status = document.createElement('div');
    status.className = 'sms-details-status sms-details-status-' + state;
    status.textContent = icon + ' ' + statusLabel
        + (d.sent_at ? ' · sent ' + format24h(d.sent_at) : '');
    content.appendChild(status);

    const to = document.createElement('div');
    to.className = 'sms-details-to';
    to.textContent = 'To: ' + (d.phone_e164 || '—');
    content.appendChild(to);

    // The message body — editable, prefilled with what was actually sent, so
    // the KJ can tweak the text before resending a fresh message.
    const bodyLabel = document.createElement('div');
    bodyLabel.className = 'sms-details-label';
    bodyLabel.textContent = 'Message — edit before resending';
    content.appendChild(bodyLabel);
    const body = document.createElement('textarea');
    body.className = 'sms-preview-body';
    body.value = d.body || '';
    content.appendChild(body);

    // Char / segment counter (mirrors the compose panel).
    const meta = document.createElement('div');
    meta.className = 'sms-preview-meta';
    const lenSpan = document.createElement('span');
    const segSpan = document.createElement('span');
    const updateMeta = () => {
        const len = body.value.length;
        const segs = len === 0 ? 0 : (len <= 160 ? 1 : Math.ceil(len / 153));
        lenSpan.textContent = len + ' chars';
        segSpan.textContent = segs + ' segment' + (segs === 1 ? '' : 's');
        lenSpan.className = 'sms-meta-len' +
            (len > 1600 ? ' sms-meta-over' : len > 160 ? ' sms-meta-multi' : '');
    };
    meta.appendChild(lenSpan);
    meta.appendChild(document.createTextNode(' · '));
    meta.appendChild(segSpan);
    content.appendChild(meta);
    body.addEventListener('input', updateMeta);
    updateMeta();

    // If it failed, surface the reason up front (not buried in tech info).
    if (state === 'failed' && d.error) {
        const errBox = document.createElement('div');
        errBox.className = 'sms-details-error';
        errBox.textContent = 'Failure reason: ' + d.error;
        content.appendChild(errBox);
    }

    // Expandable technical info
    const tech = document.createElement('details');
    tech.className = 'sms-details-tech';
    const summary = document.createElement('summary');
    summary.textContent = 'Technical info';
    tech.appendChild(summary);
    const rows = [
        ['Telnyx message ID', d.telnyx_message_id || '—'],
        ['Raw status', d.status || '—'],
        ['Error', d.error || 'none'],
        ['Sent at', d.sent_at || '—'],
        ['Sent from device', d.kj_user_agent || '—'],
    ];
    rows.forEach(([k, v]) => {
        const r = document.createElement('div');
        r.className = 'sms-details-tech-row';
        const kEl = document.createElement('span');
        kEl.className = 'sms-details-tech-key';
        kEl.textContent = k;
        const vEl = document.createElement('span');
        vEl.className = 'sms-details-tech-val';
        vEl.textContent = v;
        r.appendChild(kEl);
        r.appendChild(vEl);
        tech.appendChild(r);
    });
    content.appendChild(tech);

    // Actions
    const actions = document.createElement('div');
    actions.className = 'sms-details-actions';
    const errEl = document.createElement('div');
    errEl.className = 'sms-details-error';
    errEl.style.display = 'none';
    const closeBtn = document.createElement('button');
    closeBtn.className = 'sms-preview-cancel-btn';
    closeBtn.textContent = 'Close';
    closeBtn.onclick = closeSmsDetails;
    const resend = document.createElement('button');
    resend.className = 'sms-preview-send-btn';
    const resendLabel = state === 'failed' ? '✉ Retry send' : '✉ Resend';
    resend.textContent = resendLabel;
    // Send the (possibly edited) body directly as a fresh message.
    const doResend = async () => {
        const text = body.value.trim();
        if (!text) {
            errEl.textContent = 'Message is empty.';
            errEl.style.display = '';
            return;
        }
        errEl.style.display = 'none';
        resend.disabled = true;
        closeBtn.disabled = true;
        resend.textContent = 'Sending…';
        try {
            const resp = await fetch('/rotation/sms/send', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ entry_id: entry.id, body: body.value }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || !data.success) {
                errEl.textContent = data.error || ('Send failed (HTTP ' + resp.status + ')');
                errEl.style.display = '';
                resend.disabled = false;
                closeBtn.disabled = false;
                resend.textContent = resendLabel;
                return;
            }
            closeSmsDetails();
            showRotationIndicator('success');
            fetchRotation();
        } catch (e) {
            errEl.textContent = 'Send failed: ' + e.message;
            errEl.style.display = '';
            resend.disabled = false;
            closeBtn.disabled = false;
            resend.textContent = resendLabel;
        }
    };
    resend.onclick = doResend;
    content.appendChild(errEl);
    actions.appendChild(resend);
    actions.appendChild(closeBtn);
    content.appendChild(actions);

    // Cmd/Ctrl+Enter in the message field resends.
    body.addEventListener('keydown', (e) => {
        if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
            e.preventDefault();
            if (!resend.disabled) doResend();
        }
    });

    modal.replaceChildren(content);
}

async function openSmsPreview(row, entry) {
    closeAnySmsPanel();

    // Insert a placeholder panel immediately so the click feels responsive.
    const panel = document.createElement('div');
    panel.className = 'sms-preview-panel';
    panel.innerHTML = '<div class="sms-preview-loading">Loading preview…</div>';
    row.parentNode.insertBefore(panel, row.nextSibling);

    let preview;
    try {
        const resp = await fetch('/rotation/sms/preview', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ entry_id: entry.id }),
        });
        preview = await resp.json();
        if (!resp.ok) {
            panel.innerHTML = '';
            const err = document.createElement('div');
            err.className = 'sms-preview-error';
            err.textContent = preview.error || ('Preview failed (HTTP ' + resp.status + ')');
            panel.appendChild(err);
            const close = document.createElement('button');
            close.className = 'sms-preview-close-btn';
            close.textContent = 'Close';
            close.onclick = () => panel.remove();
            panel.appendChild(close);
            return;
        }
    } catch (e) {
        panel.innerHTML = '';
        const err = document.createElement('div');
        err.className = 'sms-preview-error';
        err.textContent = 'Preview failed: ' + e.message;
        panel.appendChild(err);
        return;
    }

    panel.innerHTML = '';
    const header = document.createElement('div');
    header.className = 'sms-preview-header';
    header.innerHTML = 'Send SMS to <strong>' + escHtml(preview.first_name || entry.singer || '') +
        '</strong> <span class="sms-preview-phone">' + escHtml(preview.phone_e164) + '</span>';
    panel.appendChild(header);

    const textarea = document.createElement('textarea');
    textarea.className = 'sms-preview-body';
    textarea.value = preview.body;
    panel.appendChild(textarea);

    const meta = document.createElement('div');
    meta.className = 'sms-preview-meta';
    const lenSpan = document.createElement('span');
    const segSpan = document.createElement('span');
    const updateMeta = () => {
        const len = textarea.value.length;
        const segs = len === 0 ? 0 : (len <= 160 ? 1 : Math.ceil(len / 153));
        lenSpan.textContent = len + ' chars';
        segSpan.textContent = segs + ' segment' + (segs === 1 ? '' : 's');
        lenSpan.className = 'sms-meta-len' +
            (len > 1600 ? ' sms-meta-over' : len > 160 ? ' sms-meta-multi' : '');
    };
    meta.appendChild(lenSpan);
    meta.appendChild(document.createTextNode(' · '));
    meta.appendChild(segSpan);
    panel.appendChild(meta);
    textarea.addEventListener('input', updateMeta);
    updateMeta();

    const actions = document.createElement('div');
    actions.className = 'sms-preview-actions';
    const errEl = document.createElement('div');
    errEl.className = 'sms-preview-error';
    errEl.style.display = 'none';
    actions.appendChild(errEl);

    const cancelBtn = document.createElement('button');
    cancelBtn.className = 'sms-preview-cancel-btn';
    cancelBtn.textContent = 'Cancel';
    cancelBtn.onclick = () => panel.remove();
    actions.appendChild(cancelBtn);

    const sendBtn = document.createElement('button');
    sendBtn.className = 'sms-preview-send-btn';
    sendBtn.textContent = 'Send';
    const doSend = async () => {
        errEl.style.display = 'none';
        sendBtn.disabled = true;
        cancelBtn.disabled = true;
        sendBtn.textContent = 'Sending…';
        try {
            const resp = await fetch('/rotation/sms/send', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ entry_id: entry.id, body: textarea.value }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || !data.success) {
                errEl.textContent = data.error || ('Send failed (HTTP ' + resp.status + ')');
                errEl.style.display = '';
                sendBtn.disabled = false;
                cancelBtn.disabled = false;
                sendBtn.textContent = 'Retry';
                return;
            }
            panel.remove();
            showRotationIndicator('success');
            // Refresh row data so the ✉ marker updates.
            fetchRotation();
        } catch (e) {
            errEl.textContent = 'Send failed: ' + e.message;
            errEl.style.display = '';
            sendBtn.disabled = false;
            cancelBtn.disabled = false;
            sendBtn.textContent = 'Retry';
        }
    };
    sendBtn.onclick = doSend;
    actions.appendChild(sendBtn);
    panel.appendChild(actions);

    textarea.focus();
    textarea.setSelectionRange(textarea.value.length, textarea.value.length);

    // Keyboard shortcuts within the textarea.
    textarea.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') { e.preventDefault(); panel.remove(); return; }
        if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
            e.preventDefault();
            if (!sendBtn.disabled) doSend();
        }
    });
}

async function updateRotationStatus(entryId, status) {
    showRotationIndicator('spin');
    try {
        const response = await fetch('/rotation/status', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: entryId, status: status })
        });
        const data = await response.json();
        if (!response.ok) {
            showRotationIndicator('error');
            return;
        }
        if (data.entries) {
            rotationData = data.entries;
            renderRotation(rotationData);
        }
        showRotationIndicator('success');
    } catch (e) {
        showRotationIndicator('error');
    }
}

async function autoOrderRotation() {
    showRotationIndicator('spin');
    try {
        const response = await fetch('/rotation/auto-order', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({}),
        });
        const data = await response.json();
        if (!response.ok || data.success === false) {
            showRotationIndicator('error');
            log('Auto Order failed: ' + (data.error || 'unknown error'), 'error');
            return;
        }
        if (data.entries) {
            rotationData = data.entries;
            renderRotation(rotationData);
            if (data.singer_stats) renderSingerStats(data.singer_stats);
        }
        if (data.history) rotationHistory.updateButtons(data.history);
        showRotationIndicator('success');
        log(data.changed ? 'Auto Order applied.' : 'Auto Order: already in order.', 'success');
    } catch (e) {
        showRotationIndicator('error');
    }
}

// Set the Auto Order bump (priority bias) on one entry. The backend applies the
// bias then re-runs Auto Order, returning the same payload shape as autoOrderRotation.
async function setRotationPriority(entryId, bias) {
    showRotationIndicator('spin');
    try {
        const response = await fetch('/rotation/set-priority', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: entryId, bias }),
        });
        const data = await response.json();
        if (!response.ok || data.success === false) {
            showRotationIndicator('error');
            log('Priority change failed: ' + (data.error || 'unknown error'), 'error');
            return;
        }
        if (data.entries) {
            rotationData = data.entries;
            renderRotation(rotationData);
            if (data.singer_stats) renderSingerStats(data.singer_stats);
        }
        if (data.history) rotationHistory.updateButtons(data.history);
        showRotationIndicator('success');
    } catch (e) {
        showRotationIndicator('error');
    }
}

async function moveRotationEntry(entryId, newPosition) {    showRotationIndicator('spin');
    try {
        const response = await fetch('/rotation/move', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: entryId, new_position: newPosition })
        });
        const data = await response.json();
        if (!response.ok) {
            showRotationIndicator('error');
            return;
        }
        if (data.entries) {
            rotationData = data.entries;
            renderRotation(rotationData);
        }
        showRotationIndicator('success');
    } catch (e) {
        showRotationIndicator('error');
    }
}

async function fetchSyncStatus() {
    try {
        const resp = await fetch('/rotation/sync-status');
        if (!resp.ok) return;
        const data = await resp.json();
        const dot = document.getElementById('rotation-sync-dot');
        if (!dot) return;
        dot.className = 'rotation-sync-dot';
        if (data.is_online) {
            dot.classList.add('sync-online');
            dot.title = 'Synced: ' + (data.last_sync || 'unknown');
        } else if (data.next_sync_in) {
            dot.classList.add('sync-offline');
            dot.title = 'Offline — sync will resume when connected';
        } else {
            dot.classList.add('sync-disabled');
            dot.title = 'Sheet sync not configured';
        }
    } catch (e) { /* ignore */ }
}
setInterval(fetchSyncStatus, 30000);

async function restoreFromSheet() {
    if (!confirm('Restore rotation from Google Sheet backup?\n\nThis will replace the current rotation with the last synced state.')) return;
    showRotationIndicator('spin');
    try {
        const resp = await fetch('/rotation/restore', { method: 'POST', headers: {'Content-Type': 'application/json'} });
        const data = await resp.json();
        if (!resp.ok) { showRotationIndicator('error'); alert('Restore failed: ' + (data.error || 'Unknown')); return; }
        if (data.entries) { rotationData = data.entries; renderRotation(rotationData); }
        showRotationIndicator('success');
    } catch (e) { showRotationIndicator('error'); }
}

function openLinkSearch(entryId, songText) {
    const form = document.getElementById('rotation-add-form');
    if (form.classList.contains('hidden')) form.classList.remove('hidden');
    // Clear any results left over from a previous link/add so a stale row can't
    // be selected against this new target before the fresh search lands.
    hideRotSearchDropdown();
    // Store the target entry ID so selectRotSearchResult can link instead of add
    form.dataset.linkTargetId = entryId;
    form.classList.add('link-mode');
    // Find the entry from rotationData for the banner
    const entry = rotationData.find(e => e.id === entryId);
    const singerName = entry ? entry.singer : '#' + entryId;
    const entrySong = entry ? entry.song_artist : '';
    const bannerText = entrySong ? singerName + ' — ' + entrySong : singerName;
    document.getElementById('rotation-link-singer-name').textContent = bannerText;
    document.getElementById('rotation-link-banner').classList.remove('hidden');
    const songInput = document.getElementById('rotation-song');
    songInput.placeholder = 'Search for song to link...';
    songInput.value = songText || '';
    songInput.select();
    songInput.focus();
    // Fire the initial search immediately (not via a debounced input event,
    // which the opening click used to cancel) so results appear without the
    // KJ having to type a throwaway character to re-trigger.
    if (songText && songText.trim().length >= 3) {
        triggerRotationSearchNow();
    }
}

function exitLinkMode() {
    const form = document.getElementById('rotation-add-form');
    delete form.dataset.linkTargetId;
    form.classList.remove('link-mode');
    document.getElementById('rotation-link-banner').classList.add('hidden');
    document.getElementById('rotation-song').placeholder = 'Song & Artist';
    document.getElementById('rotation-song').value = '';
    hideRotSearchDropdown();
    form.classList.add('hidden');
}

function toggleRotationAddForm() {
    const form = document.getElementById('rotation-add-form');
    // If in link mode, exit link mode instead of toggling
    if (form.dataset.linkTargetId) {
        exitLinkMode();
        return;
    }
    form.classList.toggle('hidden');
    if (!form.classList.contains('hidden')) {
        document.getElementById('rotation-singer').focus();
    }
}

async function addRotationEntry() {
    const singerInput = document.getElementById('rotation-singer');
    const songInput = document.getElementById('rotation-song');
    const singers = singerPillInput.getSingers();
    const songArtist = songInput.value.trim();
    if (singers.length === 0) return;

    // Cancel any pending rotation search so a late response can't pop a stale
    // dropdown whose Link/DL&Link buttons would no-op (singers already cleared).
    hideRotSearchDropdown();    showRotationIndicator('spin');
    try {
        const response = await fetch('/rotation/add', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ singers: singers, song_artist: songArtist })
        });
        const data = await response.json();
        if (!response.ok) {
            showRotationIndicator('error');
            return;
        }
        if (data.entries) {
            rotationData = data.entries;
            renderRotation(rotationData);
        }
        singerPillInput.clear();
        singerInput.value = '';
        songInput.value = '';
        singerInput.focus();
        showRotationIndicator('success');
    } catch (e) {
        hideRotSearchDropdown();
        showRotationIndicator('error');
    }
}

// --- Rotation Search-As-You-Type ---

let rotSearchTimer = null;
let rotSearchSelectedIdx = -1;
let rotSearchResults = [];
// True while a search is pending (debouncing) or in flight, so the Search
// button can show a "Searching…" indicator. Cleared by the latest search only.
let rotSearchInFlight = false;
// Monotonic id for the collapsible "more commercial versions" containers.
let rotCollapseSeq = 0;
// Bumped whenever a pending search should be discarded: each new query (so an
// older, slower in-flight request can't clobber newer results), plus submit,
// hide, and cancel. In-flight fetches capture this at start and must re-check
// before rendering, so stale responses can't resurrect or overwrite the dropdown.
let rotSearchGen = 0;

function initRotationSearch() {
    const songInput = document.getElementById('rotation-song');
    if (!songInput) return;

    songInput.addEventListener('input', () => {
        clearTimeout(rotSearchTimer);
        const query = songInput.value.trim();
        if (query.length < 3) {
            hideRotSearchDropdown();
            return;
        }
        // Show the searching indicator immediately on type so the KJ gets
        // feedback during the debounce window (and doesn't re-trigger by mashing
        // space, thinking nothing is happening).
        rotSearchInFlight = true;
        updateSearchBtn();
        // 700ms (not 300): /rotation/search does a live Karaoke Nerds scrape,
        // so a long debounce avoids firing intermediate queries on every
        // keystroke (wasted scrapes). Correctness (latest query always wins) is
        // guaranteed by rotSearchGen in doRotationSearch — the debounce only
        // cuts wasted work, so it can be generous without risking stale results.
        rotSearchTimer = setTimeout(() => doRotationSearch(query), 700);
    });

    songInput.addEventListener('keydown', (e) => {
        const dropdown = document.getElementById('rotation-search-dropdown');
        const form = document.getElementById('rotation-add-form');
        if (!dropdown || dropdown.classList.contains('hidden')) {
            if (e.key === 'Enter') addRotationEntry();
            if (e.key === 'Escape' && form && form.dataset.linkTargetId) { exitLinkMode(); return; }
            return;
        }

        // Keyboard never links a search result — attaching a version is only ever
        // an explicit click on a row's Link / Download button. (Arrow-key row
        // navigation was removed along with Enter-to-link.)
        if (e.key === 'Enter') {
            e.preventDefault();
            if (form && form.dataset.linkTargetId) {
                // Link mode: Enter just re-runs the search now (skip the debounce);
                // it must never attach a version.
                clearTimeout(rotSearchTimer);
                const q = songInput.value.trim();
                if (q.length >= 2) doRotationSearch(q);
            } else {
                // Add mode: Enter adds the singer with the typed song, unlinked.
                hideRotSearchDropdown();
                addRotationEntry();
            }
        } else if (e.key === 'Escape') {
            hideRotSearchDropdown();
            if (form && form.dataset.linkTargetId) exitLinkMode();
        } else if (e.key === 'Tab') {
            hideRotSearchDropdown();
        }
    });

    // NB: intentionally NO "close on outside click" handler. The KJ exits the
    // search via the Cancel button, Escape, Tab, or by completing a link/add.
    // Hiding on every stray click off the list forced an expensive re-search
    // (several seconds of live scraping) just to get the results back.
    updateSearchBtn();
}

async function doRotationSearch(query) {
    // Bump first so any earlier in-flight search supersedes itself: the live
    // Karaoke Nerds scrape has wildly variable latency (up to 8s), so a broad
    // earlier query (e.g. "frank") can otherwise land AFTER a newer one
    // ("frank might") and overwrite the dropdown with stale results.
    const myGen = ++rotSearchGen;
    rotSearchInFlight = true;
    updateSearchBtn();
    try {
        const resp = await fetch('/rotation/search?q=' + encodeURIComponent(query));
        if (myGen !== rotSearchGen) return;  // superseded by a newer query or save/reset
        if (!resp.ok) return;
        const data = await resp.json();
        if (myGen !== rotSearchGen) return;
        renderRotSearchDropdown(data);
    } catch (e) {
        if (myGen === rotSearchGen) hideRotSearchDropdown();
    } finally {
        // Only the latest search owns the indicator: a superseded search must
        // not clear the spinner the newer one just turned on.
        if (myGen === rotSearchGen) {
            rotSearchInFlight = false;
            updateSearchBtn();
        }
    }
}

// Run a search for the current input text right now, bypassing the type-ahead
// debounce. Wired to the Search button and the initial link-mode open.
function triggerRotationSearchNow() {
    const songInput = document.getElementById('rotation-song');
    if (!songInput) return;
    const query = songInput.value.trim();
    if (query.length < 3) { songInput.focus(); return; }
    clearTimeout(rotSearchTimer);
    doRotationSearch(query);
}

// Reflect search state on the Search button: idle shows "Search", in-flight
// shows a spinner + "Searching…".
function updateSearchBtn() {
    const btn = document.getElementById('rotation-search-btn');
    if (!btn) return;
    btn.classList.toggle('searching', rotSearchInFlight);
    btn.innerHTML = rotSearchInFlight
        ? '<span class="btn-spinner"></span>Searching…'
        : 'Search';
}

// The dropdown's MAKE row: opens the Gen modal for what was typed. Pushed onto
// rotSearchResults like any row so selectRotSearchResult can route it.
function rotMakeRowHtml() {
    const songInput = document.getElementById('rotation-song');
    const rawQuery = songInput ? songInput.value.trim() : '';
    const makeIdx = rotSearchResults.length;
    rotSearchResults.push({
        type: 'make', badge: 'MAKE', badgeClass: 'search-badge-make',
        title: 'Generate with Nomad Gen: ' + rawQuery,
        meta: 'Pick the audio, then it\u2019s added as Being Made',
        rawQuery: rawQuery,
    });
    return '<div class="rotation-search-result' + (makeIdx === rotSearchSelectedIdx ? ' selected' : '') + '" data-idx="' + makeIdx + '" onclick="selectRotSearchResult(rotSearchResults[' + makeIdx + '])">' +
        '<span class="search-badge search-badge-make">MAKE</span>' +
        '<div class="search-info">' +
            '<div class="search-title">' + escHtml('Generate with Nomad Gen: ' + rawQuery) + '</div>' +
            '<div class="search-meta">Pick the audio, then it\u2019s added as Being Made</div>' +
        '</div>' +
    '</div>';
}

function renderRotSearchDropdown(data) {
    const dropdown = document.getElementById('rotation-search-dropdown');
    if (!dropdown) return;
    rotSearchResults = [];
    rotSearchSelectedIdx = -1;

    const localResults = data.local || [];
    const knSongs = data.karaoke_nerds || [];
    const divebarVersions = data.divebar || [];
    const downloadedIdToPath = new Map(
        localMediaItems.filter(i => i.youtube_id).map(i => [i.youtube_id, i.file_path])
    );

    // Same-file dedup: a downloaded file can surface BOTH as a `local` row and
    // as a Karaoke Nerds "✓ Downloaded" row whose youtube_url resolves to the
    // exact same on-disk path. Drop the redundant local row so the file shows
    // once — the KN row carries the nicer brand/Community grouping. When no KN
    // row claims the file (KN miss/timeout) the local row stays, so there is
    // always at least one row for the file.
    const knClaimedPaths = new Set();
    for (const song of knSongs) {
        for (const track of (song.tracks || [])) {
            const vid = extractYouTubeId(track.youtube_url || '');
            const claimed = vid ? downloadedIdToPath.get(vid) : null;
            if (claimed) knClaimedPaths.add(claimed);
        }
    }
    const dedupedLocal = knClaimedPaths.size
        ? localResults.filter(m => !knClaimedPaths.has(m.path))
        : localResults;

    let html = '';

    if (localResults.length === 0 && knSongs.length === 0 && divebarVersions.length === 0) {
        html = '<div class="search-header">No results found</div>';
        html += rotMakeRowHtml();
        html += '<div class="rotation-search-hint">Click <b>Link</b> / <b>Download</b> to attach \u00B7 Esc to close</div>';
        dropdown.innerHTML = html;
        dropdown.classList.remove('hidden');
        return;
    }

    // Build a single flat list of renderable rows with priority info, then
    // sort across the WHOLE result set so community always beats commercial
    // regardless of source. Backend annotates each result with priority_rank.
    const rows = [];
    for (const match of dedupedLocal) {
        rows.push({
            kind: 'local',
            rank: typeof match.priority_rank === 'number' ? match.priority_rank : 9999,
            klass: match.priority_class || 'unknown',
            brand: match.priority_brand,
            stated: !!match.priority_stated,
            data: match,
        });
    }
    for (const song of knSongs) {
        for (const track of (song.tracks || [])) {
            rows.push({
                kind: 'kn',
                rank: typeof track.priority_rank === 'number' ? track.priority_rank : 9999,
                klass: track.priority_class || 'unknown',
                brand: track.priority_brand,
                stated: !!track.priority_stated,
                song, track,
            });
        }
    }
    // GCS-mirror (divebar) versions surfaced as their own selectable rows so
    // the KJ can pick a mirror version over a YouTube one.
    for (const dv of divebarVersions) {
        rows.push({
            kind: 'divebar',
            rank: typeof dv.priority_rank === 'number' ? dv.priority_rank : 9999,
            klass: dv.priority_class || 'unknown',
            brand: dv.priority_brand,
            stated: !!dv.priority_stated,
            data: dv,
        });
    }
    // Assign each row to a display group (Community/Commercial come from the
    // brand tier; the old "Unknown" dumping ground is split by the backend into
    // Library-folder and YouTube-trust groups). Sort by (group, brand-rank) so
    // rows in the same group are contiguous and the best option leads overall.
    rows.forEach(r => { r.group = computeRotRowGroup(r); });
    rows.sort((a, b) =>
        a.group.sort - b.group.sort
        || (a.group.label < b.group.label ? -1 : a.group.label > b.group.label ? 1 : 0)
        || a.rank - b.rank);

    // Collapse "noise" commercial downloads (non-KJ-stated brands we'd rarely
    // pick) under an expander — but only when a genuinely good option is already
    // visible (a community version, or a stated-commercial one).
    const collapseActive = rows.some(
        r => r.klass === 'community' || (r.klass === 'commercial' && r.stated));

    let prevGroupKey = null;
    let firstGroup = true;
    let collapsedHtml = '';
    let collapsedCount = 0;
    const flushCollapsed = () => {
        if (collapsedCount > 0) {
            const cid = 'rs-collapse-' + (rotCollapseSeq++);
            html += '<div class="rs-collapse-toggle" data-target="' + cid + '" data-count="' + collapsedCount + '" onclick="toggleRotCollapse(this)">'
                + '▸ ' + collapsedCount + ' more commercial version' + (collapsedCount === 1 ? '' : 's') + ' to download</div>';
            html += '<div class="rs-collapse hidden" id="' + cid + '">' + collapsedHtml + '</div>';
        }
        collapsedHtml = '';
        collapsedCount = 0;
    };

    rows.forEach((r, displayIdx) => {
        if (r.group.key !== prevGroupKey) {
            flushCollapsed(); // close out a commercial group's collapsed buffer first
            html += renderRotGroupHeader(r.group, r, firstGroup);
            prevGroupKey = r.group.key;
            firstGroup = false;
        }
        const idx = rotSearchResults.length;
        const isBest = displayIdx === 0;
        const isStarred = !!r.stated && !isBest;
        const built = buildRotRow(r, idx, isBest, isStarred, downloadedIdToPath);
        if (!built) return;
        rotSearchResults.push(built.result);
        const isNoise = collapseActive && r.klass === 'commercial' && !r.stated
            && rotRowRequiresDownload(r, downloadedIdToPath);
        if (isNoise) {
            collapsedHtml += built.html;
            collapsedCount++;
        } else {
            html += built.html;
        }
    });
    flushCollapsed();

    // MAKE option always at the bottom
    html += rotMakeRowHtml();

    html += '<div class="rotation-search-hint">Click <b>Link</b> / <b>Download</b> to attach \u00B7 Esc to close</div>';

    dropdown.innerHTML = html;
    dropdown.classList.remove('hidden');

    // No row is pre-selected: linking happens only via an explicit click on a
    // row's Link / Download button, so nothing should look armed for Enter. The
    // best option is still flagged visually by its gold "Best" pill.
    rotSearchSelectedIdx = -1;
}

// Assign a row to a display group. Community/Commercial come straight from the
// brand tier; unknown-brand local files carry a backend-provided `group`
// (Library folder or YouTube-trust); anything else unknown is "Other".
function computeRotRowGroup(r) {
    if (r.klass === 'community') return { key: 'community', label: 'Community', sort: 10 };
    if (r.klass === 'commercial') return { key: 'commercial', label: 'Commercial', sort: 20 };
    const g = r.data && r.data.group;
    if (g && g.key) return { key: g.key, label: g.label, sort: g.sort };
    return { key: 'other', label: 'Other', sort: 60 };
}

function renderRotGroupHeader(group, r, isFirst) {
    if (group.key === 'community' && isFirst) {
        const brandLabel = r.brand ? r.brand : 'community';
        return '<div class="kn-section-header rs-section-best">\u2B50 Best \u2014 ' + escHtml(brandLabel) + ' (community)</div>';
    }
    if (group.key === 'community') {
        return '<div class="kn-section-header">\u2500\u2500\u2500 Community \u2500\u2500\u2500</div>';
    }
    if (group.key === 'commercial') {
        return '<div class="kn-section-header">\u2500\u2500\u2500 Commercial \u2500\u2500\u2500</div>';
    }
    return '<div class="kn-section-header">\u2500\u2500\u2500 ' + escHtml(group.label) + ' \u2500\u2500\u2500</div>';
}

// Dispatch a row to its renderer, returning {html, result} for all kinds.
function buildRotRow(r, idx, isBest, isStarred, downloadedIdToPath) {
    if (r.kind === 'local') {
        const match = r.data;
        const html = renderRotLocalRow(match, idx, isStarred, isBest);
        const result = {
            type: 'local', path: match.path, duration: match.duration,
            song_artist: (match.artist || '') + ' - ' + (match.title || ''),
        };
        return { html, result };
    }
    if (r.kind === 'divebar') {
        return renderRotDivebarRow(r.data, idx, isStarred, isBest);
    }
    return renderRotKnRow(r.song, r.track, idx, isStarred, isBest, downloadedIdToPath);
}

// True when picking this row would require a download (so it's a candidate for
// the "more commercial versions to download" collapse). Already-local files and
// already-downloaded KN tracks are never collapsed.
function rotRowRequiresDownload(r, downloadedIdToPath) {
    if (r.kind === 'local') return false;
    if (r.kind === 'divebar') return true;
    const vid = extractYouTubeId((r.track && r.track.youtube_url) || '');
    const dp = vid ? downloadedIdToPath.get(vid) : null;
    return !dp;
}

function toggleRotCollapse(el) {
    const target = document.getElementById(el.dataset.target);
    if (!target) return;
    const nowHidden = target.classList.toggle('hidden');
    el.classList.toggle('expanded', !nowHidden);
    const n = el.dataset.count;
    el.innerHTML = (nowHidden ? '\u25B8 ' : '\u25BE ') + n + ' more commercial version' + (n === '1' ? '' : 's') + ' to download';
}

// Normalise a path/filename extension into a display format label.
function extToFormat(pathOrName) {
    const ext = (pathOrName || '').toLowerCase().split('?')[0].split('.').pop();
    if (ext === 'zip') return 'cdg+mp3';
    return ext || '';
}

// Tiny inline brand icons for the Download button — inlined (no network fetch) so
// they render on an offline device, sized ~13px to sit inside the button like a
// favicon. These replace the old separate GCS/DRIVE/YouTube source pill: the icon
// + the button's outline colour now convey the download source.
const RS_ICON_YT = '<svg class="rs-dl-ico" viewBox="0 0 24 24" width="13" height="13" aria-hidden="true">'
    + '<path fill="#ff0000" d="M23.5 6.5a3 3 0 0 0-2.11-2.12C19.5 4 12 4 12 4s-7.5 0-9.39.38A3 3 0 0 0 .5 6.5 31.5 31.5 0 0 0 0 12a31.5 31.5 0 0 0 .5 5.5 3 3 0 0 0 2.11 2.12C4.5 20 12 20 12 20s7.5 0 9.39-.38A3 3 0 0 0 23.5 17.5 31.5 31.5 0 0 0 24 12a31.5 31.5 0 0 0-.5-5.5z"/>'
    + '<path fill="#fff" d="M9.6 15.6V8.4l6.3 3.6z"/></svg>';
// Google Drive tri-colour triangle — represents "our community mirror" (GCS or Drive).
const RS_ICON_DRIVE = '<svg class="rs-dl-ico" viewBox="0 0 87.3 78" width="13" height="13" aria-hidden="true">'
    + '<path fill="#0066da" d="M6.6 66.85 10.45 73.5c.8 1.4 1.95 2.5 3.3 3.3L27.5 53H0c0 1.55.4 3.1 1.2 4.5z"/>'
    + '<path fill="#00ac47" d="M43.65 25 29.9 1.2c-1.35.8-2.5 1.9-3.3 3.3L1.2 48.5c-.8 1.4-1.2 2.95-1.2 4.5h27.5z"/>'
    + '<path fill="#ea4335" d="M73.55 76.8c1.35-.8 2.5-1.9 3.3-3.3l1.6-2.75 7.65-13.25c.8-1.4 1.2-2.95 1.2-4.5H59.8l5.85 11.5z"/>'
    + '<path fill="#00832d" d="M43.65 25 57.4 1.2C56.05.4 54.5 0 52.9 0H34.4c-1.6 0-3.15.45-4.5 1.2z"/>'
    + '<path fill="#2684fc" d="M59.8 53H27.5L13.75 76.8c1.35.8 2.9 1.2 4.5 1.2h50.8c1.6 0 3.15-.45 4.5-1.2z"/>'
    + '<path fill="#ffba00" d="M73.4 26.5 60.75 4.5c-.8-1.4-1.95-2.5-3.3-3.3L43.65 25 59.8 53h27.45c0-1.55-.4-3.1-1.2-4.5z"/></svg>';
// Chain/link glyph for the green "Link" button — inherits the button's colour
// (currentColor) so it reads as part of the button, mirroring the Download icon.
const RS_ICON_LINK = '<svg class="rs-dl-ico" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    + '<path d="M10 13a5 5 0 0 0 7.07 0l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.72"/>'
    + '<path d="M14 11a5 5 0 0 0-7.07 0l-3 3a5 5 0 0 0 7.07 7.07l1.72-1.72"/></svg>';

// Download-&-link button, colour-coded by source: YouTube (red outline + YT icon)
// vs our community mirror (green outline + Drive icon, matching the "Link" button).
// `source` is 'mirror' (GCS/Drive) or 'youtube'.
function rotDownloadBtn(source, idx) {
    const isMirror = source === 'mirror';
    const ico = isMirror ? RS_ICON_DRIVE : RS_ICON_YT;
    const cls = isMirror ? 'kn-download-btn dl-mirror' : 'kn-download-btn dl-youtube';
    const title = isMirror
        ? 'Download from our community mirror & link'
        : 'Download from YouTube & link';
    return '<span class="' + cls + '" title="' + title + '"'
        + ' onclick="event.stopPropagation();selectRotSearchResult(rotSearchResults[' + idx + '])">'
        + ico + '<span class="rs-dl-txt">Download</span></span>';
}

// The green "Link" button for a version already on disk — carries the same
// select-and-act onclick as the Download button (the row itself is inert now).
function rotLinkBtn(idx) {
    return '<span class="kn-play-btn"'
        + ' onclick="event.stopPropagation();selectRotSearchResult(rotSearchResults[' + idx + '])">'
        + RS_ICON_LINK + '<span class="rs-dl-txt">Link</span></span>';
}

// Open the technical-details modal for a search row that has a local file (on
// disk or already downloaded). Looks the path up by index so we never escape it
// through an inline onclick attribute.
function openRotTechDetails(idx) {
    const r = rotSearchResults[idx];
    if (!r) return;
    const fp = r.path || r.file_path;
    if (fp) openMediaInfoModal(fp, r.song_artist || '');
}

// Leading Best pill / trusted-brand star, with tooltips. `isTop` here means the
// row's brand is KJ-stated (reliably high quality).
function rotLeadMark(isBest, isTop) {
    if (isBest) return '<span class="rs-best-pill" title="Best available version for this song">Best</span> ';
    if (isTop) return '<span class="rs-top-star" title="Reliably high-quality brand (KJ-trusted)">⭐</span> ';
    return '';
}

// Per-render map of media_id -> {note,label}, so the ✎ edit button can pre-fill
// the note modal without embedding quote-unsafe text in an HTML attribute.
const rotVersionNotes = {};

function renderStatsBadges(stats, mediaId) {
    if (mediaId) {
        rotVersionNotes[mediaId] = { note: (stats && stats.note) || '', label: (stats && stats.label) || '' };
    }
    const parts = [];
    if (stats && stats.is_usual) parts.push('<span class="rs-stat rs-usual" title="The version you usually play">⭐</span>');
    if (stats && stats.plays) parts.push('<span class="rs-stat rs-plays" title="Times played, ever">▶ ' + stats.plays + '</span>');
    if (stats && stats.previews) parts.push('<span class="rs-stat rs-prev" title="Times previewed">👁 ' + stats.previews + '</span>');
    if (stats && stats.label) parts.push('<span class="rs-stat rs-label">' + escHtml(stats.label) + '</span>');
    if (stats && stats.note) parts.push('<span class="rs-stat rs-note" title="' + escAttr(stats.note) + '"' + (mediaId ? ' onclick="event.stopPropagation(); openNoteModal(\'' + mediaId + '\')" style="cursor:pointer"' : '') + '>📝</span>');
    // media_id is always quote-free (yt-/db-/gen-/nomad-/up-), safe to inline in onclick.
    const editBtn = mediaId
        ? '<span class="rs-stat rs-note-edit" title="Add / edit note" onclick="event.stopPropagation(); openNoteModal(\'' + mediaId + '\')">✎</span>'
        : '';
    if (!parts.length && !editBtn) return '';
    return '<span class="rs-stats">' + parts.join('') + editBtn + '</span>';
}

// Shared skeleton for every rotation-search row (local file, Karaoke Nerds
// track, or divebar mirror). Routing all three through one structure means font
// size, title colour, badge/pill styling and the fmt/brand/action columns line
// up identically. The only intentional per-source variation is content meaning:
// local rows carry a folder subline; KN/divebar rows carry a brand name and an
// optional Community badge. `actionsHtml` is the preview + status/button block.
function renderRotRowHtml(o) {
    // No row-level click handler: the row is a plain, text-selectable block, so
    // selecting the title text can't accidentally trigger a link. Only the
    // Link / Download button links; the title copies; the format pill opens the
    // technical-details modal (when the row has a local file).
    const rowClass = 'rs-row'
        + (o.isTop ? ' rs-top' : '')
        + (o.isBest ? ' rs-best' : '')
        + (o.community ? ' community' : '');
    let html = '<div class="' + rowClass + '" data-idx="' + o.idx + '">';
    html += '<div class="rs-main">';
    // Community status is conveyed by the section header + the green left-accent
    // on `.rs-row.community`, so no inline Community pill is needed here.
    html += '<span class="rs-line">' + rotLeadMark(o.isBest, o.isTop);
    if (o.brandName) html += '<span class="rs-brand-name">' + escHtml(o.brandName) + '</span>';
    html += '<span class="rs-title rotation-copyable" title="Click to copy"'
        + ' onclick="event.stopPropagation();copyRotationText(this)">' + escHtml(o.title || '') + '</span></span>';
    if (o.subline) {
        html += '<span class="rs-sub" title="' + escHtml(o.sublineTitle || o.subline) + '">'
            + escHtml(o.subline) + '</span>';
    }
    html += '</div>';
    // Sometimes-shown, variable-width column (stats + brand code). Sits to the
    // LEFT of the always-shown fixed cluster and is right-aligned against it, so
    // its presence/width never shifts the fixed columns. Brand sits on the right
    // (nearest the format pill) so the two tags read as a pair.
    const brandPill = o.brand
        ? '<span class="rs-brand-pill">' + escHtml(o.brand) + '</span>' : '';
    html += '<span class="rs-extras">' + renderStatsBadges(o.stats, o.media_id) + brandPill + '</span>';
    // Always-shown, fixed-width cluster pinned to the right edge: format pill,
    // preview button, action button. Fixed child widths keep each of these at the
    // same x on every row regardless of source/group.
    // Format pill: clickable → technical-details modal when the row has a local
    // file to probe (on-disk / already-downloaded rows); inert otherwise.
    let fmtPill = '';
    if (o.fmt) {
        const clickable = o.filePath
            ? ' format-badge-clickable" title="Click for technical details"'
                + ' onclick="event.stopPropagation();openRotTechDetails(' + o.idx + ')'
            : '';
        fmtPill = '<span class="format-badge ' + getFormatBadgeClass(o.fmt) + clickable + '">'
            + escHtml(formatPillLabel(o.fmt)) + '</span>';
    }
    html += '<span class="rs-fixed"><span class="rs-fmt">' + fmtPill + '</span>'
        + (o.actionsHtml || '') + '</span>';
    html += '</div>';
    return html;
}

function renderRotLocalRow(match, idx, isTop, isBest) {
    const fname = match.filename
        ? match.filename.replace(/\.\w+$/, '')
        : (match.disc_id || '') + ' - ' + (match.artist || '') + ' - ' + (match.title || '');
    let subline = '';
    if (match.path) {
        subline = match.path
            .replace(/\/[^/]+$/, '')
            .replace(/^\/media\/nomad\//, '')
            .replace(/^\/opt\/nomad\//, '')
            .replace(/(^|\/)Nomad4TBOne\/HyperMule\/Master Karaoke Folder\//, '$1');
    }
    let actions = '';
    if (match.path) {
        actions += previewButtonHtml({ source: 'local', file_path: match.path, title: fname,
            link_idx: idx, link_label: 'Link this version' });
    }
    actions += rotLinkBtn(idx);
    return renderRotRowHtml({
        idx, isTop, isBest, community: false,
        stats: match.stats, media_id: match.media_id,
        title: fname, subline, sublineTitle: match.path || '',
        fmt: match.format || '', brand: match.priority_brand || '',
        filePath: match.path || '',
        actionsHtml: actions,
    });
}

function renderRotKnRow(song, track, idx, isTop, isBest, downloadedIdToPath) {
    const videoId = extractYouTubeId(track.youtube_url || '');
    const downloadedPath = videoId ? downloadedIdToPath.get(videoId) : null;
    const result = { song_artist: song.artist + ' - ' + song.title };
    if (downloadedPath) {
        result.type = 'local';
        result.path = downloadedPath;
    } else if (track.divebar) {
        result.type = 'divebar';
        result.file_id = track.divebar.file_id;
        result.artist = song.artist;
        result.title = song.title;
        result.brand_code = track.brand_code;
        result.format = track.divebar.format;
    } else if (track.youtube_url) {
        result.type = 'youtube';
        result.youtube_url = track.youtube_url;
        // YouTube keeps client-built filename — backend's youtube branch still reads `filename`.
        result.filename = (track.brand_code || 'YT') + ' - ' + song.artist + ' - ' + song.title + '.mp4';
    } else {
        return null;
    }
    // File-type badge: the downloaded file's real ext, the mirror file's
    // format, or mp4 for a plain YouTube download.
    let fmt = '';
    if (downloadedPath) fmt = extToFormat(downloadedPath);
    else if (track.divebar) fmt = track.divebar.format || '';
    else if (track.youtube_url) fmt = 'mp4';
    let actions = '';
    let pvd = null;
    if (downloadedPath) {
        pvd = { source: 'local', file_path: downloadedPath, title: result.song_artist,
            link_idx: idx, link_label: 'Link this version' };
    } else if (track.divebar) {
        pvd = { source: 'divebar', file_id: track.divebar.file_id, format: track.divebar.format,
            title: result.song_artist, artist: result.artist, song_title: result.title,
            brand_code: result.brand_code, link_idx: idx, link_label: 'Download & Link' };
    } else if (track.youtube_url) {
        pvd = { source: 'youtube', youtube_url: track.youtube_url,
            title: result.song_artist, link_idx: idx, link_label: 'Download & Link' };
    }
    if (pvd) actions += previewButtonHtml(pvd);
    if (downloadedPath) {
        // Already on disk \u2014 "Link" (green) vs "Download" already signals that.
        actions += rotLinkBtn(idx);
    } else {
        // Source is conveyed by the Download button's icon + outline colour
        // (mirror = Drive icon/green, YouTube = YT icon/red) \u2014 no separate pill.
        actions += rotDownloadBtn(track.divebar ? 'mirror' : 'youtube', idx);
    }
    const html = renderRotRowHtml({
        idx, isTop, isBest, community: !!track.is_community,
        brandName: track.brand_name || '',
        title: song.artist + ' - ' + song.title,
        fmt, brand: track.brand_code || '',
        stats: track.stats, media_id: track.media_id,
        filePath: downloadedPath || '',
        actionsHtml: actions,
    });
    return { html, result };
}

// A standalone GCS-mirror (divebar) version row. The download action reuses the
// existing `type:'divebar'` path (selectRotSearchResult -> /rotation/download-and-link),
// so selecting it pulls from our own community mirror instead of YouTube.
function renderRotDivebarRow(dv, idx, isTop, isBest) {
    const isCommunity = dv.priority_class === 'community';
    const result = {
        type: 'divebar',
        file_id: dv.file_id,
        artist: dv.artist,
        title: dv.title,
        brand_code: dv.brand_code,
        format: dv.format,
        song_artist: (dv.artist || '') + ' - ' + (dv.title || ''),
    };
    let actions = previewButtonHtml({ source: 'divebar', file_id: dv.file_id, format: dv.format,
        title: result.song_artist, artist: dv.artist, song_title: dv.title,
        brand_code: dv.brand_code, link_idx: idx, link_label: 'Download & Link' });
    // Community mirror (GCS or Drive) — Drive icon + green outline on the button.
    actions += rotDownloadBtn('mirror', idx);
    const html = renderRotRowHtml({
        idx, isTop, isBest, community: isCommunity,
        brandName: dv.brand_name || '',
        title: (dv.artist || '') + ' - ' + (dv.title || ''),
        fmt: dv.format || '', brand: dv.brand_code || '',
        stats: dv.stats, media_id: dv.media_id,
        actionsHtml: actions,
    });
    return { html, result };
}

async function selectRotSearchResult(result) {
    const singerInput = document.getElementById('rotation-singer');
    const songInput = document.getElementById('rotation-song');
    const form = document.getElementById('rotation-add-form');
    const linkTargetId = form ? form.dataset.linkTargetId : null;

    // MAKE row → the guided Gen modal (pick the audio first).
    if (result.type === 'make') {
        openGenModal(result.rawQuery);
        return;
    }

    // In link mode, we don't need a singer name (already exists)
    if (!linkTargetId) {
        const singers = singerPillInput.getSingers();
        if (singers.length === 0) { if (singerInput) singerInput.focus(); return; }
    }

    hideRotSearchDropdown();    showRotationIndicator('spin');

    // Build (endpoint, body) for a search result given the identity fields
    // (either {id} for link mode, or {singers, song_artist} for add mode).
    const buildCall = (base) => {
        if (result.type === 'local') {
            return { endpoint: '/rotation/link', body: { ...base, file_path: result.path } };
        }
        if (result.type === 'divebar') {
            return { endpoint: '/rotation/download-and-link', body: {
                ...base, source: 'divebar', file_id: result.file_id,
                artist: result.artist, title: result.title, brand_code: result.brand_code,
                format: result.format,
            }};
        }
        if (result.type === 'youtube') {
            return { endpoint: '/rotation/download-and-link', body: {
                ...base, source: 'youtube', youtube_url: result.youtube_url, filename: result.filename,
            }};
        }
        return null;
    };

    let ok = false;
    try {
        if (linkTargetId) {
            // Link mode: link result to existing rotation entry
            const entryId = parseInt(linkTargetId);
            // Also update the song_artist text to match the linked result
            const newSongArtist = result.song_artist || songInput.value.trim();
            if (newSongArtist) {
                await rotationMutate('/rotation/edit', { id: entryId, song_artist: newSongArtist });
            }
            const call = buildCall({ id: entryId });
            if (call) ok = await rotationMutate(call.endpoint, call.body);
        } else {
            // Add mode: create new rotation entry with linked result
            const singers = singerPillInput.getSingers();
            const base = {
                singers,
                song_artist: result.song_artist || songInput.value.trim(),
            };
            const call = buildCall(base);
            if (call) ok = await rotationMutate(call.endpoint, call.body);
        }
    } catch (e) {
        ok = false;
    }

    if (!ok) {
        // Server/network error: leave the form populated so the user can
        // retry without re-typing. apiCall() has already logged the server's
        // error message.
        showRotationIndicator('error');
        return;
    }

    // Success: clear form and/or exit link mode.
    hideRotSearchDropdown();
    if (linkTargetId) {
        exitLinkMode();
    } else {
        singerPillInput.clear();
        if (singerInput) singerInput.value = '';
        songInput.value = '';
        // Re-focus singer name for rapid-fire adds
        if (singerInput) singerInput.focus();
    }
    showRotationIndicator('success');
}

// --- Gen modal: make a rotation entry's video with karaoke-gen ---
//
// The KJ twin of the singer make-it wizard (static-sing/make.js): gen's
// match-judge tidies the artist/title, gen's audio search finds sources, the KJ
// picks one (or pastes a YouTube link), and /rotation/gen/create starts the job
// and adds the entry as "Being Made (!)" (kj_make.py). Result ranking is the
// shared gen port in /sing/static/audio_rank.js.

const GEN_JUDGE_GATE_MS = 12000;
const GEN_WEAK_TIER = 3;
const GEN_CATEGORY_LABEL = {
    'BEST CHOICE': 'Best choice', 'HI-RES 24-BIT': 'Hi-res 24-bit', 'STUDIO ALBUMS': 'Studio albums',
    'SINGLES': 'Singles', 'LIVE VERSIONS': 'Live versions', 'COMPILATIONS': 'Compilations',
    'VINYL RIPS': 'Vinyl rips', 'SPOTIFY': 'Spotify', 'YOUTUBE': 'YouTube', 'OTHER': 'Other',
};
const GEN_ERRORS = {
    gen_auth: "Gen rejected kjbox's admin token — check gen_api_token in config.json.",
    gen_unavailable: "Couldn't reach Nomad Gen — try again in a moment.",
    rate_limited: 'Gen is rate-limiting us — wait a few seconds and retry.',
    search_expired: 'That search expired — searching again…',
    already_generating: 'This entry already has a Gen job in progress — not replaced.',
};
let genRank = null;     // audio_rank.js module (lazy)
let genState = null;

function genLoadRank() {
    if (!genRank) {
        const v = encodeURIComponent((window.KJ_CONFIG || {}).appVersion || '');
        // Forget a failed import so the next call retries it.
        genRank = import('/sing/static/audio_rank.js?v=' + v).catch((e) => { genRank = null; throw e; });
    }
    return genRank;
}

async function genPost(endpoint, body) {
    const resp = await fetch(endpoint, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    let data = {};
    try { data = await resp.json(); } catch (e) { /* non-JSON error page */ }
    if (!resp.ok) {
        const err = new Error(data.detail || data.error || ('HTTP ' + resp.status));
        err.code = data.error || '';
        throw err;
    }
    return data;
}

function genErrText(e) {
    return GEN_ERRORS[e && e.code] || (e && e.message) || 'Something went wrong.';
}

async function openGenModal(rawQuery) {
    const form = document.getElementById('rotation-add-form');
    const linkId = form && form.dataset.linkTargetId ? parseInt(form.dataset.linkTargetId) : null;
    const songInput = document.getElementById('rotation-song');
    const query = (rawQuery != null ? rawQuery : (songInput ? songInput.value : '')).trim();
    hideRotSearchDropdown();
    genState = {
        linkId, seq: 0, search: { status: 'idle', results: [], sessionId: null },
        verdict: null, appliedFrom: null, correctionActive: false, gate: false,
        showOthers: false, expanded: new Set(), busy: false, err: '', fastJudge: null,
    };
    const entry = linkId ? rotationData.find(e => e.id === linkId) : null;
    const singers = linkId ? [] : singerPillInput.getSingers();
    const target = document.getElementById('gen-target');
    if (linkId) {
        // Fall back to the link banner if a poll replaced rotationData meanwhile.
        const banner = document.getElementById('rotation-link-singer-name');
        target.innerHTML = 'For <strong>' + escHtml(entry ? entry.singer : (banner && banner.textContent) || '#' + linkId) + '</strong>'
            + (entry && entry.song_artist ? ' — replaces “' + escHtml(entry.song_artist) + '”' : '');
    } else {
        target.innerHTML = '<label>Singer<input type="text" id="gen-singer" autocomplete="off" placeholder="Singer name" value="'
            + escHtml(singers.join(', ')) + '"></label>';
    }
    const artistEl = document.getElementById('gen-artist');
    const titleEl = document.getElementById('gen-title');
    artistEl.value = '';
    titleEl.value = query;
    artistEl.onkeydown = titleEl.onkeydown = (e) => {
        if (e.key === 'Enter') { e.preventDefault(); genSearch(); }
        if (e.key === 'Escape') closeGenModal();
    };
    document.getElementById('gen-modal').classList.remove('hidden');
    genLoadRank().catch(() => {});
    genRender();
    if (!query) { artistEl.focus(); return; }
    // Pre-fill artist/title from what was typed (gen's resolver, else a split).
    genState.prefilling = true;
    genRender();
    const state = genState;
    try {
        const resp = await fetch('/rotation/gen/resolve?q=' + encodeURIComponent(query));
        const pre = await resp.json();
        if (state !== genState) return;
        if (artistEl.value === '' && titleEl.value === query) {
            artistEl.value = pre.artist || '';
            titleEl.value = pre.title || query;
        }
    } catch (e) { /* keep the raw text */ }
    if (state !== genState) return;
    state.prefilling = false;
    if (artistEl.value.trim() && titleEl.value.trim()) genSearch();
    else { genRender(); (artistEl.value.trim() ? titleEl : artistEl).focus(); }
}

function closeGenModal() {
    document.getElementById('gen-modal').classList.add('hidden');
    genState = null;
}

function genFields() {
    return {
        artist: document.getElementById('gen-artist').value.trim(),
        title: document.getElementById('gen-title').value.trim(),
    };
}

function genSetFields(artist, title) {
    document.getElementById('gen-artist').value = artist;
    document.getElementById('gen-title').value = title;
}

// Search + match-judge, like make.js beginSearch(). `seq` drops stale replies.
function genSearch({ judge = true } = {}) {
    const s = genState;
    if (!s) return;
    const { artist, title } = genFields();
    if (!artist || !title) {
        s.err = 'Enter both the artist and the song title.';
        genRender();
        return;
    }
    s.err = '';
    s.showOthers = false;
    s.expanded = new Set();
    s.search = { status: 'searching', results: [], sessionId: null };
    const seq = ++s.seq;
    if (judge) {
        s.gate = false;
        s.verdict = null;
        s.appliedFrom = null;
        s.correctionActive = false;
        s.fastJudge = genPost('/rotation/gen/check', { artist, title, stage: 'fast' })
            .then((v) => {
                if (seq === s.seq && v.kind === 'cosmetic' && v.confident && !v.needs_ai) {
                    s.verdict = v;
                    genApplyCorrection(v.canonical_artist, v.canonical_title, false);
                }
                return v;
            })
            .catch(() => null);
    }
    genPost('/rotation/gen/search', { artist, title })
        .then((data) => {
            if (s !== genState || seq !== s.seq) return;
            s.search = { status: 'done', results: data.results || [], sessionId: data.search_session_id };
            if (judge) genRunFullJudge(seq); else s.gate = true;
            genRender();
        })
        .catch((e) => {
            if (s !== genState || seq !== s.seq) return;
            s.search = { status: 'error', results: [], sessionId: null };
            s.err = genErrText(e);
            s.gate = true;
            genRender();
        });
    genRender();
}

async function genRunFullJudge(seq) {
    const s = genState;
    const timer = setTimeout(() => { if (s === genState && seq === s.seq) { s.gate = true; genRender(); } }, GEN_JUDGE_GATE_MS);
    let tier = GEN_WEAK_TIER;
    try {
        const rank = await genLoadRank();
        tier = rank.getSearchConfidence(s.search.results, genFields().title, genFields().artist).tier;
    } catch (e) { /* ranking script failed to load; genRender reports it */ }
    const fast = await (s.fastJudge || Promise.resolve(null));
    const isCatalogConfident = fast && fast.confident && fast.engine === 'catalog';
    if (!fast || fast.needs_ai || (isCatalogConfident && tier >= GEN_WEAK_TIER)) {
        try {
            const { artist, title } = genFields();
            const v = await genPost('/rotation/gen/check', { artist, title, stage: 'full', tier });
            if (s === genState && seq === s.seq) {
                s.verdict = v;
                if (v.kind === 'cosmetic' && v.confident) genApplyCorrection(v.canonical_artist, v.canonical_title, false);
                else if (v.kind === 'content' && v.confident) genApplyCorrection(v.canonical_artist, v.canonical_title, tier >= GEN_WEAK_TIER);
            }
        } catch (e) { /* matching is a nice-to-have */ }
    }
    clearTimeout(timer);
    if (s === genState && seq === s.seq) { s.gate = true; genRender(); }
}

function genApplyCorrection(artist, title, reSearch) {
    const s = genState;
    const cur = genFields();
    if (!s || !artist || !title || (artist === cur.artist && title === cur.title)) return;
    s.appliedFrom = cur;
    s.correctionActive = true;
    genSetFields(artist, title);
    if (reSearch) genSearch({ judge: false });
    genRender();
}

function genToggleCorrection() {
    const s = genState;
    if (!s || !s.appliedFrom || !s.verdict) return;
    if (s.correctionActive) genSetFields(s.appliedFrom.artist, s.appliedFrom.title);
    else genSetFields(s.verdict.canonical_artist, s.verdict.canonical_title);
    s.correctionActive = !s.correctionActive;
    genRender();
}

function genAcceptSuggestion(i) {
    const s = genState;
    const alt = s && s.suggestions && s.suggestions[i];
    if (!alt) return;
    s.verdict = { kind: 'content', confident: true, canonical_artist: alt.artist,
                  canonical_title: alt.title, alternatives: [], engine: 'ai' };
    genApplyCorrection(alt.artist, alt.title, true);
}

function genToggleOthers() { if (genState) { genState.showOthers = !genState.showOthers; genRender(); } }
function genToggleCat(cat) {
    const s = genState;
    if (!s) return;
    if (s.expanded.has(cat)) s.expanded.delete(cat); else s.expanded.add(cat);
    genRender();
}

async function genCreate(source) {
    const s = genState;
    if (!s || s.busy) return;
    const { artist, title } = genFields();
    const body = { artist, title, ...source };
    if (s.linkId) {
        body.id = s.linkId;
    } else {
        const singerEl = document.getElementById('gen-singer');
        const singers = (singerEl ? singerEl.value : '').split(',').map(x => x.trim()).filter(Boolean);
        if (!singers.length) {
            s.err = 'Enter the singer’s name first.';
            genRender();
            if (singerEl) singerEl.focus();
            return;
        }
        body.singers = singers;
    }
    s.busy = true;
    s.err = '';
    genRender();
    try {
        const data = await genPost('/rotation/gen/create', body);
        if (data.entries) { rotationData = data.entries; renderRotation(rotationData); }
        if (data.warning) {
            log('Gen job ' + data.job_id + ' started (' + title + ' - ' + artist
                + ') but the rotation update failed — link it to the entry by hand', 'error');
            alert('The Gen job started, but adding it to the rotation failed. Check the log, and link the song by hand when it is ready.');
        } else {
            log('Gen job ' + data.job_id + ' started: ' + title + ' - ' + artist, 'success');
        }
        closeGenModal();
        if (s.linkId) {
            exitLinkMode();
        } else {
            singerPillInput.clear();
            document.getElementById('rotation-singer').value = '';
            document.getElementById('rotation-song').value = '';
        }
        showRotationIndicator('success');
    } catch (e) {
        if (s !== genState) return;
        s.busy = false;
        if (e.code === 'already_generating' && !source.replace
            && confirm('This entry already has a Gen job in progress. Start a new one anyway?')) {
            genCreate({ ...source, replace: true });
            return;
        }
        s.err = genErrText(e);
        if (e.code === 'search_expired') { genSearch({ judge: false }); return; }
        genRender();
    }
}

function genPick(index) {
    const s = genState;
    if (!s || !s.gate || !s.search.sessionId) return;
    genCreate({ search_session_id: s.search.sessionId, selection_index: index });
}

async function genUseUrl() {
    const s = genState;
    const input = document.getElementById('gen-yt-url');
    const url = input ? input.value.trim() : '';
    if (!s || !url) return;
    s.ytUrl = url;
    s.busy = true; s.err = ''; genRender();
    try {
        const v = await genPost('/rotation/gen/validate-url', { url });
        s.busy = false;
        if (!v.supported) { s.err = v.detail || "Gen can't use that link."; genRender(); return; }
    } catch (e) {
        s.busy = false; s.err = genErrText(e); genRender(); return;
    }
    genCreate({ youtube_url: url });
}

// ---- Rendering ----

function genResultHtml(rank, r, hero) {
    const s = genState;
    const title = genFields().title;
    const prov = (r.provider || '').toLowerCase();
    const who = (prov === 'youtube' && r.channel) ? r.channel : (r.artist || '');
    const name = [who, r.title].filter(Boolean).join(' - ');
    const tags = [];
    if (r.is_lossless) tags.push('<span class="gen-tag gen-tag-lossless">Lossless</span>');
    if (prov === 'spotify') tags.push('<span class="gen-tag gen-tag-sp">Spotify</span>');
    else if (prov === 'youtube') tags.push('<span class="gen-tag gen-tag-yt">YouTube</span>');
    const q = rank.formatQuality(r);
    if (q) tags.push('<span class="gen-quality">' + escHtml(q) + '</span>');
    if (r.seeders != null) {
        const lvl = r.seeders >= 50 ? 'high' : r.seeders >= 10 ? 'medium' : 'low';
        tags.push('<span class="gen-tag gen-avail-' + lvl + '" title="' + r.seeders + ' seeders">'
            + { high: 'High', medium: 'Medium', low: 'Low' }[lvl] + ' avail.</span>');
    } else if (r.view_count != null) {
        tags.push('<span class="gen-tag">' + escHtml(rank.formatCount(r.view_count)) + ' views</span>');
    }
    const mm = rank.checkFilenameMismatch(title, r);
    if (mm.filename && mm.isMismatch) {
        tags.push('<span class="gen-tag gen-tag-warn" title="File looks like: ' + escHtml(mm.filename) + '">Wrong track?</span>');
    }
    const meta = rank.formatMetadata(r);
    const disabled = (s.gate && !s.busy) ? '' : ' disabled';
    return '<div class="gen-result' + (hero ? ' gen-result-hero' : '') + '" data-testid="gen-result">'
        + '<div class="gen-result-main">'
        + '<div class="gen-result-name">' + escHtml(name || '(untitled)') + '</div>'
        + (r.target_file ? '<div class="gen-result-file" title="File inside the release">' + escHtml(r.target_file) + '</div>' : '')
        + '<div class="gen-result-tags">' + tags.join('') + (meta ? '<span class="gen-meta">' + escHtml(meta) + '</span>' : '') + '</div>'
        + '</div>'
        + '<button class="gen-use-btn' + (hero ? ' primary' : '') + '"' + disabled
        + ' onclick="genPick(' + Number(r.index) + ')">' + (hero ? 'Use this' : 'Use') + '</button>'
        + '</div>';
}

function genCorrectionHtml() {
    const s = genState;
    const v = s.verdict;
    s.suggestions = [];
    if (!v) return '';
    const cur = genFields();
    if (s.appliedFrom && (v.kind === 'cosmetic' || v.kind === 'content') && v.confident) {
        const other = s.correctionActive ? s.appliedFrom : { artist: v.canonical_artist, title: v.canonical_title };
        return '<div class="gen-correction" data-testid="gen-correction">'
            + (s.correctionActive ? 'Corrected to ' : 'Kept as typed: ') + '<strong>' + escHtml(cur.title + ' — ' + cur.artist) + '</strong> '
            + '<button class="gen-link-btn" onclick="genToggleCorrection()">'
            + (s.correctionActive ? 'Undo' : 'Use ' + escHtml(other.title + ' — ' + other.artist)) + '</button></div>';
    }
    const alts = [];
    if (v.kind === 'ambiguous' || (v.kind === 'content' && !v.confident)) {
        if (v.canonical_artist && v.canonical_title) alts.push({ artist: v.canonical_artist, title: v.canonical_title });
        for (const a of v.alternatives || []) alts.push(a);
    }
    s.suggestions = alts.filter((a, i) => a.artist && a.title
        && alts.findIndex(b => b.artist === a.artist && b.title === a.title) === i
        && !(a.artist === cur.artist && a.title === cur.title)).slice(0, 4);
    if (!s.suggestions.length) return '';
    return '<div class="gen-didyoumean" data-testid="gen-didyoumean">Did you mean: '
        + s.suggestions.map((a, i) => '<button class="gen-link-btn" onclick="genAcceptSuggestion(' + i + ')">'
            + escHtml(a.title + ' — ' + a.artist) + '</button>').join(' · ') + '</div>';
}

function genFallbackHtml() {
    const s = genState;
    return '<div class="gen-fallback" data-testid="gen-fallback">'
        + '<div class="gen-section-title">Or use a YouTube link</div>'
        + '<div class="gen-fallback-row"><input type="url" id="gen-yt-url" placeholder="https://www.youtube.com/watch?v=…" value="'
        + escHtml(s.ytUrl || '') + '"><button' + ((s.busy || !s.gate) ? ' disabled' : '')
        + ' onclick="genUseUrl()">Use link</button></div></div>';
}

async function genRender() {
    const s = genState;
    const body = document.getElementById('gen-body');
    const btn = document.getElementById('gen-search-btn');
    if (!s || !body) return;
    btn.disabled = s.search.status === 'searching' || s.busy || !!s.prefilling;
    btn.textContent = s.search.status === 'idle' ? 'Find audio' : 'Search again';
    let html = '';
    if (s.err) html += '<div class="gen-error" data-testid="gen-error">' + escHtml(s.err) + '</div>';
    if (s.busy) html += '<div class="gen-hint"><span class="btn-spinner"></span> Starting the Gen job…</div>';
    if (s.prefilling) {
        html += '<div class="gen-hint"><span class="btn-spinner"></span> Working out the artist and title…</div>';
    } else if (s.search.status === 'searching') {
        html += genCorrectionHtml()
            + '<div class="gen-hint" data-testid="gen-searching"><span class="btn-spinner"></span> Searching for audio (lossless first; up to ~30s)…</div>';
    } else if (s.search.status === 'done') {
        let rank;
        try { rank = await genLoadRank(); } catch (e) { body.innerHTML = '<div class="gen-error">Could not load the audio ranking script.</div>'; return; }
        if (s !== genState) return;
        const results = s.search.results;
        html += genCorrectionHtml();
        if (!s.gate && results.length) html += '<div class="gen-hint">Checking the song name…</div>';
        if (!results.length) {
            html += '<div class="gen-none">No audio found. Fix the artist/title and search again, or paste a YouTube link.</div>';
        } else {
            const conf = rank.getSearchConfidence(results, genFields().title, genFields().artist);
            if (conf.tier !== 3) {
                html += '<div class="gen-section-title">' + (conf.tier === 1 ? 'Perfect match found' : 'Recommended audio') + '</div>'
                    + '<div data-testid="gen-pick">' + genResultHtml(rank, conf.best, true) + '</div>';
            } else {
                html += '<div class="gen-hint">No clear best match — check the filenames below, or use a YouTube link.</div>';
            }
            const showAll = conf.tier === 3;
            const others = results.filter(r => showAll || r !== conf.best);
            if (others.length && !showAll) {
                html += '<button class="gen-link-btn gen-others-toggle" data-testid="gen-others-toggle" onclick="genToggleOthers()">'
                    + (s.showOthers ? 'Hide other options' : 'See ' + others.length + ' other option' + (others.length === 1 ? '' : 's')) + '</button>';
            }
            if (others.length && (showAll || s.showOthers)) {
                for (const g of rank.groupResults(others)) {
                    const max = rank.CATEGORY_MAX[g.category] || 3;
                    const open = s.expanded.has(g.category);
                    const rows = open ? g.results : g.results.slice(0, max);
                    html += '<div class="gen-cat"><div class="gen-section-title">' + escHtml(GEN_CATEGORY_LABEL[g.category] || g.category)
                        + ' <span class="gen-cat-count">(' + g.results.length + ')</span>'
                        + (g.results.length > max ? ' <button class="gen-link-btn" onclick="genToggleCat(\'' + g.category + '\')">'
                            + (open ? 'Show less' : '+' + (g.results.length - max) + ' more') + '</button>' : '')
                        + '</div>' + rows.map(r => genResultHtml(rank, r, false)).join('') + '</div>';
                }
            }
        }
        html += genFallbackHtml();
    } else if (s.search.status === 'error') {
        html += genFallbackHtml();
    }
    body.innerHTML = html;
}

function hideRotSearchDropdown() {
    const dropdown = document.getElementById('rotation-search-dropdown');
    if (dropdown) dropdown.classList.add('hidden');
    rotSearchSelectedIdx = -1;
    // Cancel any pending/in-flight search so a late response can't re-show stale results
    rotSearchGen++;
    clearTimeout(rotSearchTimer);
    rotSearchInFlight = false;
    updateSearchBtn();
}

function fmtDur(seconds) {
    if (!seconds) return '';
    const m = Math.floor(seconds / 60);
    const s = seconds % 60;
    return m + ':' + String(s).padStart(2, '0');
}

function escHtml(text) {
    const div = document.createElement('div');
    div.textContent = text || '';
    return div.innerHTML;
}

function escAttr(text) { return escHtml(text).replace(/"/g, '&quot;'); }

// Initialize on load
document.addEventListener('DOMContentLoaded', initRotationSearch);

async function archiveRotation() {
    if (!confirm('Archive all entries to "Past events" and start a new rotation?\n\nThis cannot be undone.')) return;
    showRotationIndicator('spin');
    try {
        const response = await fetch('/rotation/archive', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
        });
        const data = await response.json();
        if (!response.ok) {
            showRotationIndicator('error');
            alert('Failed to archive: ' + (data.error || 'Unknown error'));
            return;
        }
        if (data.entries) {
            rotationData = data.entries;
            renderRotation(rotationData);
        }
        showRotationIndicator('success');
    } catch (e) {
        showRotationIndicator('error');
    }
}

// --- Browser Mode ---

let browserModeActive = false;

async function toggleBrowserMode() {
    if (browserModeActive) {
        await disableBrowserMode();
    } else {
        await enableBrowserMode();
    }
}

async function enableBrowserMode(overrideUrl) {
    const urlInput = document.getElementById('browser-mode-url');
    const url = overrideUrl || urlInput.value.trim() || 'https://youtube.com';

    log('Enabling browser mode...');
    const btn = document.getElementById('browser-mode-toggle');
    btn.disabled = true;
    btn.textContent = 'Switching...';

    const data = await apiCall('/browser-mode/enable', { url });
    btn.disabled = false;
    if (data && data.success) {
        log(`Browser mode enabled — ${url}`, 'success');
    } else {
        btn.textContent = 'Enable Browser Mode';
    }
}

async function disableBrowserMode() {
    log('Disabling browser mode...');
    const btn = document.getElementById('browser-mode-toggle');
    btn.disabled = true;
    btn.textContent = 'Switching...';

    const data = await apiCall('/browser-mode/disable', {});
    btn.disabled = false;
    if (data && data.success) {
        log('Browser mode disabled — back to VLC', 'success');
    } else {
        btn.textContent = 'Disable Browser Mode';
    }
}

async function browserModeNavigate() {
    const urlInput = document.getElementById('browser-mode-url');
    const url = urlInput.value.trim();
    if (!url) return;
    const goBtn = document.getElementById('browser-mode-go');
    goBtn.disabled = true;
    goBtn.textContent = '...';
    const data = await apiCall('/browser-mode/navigate', { url });
    goBtn.disabled = false;
    goBtn.textContent = 'Go';
    if (data && data.success) {
        log(`Navigated to ${url}`, 'success');
    }
}

function updateBrowserModeUI(browserMode) {
    if (!browserMode) return;
    browserModeActive = browserMode.enabled;

    const btn = document.getElementById('browser-mode-toggle');
    const badge = document.getElementById('browser-mode-badge');
    const statusEl = document.getElementById('browser-mode-status');
    const urlInput = document.getElementById('browser-mode-url');
    const goBtn = document.getElementById('browser-mode-go');

    if (browserModeActive) {
        btn.textContent = 'Disable Browser Mode';
        btn.className = 'system-btn system-btn-danger';
        btn.disabled = false;
        badge.classList.remove('hidden');
        goBtn.classList.remove('hidden');
        const pid = browserMode.pid ? ` (PID ${browserMode.pid})` : '';
        statusEl.innerHTML = `Mode: <strong>Browser</strong>${pid} — <span class="browser-mode-url-display">${escapeHtml(browserMode.url || '')}</span>`;
    } else {
        btn.textContent = 'Enable Browser Mode';
        btn.className = 'btn-primary';
        btn.disabled = false;
        badge.classList.add('hidden');
        goBtn.classList.add('hidden');
        statusEl.innerHTML = 'Mode: <strong>VLC</strong> (default)';
    }
}

// Update the Shift-hover edit indicator as keys change
document.addEventListener('keydown', (e) => {
    // Skip modifier-key highlighting when any rotation row is being edited
    if (document.querySelector('.rotation-editing')) return;
    const hovered = document.querySelector('.rotation-entry:hover');
    if (!hovered) return;
    if (e.shiftKey) {
        hovered.classList.add('rotation-edit-hover');
    }
});
document.addEventListener('keyup', (e) => {
    if (document.querySelector('.rotation-editing')) return;
    if (!e.shiftKey) {
        document.querySelectorAll('.rotation-edit-hover').forEach(el => el.classList.remove('rotation-edit-hover'));
    }
});

// ============================================================================
// Public Singer Request Form — pending queue + settings modal
// ============================================================================

const SingRequests = (() => {
    let pollTimer = null;
    let pending = [];
    let config = { token: '', enabled: true, auto_approve: false, auto_sms_next: false, public_url: '', local_url: '', pending_count: 0 };

    async function fetchPending() {
        try {
            const resp = await fetch('/rotation/requests?status=pending');
            if (!resp.ok) return;
            const data = await resp.json();
            pending = data.requests || [];
            renderPanel();
        } catch (e) { /* offline is fine */ }
    }

    // Rows the server is still auto-adding need nothing from the KJ, so they
    // don't count toward the "needs you" badge.
    function needsKjCount() {
        return pending.filter((r) => !r.auto_in_progress).length;
    }

    async function fetchConfig() {
        try {
            const resp = await fetch('/rotation/requests/config');
            if (!resp.ok) return;
            config = await resp.json();
            applyConfigToModal();
            updateStatusDot();
            renderPanel();
        } catch (e) { /* offline is fine */ }
    }

    function updateBadge(count) {
        // Count badge in the Requests section header — hidden when the queue is
        // empty so a permanent "0" doesn't sit there looking alarming.
        const el = document.getElementById('pending-requests-count');
        if (!el) return;
        el.textContent = String(count || 0);
        el.classList.toggle('hidden', !count);
    }

    function updateStatusDot() {
        // Green when the public request form is accepting requests, grey (base)
        // when the KJ has switched it off. Uses the shared .yt-health-dot classes
        // (base grey + .yt-dot-ok green) so it matches the other section dots.
        const dot = document.getElementById('requests-status-dot');
        if (!dot) return;
        dot.classList.toggle('yt-dot-ok', !!config.enabled);
        dot.title = config.enabled
            ? 'Public request form: ON'
            : 'Public request form: OFF';
    }

    // Number of full requests to show before the list starts scrolling.
    const REQUESTS_VISIBLE = 3;

    // Cards vary a lot in height (a KJ_PICK version picker is far taller than a
    // plain row), so a fixed px cap either clips a tall card or wastes space.
    // Size the list to the first N full cards instead: no cap at all when there
    // are ≤N requests (show every one in full), otherwise cap to the measured
    // height of the first N cards and scroll the rest.
    function applyRequestsHeightCap() {
        const list = document.getElementById('pending-requests-list');
        if (!list) return;
        const rows = Array.from(list.children);
        if (rows.length <= REQUESTS_VISIBLE) {
            list.style.maxHeight = 'none';
            list.style.overflowY = 'visible';
            return;
        }
        const top = rows[0].getBoundingClientRect().top;
        const bottom = rows[REQUESTS_VISIBLE - 1].getBoundingClientRect().bottom;
        const cap = Math.round(bottom - top);
        if (cap > 0) {
            list.style.maxHeight = cap + 'px';
            list.style.overflowY = 'auto';
        } else {
            // Not laid out yet (section hidden) — fall back to a safe px cap so
            // the list can never collapse to zero height.
            list.style.maxHeight = '400px';
            list.style.overflowY = 'auto';
        }
    }

    function renderPanel() {
        // The section is permanent (always visible in the right rail). Render the
        // pending rows when there are any, else show the empty-state line — the
        // section itself never appears/disappears, so Rotation never shifts.
        const list = document.getElementById('pending-requests-list');
        const empty = document.getElementById('pending-requests-empty');
        if (!list) return;
        updateBadge(needsKjCount());
        if (empty) {
            empty.style.display = pending.length ? 'none' : '';
            // With auto-approve on, say what CAN still land here so an
            // occasional row reads as "this one needs you", not a glitch.
            empty.textContent = config.auto_approve
                ? 'Auto-approve is on — requests go straight into the rotation. Only tips to confirm and anything the system couldn\'t add on its own show up here.'
                : 'No pending requests — singers submit via the QR code.';
        }
        list.innerHTML = '';
        for (const req of pending) {
            list.appendChild(renderRow(req));
        }
        applyRequestsHeightCap();
        // YouTube thumbnails load async and change card height — recompute the
        // cap once each image lands so the first N cards stay fully visible.
        list.querySelectorAll('img').forEach((img) => {
            if (!img.complete) img.addEventListener('load', applyRequestsHeightCap, { once: true });
        });
        // Recompute on resize (wrapping changes card heights). Bind once.
        if (!applyRequestsHeightCap._bound) {
            window.addEventListener('resize', applyRequestsHeightCap);
            applyRequestsHeightCap._bound = true;
        }
    }

    function renderRow(req) {
        const row = document.createElement('div');
        row.className = 'pending-req-row';
        // Auto-approve is still adding this one (usually a few seconds, e.g. a
        // Divebar download resolving) — nothing to click, and the server would
        // refuse a manual approve that double-adds it.
        if (req.auto_in_progress) {
            const what = req.source_type === 'reorder'
                ? `${req.singer_name}'s reorder`
                : [req.singer_name, [req.song_title, req.song_artist].filter(Boolean).join(' — ')]
                    .filter(Boolean).join(': ');
            row.className = 'pending-req-row pr-auto-progress';
            row.innerHTML = `
              <div class="pr-main"><span class="pr-auto-spinner" aria-hidden="true">⏳</span>
                <span class="pr-song">${escapeHtml(what)}</span>
                <span class="pr-auto-label">Adding automatically…</span></div>`;
            return row;
        }
        // Tip claim — not a song. Confirm hearts the singer's entries and
        // (>= threshold) applies the same +1 bump as the rotation bump-up.
        if (req.source_type === 'tip') {
            let meta = {};
            try { meta = JSON.parse(req.source_meta || '{}') || {}; } catch (e) { /* leave empty */ }
            const amt = (meta.amount != null && meta.amount !== '') ? `$${meta.amount}` : 'amount unknown';
            const via = meta.method ? ` via ${meta.method}` : '';
            row.className = 'pending-req-row pr-tip-row';
            row.innerHTML = `
              <div class="pr-main"><strong>💜 Tip ${escapeHtml(amt)}</strong>
                <span class="pr-song">${escapeHtml(req.singer_name)}${escapeHtml(via)}</span></div>
              <div class="pr-actions">
                <button class="btn-approve" data-id="${req.id}" title="Confirm the tip arrived — hearts their rotation entries and bumps priority if at/above the threshold">Confirm</button>
                <button class="btn-reject" data-id="${req.id}" title="Dismiss without applying priority">Dismiss</button>
              </div>`;
            row.querySelector('.btn-approve').addEventListener('click', () => approve(req.id));
            row.querySelector('.btn-reject').addEventListener('click', () => reject(req.id,
                'Dismiss this tip claim? No message is sent to the singer — their Tip tab just shows it as not confirmed.'));
            return row;
        }
        // Reorder request — not a song; minimal row with Approve/Reject only.
        if (req.source_type === 'reorder') {
            row.className = 'pending-req-row pr-reorder';
            row.innerHTML = `
              <div class="pr-main"><strong>↕ Reorder</strong>
                <span class="pr-song">${escapeHtml(req.singer_name)}'s songs</span></div>
              <div class="pr-actions">
                <button class="btn-approve" data-id="${req.id}">Approve</button>
                <button class="btn-reject" data-id="${req.id}">Reject</button>
              </div>`;
            row.querySelector('.btn-approve').addEventListener('click', () => approve(req.id));
            row.querySelector('.btn-reject').addEventListener('click', () => reject(req.id));
            appendAutoFailedNote(row, req);
            return row;
        }
        // Change request (singer edited an approved song) — tag it; it still
        // carries a real new song, so the normal approve/download path applies.
        if (req.supersedes_request_id) {
            row.classList.add('pr-change');
        }
        const song = (req.supersedes_request_id ? '✎ ' : '')
            + [req.song_title, req.song_artist].filter(Boolean).join(' — ');
        const isKjPick = req.source_type === 'kj_pick';
        const isYoutube = req.source_type === 'youtube';
        let approveButton;
        if (isKjPick) {
            approveButton = `<span class="pr-approve-hint">pick a version below ↓</span>`;
        } else if (isYoutube) {
            // Two-button: KJ may approve-and-download the pasted URL, or
            // approve-without-download when the URL isn't a karaoke version
            // (they'll use the rotation 🔗 button to link a better file).
            approveButton = `
              <button class="btn-approve" data-id="${req.id}" title="Approve and download this YouTube URL as the karaoke video">Approve</button>
              <button class="btn-approve-skip" data-id="${req.id}" title="Approve without downloading — adds the singer to rotation; use the 🔗 button on the rotation row to link a better file">Approve, link later</button>
            `;
        } else {
            approveButton = `<button class="btn-approve" data-id="${req.id}">Approve</button>`;
        }
        row.innerHTML = `
          <div class="pr-main">
            <strong>${escapeHtml(req.singer_name)}</strong>
            <span class="pr-phone">${escapeHtml(req.phone || '')}</span>
            <span class="pr-song">${escapeHtml(song)}</span>
            <span class="pr-badge pr-${escapeHtml(req.source_type)}">${escapeHtml(req.source_type)}</span>
          </div>
          <div class="pr-actions">
            ${approveButton}
            <button class="btn-edit" data-id="${req.id}">Edit</button>
            <button class="btn-reject" data-id="${req.id}">Reject</button>
          </div>
        `;
        const approveBtn = row.querySelector('.btn-approve');
        if (approveBtn) approveBtn.addEventListener('click', () => approve(req.id));
        const approveSkipBtn = row.querySelector('.btn-approve-skip');
        if (approveSkipBtn) approveSkipBtn.addEventListener('click', () => approve(req.id, { skipDownload: true }));
        row.querySelector('.btn-edit').addEventListener('click', () => editInline(row, req));
        row.querySelector('.btn-reject').addEventListener('click', () => reject(req.id));
        if (req.source_type === 'youtube' && req.source_ref) {
            const preview = renderYouTubePreview(req.source_ref);
            if (preview) row.appendChild(preview);
        }
        if (Array.isArray(req.additional_singers) && req.additional_singers.length > 0) {
            const block = document.createElement('div');
            block.className = 'request-duet-partners';
            const title = document.createElement('div');
            title.className = 'request-duet-title';
            title.textContent = `👥 Singing with ${req.additional_singers.length} other${req.additional_singers.length === 1 ? '' : 's'}`;
            block.appendChild(title);
            const list = document.createElement('ul');
            list.className = 'request-duet-list';
            for (const p of req.additional_singers) {
                const li = document.createElement('li');
                const name = document.createElement('span');
                name.className = 'duet-name';
                name.textContent = p.name;
                li.appendChild(name);
                if (p.phone) {
                    const phone = document.createElement('a');
                    phone.className = 'duet-phone';
                    phone.href = `sms:${p.phone}`;
                    phone.textContent = p.phone;
                    li.appendChild(phone);
                } else {
                    const noPhone = document.createElement('span');
                    noPhone.className = 'duet-no-phone';
                    noPhone.textContent = '(no phone)';
                    li.appendChild(noPhone);
                }
                list.appendChild(li);
            }
            block.appendChild(list);
            row.appendChild(block);
        }
        appendAutoFailedNote(row, req);
        if (isKjPick) {
            const picker = renderKjPickPicker(req);
            if (picker) row.appendChild(picker);
        }
        return row;
    }

    // Auto-approve tried and couldn't add this request — say why, so the KJ
    // knows this row genuinely needs a decision (and what to look at).
    function appendAutoFailedNote(row, req) {
        let reason = null;
        if (req.auto_status === 'failed') {
            reason = req.auto_error || 'Couldn\'t add automatically.';
        } else if (req.auto_status === 'in_progress') {
            // Stale in-progress (server restarted mid-add) — hand it back.
            reason = 'Automatic add didn\'t finish — approve, edit or reject.';
        }
        if (!reason) return;
        row.classList.add('pr-auto-failed');
        const note = document.createElement('div');
        note.className = 'pr-auto-failed-note';
        note.textContent = '⚠ Needs you: ' + reason;
        row.appendChild(note);
    }

    function renderYouTubePreview(url) {
        // Singers paste arbitrary URLs — only render an anchor if it's http(s).
        // Anything else (javascript:, data:, mailto:) gets shown as text only.
        let safeHref = null;
        try {
            const u = new URL(url);
            if (u.protocol === 'http:' || u.protocol === 'https:') safeHref = u.href;
        } catch (e) { /* not a valid URL — fall through to text-only */ }
        const ytId = extractYouTubeId(url);
        const wrap = document.createElement('div');
        wrap.className = 'pr-youtube-preview';
        const thumbHtml = ytId
            ? `<img class="pr-yt-thumb" src="https://i.ytimg.com/vi/${ytId}/default.jpg" alt="" loading="lazy" referrerpolicy="no-referrer">`
            : `<div class="pr-yt-thumb pr-yt-thumb-fallback" aria-hidden="true">▶</div>`;
        const linkHtml = safeHref
            ? `<a class="pr-yt-link" href="${escapeHtml(safeHref)}" target="_blank" rel="noopener noreferrer">▶ Watch on YouTube</a>`
            : `<span class="pr-yt-link pr-yt-link-unsafe">⚠ Unsafe URL — review manually</span>`;
        wrap.innerHTML = `
          ${thumbHtml}
          <div class="pr-yt-info">
            ${linkHtml}
            <div class="pr-yt-url" title="${escapeHtml(url)}">${escapeHtml(url)}</div>
          </div>
        `;
        return wrap;
    }

    function renderKjPickPicker(req) {
        let versions;
        try {
            const meta = typeof req.source_meta === 'string'
                ? JSON.parse(req.source_meta || '{}')
                : (req.source_meta || {});
            versions = meta.versions || [];
        } catch (e) {
            return null;
        }
        if (!versions.length) {
            const empty = document.createElement('div');
            empty.className = 'pr-picker empty';
            empty.textContent = 'No versions in snapshot — edit or reject.';
            return empty;
        }

        // Prefer backend-computed priority_rank; fall back to legacy
        // 4-bucket sort for snapshots written before this deploy.
        const hasRank = versions.some(v => typeof v.priority_rank === 'number');
        const ranked = versions
            .map((v, idx) => ({
                v, idx,
                rank: hasRank
                    ? (typeof v.priority_rank === 'number' ? v.priority_rank : 9999)
                    : versionBucketLegacy(v),
            }))
            // A variant (parody, short cut…) is never ⭐ BEST while a regular
            // version exists — same rule as the server's auto-pick.
            .sort((a, b) => (Boolean(a.v.variant) - Boolean(b.v.variant)) || (a.rank - b.rank));

        const container = document.createElement('div');
        container.className = 'pr-picker';

        // Hero card for the best version
        const best = ranked[0];
        container.appendChild(renderHeroCard(req.id, best.v, best.idx));

        // Alternates inside <details>, collapsed by default unless every
        // option is tier-unknown (rank >= 4000) — then open so the KJ sees
        // them all without an extra click.
        if (ranked.length > 1) {
            const alternates = ranked.slice(1);
            const details = document.createElement('details');
            details.className = 'pr-picker-alternates';
            const allUnknown = ranked.every(r => r.rank >= 4000);
            if (allUnknown) details.setAttribute('open', '');
            const summary = document.createElement('summary');
            summary.textContent = `Show ${alternates.length} other version${alternates.length === 1 ? '' : 's'}`;
            details.appendChild(summary);
            for (const { v, idx } of alternates) {
                details.appendChild(renderVersionCard(req.id, v, idx));
            }
            container.appendChild(details);
        }

        return container;
    }

    // Legacy bucket sort, retained for back-compat with snapshots written
    // before priority_rank was added to the version schema.
    function versionBucketLegacy(v) {
        if (v.source === 'local') return 0;
        if (v.source === 'kn' && v.kn && v.kn.divebar && v.kn.divebar.file_id) return 1;
        if (v.source === 'kn' && v.kn && v.kn.is_community) return 2;
        return 3;
    }

    function renderHeroCard(reqId, v, idx) {
        const meta = describeVersion(v);
        const card = document.createElement('div');
        card.className = 'pr-version-hero pr-class-' + meta.klass;
        card.innerHTML = `
          <div class="pr-hero-header">
            <span class="pr-hero-star">⭐</span>
            <span class="pr-hero-title">BEST: ${escapeHtml(meta.primary)}${kjVariantBadgeHtml(v.variant)}</span>
            <span class="pr-hero-class">${escapeHtml(meta.klass)}</span>
          </div>
          <div class="pr-hero-secondary">${escapeHtml(meta.secondary)}</div>
          <div class="pr-hero-source">${escapeHtml(meta.sourceLabel)}</div>
          <div class="pr-hero-cta-wrap">
            <button class="pr-hero-cta btn-approve-version" data-idx="${idx}">
              Approve with this →
            </button>
          </div>
        `;
        card.querySelector('.pr-hero-cta').addEventListener('click', () => {
            approve(reqId, { versionIndex: idx });
        });
        return card;
    }

    function renderVersionCard(reqId, v, idx) {
        const meta = describeVersion(v);
        const card = document.createElement('div');
        card.className = 'pr-version pr-class-' + meta.klass;
        card.innerHTML = `
          <div class="pr-v-icon">${meta.icon}</div>
          <div class="pr-v-main">
            <div class="pr-v-primary">${escapeHtml(meta.primary)}${kjVariantBadgeHtml(v.variant)}</div>
            <div class="pr-v-secondary">${escapeHtml(meta.secondary)}</div>
          </div>
          <button class="btn-approve-version" data-idx="${idx}">Approve →</button>
        `;
        card.querySelector('.btn-approve-version').addEventListener('click', () => {
            approve(reqId, { versionIndex: idx });
        });
        return card;
    }

    // Describe a version for both hero card and alternate card rendering.
    function describeVersion(v) {
        const klass = v.priority_class || 'unknown';
        if (v.source === 'local') {
            const local = v.local || {};
            const brand = v.priority_brand
                ? `${v.priority_brand} (local file)`
                : 'Local file';
            return {
                icon: '📁',
                primary: brand,
                secondary: local.filename || local.path || '',
                sourceLabel: 'Local file — plays instantly',
                klass,
            };
        }
        if (v.source === 'kn' && v.kn) {
            const kn = v.kn;
            const hasDivebar = kn.divebar && kn.divebar.file_id;
            const isCommunity = !!kn.is_community;
            const icon = hasDivebar ? '💿' : (isCommunity ? '🎤' : '📺');
            const brandLabel = v.priority_brand
                ? `${kn.brand_name || kn.brand_code || v.priority_brand} (${v.priority_brand})`
                : (kn.brand_name || kn.brand_code || 'Karaoke Nerds');
            const sourceLabel = hasDivebar
                ? 'Divebar mirror — will download on approve'
                : 'YouTube — will download on approve';
            return {
                icon,
                primary: `${brandLabel} — ${isCommunity ? 'community' : 'commercial'}`,
                secondary: kn.title || kn.song_title || '',
                sourceLabel,
                klass,
            };
        }
        return {
            icon: '🎵',
            primary: 'Unknown source',
            secondary: '',
            sourceLabel: '',
            klass,
        };
    }

    async function approve(id, opts) {
        const { versionIndex, skipDownload } = opts || {};
        try {
            const body = {};
            if (versionIndex !== undefined) body.version_index = versionIndex;
            if (skipDownload) body.skip_download = true;
            const init = { method: 'POST' };
            if (Object.keys(body).length) {
                init.headers = { 'Content-Type': 'application/json' };
                init.body = JSON.stringify(body);
            }
            const resp = await fetch(`/rotation/requests/${id}/approve`, init);
            if (!resp.ok) {
                const data = await resp.json().catch(() => ({}));
                alert('Approval failed: ' + (data.error || resp.statusText));
                return;
            }
        } catch (e) { alert('Approval failed: ' + e.message); return; }
        await fetchPending();
        if (typeof fetchRotation === 'function') fetchRotation();
    }

    async function reject(id, message) {
        if (!confirm(message || 'Reject this request? The singer will be asked to see the KJ.')) return;
        try {
            const resp = await fetch(`/rotation/requests/${id}/reject`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({}),
            });
            if (!resp.ok) {
                const data = await resp.json().catch(() => ({}));
                alert('Reject failed: ' + (data.error || resp.statusText));
                return;
            }
        } catch (e) { alert('Reject failed: ' + e.message); return; }
        await fetchPending();
    }

    function editInline(row, req) {
        const main = row.querySelector('.pr-main');
        main.innerHTML = `
          <input type="text" class="pr-edit-name" value="${escapeHtml(req.singer_name)}">
          <input type="text" class="pr-edit-artist" value="${escapeHtml(req.song_artist || '')}" placeholder="Artist">
          <input type="text" class="pr-edit-title" value="${escapeHtml(req.song_title || '')}" placeholder="Title">
        `;
        const actions = row.querySelector('.pr-actions');
        actions.innerHTML = `
          <button class="btn-save">Save & Approve</button>
          <button class="btn-cancel">Cancel</button>
        `;
        actions.querySelector('.btn-save').addEventListener('click', async () => {
            const payload = {
                singer_name: main.querySelector('.pr-edit-name').value.trim(),
                song_artist: main.querySelector('.pr-edit-artist').value.trim(),
                song_title: main.querySelector('.pr-edit-title').value.trim(),
            };
            const r1 = await fetch(`/rotation/requests/${req.id}/edit`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            if (!r1.ok) { alert('Edit failed'); return; }
            await approve(req.id);
        });
        actions.querySelector('.btn-cancel').addEventListener('click', () => renderPanel());
    }

    function applyConfigToModal() {
        const eEl = document.getElementById('sing-enabled-toggle');
        const aEl = document.getElementById('sing-auto-approve-toggle');
        const mEl = document.getElementById('sing-accept-make-toggle');
        const sEl = document.getElementById('sing-auto-sms-next-toggle');
        const pub = document.getElementById('sing-public-url');
        const loc = document.getElementById('sing-local-url');
        const qp = document.getElementById('sing-qr-public');
        const ql = document.getElementById('sing-qr-local');
        const tok = document.getElementById('sing-current-token');
        if (eEl) eEl.checked = !!config.enabled;
        if (aEl) aEl.checked = !!config.auto_approve;
        // Phase C — defaults to true since the backend defaults are "1"; if the
        // field is missing (older backend) we still show enabled.
        if (mEl) mEl.checked = config.accept_make_requests !== false;
        if (sEl) sEl.checked = !!config.auto_sms_next;
        const rEl = document.getElementById('sing-auto-reorder-toggle');
        if (rEl) rEl.checked = !!config.auto_reorder;
        if (pub) pub.textContent = config.public_url || '—';
        if (loc) loc.textContent = config.local_url || '—';
        if (tok) tok.textContent = config.token || '—';
        const bust = Date.now();
        if (qp) qp.src = `/rotation/requests/qr.svg?scope=public&cb=${bust}`;
        if (ql) ql.src = `/rotation/requests/qr.svg?scope=local&cb=${bust}`;

        // --- SMS section ---
        const smsStatus = document.getElementById('sing-sms-status');
        const smsTpl = document.getElementById('sing-sms-template');
        const smsRegion = document.getElementById('sing-sms-region');
        if (smsStatus) {
            if (config.sms_enabled) {
                smsStatus.textContent = '✓ Telnyx configured' +
                    (config.sms_from_number ? ' · from ' + config.sms_from_number : '');
                smsStatus.className = 'sing-sms-status sing-sms-status-ok';
            } else {
                smsStatus.textContent = '⚠ Not configured (set TELNYX_API_KEY + TELNYX_FROM_NUMBER)';
                smsStatus.className = 'sing-sms-status sing-sms-status-off';
            }
        }
        if (smsTpl && document.activeElement !== smsTpl) {
            smsTpl.value = config.sms_template || '';
        }
        if (smsRegion && config.sms_default_region) {
            smsRegion.value = config.sms_default_region;
        }

        // --- Tipping section ---
        const ts = config.tip_settings || {};
        const tipToggle = document.getElementById('sing-tips-enabled-toggle');
        if (tipToggle) tipToggle.checked = ts.enabled !== false;
        const tipStatus = document.getElementById('sing-tips-status');
        if (tipStatus) {
            const direct = ['venmo', 'cashapp', 'paypal', 'zelle', 'stripe_url']
                .filter((k) => ts[k]).length;
            tipStatus.textContent = ts.enabled === false
                ? 'off'
                : (direct ? `✓ ${direct} direct method${direct === 1 ? '' : 's'}`
                          : '↪ Nomad tip page fallback');
            tipStatus.className = 'sing-sms-status ' +
                (ts.enabled === false ? 'sing-sms-status-off' : 'sing-sms-status-ok');
        }
        for (const [id, key] of [
            ['sing-tip-kj-name', 'kj_name'],
            ['sing-tip-venmo', 'venmo'],
            ['sing-tip-cashapp', 'cashapp'],
            ['sing-tip-paypal', 'paypal'],
            ['sing-tip-zelle', 'zelle'],
            ['sing-tip-stripe-url', 'stripe_url'],
            ['sing-tip-threshold', 'threshold'],
        ]) {
            const el2 = document.getElementById(id);
            if (el2 && document.activeElement !== el2) el2.value = ts[key] ?? '';
        }

        // --- Footer & venue notices section ---
        const fs = config.footer_settings || { message: '', notices: [] };
        // Don't clobber the notice editor while the KJ is typing in it.
        const noticeWrap = document.getElementById('sing-footer-notices');
        if (noticeWrap && !noticeWrap.contains(document.activeElement)) {
            renderFooterNotices(fs.notices || [], fs.notice_defs || {});
        }
        const msgEl = document.getElementById('sing-footer-message');
        if (msgEl && document.activeElement !== msgEl) msgEl.value = fs.message || '';
        const social = fs.social || {};
        document.querySelectorAll('#sing-footer-social input[data-social]').forEach((inp) => {
            if (document.activeElement !== inp) inp.value = social[inp.dataset.social] || '';
        });
        const askEl = document.getElementById('sing-footer-ask-photo-consent');
        if (askEl) askEl.checked = !!fs.ask_photo_consent;
        const footerStatus = document.getElementById('sing-footer-status');
        if (footerStatus) {
            const n = (fs.notices || []).length;
            const parts = [];
            if (n) parts.push(`${n} notice${n === 1 ? '' : 's'}`);
            if (fs.message) parts.push('custom message');
            const nLinks = Object.keys(social).length;
            if (nLinks) parts.push(`${nLinks} link${nLinks === 1 ? '' : 's'}`);
            if (fs.ask_photo_consent) parts.push('photo consent');
            footerStatus.textContent = parts.length ? `✓ ${parts.join(' + ')}` : 'off';
            footerStatus.className = 'sing-sms-status ' +
                (parts.length ? 'sing-sms-status-ok' : 'sing-sms-status-off');
        }
    }

    async function postConfig(body) {
        let resp;
        try {
            resp = await fetch('/rotation/requests/config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            });
        } catch (e) {
            // Network failure — report as a failed update so callers roll back the UI.
            alert('Config update failed');
            return false;
        }
        if (!resp.ok) {
            // Surface the server's validation message (e.g. a bad social link).
            let msg = '';
            try { msg = (await resp.json()).error || ''; } catch (e) { /* non-JSON */ }
            alert('Config update failed' + (msg ? ': ' + msg : ''));
            return false;
        }
        return true;
    }

    async function toggleEnabled(checked) {
        // If the server update fails, fetchConfig() reverts the checkbox to the
        // actual server state so the UI can't lie.
        const ok = await postConfig({ enabled: checked });
        if (!ok) {
            const el = document.getElementById('sing-enabled-toggle');
            if (el) el.checked = !checked;
        }
        await fetchConfig();
    }

    async function toggleAutoApprove(checked) {
        const ok = await postConfig({ auto_approve: checked });
        if (!ok) {
            const el = document.getElementById('sing-auto-approve-toggle');
            if (el) el.checked = !checked;
        }
        await fetchConfig();
    }

    async function toggleAcceptMake(checked) {
        const ok = await postConfig({ accept_make_requests: checked });
        if (!ok) {
            const el = document.getElementById('sing-accept-make-toggle');
            if (el) el.checked = !checked;
        }
        await fetchConfig();
    }

    async function toggleAutoSmsNext(checked) {
        const ok = await postConfig({ auto_sms_next: checked });
        if (!ok) {
            const el = document.getElementById('sing-auto-sms-next-toggle');
            if (el) el.checked = !checked;
        }
        await fetchConfig();
    }

    async function toggleAutoReorder(checked) {
        const ok = await postConfig({ auto_reorder: checked });
        if (!ok) {
            const el = document.getElementById('sing-auto-reorder-toggle');
            if (el) el.checked = !checked;
        }
        await fetchConfig();
    }

    // Exposed for the play-and-advance auto-SMS timer (lives outside this IIFE).
    function autoSmsNextEnabled() { return !!config.auto_sms_next; }

    async function regenerate() {
        if (!confirm('Regenerate the event token? The current QR code stops working.')) return;
        if (await postConfig({ regenerate: true })) await fetchConfig();
    }

    async function setCustom() {
        const input = document.getElementById('sing-custom-token-input');
        if (!input) return;
        const raw = (input.value || '').trim();
        if (!/^\d{4}$/.test(raw)) {
            alert('Code must be exactly 4 digits.');
            input.focus();
            return;
        }
        if (raw === (config.token || '') ) {
            // Same as current — no point asking the singer to retype.
            input.value = '';
            return;
        }
        if (!confirm(`Set the event code to ${raw}? The current QR will keep working only if the new code matches its URL.`)) return;
        const resp = await fetch('/rotation/requests/config', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token: raw }),
        });
        if (!resp.ok) {
            const data = await resp.json().catch(() => ({}));
            alert('Set code failed: ' + (data.error || resp.statusText));
            return;
        }
        input.value = '';
        await fetchConfig();
    }

    function copyUrl(scope) {
        const el = document.getElementById(scope === 'local' ? 'sing-local-url' : 'sing-public-url');
        if (!el) return;
        const url = el.textContent.trim();
        if (!url || url === '—') return;
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(url).catch(() => {});
        }
    }

    function openModal() {
        const m = document.getElementById('sing-requests-modal');
        if (!m) return;
        m.classList.remove('hidden');
        fetchConfig();
    }

    function closeModal() {
        const m = document.getElementById('sing-requests-modal');
        if (m) m.classList.add('hidden');
    }

    function escapeHtml(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
        }[c]));
    }

    function start() {
        fetchPending();
        fetchConfig();
        pollTimer = setInterval(fetchPending, 5000);
    }

    async function saveSmsTemplate() {
        const tpl = document.getElementById('sing-sms-template');
        const region = document.getElementById('sing-sms-region');
        if (!tpl) return;
        const body = { sms_template: tpl.value, sms_default_region: region ? region.value : 'US' };
        if (await postConfig(body)) await fetchConfig();
    }

    async function resetSmsTemplate() {
        if (!confirm('Reset the SMS template to the default?')) return;
        if (await postConfig({ sms_template: null })) await fetchConfig();
    }

    async function toggleTipsEnabled(checked) {
        const ok = await postConfig({ tip_settings: { enabled: checked } });
        if (!ok) {
            const el = document.getElementById('sing-tips-enabled-toggle');
            if (el) el.checked = !checked;
        }
        await fetchConfig();
    }

    async function saveTipSettings() {
        const val = (id) => {
            const el = document.getElementById(id);
            return el ? el.value.trim() : '';
        };
        const thresholdRaw = val('sing-tip-threshold');
        const threshold = thresholdRaw === '' ? null : parseFloat(thresholdRaw);
        if (threshold !== null && (isNaN(threshold) || threshold < 0)) {
            alert('♥ threshold must be a number ≥ 0 (or empty for the default).');
            return;
        }
        const body = { tip_settings: {
            kj_name: val('sing-tip-kj-name'),
            venmo: val('sing-tip-venmo'),
            cashapp: val('sing-tip-cashapp'),
            paypal: val('sing-tip-paypal'),
            zelle: val('sing-tip-zelle'),
            stripe_url: val('sing-tip-stripe-url'),
            threshold: threshold,
        } };
        if (await postConfig(body)) await fetchConfig();
    }

    // --- Footer notices editor -------------------------------------------
    // Pre-built notices (translated on the singer page unless re-worded) +
    // the KJ's own ("c-<id>"), each with an on/off tick, an emoji and text.
    const BUILTIN_NOTICES = [
        ['chargers', '🔌', "Phone chargers at the host's table — ask if you're running low."],
        ['lyricsScreen', '📺', "The lyrics are on the big screen — no need to look at your phone while you sing."],
        ['duets', '🎤', 'Duets and groups are welcome — add singers when you request a song.'],
        ['moreSongs', '📱', 'You can add more songs any time from this page.'],
        ['tipsHelp', '💜', 'Tips help keep the show going — see the Tip tab.'],
        ['wifi', '📶', 'Free wifi — ask the host for the password.'],
        ['water', '💧', 'Free water and ice available near the bar.'],
        ['photos', '📸', 'Photos and videos are welcome.'],
    ];
    const BUILTIN_DEFAULTS = Object.fromEntries(BUILTIN_NOTICES.map(([k, icon, text]) => [k, { icon, text }]));

    function noticeRow(key, on, icon, text) {
        const custom = !BUILTIN_DEFAULTS[key];
        const row = document.createElement('div');
        row.className = 'sing-footer-notice-row';
        row.dataset.notice = key;
        const tick = document.createElement('input');
        tick.type = 'checkbox';
        tick.checked = on;
        tick.title = 'Show this notice tonight';
        tick.dataset.role = 'on';
        const iconIn = document.createElement('input');
        iconIn.type = 'text';
        iconIn.className = 'sing-footer-notice-icon';
        iconIn.maxLength = 16;
        iconIn.value = icon;
        iconIn.placeholder = custom ? '📣' : BUILTIN_DEFAULTS[key].icon;
        iconIn.title = 'Emoji icon';
        iconIn.dataset.role = 'icon';
        const textIn = document.createElement('input');
        textIn.type = 'text';
        textIn.className = 'sing-footer-notice-text';
        textIn.maxLength = 200;
        textIn.value = text;
        textIn.placeholder = custom ? 'Your notice…' : BUILTIN_DEFAULTS[key].text + ' (default, translated)';
        textIn.dataset.role = 'text';
        const btn = (label, title, fn) => {
            const b = document.createElement('button');
            b.type = 'button';
            b.className = 'sing-footer-notice-btn';
            b.textContent = label;
            b.title = title;
            b.onclick = fn;
            return b;
        };
        row.append(tick, iconIn, textIn,
            btn('↑', 'Move up', () => row.previousElementSibling && row.parentNode.insertBefore(row, row.previousElementSibling)),
            btn('↓', 'Move down', () => row.nextElementSibling && row.parentNode.insertBefore(row.nextElementSibling, row)));
        if (custom) row.append(btn('✕', 'Delete this notice', () => row.remove()));
        return row;
    }

    function renderFooterNotices(notices, defs) {
        const wrap = document.getElementById('sing-footer-notices');
        if (!wrap) return;
        wrap.innerHTML = '';
        // Switched-on notices first (in their order), then the rest.
        const keys = [...notices];
        for (const [k] of BUILTIN_NOTICES) if (!keys.includes(k)) keys.push(k);
        for (const k of Object.keys(defs)) if (!keys.includes(k)) keys.push(k);
        for (const k of keys) {
            const d = defs[k] || {};
            if (!BUILTIN_DEFAULTS[k] && !d.text) continue;
            // Pre-built icons show their default until the KJ changes them.
            const icon = d.icon || (BUILTIN_DEFAULTS[k] ? BUILTIN_DEFAULTS[k].icon : '📣');
            wrap.appendChild(noticeRow(k, notices.includes(k), icon, d.text || ''));
        }
    }

    function addFooterNotice() {
        const wrap = document.getElementById('sing-footer-notices');
        if (!wrap) return;
        const key = 'c-' + Math.random().toString(36).slice(2, 10);
        const row = noticeRow(key, true, '📣', '');
        wrap.appendChild(row);
        row.querySelector('[data-role="text"]').focus();
    }

    function collectFooterNotices() {
        const notices = [];
        const defs = {};
        document.querySelectorAll('#sing-footer-notices .sing-footer-notice-row').forEach((row) => {
            const key = row.dataset.notice;
            const on = row.querySelector('[data-role="on"]').checked;
            const icon = row.querySelector('[data-role="icon"]').value.trim();
            const text = row.querySelector('[data-role="text"]').value.trim();
            const builtin = BUILTIN_DEFAULTS[key];
            if (!builtin && !text) return;   // an empty custom notice is dropped
            const iconOverride = builtin && icon === builtin.icon ? '' : icon;
            if (!builtin || iconOverride || text) defs[key] = { icon: builtin ? iconOverride : (icon || '📣'), text };
            if (on) notices.push(key);
        });
        return { notices, defs };
    }

    async function saveFooterSettings() {
        const { notices, defs: noticeDefs } = collectFooterNotices();
        const msgEl = document.getElementById('sing-footer-message');
        const social = {};
        document.querySelectorAll('#sing-footer-social input[data-social]').forEach((inp) => {
            social[inp.dataset.social] = inp.value.trim();
        });
        const askEl = document.getElementById('sing-footer-ask-photo-consent');
        const body = { footer_settings: {
            message: msgEl ? msgEl.value.trim() : '',
            notice_defs: noticeDefs,
            notices,
            social,
            ask_photo_consent: !!(askEl && askEl.checked),
        } };
        if (await postConfig(body)) await fetchConfig();
    }

    return { start, openModal, closeModal, toggleEnabled, toggleAutoApprove, toggleAcceptMake, toggleAutoSmsNext, toggleAutoReorder, autoSmsNextEnabled, regenerate, setCustom, saveSmsTemplate, resetSmsTemplate, toggleTipsEnabled, saveTipSettings, saveFooterSettings, addFooterNotice, copyUrl };
})();

function openSingRequestsModal()   { SingRequests.openModal(); }
function closeSingRequestsModal()  { SingRequests.closeModal(); }
function toggleSingEnabled(c)      { SingRequests.toggleEnabled(c); }
function toggleSingAutoApprove(c)  { SingRequests.toggleAutoApprove(c); }
function toggleSingAcceptMake(c)   { SingRequests.toggleAcceptMake(c); }
function toggleSingAutoSmsNext(c)  { SingRequests.toggleAutoSmsNext(c); }
function toggleSingAutoReorder(c)  { SingRequests.toggleAutoReorder(c); }
function regenerateSingToken()     { SingRequests.regenerate(); }
function setCustomSingToken()      { SingRequests.setCustom(); }
function saveSingSmsTemplate()     { SingRequests.saveSmsTemplate(); }
function resetSingSmsTemplate()    { SingRequests.resetSmsTemplate(); }
function toggleSingTipsEnabled(c)  { SingRequests.toggleTipsEnabled(c); }
function saveSingTipSettings()     { SingRequests.saveTipSettings(); }
function saveSingFooterSettings()  { SingRequests.saveFooterSettings(); }
function addSingFooterNotice()     { SingRequests.addFooterNotice(); }
function copySingUrl(scope)        { SingRequests.copyUrl(scope); }

window.addEventListener('DOMContentLoaded', () => SingRequests.start());
