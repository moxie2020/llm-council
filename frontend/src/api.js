/**
 * API client for the LLM Council backend.
 */

// Same-origin by default: in production FastAPI serves the frontend, and in
// development Vite proxies /api to the backend (see vite.config.js).
const API_BASE = import.meta.env.VITE_API_BASE ?? '';

/**
 * fetch() wrapper that sends the session cookie and bounces to the sign-in
 * page if the session has expired.
 */
async function apiFetch(url, options = {}) {
  const response = await fetch(url, { credentials: 'include', ...options });
  if (response.status === 401) {
    window.location.href = '/login';
    throw new Error('Not authenticated');
  }
  return response;
}

/**
 * JSON request helper. Throws an Error whose message is the server's detail
 * (and whose .detail keeps structured info such as missing model IDs).
 */
async function request(path, { method = 'GET', body } = {}) {
  const response = await apiFetch(`${API_BASE}${path}`, {
    method,
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try {
    data = await response.json();
  } catch {
    // empty or non-JSON body
  }
  if (!response.ok) {
    const detail = data?.detail;
    let message = `Request failed (${response.status})`;
    if (typeof detail === 'string') message = detail;
    else if (detail?.message) message = detail.message;
    else if (Array.isArray(detail) && detail[0]?.msg) message = detail.map((d) => d.msg).join('; ');
    const error = new Error(message);
    error.detail = detail;
    error.status = response.status;
    throw error;
  }
  return data;
}

/**
 * POST and read a Server-Sent Events stream. Throws an Error with
 * .status/.detail if the server refuses, or .streamLost if the connection
 * drops after the server accepted (the run continues on the server).
 * Calls onEvent('accepted') once the server has accepted the request.
 */
async function streamEvents(url, body, onEvent) {
  const response = await apiFetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(
      Object.fromEntries(Object.entries(body).filter(([, v]) => v !== undefined && v !== null))
    ),
  });

  if (!response.ok) {
    let detail = null;
    try {
      detail = (await response.json()).detail;
    } catch {
      // non-JSON error body
    }
    const error = new Error(
      (typeof detail === 'string' ? detail : detail?.message) || `Request failed (${response.status})`
    );
    error.status = response.status;
    error.detail = detail;
    throw error;
  }

  onEvent('accepted', {});

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  // Events can be split across network chunks (common on mobile), so keep
  // any incomplete trailing line in a buffer until the rest arrives.
  let buffer = '';

  while (true) {
    let chunk;
    try {
      chunk = await reader.read();
    } catch (e) {
      const error = new Error('Connection lost while the council was running.');
      error.streamLost = true;
      error.cause = e;
      throw error;
    }
    const { done, value } = chunk;
    buffer += decoder.decode(value || new Uint8Array(), { stream: !done });

    const lines = buffer.split('\n');
    buffer = done ? '' : lines.pop();

    for (const line of lines) {
      if (line.startsWith('data: ')) {
        const data = line.slice(6);
        try {
          const event = JSON.parse(data);
          onEvent(event.type, event);
        } catch (e) {
          console.error('Failed to parse SSE event:', e);
        }
      }
    }

    if (done) break;
  }
}

