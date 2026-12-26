// js/assistant.js — Collapsible Assistant panel, multi-turn chat history & async PDF intake (INT-007)

const DEFAULT_ASSISTANT_GREETING =
  "Hello! I'm your Personal Finance Assistant. Upload PDF bank statements, or ask me in English or Spanish about spending, income, savings, budget, debt, or net worth.";

// ==========================================================================
// SIDE PANEL & INPUT / INDICATOR HELPERS
// ==========================================================================
function togglePanel(open) {
  const container = document.getElementById('appContainer');
  const badge = document.getElementById('activityBadge');

  isPanelOpen = open;
  if (open) {
    if (container) container.classList.add('panel-expanded');
    if (badge) badge.classList.remove('active');
  } else {
    if (container) container.classList.remove('panel-expanded');
  }

  setTimeout(resizeDashboardCharts, 300);
}

function setChatInputEnabled(enabled) {
  const wrapper = document.querySelector('.chat-input-wrapper');
  const inputEl = document.getElementById('chatInput');
  if (!wrapper || !inputEl) return;
  if (enabled) {
    wrapper.classList.remove('disabled');
    inputEl.placeholder = 'Ask about spending, budget, debt...';
  } else {
    wrapper.classList.add('disabled');
    inputEl.placeholder = 'Waiting for response...';
  }
}

function showTypingIndicator() {
  const container = document.getElementById('chatMessages');
  if (!container) return;
  removeTypingIndicator();
  const indicator = document.createElement('div');
  indicator.className = 'typing-indicator';
  indicator.id = 'typingIndicator';
  indicator.innerHTML = '<span></span><span></span><span></span>';
  container.appendChild(indicator);
  container.scrollTop = container.scrollHeight;
}

function removeTypingIndicator() {
  const existing = document.getElementById('typingIndicator');
  if (existing) existing.remove();
}

function setUploadZoneProcessing(active) {
  const zone = document.getElementById('uploadZone');
  if (!zone) return;
  if (active) {
    zone.classList.add('processing');
  } else {
    zone.classList.remove('processing');
  }
}

// ==========================================================================
// MULTI-TURN CHAT HISTORY PERSISTENCE (sessionStorage)
// ==========================================================================
function loadChatHistoryFromSession() {
  try {
    const raw = window.sessionStorage.getItem(CHAT_HISTORY_STORAGE_KEY);
    if (!raw) {
      chatHistory = [];
      return;
    }
    const parsed = JSON.parse(raw);
    if (Array.isArray(parsed)) {
      chatHistory = parsed
        .filter(item => item && (item.role === 'user' || item.role === 'assistant') && typeof item.text === 'string')
        .slice(-MAX_CHAT_HISTORY_TURNS);
    } else {
      chatHistory = [];
    }
  } catch (err) {
    console.warn('Could not restore chat history from sessionStorage:', err);
    chatHistory = [];
  }
}

function saveChatHistoryToSession() {
  try {
    const trimmed = chatHistory.slice(-MAX_CHAT_HISTORY_TURNS);
    chatHistory = trimmed;
    window.sessionStorage.setItem(CHAT_HISTORY_STORAGE_KEY, JSON.stringify(trimmed));
  } catch (err) {
    console.warn('Could not persist chat history to sessionStorage:', err);
  }
}

function appendChatTurn(role, text, sources = null) {
  if (!text) return;
  const entry = { role: role === 'user' ? 'user' : 'assistant', text: String(text) };
  if (Array.isArray(sources) && sources.length > 0) {
    entry.sources = [...new Set(sources.filter(Boolean))];
  }
  chatHistory.push(entry);
  if (chatHistory.length > MAX_CHAT_HISTORY_TURNS) {
    chatHistory = chatHistory.slice(-MAX_CHAT_HISTORY_TURNS);
  }
  saveChatHistoryToSession();
}

function restoreChatMessagesUI() {
  loadChatHistoryFromSession();
  const container = document.getElementById('chatMessages');
  if (!container) return;
  if (!chatHistory.length) return;

  container.innerHTML = '';
  addChatMessage('assistant', DEFAULT_ASSISTANT_GREETING);
  chatHistory.forEach(turn => {
    addChatMessage(turn.role, turn.text, null, null, turn.sources || null);
  });
}

