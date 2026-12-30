import { SettingsIcon, PlusIcon, SpendIcon, FolderIcon } from './Icons';
import './Sidebar.css';
import './Projects.css';

export default function Sidebar({
  conversations,
  currentConversationId,
  onSelectConversation,
  onNewConversation,
  onOpenSettings,
  settingsOpen,
  onOpenSpending,
  spendingOpen,
  projects = [],
  scope,
  onScopeChange,
  onOpenProjects,
  projectsOpen,
}) {
  const projectName = Object.fromEntries(projects.map((p) => [p.id, p.name]));
  const shown = conversations.filter((c) => (
    scope === 'all' ? true : scope === 'none' ? !c.project_id : c.project_id === scope
  ));
  const scopedProject = scope !== 'all' && scope !== 'none' ? projectName[scope] : null;
  return (
    <aside className="sidebar">
      <div className="sidebar-header">
        <h1 className="sidebar-title">LLM Council</h1>
        <button className="btn btn-primary btn-block" onClick={onNewConversation}>
          <PlusIcon /> {scopedProject ? `New in ${scopedProject}` : 'New conversation'}
        </button>
      </div>

      <label className="sidebar-scope">
        <span className="visually-hidden">Show conversations from</span>
        <select className="field" value={scope} onChange={(e) => onScopeChange(e.target.value)}>
          <option value="all">All conversations</option>
          <option value="none">Not in a project</option>
          {projects.map((p) => <option key={p.id} value={p.id}>Project: {p.name}</option>)}
        </select>
      </label>

      <div className="conversation-list">
        {shown.length === 0 ? (
          <div className="no-conversations">No conversations yet</div>
        ) : (
          shown.map((conv) => (
            <button
              key={conv.id}
              className={`conversation-item ${
                conv.id === currentConversationId ? 'active' : ''
              }`}
              onClick={() => onSelectConversation(conv.id)}
            >
              <div className="conversation-title">
                {conv.title || 'New Conversation'}
              </div>
              <div className="conversation-meta">
                {conv.consultation && `${conv.consultation.agent_name} · `}{conv.message_count} messages
                {conv.created_at && ` · ${new Date(conv.created_at + 'Z').toLocaleDateString()}`}
                {scope === 'all' && conv.project_id && projectName[conv.project_id] && (
                  <span className="conversation-project"> · {projectName[conv.project_id]}</span>
                )}
              </div>
            </button>
          ))
        )}
      </div>

      <div className="sidebar-footer">
        <button
          className={`btn btn-block desktop-only ${projectsOpen ? 'btn-primary' : ''}`}
          onClick={onOpenProjects}
        >
          <FolderIcon /> {projectsOpen ? 'Back to council' : 'Projects'}
        </button>
        <button
          className={`btn btn-block desktop-only ${spendingOpen ? 'btn-primary' : ''}`}
          onClick={onOpenSpending}
        >
          <SpendIcon /> {spendingOpen ? 'Back to council' : 'Spending'}
        </button>
        <button
          className={`btn btn-block desktop-only ${settingsOpen ? 'btn-primary' : ''}`}
          onClick={onOpenSettings}
        >
          <SettingsIcon /> {settingsOpen ? 'Back to council' : 'Council settings'}
        </button>
        <form method="post" action="/logout">
          <button type="submit" className="btn btn-ghost btn-block logout-btn">Sign out</button>
        </form>
      </div>
    </aside>
  );
}
