import { useState } from 'react';
import { api } from '../api';
import Collapsible from './Collapsible';
import { shortModel } from './money';
import { formatDate } from './projectLabels';

const LOOKUP_TEXT = {
  search_project: 'searched the project', list_documents: 'listed the documents', read_document: 'read', read_register: 'read the register',
  list_repository_files: 'listed files', search_repository: 'searched the code', read_repository_file: 'read',
  repository_history: 'looked at the history', compare_versions: 'compared versions', pull_requests: 'looked at pull requests',
  list_branches: 'listed branches', search_web: 'searched the web for', open_web_page: 'opened',
};

/** One lookup in a few words. Models choose the arguments, so they are only ever shown as text. */
function describe({ tool, args = {} }) {
  const what = args.path || args.document || args.query || args.url || args.folder || args.repository;
  return `${LOOKUP_TEXT[tool] || tool}${what ? ` ${String(what).slice(0, 80)}` : ''}`;
}

const ROLES = { researcher: 'Researcher', checker: 'Checker' };

/** Members are known by their model, the two roles that work for everyone by name. */
const investigator = (who, members) => (ROLES[who]
  ? `${ROLES[who]}${members?.[who]?.model ? ` (${shortModel(members[who].model)})` : ''}` : shortModel(who));

/** Shown while members are looking things up. */
export function LiveLookups({ lookups }) {
  if (!lookups?.length) return null;
  return (
    <ul className="live-lookups" aria-live="polite">
      {lookups.slice(-3).map((l, i) => (
        <li key={lookups.length - i} className="settings-hint">{ROLES[l.who] || shortModel(l.model)} {describe(l)}</li>
      ))}
    </ul>
  );
}

function PacketText({ packetId, item }) {
  const [text, setText] = useState(null);
  const [error, setError] = useState(null);
  const open = (e) => {
    if (e.currentTarget.open && text === null) {
      api.getPacketText(packetId, item.sha256).then(setText).catch((x) => setError(x.message));
    }
  };
  return (
    <details className="history-details" onToggle={open}>
      <summary>[{item.label}] {item.reference}</summary>
      <span className="settings-hint">
        Found by {item.found_by.map((w) => investigator(w)).join(', ')} · {item.chars.toLocaleString()} characters
        {item.excerpt && ' · only an excerpt'}{item.common && ' · given to every member'}
      </span>
      {error ? <div className="notice notice-error">{error}</div> : <pre className="verbatim">{text ?? 'Loading…'}</pre>}
    </details>
  );
}

function Manifest({ packetId }) {
  const [packet, setPacket] = useState(null);
  const [error, setError] = useState(null);
  const load = (e) => {
    if (e.currentTarget.open && !packet) api.getPacket(packetId).then(setPacket).catch((x) => setError(x.message));
  };
  const common = packet?.common;
  return (
    <details className="history-details" onToggle={load}>
      <summary>Evidence record</summary>
      {error && <div className="notice notice-error">{error}</div>}
      {!packet && !error && <p className="settings-muted">Loading…</p>}
      {packet && (
        <>
          <p className="settings-hint">
            Fixed {formatDate(packet.created_at, true)} ·{' '}
            {packet.intact ? 'contents match their recorded fingerprints' : 'WARNING: contents no longer match their recorded fingerprints'}
          </p>
          <ul className="brief-list">
            {common.repositories.map((r) => (
              <li key={r.repo}>{r.repo}{r.error ? `: ${r.error}` : ` · ${r.branch} at ${r.commit.slice(0, 12)}`}</li>
            ))}
            <li>{common.documents_available.length} document(s) and {common.register.length} register entr{common.register.length === 1 ? 'y' : 'ies'} available</li>
            {packet.shared && (
              <li>
                {packet.shared.labels.length} finding(s) shared with every evaluator and the chairman
                {packet.shared.not_in_full.map((n) => (
                  <span key={n.label} className="settings-hint">[{n.label}] {n.reference}: {n.reason}</span>
                ))}
              </li>
            )}
          </ul>
          {Object.entries(packet.members).map(([model, m]) => (
            <details key={model} className="history-details">
              <summary>{investigator(model, packet.members)}: {m.lookups.length} lookup{m.lookups.length === 1 ? '' : 's'}</summary>
              <ol className="brief-list">
                {m.lookups.map((l, i) => <li key={i}>{describe(l)} <span className="settings-hint">[{l.label}]</span></li>)}
                {m.failed.map((l, i) => <li key={`f${i}`}>{describe(l)} <span className="settings-hint">Failed: {l.reason}</span></li>)}
              </ol>
            </details>
          ))}
          <a className="btn" href={api.packetDownloadUrl(packetId)} download>Download everything</a>
        </>
      )}
    </details>
  );
}