function clearChatHistory() {
  chatHistory = [];
  try {
    window.sessionStorage.removeItem(CHAT_HISTORY_STORAGE_KEY);
  } catch (err) {
    console.warn('Could not clear sessionStorage chat history:', err);
  }
  const container = document.getElementById('chatMessages');
  if (container) {
    container.innerHTML = '';
    addChatMessage('assistant', DEFAULT_ASSISTANT_GREETING);
  }
  setAppStatus('idle', 'Chat cleared');
}

// ==========================================================================
// DRAG AND DROP FILE UPLOAD & ASYNC INTAKE POLLING
// ==========================================================================
function setupDragAndDrop() {
  const uploadZone = document.getElementById('uploadZone');
  if (!uploadZone) return;

  function preventDefaults(e) {
    e.preventDefault();
    e.stopPropagation();
  }

  ['dragenter', 'dragover', 'dragleave', 'drop'].forEach(eventName => {
    uploadZone.addEventListener(eventName, preventDefaults, false);
  });

  ['dragenter', 'dragover'].forEach(eventName => {
    uploadZone.addEventListener(eventName, () => uploadZone.classList.add('dragover'), false);
  });

  ['dragleave', 'drop'].forEach(eventName => {
    uploadZone.addEventListener(eventName, () => uploadZone.classList.remove('dragover'), false);
  });

  uploadZone.addEventListener('drop', e => {
    const dt = e.dataTransfer;
    const files = dt && dt.files;
    if (files && files.length > 0) {
      uploadFile(files[0]);
    }
  });
}

function handleFileSelect(event) {
  const files = event.target && event.target.files;
  if (files && files.length > 0) {
    uploadFile(files[0]);
  }
}

async function uploadFile(file) {
  if (!file.name.toLowerCase().endsWith('.pdf')) {
    alert('Please upload a valid PDF bank statement.');
    return;
  }

  const statusEl = document.getElementById('uploadStatus');
  if (statusEl) {
    statusEl.style.display = 'block';
    statusEl.textContent = `Uploading ${file.name}...`;
  }
  setAppStatus('loading', `Uploading ${file.name}...`);
  setUploadZoneProcessing(true);

  const formData = new FormData();
  formData.append('file', file);

  try {
    const response = await fetch('/api/upload', { method: 'POST', body: formData });
    const result = await response.json();

    if (response.ok && result.fileId) {
      const uploadedName = result.fileName || file.name;
      lastUploadedFileId = result.fileId;
      if (statusEl) statusEl.textContent = `Uploaded: ${uploadedName}`;

      addChatMessage(
        'assistant',
        `Statement '${uploadedName}' uploaded. Processing automatically...`,
        result.fileId,
        uploadedName
      );

      // Automatically trigger processing (async job with sync fallback)
      await processUploadedFileId(result.fileId, uploadedName);
    } else {
      if (statusEl) statusEl.textContent = `Error: ${result.error || 'Upload failed'}`;
      setAppStatus('error', 'Upload failed');
      setUploadZoneProcessing(false);
    }
  } catch (err) {
    if (statusEl) statusEl.textContent = `Selected: ${file.name}`;
    setAppStatus('error', 'Upload error');
    setUploadZoneProcessing(false);
    addChatMessage('assistant', `Could not upload '${file.name}'. Check if the server is running.`);
  }
}

function formatSkippedNote(skipped) {
  return Number(skipped) > 0 ? `, ${Number(skipped)} skipped because they were already stored` : '';
}

