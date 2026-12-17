import { SettingsIcon, PlusIcon, SpendIcon } from './Icons';
import './Sidebar.css';

export default function Sidebar({
  conversations,
  currentConversationId,
  onSelectConversation,
  onNewConversation,
  onOpenSettings,
  settingsOpen,
  onOpenSpending,
  spendingOpen,
}) {
  return (
    <aside className="sidebar">
      <div className="sidebar-header">
        <h1 className="sidebar-title">LLM Council</h1>
        <button className="btn btn-primary btn-block" onClick={onNewConversation}>
          <PlusIcon /> New conversation
        </button>
      </div>

      <div className="conversation-list">
        {conversations.length === 0 ? (
          <div className="no-conversations">No conversations yet</div>
        ) : (
          conversations.map((conv) => (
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
                {conv.message_count} messages
                {conv.created_at && ` · ${new Date(conv.created_at + 'Z').toLocaleDateString()}`}
              </div>
            </button>
          ))
        )}
      </div>

      <div className="sidebar-footer">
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