/** What the answer is based on, how much was really read, and what could not be checked. */
export default function Evidence({ evidence, defaultOpen = false }) {
  if (!evidence) return null;
  const members = Object.entries(evidence.members);
  const gaps = [...new Set(members.flatMap(([, m]) => m.gaps))];
  const failed = members.reduce((n, [, m]) => n + m.failed.length, 0);
  const stopped = members.filter(([, m]) => m.stopped);
  const found = evidence.evidence.filter((e) => e.kind !== 'listing');
  const [first] = evidence.coverage;
  const { documents, web } = evidence; // not recorded for older answers
  const subtitle = [
    first && !first.error && `${first.files_read} of ${first.files_total} files opened`,
    documents?.opened > 0 && `${documents.opened} of ${documents.available} documents opened`,
    web?.searches > 0 && `${web.searches} web search${web.searches === 1 ? '' : 'es'}`,
    found.length > 0 && `${found.length} finding${found.length === 1 ? '' : 's'}`,
    gaps.length > 0 && `${gaps.length} gap${gaps.length === 1 ? '' : 's'}`,
  ].filter(Boolean).join(' · ') || 'Nothing was looked up';
  return (
    <Collapsible className="evidence" title="Evidence examined" subtitle={subtitle} defaultOpen={defaultOpen}>
      <ul className="brief-list">
        {evidence.coverage.map((c) => (
          <li key={c.repository}>
            <strong>{c.repository}</strong>
            {c.error ? `: could not be opened. ${c.error}` : (
              <>
                {`: ${c.files_read} of ${c.files_total} files opened, ${c.files_read_fully} in full, at commit ${c.commit.slice(0, 12)}.`}
                {c.files_read_fully < c.files_total && ' This is not a review of the whole repository.'}
              </>
            )}
          </li>
        ))}
        {documents?.available > 0 && (
          <li>
            Documents: {documents.opened} of {documents.available} opened, {documents.opened_fully} in full.
            {documents.opened_fully < documents.available && ' This is not a review of everything in the project.'}
          </li>
        )}
        {web && (web.searches > 0 || web.pages > 0) && (
          <li>
            Web: {web.searches} search{web.searches === 1 ? '' : 'es'}, {web.pages} page{web.pages === 1 ? '' : 's'} seen, {web.pages_opened} opened.
            {web.pages_opened < web.pages && ' The others were only seen as search excerpts.'}
          </li>
        )}
        {members.map(([who, m]) => (
          <li key={who}>{investigator(who, evidence.members)}: {m.lookups} lookup{m.lookups === 1 ? '' : 's'}{m.stopped && `, ${m.stopped}`}</li>
        ))}
        {failed > 0 && <li>{failed} lookup{failed === 1 ? '' : 's'} failed or were refused. The evidence record lists them.</li>}
      </ul>
      {(gaps.length > 0 || stopped.length > 0) && (
        <div className="notice notice-warning">
          Not established:
          <ul className="brief-list">
            {gaps.map((g) => <li key={g}>{g}</li>)}
            {stopped.length > 0 && <li>{stopped.length} investigation{stopped.length === 1 ? ' was' : 's were'} cut short by a limit.</li>}
          </ul>
        </div>
      )}
      {evidence.documents_unread.length > 0 && (
        <div className="notice notice-warning">
          Not readable: {evidence.documents_unread.map((d) => `${d.filename} (${d.reason})`).join('; ')}
        </div>
      )}
      {found.length > 0 && (
        <details className="history-details">
          <summary>Findings ({found.length})</summary>
          {found.map((e) => <PacketText key={e.label} packetId={evidence.packet_id} item={e} />)}
        </details>
      )}
      <Manifest packetId={evidence.packet_id} />
    </Collapsible>
  );
}