async function processUploadedFileId(fileId, fileName) {
  const safeFileName = fileName || 'statement';
  setAppStatus('processing', `Processing ${safeFileName}...`);
  setUploadZoneProcessing(true);
  setChatInputEnabled(false);
  const statusEl = document.getElementById('uploadStatus');

  // Clear pending fileId immediately so subsequent chat replies cannot re-trigger stale intake
  if (lastUploadedFileId === fileId) {
    lastUploadedFileId = null;
  }

  addChatMessage(
    'assistant',
    `Processing '${safeFileName}' — identifying bank, extracting transactions, categorizing, embedding, and writing to database...`
  );
  showTypingIndicator();

  try {
    const res = await fetch(`/api/process_upload/${encodeURIComponent(fileId)}?async=true`, {
      method: 'POST'
    });
    const data = await res.json();

    // Async background job (HTTP 202 or explicit job_id returned)
    if ((res.status === 202 || data.job_id) && data.job_id) {
      lastUploadedFileId = null;
      if (statusEl) {
        statusEl.style.display = 'block';
        statusEl.textContent = `Queued: ${safeFileName}...`;
      }
      await pollIntakeJob(data.job_id, safeFileName);
      return;
    }

    removeTypingIndicator();
    if (res.ok && data.success) {
      lastUploadedFileId = null;
      const txCount = data.transactions_written || 0;
      if (statusEl) statusEl.textContent = `Done: ${txCount} transactions from ${safeFileName}`;
      const doneMsg = `Successfully processed '${safeFileName}' — ${txCount} transactions committed to database${formatSkippedNote(data.transactions_skipped)}. Charts are updating now.`;
      addChatMessage('assistant', doneMsg);
      appendChatTurn('assistant', doneMsg);
      setAppStatus('success', `${txCount} transactions loaded`);
      refreshAllViewsAfterIntake(data.charts || null);
    } else {
      if (statusEl) statusEl.textContent = `Failed: ${safeFileName}`;
      const failMsg = `Intake failed for '${safeFileName}': ${data.message || data.error || 'Unknown error'}`;
      addChatMessage('assistant', failMsg);
      setAppStatus('error', 'Intake failed');
    }
  } catch (e) {
    removeTypingIndicator();
    if (statusEl) statusEl.textContent = `Error: ${safeFileName}`;
    addChatMessage('assistant', `Network error processing '${safeFileName}': ${e.message}`);
    setAppStatus('error', 'Network error');
  } finally {
    setUploadZoneProcessing(false);
    setChatInputEnabled(true);
  }
}

