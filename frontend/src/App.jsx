import { useState, useEffect, useCallback, useRef } from 'react';
import Sidebar from './components/Sidebar';
import ChatInterface from './components/ChatInterface';
import CouncilSettings from './components/CouncilSettings';
import SpendingDashboard from './components/SpendingDashboard';
import CostSheet from './components/CostSheet';
import ProjectWorkspace from './components/ProjectWorkspace';
import SaveToProjectSheet from './components/SaveToProjectSheet';
import { ChatIcon, HistoryIcon, SettingsIcon, PlusIcon, SpendIcon, FolderIcon } from './components/Icons';
import { api } from './api';
import { newIdempotencyKey } from './idempotency';
import { applyTheme } from './theme';
import { BLANK_OPTIONS, requestOptions } from './components/questionOptions';
import './App.css';

const VIEW_TITLES = { chat: 'Council', history: 'History', projects: 'Projects', spending: 'Spending', settings: 'Settings' };
const SCOPE_KEY = 'council.conversationScope';

function storedScope() {
  try {
    return window.localStorage.getItem(SCOPE_KEY) || 'all';
  } catch {
    return 'all';
  }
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
  // { data, mode: 'confirm' | 'details' | 'round' | 'resume', content, kind, request } while the cost sheet is open.
  // `request` is what was estimated: the options, or a one-time approval for a round or a resumed run
  const [costSheet, setCostSheet] = useState(null);
  const [recalculating, setRecalculating] = useState(false);
  // Live upper-bound estimate for the draft: { content, data }
  const [preview, setPreview] = useState(null);
  // For the next question: which steps run, how hard the models think, and one-off choices
  const [runMode, setRunMode] = useState('auto');
  const [profile, setProfile] = useState('');
  const [options, setOptions] = useState(BLANK_OPTIONS);
  // Everything the server needs to know, as text so it can be compared
  const optionsKey = JSON.stringify(requestOptions(runMode, profile, options));
  // Extended council rounds: busy flag and last error
  const [roundBusy, setRoundBusy] = useState(false);
  const [roundError, setRoundError] = useState(null);
  const idempotency = useRef(null);
  const started = useRef(false);
  // Project workspaces: list, which conversations the history shows ('all' | 'none' | project id),
  // the project open in the Projects tab, and the "save to project" sheet
  const [projects, setProjects] = useState([]);
  const [scope, setScope] = useState(storedScope);
  const [openProjectId, setOpenProjectId] = useState(null);
  const [saveTarget, setSaveTarget] = useState(null);
  const [notice, setNotice] = useState(null);

  const loadProjects = useCallback(async () => {
    try {
      const list = await api.listProjects();
      setProjects(list);
      // A deleted project can't stay selected
      setScope((s) => (s === 'all' || s === 'none' || list.some((p) => p.id === s) ? s : 'all'));
    } catch (error) {
      console.error('Failed to load projects:', error);
    }
  }, []);

  useEffect(() => {
    try {
      window.localStorage.setItem(SCOPE_KEY, scope);
    } catch {
      // storage unavailable: the choice lasts for this visit
    }
  }, [scope]);

  useEffect(() => {
    if (!notice) return;
    const timer = setTimeout(() => setNotice(null), 4000);
    return () => clearTimeout(timer);
  }, [notice]);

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
    if (started.current) return;
    started.current = true;
    // Open ready to type: reuse an unused conversation if there is one, else create it
    api.listConversations()
      .then(async (list) => {
        const unused = list.find((c) => c.message_count === 0 && !c.project_id && !c.consultation);
        const open = unused || await api.createConversation();
        setConversations(unused ? list : [{ ...open, message_count: 0 }, ...list]);
        setCurrentConversationId((id) => id || open.id);
      })
      .catch((error) => console.error('Failed to load conversations:', error));
    api.listProjects()
      .then(setProjects)
      .catch((error) => console.error('Failed to load projects:', error));
    api.getSettings()
      .then((data) => {
        setSettings(data);
        applyTheme(data.ui?.theme);
        setRunMode(data.ui?.default_mode || 'auto');
        setProfile(data.ui?.default_profile === 'default' ? '' : data.ui?.default_profile || '');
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
      api.estimate(currentConversationId, draft, JSON.parse(optionsKey))
        .then((data) => setPreview({ content: draft, conversationId: currentConversationId, optionsKey, data }))
        .catch(() => setPreview(null));
    }, 700);
    return () => clearTimeout(timer);
  }, [draft, currentConversationId, view, optionsKey]);

  /** New conversation: in the given project, else in the project the history is showing. */
  const handleNewConversation = async (projectId) => {
    const target = typeof projectId === 'string' ? projectId : (scope !== 'all' && scope !== 'none' ? scope : null);
    try {
      const newConv = await api.createConversation(target);
      setConversations([
        { id: newConv.id, created_at: newConv.created_at, message_count: 0, project_id: newConv.project_id },
        ...conversations,
      ]);
      if (target) loadProjects();
      setCurrentConversationId(newConv.id);
      setOptions(BLANK_OPTIONS);
      setSendError(null);
      setView('chat');
    } catch (error) {
      console.error('Failed to create conversation:', error);
    }
  };

  const handleSelectConversation = (id) => {
    setCurrentConversationId(id);
    setOptions(BLANK_OPTIONS);
    setSendError(null);
    setRoundError(null);
    setView('chat');
  };

  const handleMoveConversation = async (conversationId, projectId) => {
    try {
      await api.moveConversation(conversationId, projectId);
      await Promise.all([reloadConversation(conversationId), loadConversations(), loadProjects()]);
      setNotice(projectId ? 'Moved into the project.' : 'Removed from the project.');
    } catch (error) {
      setNotice(error.message || 'Could not move the conversation.');
    }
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
   * Recovery after the phone drops the stream (screen off, app switch,
   * network change): the run keeps going on the server, so while it is
   * active re-read the conversation every few seconds, and immediately when
   * the page becomes visible again or the network comes back.
   */
  const lastMessage = currentConversation?.messages?.at(-1);
  const needsRecovery = !isLoading && Boolean(
    currentConversation?.active_run || lastMessage?.streamLost
  );
  useEffect(() => {
    if (!needsRecovery || !currentConversationId) return undefined;
    const refresh = () => {
      if (document.visibilityState === 'visible' && navigator.onLine !== false) {
        reloadConversation(currentConversationId);
      }
    };
    const timer = window.setInterval(refresh, 5000);
    document.addEventListener('visibilitychange', refresh);
    window.addEventListener('online', refresh);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', refresh);
      window.removeEventListener('online', refresh);
    };
  }, [needsRecovery, currentConversationId, reloadConversation]);

  /**
   * Same question text -> same key until the server accepts it, so a
   * double tap or a retry after a network error can never start a second
   * paid run (the server answers 409 duplicate instead).
   */
  const keyFor = (...parts) => {
    const signature = JSON.stringify([currentConversationId, ...parts]);
    if (idempotency.current?.signature !== signature) {
      idempotency.current = { signature, key: newIdempotencyKey() };
    }
    return idempotency.current.key;
  };

  const handleModeChange = (mode) => {
    setRunMode(mode);
    // Remembered as the default for the next question
    handleUiChange({ default_mode: mode });
  };

  const handleProfileChange = (value) => {
    setProfile(value);
    handleUiChange({ default_profile: value || 'default' });
  };

  const showEstimateSheet = async (content, mode, request = JSON.parse(optionsKey)) => {
    setEstimating(true);
    try {
      const data = await api.estimate(currentConversationId, content, request);
      setCostSheet({ data, mode, content, request });
    } catch (error) {
      setSendError({ message: error.message || 'Could not estimate the cost.' });
    } finally {
      setEstimating(false);
    }
  };

  /** In the cost sheet: the same run with another budget, or with a one-time approval above the limits. */
  const handleRecalculate = async (changes) => {
    const { mode, content, kind } = costSheet;
    const request = { ...costSheet.request, ...changes };
    if (request.exception_usd == null) delete request.exception_usd;
    setRecalculating(true);
    try {
      const data = mode === 'round' ? await api.estimateRound(currentConversationId, kind, request)
        : mode === 'resume' ? await api.estimateResume(currentConversationId, request)
          : await api.estimate(currentConversationId, content, request);
      setCostSheet((open) => open && { ...open, data, request });
    } catch (error) {
      setCostSheet(null);
      setSendError({ message: error.message || 'Could not estimate the cost. Nothing was sent.' });
    } finally {
      setRecalculating(false);
    }
  };

  /** Step 1: estimate. Runs immediately only when no confirmation is needed. */
  const handleSendMessage = async (content) => {
    if (!currentConversationId || isLoading || estimating) return;
    setSendError(null);
    setEstimating(true);
    const request = JSON.parse(optionsKey);
    let data;
    try {
      data = await api.estimate(currentConversationId, content, request);
    } catch (error) {
      setSendError({ message: error.message || 'Could not estimate the cost. Nothing was sent.' });
      setEstimating(false);
      return;
    }
    setEstimating(false);
    if (data.blocked && !data.exception && data.blocked.code !== 'resource_profile') {
      setSendError({ message: data.blocked.message, code: data.blocked.code });
      return;
    }
    if (data.blocked || data.requires_confirmation) { // the sheet offers what can be done about it
      setCostSheet({ data, mode: 'confirm', content, request });
      return;
    }
    runCouncil(content, null, request);
  };

  const handleConfirmRun = () => {
    const { content, data, mode, kind, request } = costSheet;
    setCostSheet(null);
    if (mode === 'round') runRound(kind, data.estimate.total_usd, request);
    else if (mode === 'resume') finishInterrupted(data.estimate.total_usd, request);
    else runCouncil(content, data.estimate.total_usd, request, data.plan);
  };

  /** The council recommended more investigation: put the question in the composer. Nothing runs until it is sent. */
  const handleInvestigateFurther = (further, runId) => {
    setDraft(further.question);
    setOptions({
      ...BLANK_OPTIONS, continues: runId, resources: further.resources || '', web: further.web ? 'yes' : '',
    });
    if (runMode !== 'auto') setRunMode('auto');
    setSendError(null);
  };

  /** An interrupted run: show what finishing costs, then finish it in the background on the server. */
  const handleResume = async () => {
    setSendError(null);
    try {
      const data = await api.estimateResume(currentConversationId);
      if (data.blocked && !data.exception) setSendError({ message: data.blocked.message, code: data.blocked.code });
      else setCostSheet({ data, mode: 'resume', request: {} });
    } catch (error) {
      setSendError({ message: error.message });
    }
  };

  const finishInterrupted = async (approvedMaxUsd, request) => {
    try {
      await api.resume(currentConversationId, {
        ...request, idempotencyKey: keyFor('resume', currentConversation?.interrupted?.run_id, request), approvedMaxUsd,
      });
    } catch (error) {
      setSendError({ message: error.message || 'The run could not be finished.' });
    }
    // The conversation now has an active run, which the recovery timer follows
    await reloadConversation(currentConversationId);
  };

  const handleDiscardResume = async () => {
    if (!window.confirm('Discard the saved steps of this question? Their cost stays recorded.')) return;
    await api.discardResume(currentConversationId).catch((error) => setSendError({ message: error.message }));
    await reloadConversation(currentConversationId);
  };

  /** Extended council: estimate one more round and always ask for approval. */
  const handleRequestRound = async (kind) => {
    if (!currentConversationId || roundBusy || isLoading) return;
    setRoundError(null);
    setRoundBusy(true);
    try {
      const data = await api.estimateRound(currentConversationId, kind);
      if (data.blocked && !data.exception) setRoundError(data.blocked.message);
      else setCostSheet({ data, mode: 'round', kind, request: {} });
    } catch (error) {
      setRoundError(error.message || 'Could not estimate the round.');
    } finally {
      setRoundBusy(false);
    }
  };

  const runRound = async (kind, approvedMaxUsd, request) => {
    const conversationId = currentConversationId;
    const roundsSoFar = currentConversation?.messages?.at(-1)?.rounds?.length || 0;
    const idempotencyKey = keyFor('round', roundsSoFar, kind, request);
    setRoundBusy(true);
    setRoundError(null);
    const onEvent = (eventType, event) => {
      switch (eventType) {
        case 'accepted':
          idempotency.current = null;
          updateLast({ pendingRound: { kind, responses: null } });
          break;
        case 'round_start':
          updateLast((last) => ({ pendingRound: { ...last.pendingRound, number: event.round_number, warning: event.warning } }));
          break;
        case 'round_responses':
          updateLast((last) => ({ pendingRound: { ...last.pendingRound, responses: event.data.responses } }));
          break;
        case 'round_complete':
          updateLast((last) => ({ rounds: [...(last.rounds || []), event.data], pendingRound: null }));
          break;
        case 'error':
          setRoundError(event.message);
          break;
        default:
          break;
      }
    };
    try {
      await api.runRoundStream(conversationId, kind, onEvent, { ...request, idempotencyKey, approvedMaxUsd });
    } catch (error) {
      if (error.streamLost) {
        setRoundError('Connection lost. The round keeps running on the server; refresh to see it.');
      } else if (error.detail?.code === 'confirmation_required') {
        await handleRequestRound(kind);
      } else {
        setRoundError(error.message || 'The round could not start.');
      }
    } finally {
      updateLast({ pendingRound: null });
      setRoundBusy(false);
      // Pick up the stored round and its recorded cost
      await reloadConversation(conversationId);
    }
  };

  /** Step 2: start the paid run. */
  const runCouncil = async (content, approvedMaxUsd, request, approvedPlan) => {
    const conversationId = currentConversationId;
    const idempotencyKey = keyFor('question', content, request);
    let unfinished = false;
    setIsLoading(true);
    setSendError(null);

    const onEvent = (eventType, event) => {
      switch (eventType) {
        case 'accepted':
          // The server reserved the cost and owns the run now.
          idempotency.current = null;
          setDraft('');
          setOptions(BLANK_OPTIONS);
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
                mode: request.mode === 'auto' ? null : request.mode,
                loading: {},
              },
            ],
          }));
          break;

        case 'council':
          updateLast({
            mode: event.mode,
            council: { ...event.data, run_id: event.run_id },
            context: event.context,
            warning: event.warning,
            costEstimate: event.estimate,
          });
          break;

        case 'research_start':
          updateLast((last) => ({ loading: { ...last.loading, evidence: false, research: event.approach === 'hybrid' ? 'gather' : 'investigate' } }));
          break;

        case 'research_report':
          updateLast((last) => ({ research: event.data, loading: { ...last.loading, research: false, check: Boolean(last.council?.research?.checker) } }));
          break;

        case 'research_complete':
          updateLast((last) => ({
            research: event.data,
            researchFailed: event.failed,
            failureReasons: { ...last.failureReasons, ...event.failure_reasons },
            loading: { ...last.loading, research: false, check: false },
          }));
          break;

        case 'citation_check':
          updateLast({ unknownCitations: event.unknown });
          break;

        case 'evidence_start':
          setStageLoading('evidence', true);
          break;

        case 'lookup':
          updateLast((last) => ({ lookups: [...(last.lookups || []), { model: event.model, who: event.who, tool: event.tool, args: event.args }] }));
          break;

        case 'evidence_complete':
          updateLast({ evidence: event.data });
          break;

        case 'challenge_start':
          setStageLoading('challenge', true);
          break;

        case 'challenge_complete':
          updateLast((last) => ({ challenge: event.data, loading: { ...last.loading, challenge: false } }));
          break;

        case 'stage1_start':
          updateLast((last) => ({ loading: { ...last.loading, evidence: false, stage1: true } }));
          break;

        case 'stage1_complete':
          updateLast((last) => ({
            stage1: event.data,
            failedModels: event.failed_models || [],
            failureReasons: { ...last.failureReasons, ...event.failure_reasons },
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
          unfinished = Boolean(event.unfinished);
          updateLast({ loading: null });
          loadConversations();
          break;

        case 'error':
          console.error('Stream error:', event.message);
          updateLast({
            error: event.message,
            loading: {},
          });
          break;

        default:
          console.log('Unknown event type:', eventType);
      }
    };

    try {
      await api.sendMessageStream(conversationId, content, onEvent, { idempotencyKey, approvedMaxUsd, approvedPlan, options: request });
      if (unfinished) await reloadConversation(conversationId); // which then offers to finish it
    } catch (error) {
      console.error('Failed to send message:', error);
      const code = error.detail?.code;
      if (error.streamLost) {
        // The run is reserved and keeps going on the server.
        updateLast({
          loading: {},
          error: 'Connection lost. The council keeps running on the server and its cost is recorded; this page will show the result when it is ready.',
          streamLost: true,
        });
      } else if (code === 'confirmation_required') {
        // Prices, limits or what would be run changed since the estimate: review again.
        setIsLoading(false);
        setNotice(error.message);
        await showEstimateSheet(content, 'confirm', request);
      } else if (code === 'duplicate') {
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
        projects={projects}
        scope={scope}
        onScopeChange={setScope}
        onOpenProjects={() => setView(view === 'projects' ? 'chat' : 'projects')}
        projectsOpen={view === 'projects'}
      />

      <main className="main-pane">
        {view === 'projects' ? (
          <ProjectWorkspace
            projectId={openProjectId}
            onSelectProject={setOpenProjectId}
            onProjectsChanged={() => { loadProjects(); loadConversations(); }}
            onNewConversation={(pid) => { setScope(pid); handleNewConversation(pid); }}
            onOpenConversation={handleSelectConversation}
            settings={settings}
          />
        ) : view === 'spending' ? (
          <SpendingDashboard onOpenConversation={handleSelectConversation} onLimitsChange={loadSettings}
            defaultResources={settings?.ui?.default_resources} onDefaultResources={(default_resources) => handleUiChange({ default_resources })} />
        ) : view === 'settings' ? (
          <CouncilSettings
            settings={settings}
            settingsError={settingsError}
            onSettingsChange={setSettings}
            onReload={loadSettings}
            projects={projects}
            onOpenConversation={handleSelectConversation}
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
                && preview.optionsKey === optionsKey
                ? preview.data
                : null
            }
            runMode={runMode}
            onModeChange={handleModeChange}
            profile={profile}
            onProfileChange={handleProfileChange}
            options={options}
            onOptionsChange={(patch) => setOptions((o) => ({ ...o, ...patch }))}
            settings={settings}
            onRequestRound={handleRequestRound}
            roundBusy={roundBusy}
            roundError={roundError}
            onShowEstimate={() => showEstimateSheet(draft, 'details')}
            onRefresh={() => reloadConversation(currentConversationId)}
            projects={projects}
            onMoveConversation={handleMoveConversation}
            onSaveToProject={setSaveTarget}
            onResume={handleResume}
            onDiscardResume={handleDiscardResume}
            onInvestigateFurther={handleInvestigateFurther}
          />
        )}
      </main>

      <nav className="bottom-nav" aria-label="Main">
        {[
          ['history', 'History', <HistoryIcon key="h" />],
          ['chat', 'Council', <ChatIcon key="c" />],
          ['projects', 'Projects', <FolderIcon key="p" />],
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

      {saveTarget && currentConversation?.project_id && (
        <SaveToProjectSheet
          target={saveTarget}
          projectId={currentConversation.project_id}
          onClose={() => setSaveTarget(null)}
          onSaved={(message) => { setSaveTarget(null); setNotice(message); loadProjects(); }}
        />
      )}

      {notice && <div className="toast" role="status">{notice}</div>}

      {costSheet && (
        <CostSheet
          data={costSheet.data}
          mode={costSheet.mode}
          busy={isLoading || recalculating}
          limits={settings?.spending}
          onConfirm={handleConfirmRun}
          onRecalculate={handleRecalculate}
          onCancel={() => setCostSheet(null)}
        />
      )}
    </div>
  );
}

export default App;
