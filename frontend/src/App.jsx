import { useState, useEffect, useCallback } from 'react';
import Sidebar from './components/Sidebar';
import ChatInterface from './components/ChatInterface';
import CouncilSettings from './components/CouncilSettings';
import { ChatIcon, HistoryIcon, SettingsIcon, PlusIcon } from './components/Icons';
import { api } from './api';
import { applyTheme } from './theme';
import './App.css';

const VIEW_TITLES = { chat: 'Council', history: 'History', settings: 'Settings' };

function App() {
  const [conversations, setConversations] = useState([]);
  const [currentConversationId, setCurrentConversationId] = useState(null);
  const [currentConversation, setCurrentConversation] = useState(null);
  const [isLoading, setIsLoading] = useState(false);
  const [sendError, setSendError] = useState(null);
  // The question being typed lives here so it survives switching tabs
  const [draft, setDraft] = useState('');
  // 'chat' | 'history' | 'settings'. On wide screens history is always visible.
  const [view, setView] = useState('chat');
  const [settings, setSettings] = useState(null);
  const [settingsError, setSettingsError] = useState(null);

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

  const handleSendMessage = async (content) => {
    if (!currentConversationId) return;

    setIsLoading(true);
    setSendError(null);
    let councilStarted = false;

    const rollBack = (message) => {
      // The council refused to start (e.g. a model is unavailable): nothing
      // was saved, so remove the optimistic messages and give the text back.
      setCurrentConversation((prev) => ({
        ...prev,
        messages: prev.messages.slice(0, -2),
      }));
      setSendError({ message });
      setDraft(content);
      setIsLoading(false);
    };

    try {
      // Optimistically add user message and a partial assistant message
      const userMessage = { role: 'user', content };
      const assistantMessage = {
        role: 'assistant',
        stage1: null,
        stage2: null,
        stage3: null,
        metadata: null,
        loading: { stage1: false, stage2: false, stage3: false },
      };
      setCurrentConversation((prev) => ({
        ...prev,
        messages: [...prev.messages, userMessage, assistantMessage],
      }));

      await api.sendMessageStream(currentConversationId, content, (eventType, event) => {
        switch (eventType) {
          case 'council':
            councilStarted = true;
            updateLast({ council: event.data, warning: event.warning });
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

          case 'complete':
            loadConversations();
            setIsLoading(false);
            break;

          case 'error':
            console.error('Stream error:', event.message);
            if (!councilStarted) {
              rollBack(event.message);
            } else {
              updateLast({
                error: event.message,
                loading: { stage1: false, stage2: false, stage3: false },
              });
              setIsLoading(false);
            }
            break;

          default:
            console.log('Unknown event type:', eventType);
        }
      });
    } catch (error) {
      console.error('Failed to send message:', error);
      rollBack(error.message || 'Failed to send message.');
    }
  };

  const activeConfig = settings?.configs?.find((c) => c.id === settings.active_config_id) || null;

  return (
    <div className={`app view-${view}`}>
      <header className="mobile-topbar">
        <h1>{VIEW_TITLES[view]}</h1>
        {view !== 'settings' && (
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
      />

      <main className="main-pane">
        {view === 'settings' ? (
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
          />
        )}
      </main>

      <nav className="bottom-nav" aria-label="Main">
        {[
          ['history', 'History', <HistoryIcon key="h" />],
          ['chat', 'Council', <ChatIcon key="c" />],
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
    </div>
  );
}

export default App;