async function pollIntakeJob(jobId, fileName = 'statement') {
  const statusEl = document.getElementById('uploadStatus');
  const maxPolls = 375; // ~5 minutes at 800ms intervals
  const pollIntervalMs = 800;

  setUploadZoneProcessing(true);
  setChatInputEnabled(false);

  try {
    for (let attempt = 0; attempt < maxPolls; attempt++) {
      const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`);
      if (!res.ok) {
        throw new Error(`Job status check failed (HTTP ${res.status}).`);
      }
      const job = await res.json();
      const jobStatus = String(job.status || '').toLowerCase();

      if (jobStatus === 'completed' || jobStatus === 'succeeded' || jobStatus === 'done') {
        removeTypingIndicator();
        lastUploadedFileId = null;
        const payload = (job.result && typeof job.result === 'object') ? job.result : job;
        const txCount = payload.transactions_written != null ? payload.transactions_written : (job.transactions_written || 0);
        const resolvedName = job.file_name || job.fileName || fileName;
        if (statusEl) {
          statusEl.style.display = 'block';
          statusEl.textContent = `Done: ${txCount} transactions from ${resolvedName}`;
        }
        const doneMsg = payload.message || `Successfully processed '${resolvedName}' — ${txCount} transactions committed to database${formatSkippedNote(payload.transactions_skipped)}. Views updated.`;
        addChatMessage('assistant', doneMsg);
        appendChatTurn('assistant', doneMsg);
        setAppStatus('success', `${txCount} transactions loaded`);
        refreshAllViewsAfterIntake(payload.charts || job.charts || null);
        return;
      }

      if (jobStatus === 'failed' || jobStatus === 'error') {
        removeTypingIndicator();
        lastUploadedFileId = null;
        const errText = job.error || (job.result && (job.result.error || job.result.message)) || 'Unknown intake error';
        if (statusEl) {
          statusEl.style.display = 'block';
          statusEl.textContent = `Failed: ${fileName}`;
        }
        addChatMessage('assistant', `Intake failed for '${fileName}': ${errText}`);
        setAppStatus('error', 'Intake failed');
        return;
      }

      const stageText = job.stage || job.progress || jobStatus || 'processing';
      if (statusEl) {
        statusEl.style.display = 'block';
        statusEl.textContent = `Processing ${fileName} (${stageText})...`;
      }
      setAppStatus('processing', `Processing ${fileName}...`);

      await new Promise(resolve => setTimeout(resolve, pollIntervalMs));
    }

    removeTypingIndicator();
    if (statusEl) statusEl.textContent = `Still running: ${fileName}`;
    addChatMessage('assistant', `Processing '${fileName}' is taking longer than expected. Refresh in a moment to see updated charts.`);
    setAppStatus('idle', 'Job still running');
  } catch (err) {
    removeTypingIndicator();
    lastUploadedFileId = null;
    if (statusEl) statusEl.textContent = `Error: ${fileName}`;
    addChatMessage('assistant', `Could not check processing status for '${fileName}': ${err.message}`);
    setAppStatus('error', 'Job check failed');
  } finally {
    setUploadZoneProcessing(false);
    setChatInputEnabled(true);
  }
}

// ==========================================================================
// MULTI-TURN CHAT ASSISTANT THREAD HANDLER
// ==========================================================================
function handleKeyPress(event) {
  if (event.key === 'Enter') {
    sendMessage();
  }
}

async function sendMessage() {
  const inputEl = document.getElementById('chatInput');
  if (!inputEl) return;
  const query = inputEl.value.trim();
  if (!query) return;

  // Snapshot prior history BEFORE adding the current user message
  const priorHistory = chatHistory
    .slice(-MAX_CHAT_HISTORY_TURNS)
    .map(turn => ({ role: turn.role, text: turn.text }));

  addChatMessage('user', query);
  appendChatTurn('user', query);
  inputEl.value = '';
  setChatInputEnabled(false);
  setAppStatus('loading', 'Waiting for response...');
  showTypingIndicator();

  if (!isPanelOpen) {
    const badge = document.getElementById('activityBadge');
    if (badge) badge.classList.add('active');
  }

  try {
    const response = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        message: query,
        fileId: lastUploadedFileId,
        history: priorHistory
      })
    });

    removeTypingIndicator();

    if (response.ok) {
      const res = await response.json();
      const replyText = res.reply || res.answer_summary || 'Query processed.';
      const sources = Array.isArray(res.sources) ? res.sources : null;

      // Immediately clear stale fileId after processing triggers or completes
      if (res.action === 'processed' || res.job_id || res.clearFileId === true) {
        lastUploadedFileId = null;
      }

      addChatMessage('assistant', replyText, null, null, sources);
      appendChatTurn('assistant', replyText, sources);
      setAppStatus('success', 'Response received');

      if (res.job_id) {
        await pollIntakeJob(res.job_id, res.fileName || res.file_name || 'statement');
      } else {
        if (res.charts) {
          applyChartsPayload(res.charts);
        }
        if (res.action === 'processed') {
          refreshAllViewsAfterIntake(res.charts || null);
        }
      }

      if (res.supporting_data) {
        renderSupportingDataCard(res.supporting_data);
      }
    } else {
      setAppStatus('loading', 'Querying analysis engine...');
      showTypingIndicator();
      const fallbackRes = await fetch('/api/analysis_query', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ prompt: query })
      });
      removeTypingIndicator();
      const insight = await fallbackRes.json();
      const fallbackText = insight.answer_summary || insight.error || 'Analysis query complete.';
      const fallbackSources = Array.isArray(insight.sources) ? insight.sources : null;
      addChatMessage('assistant', fallbackText, null, null, fallbackSources);
      appendChatTurn('assistant', fallbackText, fallbackSources);
      setAppStatus('success', 'Analysis complete');
      if (insight.supporting_data) {
        renderSupportingDataCard(insight.supporting_data);
      }
    }
  } catch (e) {
    removeTypingIndicator();
    addChatMessage('assistant', 'Could not reach the server. Is it running?');
    setAppStatus('error', 'Server unreachable');
  } finally {
    setChatInputEnabled(true);
    if (!isPanelOpen) {
      const badge = document.getElementById('activityBadge');
      if (badge) badge.classList.add('active');
    }
  }
}

function addChatMessage(sender, text, fileId = null, fileName = null, sources = null) {
  const messagesContainer = document.getElementById('chatMessages');
  if (!messagesContainer) return;

  const bubble = document.createElement('div');
  bubble.className = `chat-bubble ${sender}`;

  const textNode = document.createElement('div');
  textNode.textContent = text;
  bubble.appendChild(textNode);

  if (Array.isArray(sources) && sources.length > 0) {
    const srcDiv = document.createElement('div');
    srcDiv.className = 'chat-sources-list';
    srcDiv.innerHTML = `<span style="color: var(--color-text-secondary); font-weight: 600;">Sources:</span> ${renderSourceCitationMarkup(sources)}`;
    bubble.appendChild(srcDiv);
  }

  if (fileId) {
    const btnRow = document.createElement('div');
    btnRow.className = 'action-btn-row';
    const actionBtn = document.createElement('button');
    actionBtn.className = 'action-btn';
    actionBtn.textContent = '⚡ Process Statement Now';
    actionBtn.onclick = () => processUploadedFileId(fileId, fileName || 'statement');
    btnRow.appendChild(actionBtn);
    bubble.appendChild(btnRow);
  }

  messagesContainer.appendChild(bubble);
  messagesContainer.scrollTop = messagesContainer.scrollHeight;
}

function renderSupportingDataCard(data) {
  if (data && !Array.isArray(data) && Array.isArray(data.review_candidates)) {
    renderSpendReviewCards(data.review_candidates);
    return;
  }
  if (!Array.isArray(data) || data.length === 0) return;

  const messagesContainer = document.getElementById('chatMessages');
  if (!messagesContainer) return;

  const card = document.createElement('div');
  card.className = 'insight-card';

  data.slice(0, 4).forEach(item => {
    const row = document.createElement('div');
    row.className = 'insight-card-row';
    const label = item.description || item.category || 'Item';
    const amt = item.total_amount || item.amount || 0;
    const curr = item.currency ? `${escapeHtml(item.currency)} ` : '';
    row.innerHTML = `<span><b>${escapeHtml(label)}</b></span><span>${curr}${parseFloat(amt).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</span>`;
    card.appendChild(row);
  });

  messagesContainer.appendChild(card);
  messagesContainer.scrollTop = messagesContainer.scrollHeight;
}

function renderSpendReviewCards(candidates) {
  if (!candidates || candidates.length === 0) return;
  const messagesContainer = document.getElementById('chatMessages');
  if (!messagesContainer) return;

  candidates.slice(0, 8).forEach(candidate => {
    const card = document.createElement('article');
    card.className = 'spend-review-card';
    const badges = [];
    if (candidate.unidentified) badges.push('<span class="review-badge unidentified">Unidentified</span>');
    if (candidate.discretionary) badges.push('<span class="review-badge discretionary">Discretionary</span>');

    const sourceNames = [...new Set((candidate.source_files || []).filter(Boolean))].slice(0, 6);
    let sourceMarkup = '';
    if (sourceNames.length) {
      const links = sourceNames.map(name =>
        `<a href="/api/source_pdf?name=${encodeURIComponent(name)}" target="_blank" rel="noopener">${escapeHtml(name)}</a>`
      ).join('<br>');
      sourceMarkup = `<details class="source-dropdown"><summary title="${escapeHtml(sourceNames.join(' • '))}">Sources (${sourceNames.length})</summary><div class="source-popover">${links}</div></details>`;
    }

    card.innerHTML = `
      <div class="review-card-head">
        <div><div class="review-description">${escapeHtml(candidate.description)}</div><div class="review-path">${escapeHtml(candidate.category)} · ${escapeHtml(candidate.macro_group)}</div></div>
        <div class="review-amount">${escapeHtml(candidate.currency)} ${parseFloat(candidate.total || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</div>
      </div>
      <div class="review-meta">${badges.join('')}<span>${parseInt(candidate.count || 0, 10)} transaction(s)</span></div>
      ${sourceMarkup}`;
    messagesContainer.appendChild(card);
  });
  messagesContainer.scrollTop = messagesContainer.scrollHeight;
}