export const api = {
  /** Saved council configurations, active configuration, UI preferences. */
  getSettings() {
    return request('/api/settings');
  },

  createConfig(config) {
    return request('/api/configs', { method: 'POST', body: config });
  },

  updateConfig(id, config) {
    return request(`/api/configs/${encodeURIComponent(id)}`, { method: 'PUT', body: config });
  },

  deleteConfig(id) {
    return request(`/api/configs/${encodeURIComponent(id)}`, { method: 'DELETE' });
  },

  activateConfig(id) {
    return request(`/api/configs/${encodeURIComponent(id)}/activate`, { method: 'POST' });
  },

  updateUiPrefs(prefs) {
    return request('/api/settings/ui', { method: 'PUT', body: prefs });
  },

  /** Live OpenRouter catalog (cached server-side); refresh forces a reload. */
  getModels(refresh = false) {
    return request(`/api/models${refresh ? '?refresh=true' : ''}`);
  },

  /**
   * List all conversations.
   */
  async listConversations() {
    const response = await apiFetch(`${API_BASE}/api/conversations`);
    if (!response.ok) {
      throw new Error('Failed to list conversations');
    }
    return response.json();
  },

  /**
   * Create a new conversation.
   */
  async createConversation(projectId = null) {
    const response = await apiFetch(`${API_BASE}/api/conversations`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(projectId ? { project_id: projectId } : {}),
    });
    if (!response.ok) {
      throw new Error('Failed to create conversation');
    }
    return response.json();
  },

  /**
   * Get a specific conversation.
   */
  async getConversation(conversationId) {
    const response = await apiFetch(
      `${API_BASE}/api/conversations/${conversationId}`
    );
    if (!response.ok) {
      throw new Error('Failed to get conversation');
    }
    return response.json();
  },

  /** Move a conversation into a project (or out, with null). */
  moveConversation(conversationId, projectId) {
    return request(`/api/conversations/${conversationId}`, { method: 'PATCH', body: { project_id: projectId } });
  },

  /** URL that downloads a conversation export (markdown | json). */
  conversationExportUrl(conversationId, format = 'markdown') {
    return `${API_BASE}/api/conversations/${conversationId}/export?format=${format}`;
  },

  /** Project workspaces. */
  listProjects() {
    return request('/api/projects');
  },

  createProject(project) {
    return request('/api/projects', { method: 'POST', body: project });
  },

  getProject(id) {
    return request(`/api/projects/${id}`);
  },

  updateProject(id, changes) {
    return request(`/api/projects/${id}`, { method: 'PATCH', body: changes });
  },

  deleteProject(id) {
    return request(`/api/projects/${id}`, { method: 'DELETE' });
  },

  /** Upload a file unchanged; the file's own date goes with it. */
  async uploadDocument(projectId, file, note = '') {
    const form = new FormData();
    form.append('file', file, file.name);
    if (file.lastModified) form.append('last_modified', String(file.lastModified));
    form.append('note', note);
    const response = await apiFetch(`${API_BASE}/api/projects/${projectId}/documents`, { method: 'POST', body: form });
    let data = null;
    try {
      data = await response.json();
    } catch {
      // non-JSON body
    }
    if (!response.ok) {
      const detail = data?.detail;
      throw new Error(typeof detail === 'string' ? detail : `Upload failed (${response.status})`);
    }
    return data;
  },

  getBackups() {
    return request('/api/backups');
  },

  createSnapshot() {
    return request('/api/backups/snapshot', { method: 'POST' });
  },

  backupDownloadUrl() {
    return `${API_BASE}/api/backups/download`;
  },

  queueSnapshotRestore(name) {
    return request('/api/backups/restore', { method: 'POST', body: { name } });
  },

  cancelRestore() {
    return request('/api/backups/restore', { method: 'DELETE' });
  },

  async queueArchiveRestore(file) {
    const form = new FormData();
    form.append('file', file, file.name);
    const response = await apiFetch(`${API_BASE}/api/backups/restore-upload`, { method: 'POST', body: form });
    let data = null;
    try {
      data = await response.json();
    } catch {
      // non-JSON body
    }
    if (!response.ok) {
      const detail = data?.detail;
      throw new Error(typeof detail === 'string' ? detail : `Upload failed (${response.status})`);
    }
    return data;
  },

  getDocument(projectId, documentId, version, startLine = 1, maxLines = 1000) {
    const params = new URLSearchParams({ start_line: String(startLine), max_lines: String(maxLines) });
    if (version) params.set('version', String(version));
    return request(`/api/projects/${projectId}/documents/${documentId}?${params}`);
  },

  documentDownloadUrl(projectId, documentId, version) {
    return `${API_BASE}/api/projects/${projectId}/documents/${documentId}/download${version ? `?version=${version}` : ''}`;
  },

  deleteDocument(projectId, documentId) {
    return request(`/api/projects/${projectId}/documents/${documentId}`, { method: 'DELETE' });
  },

  addOwnerEntry(projectId, entry) {
    return request(`/api/projects/${projectId}/entries`, { method: 'POST', body: entry });
  },

  /** Save a verbatim quote of AI output (recommendation | hypothesis | question). */
  addAiEntry(projectId, entry) {
    return request(`/api/projects/${projectId}/entries/from-ai`, { method: 'POST', body: entry });
  },

  updateEntry(projectId, entryId, changes) {
    return request(`/api/projects/${projectId}/entries/${entryId}`, { method: 'PATCH', body: changes });
  },

  deleteEntry(projectId, entryId) {
    return request(`/api/projects/${projectId}/entries/${entryId}`, { method: 'DELETE' });
  },

  searchProject(projectId, q, types) {
    const params = new URLSearchParams({ q });
    if (types) params.set('types', types);
    return request(`/api/projects/${projectId}/search?${params}`);
  },

  projectExportUrl(projectId, format = 'json') {
    return `${API_BASE}/api/projects/${projectId}/export?format=${format}`;
  },

  /** Perspective library. */
  createPerspective(perspective) {
    return request('/api/perspectives', { method: 'POST', body: perspective });
  },

  updatePerspective(id, perspective) {
    return request(`/api/perspectives/${encodeURIComponent(id)}`, { method: 'PUT', body: perspective });
  },

  deletePerspective(id) {
    return request(`/api/perspectives/${encodeURIComponent(id)}`, { method: 'DELETE' });
  },

  restorePerspectives() {
    return request('/api/perspectives/restore-defaults', { method: 'POST' });
  },

  /** Cost of one more extended-council round. Sends nothing to any model. */
  estimateRound(conversationId, kind) {
    return request(`/api/conversations/${conversationId}/rounds/estimate`, { method: 'POST', body: { kind } });
  },

  /** Run an approved round and stream its events. */
  runRoundStream(conversationId, kind, onEvent, { idempotencyKey, approvedMaxUsd } = {}) {
    return streamEvents(
      `${API_BASE}/api/conversations/${conversationId}/rounds/stream`,
      { kind, idempotency_key: idempotencyKey, approved_max_usd: approvedMaxUsd },
      onEvent
    );
  },

  /** Cost preview for a question. Sends nothing to any model. */
  estimate(conversationId, content, { mode, singleModel } = {}) {
    return request(`/api/conversations/${conversationId}/estimate`, {
      method: 'POST',
      body: { content, mode, ...(mode === 'single' && singleModel ? { single_model: singleModel } : {}) },
    });
  },

  /** Spending dashboard data; period is day | week | month | lifetime. */
  getSpending(period = 'month') {
    return request(`/api/spending?period=${encodeURIComponent(period)}`);
  },

  getBalance(refresh = false) {
    return request(`/api/spending/balance${refresh ? '?refresh=true' : ''}`);
  },

  updateLimits(limits) {
    return request('/api/spending/limits', { method: 'PUT', body: limits });
  },

  /**
   * Send a message and receive streaming updates.
   * @param {string} conversationId - The conversation ID
   * @param {string} content - The message content
   * @param {function} onEvent - Callback for each event: (eventType, data) => void.
   *   Receives ('accepted') as soon as the server has reserved the run.
   * @param {object} options - { idempotencyKey, approvedMaxUsd }
   * Errors: a refused run throws with .status and .detail (e.g. detail.code
   * 'confirmation_required'); a dropped connection after acceptance throws
   * with .streamLost = true (the run continues on the server).
   */
  /** Start a run in the given mode and stream its events (see streamEvents). */
  sendMessageStream(conversationId, content, onEvent, { idempotencyKey, approvedMaxUsd, mode, singleModel } = {}) {
    return streamEvents(
      `${API_BASE}/api/conversations/${conversationId}/message/stream`,
      {
        content,
        idempotency_key: idempotencyKey,
        approved_max_usd: approvedMaxUsd,
        mode,
        single_model: mode === 'single' ? singleModel : undefined,
      },
      onEvent
    );
  },
};
