import { useState, useEffect, useCallback, useRef } from 'react';
import Sidebar from './components/Sidebar';
import ChatInterface from './components/ChatInterface';
import CouncilSettings from './components/CouncilSettings';
import SpendingDashboard from './components/SpendingDashboard';
import CostSheet from './components/CostSheet';
import { ChatIcon, HistoryIcon, SettingsIcon, PlusIcon, SpendIcon } from './components/Icons';
import { api } from './api';
import { applyTheme } from './theme';
import './App.css';

const VIEW_TITLES = { chat: 'Council', history: 'History', spending: 'Spending', settings: 'Settings' };

function newIdempotencyKey() {
  if (window.crypto?.randomUUID) return window.crypto.randomUUID();
  const bytes = new Uint8Array(16);
  window.crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

function App() {
  const [conversations, setConversations] = useState([]);
  const [currentConversationId, setCurrentConversationId] = useState(null);
  const [currentConversation, setCurrentConversation] = useState(null);
  const [isLoading, setIsLoading] = useState(false);
  const [sendError, setSendError] = useState(null);
  // The question being typed lives here so it survives switching tabs
  const [draft, setDraft] = useState('');
  // 'chat' | 'history' | 'spending' | 'settings'. On wide screens history is always visible.
  const [view, setView] = useState('chat');
  const [settings, setSettings] = useState(null);
  const [settingsError, setSettingsError] = useState(null);
  const [estimating, setEstimating] = useState(false);
  // { data, mode: 'confirm' | 'details', content } while the cost sheet is open
  const [costSheet, setCostSheet] = useState(null);
  // Live upper-bound estimate for the draft: { content, data }
  const [preview, setPreview] = useState(null);
  const idempotency = useRef(null);

  const loadConversations = useCallback(async () => {
    try {
      const convs = await api.listConversations();
      setConversations(convs);
    } catch (error) {
      console.error('Failed to load conversations:', error);
    }
  }, []);

  const loadSettings = useCallback(async () => {
    try {
      const data = await api.getSettings();
      setSettings(data);
      setSettingsError(null);
      applyTheme(data.ui?.theme);
    } catch (error) {
      console.error('Failed to load settings:', error);
      setSettingsError(error.message);
    }
  }, []);

  // Load conversations and settings on mount
  useEffect(() => {
    api.listConversations()
      .then(setConversations)
      .catch((error) => console.error('Failed to load conversations:', error));
    api.getSettings()
      .then((data) => {
        setSettings(data);
        applyTheme(data.ui?.theme);
      })
      .catch((error) => {
        console.error('Failed to load settings:', error);
        setSettingsError(error.message);
      });
  }, []);

  // Load conversation details when selected
  useEffect(() => {
    if (!currentConversationId) return;
    api.getConversation(currentConversationId)
      .then(setCurrentConversation)
      .catch((error) => console.error('Failed to load conversation:', error));
  }, [currentConversationId]);

  // Debounced live estimate of the draft (free: no model is called)
  useEffect(() => {
    const content = draft.trim();
    if (!content || !currentConversationId || view !== 'chat') return;
    const timer = setTimeout(() => {
      api.estimate(currentConversationId, draft)
        .then((data) => setPreview({ content: draft, conversationId: currentConversationId, data }))
        .catch(() => setPreview(null));
    }, 700);
    return () => clearTimeout(timer);
  }, [draft, currentConversationId, view]);

  const handleNewConversation = async () => {
    try {
      const newConv = await api.createConversation();
      setConversations([
        { id: newConv.id, created_at: newConv.created_at, message_count: 0 },
        ...conversations,
      ]);
      setCurrentConversationId(newConv.id);
      setSendError(null);
      setView('chat');
    } catch (error) {
      console.error('Failed to create conversation:', error);
    }
  };

  const handleSelectConversation = (id) => {
    setCurrentConversationId(id);
    setSendError(null);
    setView('chat');
  };

  const handleUiChange = async (prefs) => {
    if (prefs.theme) applyTheme(prefs.theme);
    setSettings((prev) => (prev ? { ...prev, ui: { ...prev.ui, ...prefs } } : prev));
    try {
      const ui = await api.updateUiPrefs(prefs);
      setSettings((prev) => (prev ? { ...prev, ui } : prev));
    } catch (error) {
      console.error('Failed to save preferences:', error);
    }
  };

  /** Apply a patch to the in-progress assistant message (last message). */
  const updateLast = (patch) => {
    setCurrentConversation((prev) => {
      if (!prev) return prev;
      const messages = [...prev.messages];
      const last = messages[messages.length - 1];
      const next = typeof patch === 'function' ? patch(last) : patch;
      messages[messages.length - 1] = { ...last, ...next };
      return { ...prev, messages };
    });
  };

  const setStageLoading = (stage, value) =>
    updateLast((last) => ({ loading: { ...last.loading, [stage]: value } }));

  /** Re-read the open conversation from the server (e.g. after a lost stream). */
  const reloadConversation = useCallback(async (id) => {
    if (!id) return;
    try {
      setCurrentConversation(await api.getConversation(id));
    } catch (error) {
      console.error('Failed to reload conversation:', error);
    }
  }, []);

  /**
   * Same question text -> same key until the server accepts it, so a
   * double tap or a retry after a network error can never start a second
   * paid run (the server answers 409 duplicate_request instead).
   */
  const keyFor = (content) => {
    if (idempotency.current?.content !== content) {
      idempotency.current = { content, key: newIdempotencyKey() };
    }
    return idempotency.current.key;
  };

  const showEstimateSheet = async (content, mode) => {
    setEstimating(true);
    try {
      const data = await api.estimate(currentConversationId, content);
      setCostSheet({ data, mode, content });
    } catch (error) {
      setSendError({ message: error.message || 'Could not estimate the cost.' });
    } finally {
      setEstimating(false);
    }
  };

  /** Step 1: estimate. Runs immediately only when no confirmation is needed. */
  const handleSendMessage = async (content) => {
    if (!currentConversationId || isLoading || estimating) return;
    setSendError(null);
    setEstimating(true);
    let data;
    try {
      data = await api.estimate(currentConversationId, content);
    } catch (error) {
      setSendError({ message: error.message || 'Could not estimate the cost. Nothing was sent.' });
      setEstimating(false);
      return;
    }
    setEstimating(false);
    if (data.blocked) {
      setSendError({ message: data.blocked.message, code: data.blocked.code });
      return;
    }
    if (data.requires_confirmation) {
      setCostSheet({ data, mode: 'confirm', content });
      return;
    }
    runCouncil(content, null);
  };

  const handleConfirmRun = () => {
    const { content, data } = costSheet;
    setCostSheet(null);
    runCouncil(content, data.estimate.total_usd);
  };

  /** Step 2: start the paid run. */
  const runCouncil = async (content, approvedMaxUsd) => {
    const conversationId = currentConversationId;
    const idempotencyKey = keyFor(content);
    setIsLoading(true);
    setSendError(null);

    const onEvent = (eventType, event) => {
      switch (eventType) {
        case 'accepted':
          // The server reserved the cost and owns the run now.
          idempotency.current = null;
          setDraft('');
          setCurrentConversation((prev) => ({
            ...prev,
            messages: [
              ...prev.messages,
              { role: 'user', content },
              {
                role: 'assistant',
                stage1: null,
                stage2: null,
                stage3: null,
                metadata: null,
                loading: { stage1: false, stage2: false, stage3: false },
              },
            ],
          }));
          break;

        case 'council':
          updateLast({
            council: { ...event.data, run_id: event.run_id },
            warning: event.warning,
            costEstimate: event.estimate,
          });
          break;

        case 'stage1_start':
          setStageLoading('stage1', true);
          break;

        case 'stage1_complete':
          updateLast((last) => ({
            stage1: event.data,
            failedModels: event.failed_models || [],
            loading: { ...last.loading, stage1: false },
          }));
          break;

        case 'stage2_start':
          setStageLoading('stage2', true);
          break;

        case 'stage2_complete':
          updateLast((last) => ({
            stage2: event.data,
            metadata: event.metadata,
            failedRankers: event.failed_models || [],
            loading: { ...last.loading, stage2: false },
          }));
          break;

        case 'stage3_start':
          setStageLoading('stage3', true);
          break;

        case 'stage3_complete':
          updateLast((last) => ({
            stage3: event.data,
            loading: { ...last.loading, stage3: false },
          }));
          break;

        case 'title_complete':
          loadConversations();
          break;

        case 'cost':
          updateLast({ cost: event.data, skippedCalls: event.skipped_calls || [] });
          break;

        case 'complete':
          loadConversations();
          break;

        case 'error':
          console.error('Stream error:', event.message);
          updateLast({
            error: event.message,
            loading: { stage1: false, stage2: false, stage3: false },
          });
          break;

        default:
          console.log('Unknown event type:', eventType);
      }
    };

    try {
      await api.sendMessageStream(conversationId, content, onEvent, { idempotencyKey, approvedMaxUsd });
    } catch (error) {
      console.error('Failed to send message:', error);
      const code = error.detail?.code;
      if (error.streamLost) {
        // The run is reserved and keeps going on the server.
        updateLast({
          loading: { stage1: false, stage2: false, stage3: false },
          error: 'Connection lost. The council keeps running on the server and its cost is recorded; refresh to see the result.',
          streamLost: true,
        });
      } else if (code === 'confirmation_required') {
        // Prices or limits changed since the estimate: review again.
        setIsLoading(false);
        await showEstimateSheet(content, 'confirm');
      } else if (code === 'duplicate_request') {
        idempotency.current = null;
        setDraft('');
        setSendError({ message: 'This question was already submitted; showing its run instead of starting another.' });
        await reloadConversation(conversationId);
      } else {
        // Nothing was reserved or sent: keep the draft (and its key) for a retry.
        setSendError({ message: error.message || 'Failed to send message.', code });
      }
    } finally {
      setIsLoading(false);
      loadConversations();
    }
  };

  const activeConfig = settings?.configs?.find((c) => c.id === settings.active_config_id) || null;

  return (
    <div className={`app view-${view}`}>
      <header className="mobile-topbar">
        <h1>{VIEW_TITLES[view]}</h1>
        {(view === 'chat' || view === 'history') && (
          <button className="icon-btn" onClick={handleNewConversation} aria-label="New conversation">
            <PlusIcon />
          </button>
        )}
      </header>

      <Sidebar
        conversations={conversations}
        currentConversationId={currentConversationId}
        onSelectConversation={handleSelectConversation}
        onNewConversation={handleNewConversation}
        onOpenSettings={() => setView(view === 'settings' ? 'chat' : 'settings')}
        settingsOpen={view === 'settings'}
        onOpenSpending={() => setView(view === 'spending' ? 'chat' : 'spending')}
        spendingOpen={view === 'spending'}
      />

      <main className="main-pane">
        {view === 'spending' ? (
          <SpendingDashboard onOpenConversation={handleSelectConversation} />
        ) : view === 'settings' ? (
          <CouncilSettings
            settings={settings}
            settingsError={settingsError}
            onSettingsChange={setSettings}
            onReload={loadSettings}
            onUiChange={handleUiChange}
          />
        ) : (
          <ChatInterface
            conversation={currentConversation}
            onSendMessage={handleSendMessage}
            onNewConversation={handleNewConversation}
            isLoading={isLoading}
            sendError={sendError}
            draft={draft}
            onDraftChange={setDraft}
            activeConfig={activeConfig}
            uiPrefs={settings?.ui}
            onOpenSettings={() => setView('settings')}
            estimating={estimating}
            preview={
              preview && preview.content === draft && preview.conversationId === currentConversationId
                ? preview.data
                : null
            }
            onShowEstimate={() => showEstimateSheet(draft, 'details')}
            onRefresh={() => reloadConversation(currentConversationId)}
          />
        )}
      </main>

      <nav className="bottom-nav" aria-label="Main">
        {[
          ['history', 'History', <HistoryIcon key="h" />],
          ['chat', 'Council', <ChatIcon key="c" />],
          ['spending', 'Spending', <SpendIcon key="m" />],
          ['settings', 'Settings', <SettingsIcon key="s" />],
        ].map(([key, label, icon]) => (
          <button
            key={key}
            className={`bottom-nav-item ${view === key ? 'active' : ''}`}
            aria-current={view === key ? 'page' : undefined}
            onClick={() => setView(key)}
          >
            {icon}
            <span>{label}</span>
          </button>
        ))}
      </nav>

      {costSheet && (
        <CostSheet
          data={costSheet.data}
          mode={costSheet.mode}
          busy={isLoading}
          onConfirm={handleConfirmRun}
          onCancel={() => setCostSheet(null)}
        />
      )}
    </div>
  );
}

export default App;
