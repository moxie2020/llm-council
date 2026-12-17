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
  async createConversation() {
    const response = await apiFetch(`${API_BASE}/api/conversations`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({}),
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

  /**
   * Send a message in a conversation.
   */
  async sendMessage(conversationId, content) {
    const response = await apiFetch(
      `${API_BASE}/api/conversations/${conversationId}/message`,
      {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({ content }),
      }
    );
    if (!response.ok) {
      throw new Error('Failed to send message');
    }
    return response.json();
  },

  /**
   * Send a message and receive streaming updates.
   * @param {string} conversationId - The conversation ID
   * @param {string} content - The message content
   * @param {function} onEvent - Callback function for each event: (eventType, data) => void
   * @returns {Promise<void>}
   */
  async sendMessageStream(conversationId, content, onEvent) {
    const response = await apiFetch(
      `${API_BASE}/api/conversations/${conversationId}/message/stream`,
      {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({ content }),
      }
    );

    if (!response.ok) {
      throw new Error('Failed to send message');
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    // Events can be split across network chunks (common on mobile), so keep
    // any incomplete trailing line in a buffer until the rest arrives.
    let buffer = '';

    while (true) {
      const { done, value } = await reader.read();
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
  },
};
