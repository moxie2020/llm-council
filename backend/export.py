"""Exports of conversations and whole projects.

Exports reproduce stored text exactly. Markdown exports add headings and
attribution around the text but never summarise or rewrite it. JSON
exports are the stored records themselves, plus document bytes as text.
"""

import base64
import io
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional, TextIO

from . import projects, storage

EXPORT_FORMAT_VERSION = 1
MODE_LABELS = {"single": "Single model", "comparison": "Comparison", "council": "Full council", "extended": "Extended council",
               "brainstorm": "Brainstorm", "research": "Research"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fence(text: str) -> str:
    """Quote text verbatim inside a fence that cannot be closed by its content."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def _votes(votes: Dict[str, Any]) -> List[str]:
    lines = ["### Vote record", "", votes["method"], ""]
    if votes["sufficient"]:
        lines += [f"{r['rank']}. {r['label']} ({r['model']}): {r['score'] * 100:.0f}% head-to-head share{', tied' if r['tied'] else ''}"
                  for r in votes["ranking"]]
    else:
        lines.append(f"No ranking: {votes['reason']}")
    lines += ["", "Ballots:"]
    for b in votes["ballots"]:
        order = " > ".join(" = ".join(t) for t in b["tiers"]) or "none"
        why = f" ({'; '.join(b['problems'])})" if b["problems"] else ""
        lines.append(f"- {b['model']}: {order}; {b['outcome']}{why}; weight {b['weight']}; could not vote on {', '.join(b['excluded']) or 'none'}")
    if votes["components"]:
        lines += ["", "Strongest contributions, whatever the overall rank:"]
        lines += [f"- {c['label']}: {c['name']} ({c['rating']}/5, {c['use']}, by {c['by']})" for c in votes["components"]]
    return [*lines, ""]


def _evidence(e: Dict[str, Any]) -> List[str]:
    lines = ["### Evidence examined", "", f"Packet `{e['packet_id']}`, integrity SHA-256 `{e['integrity_sha256']}`.", ""]
    for r in e["coverage"]:
        lines.append(f"- {r['repository']}: could not be opened ({r['error']})" if r.get("error") else
                     f"- {r['repository']} at commit `{r['commit']}`: {r['files_read']} of {r['files_total']} files opened, "
                     f"{r['files_read_fully']} in full")
    lines += [f"- Not readable: {d['filename']} ({d['reason']})" for d in e["documents_unread"]]
    for model, m in e["members"].items():
        lines.append(f"- {model}: {m['lookups']} lookup(s), {len(m['failed'])} failed" + (f"; stopped: {m['stopped']}" if m["stopped"] else ""))
        lines += [f"  - Gap: {g}" for g in m["gaps"]]
    lines += [f"- [{i['label']}] {i['reference']} (SHA-256 `{i['sha256'][:16]}…`)" for i in e["evidence"]]
    return [*lines, ""]


def conversation_markdown(conversation: Dict[str, Any], costs: Optional[List[Dict[str, Any]]] = None) -> str:
    lines = [f"# {conversation.get('title') or 'Conversation'}", ""]
    lines.append(f"- Conversation ID: `{conversation['id']}`")
    lines.append(f"- Created: {conversation['created_at']}")
    if conversation.get("project_id"):
        project = projects.get_project(conversation["project_id"])
        lines.append(f"- Project: {project['name'] if project else conversation['project_id']}")
    lines.append(f"- Exported: {_now()}")
    lines.append("")
    lines.append("> Model outputs below are AI-generated and are not owner decisions. Text is reproduced exactly as stored.")
    lines.append("")
    for i, m in enumerate(conversation.get("messages", [])):
        if m.get("role") == "user":
            lines += [f"## Owner question (message {i})", ""]
            if m.get("created_at"):
                lines += [f"_Asked {m['created_at']}_", ""]
            lines += [m.get("content", ""), ""]
            continue
        mode = m.get("mode") or "council"
        lines += [f"## AI answer (message {i}) — {MODE_LABELS.get(mode, mode)}", ""]
        council = m.get("council") or {}
        if council.get("config_name"):
            lines.append(f"_Configuration: {council['config_name']}_")
        if m.get("context", {}).get("sources"):
            lines.append("")
            lines.append("**Project sources supplied to the models:**")
            for s in m["context"]["sources"]:
                lines.append(f"- [{s['label']}] {s['class']} — {s['title']}: {s['reference']}")
        lines.append("")
        report = m.get("research")
        if report:
            lines += [f"### Web research — {report['researcher']} ({report['created_at'][:10]})", "", report["report"], ""]
            for s in report["sources"]:
                lines.append(f"- {s['url']} ({s.get('status', 'not_checked').replace('_', ' ')}, "
                             f"{'returned by the search' if s['from_search'] else 'not returned by the search'})")
            lines += ["", *(f"> Source check: {n}" for n in report.get("notes") or []), ""]
            check = report.get("check") or {}
            if check.get("response"):
                lines += [f"### Independent research check — {check['model']}", "", check["response"], ""]
        if m.get("evidence"):
            lines += _evidence(m["evidence"])
        for r in m.get("stage1") or []:
            persp = r.get("perspective") or {}
            who = r["model"] + (f" (perspective: {persp.get('name')})" if persp.get("name") else "")
            lines += [f"### Stage 1 — {who}", "", r["response"], ""]
        for r in m.get("stage2") or []:
            lines += [f"### Stage 2 evaluation — {r['model']}", "", r["ranking"], ""]
            if r.get("parsed_ranking"):
                lines += ["Extracted ranking: " + ", ".join(r["parsed_ranking"]), ""]
        label_map = (m.get("metadata") or {}).get("label_to_model")
        if label_map:
            lines += ["Anonymous labels: " + ", ".join(f"{k} = {v}" for k, v in label_map.items()), ""]
        votes = (m.get("metadata") or {}).get("votes")
        if votes:
            lines += _votes(votes)
        s3 = m.get("stage3")
        if s3:
            lines += [f"### Chairman synthesis — {s3.get('model')}", "", s3.get("response", ""), ""]
        challenge = m.get("challenge")
        if challenge:
            lines += [f"### Independent challenge — {challenge['model']}", "", challenge.get("response") or "No answer was received.", ""]
        for rnd in m.get("rounds") or []:
            lines += [f"### Round {rnd.get('number')}: {rnd.get('kind')}", ""]
            for r in rnd.get("responses") or []:
                lines += [f"#### {r['model']}", "", r["response"], ""]
            syn = rnd.get("synthesis")
            if syn:
                lines += [f"#### Updated synthesis — {syn.get('model')}", "", syn.get("response", ""), ""]
    if costs:
        total = sum(c["totals"]["total"] for c in costs)
        lines += ["## Costs", "", f"Recorded spend for this conversation: ${total:.4f} across {len(costs)} run(s).", ""]
    return "\n".join(lines).rstrip() + "\n"


def conversation_json(conversation: Dict[str, Any], costs: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    return {
        "export_format": EXPORT_FORMAT_VERSION,
        "exported_at": _now(),
        "type": "conversation",
        "conversation": conversation,
        "costs": costs or [],
    }


TEXT_CHUNK = 1024 * 1024  # characters per read when streaming a stored document


def _read_text_chunks(path) -> Iterator[str]:
    """A stored document's text, decoded incrementally (BOM removed), in pieces."""
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        while True:
            chunk = f.read(TEXT_CHUNK)
            if not chunk:
                return
            yield chunk


def _longest_backtick_run(path) -> int:
    """Longest run of backticks in a stored document, read in pieces (runs may span pieces)."""
    longest = carry = 0
    for chunk in _read_text_chunks(path):
        runs = [(m.start(), m.end()) for m in _BACKTICKS.finditer(chunk)]
        if not runs:
            carry = 0
            continue
        for start, end in runs:
            length = end - start + (carry if start == 0 else 0)
            longest = max(longest, length)
        last_start, last_end = runs[-1]
        carry = (last_end - last_start + (carry if last_start == 0 else 0)) if last_end == len(chunk) else 0
    return longest


_BACKTICKS = re.compile(r"`+")


def _document_export(project_id: str, meta: Dict[str, Any]) -> Dict[str, Any]:
    """In-memory form, for small projects and tests. Large exports use write_project_json."""
    versions = []
    for v in meta["versions"]:
        data = projects.read_version(project_id, meta["id"], v["version"])
        if meta["kind"] in projects.BINARY_KINDS:
            path = projects.text_path(project_id, meta["id"], v["version"])
            versions.append({**v, "base64": base64.b64encode(data).decode() if data is not None else None,
                             "extraction": v.get("text"), "text": path.read_text(encoding="utf-8") if path else None})
            continue
        versions.append({**v, "text": data.decode("utf-8-sig") if data is not None else None})
    return {**{k: v for k, v in meta.items() if k != "versions"}, "versions": versions}


def _project_conversations(project_id: str, cost_lookup=None) -> List[Dict[str, Any]]:
    conversations = []
    for c in storage.list_conversations():
        if c.get("project_id") == project_id:
            full = storage.get_conversation(c["id"])
            if full:
                conversations.append({**full, "costs": cost_lookup(c["id"]) if cost_lookup else []})
    return conversations


def project_json(project_id: str, cost_lookup=None) -> Optional[Dict[str, Any]]:
    project = projects.get_project(project_id)
    if project is None:
        return None
    return {
        "export_format": EXPORT_FORMAT_VERSION,
        "exported_at": _now(),
        "type": "project",
        "project": project,
        "entries": projects.list_entries(project_id),
        "documents": [_document_export(project_id, d) for d in projects.list_documents(project_id)],
        "conversations": _project_conversations(project_id, cost_lookup),
    }


def write_project_json(project_id: str, out: TextIO, cost_lookup=None) -> bool:
    """
    Write the same bundle as project_json to `out`, streaming each document
    version from disk so memory use doesn't grow with the size of the archive.
    """
    project = projects.get_project(project_id)
    if project is None:
        return False
    dump = lambda value: json.dumps(value, ensure_ascii=False)  # noqa: E731
    out.write("{\n")
    for key, value in (("export_format", EXPORT_FORMAT_VERSION), ("exported_at", _now()), ("type", "project"),
                       ("project", project), ("entries", projects.list_entries(project_id))):
        out.write(f"{dump(key)}: {dump(value)},\n")
    out.write('"documents": [')
    for i, meta in enumerate(projects.list_documents(project_id)):
        out.write(",\n" if i else "\n")
        out.write("{")
        for key, value in meta.items():
            if key != "versions":
                out.write(f"{dump(key)}: {dump(value)}, ")
        out.write('"versions": [')
        for j, v in enumerate(meta["versions"]):
            out.write(", " if j else "")
            out.write("{")
            binary = meta["kind"] in projects.BINARY_KINDS
            for key, value in v.items():
                out.write(f"{dump('extraction' if key == 'text' else key)}: {dump(value)}, ")
            path = projects.version_path(project_id, meta["id"], v["version"])
            if binary:
                out.write('"base64": ')
                if path is None:
                    out.write("null, ")
                else:
                    out.write('"')
                    with open(path, "rb") as f:
                        while chunk := f.read(3 * 256 * 1024):  # a multiple of 3, so the pieces join up
                            out.write(base64.b64encode(chunk).decode())
                    out.write('", ')
                path = projects.text_path(project_id, meta["id"], v["version"])
            if path is None:
                out.write('"text": null}')
                continue
            out.write('"text": "')
            for chunk in _read_text_chunks(path):
                out.write(dump(chunk)[1:-1])  # a JSON string's body, escaped
            out.write('"}')
        out.write("]}")
    out.write("\n],\n")
    out.write(f'"conversations": {dump(_project_conversations(project_id, cost_lookup))}\n}}\n')
    return True


def project_markdown(project_id: str) -> Optional[str]:
    buffer = io.StringIO()
    return buffer.getvalue() if write_project_markdown(project_id, buffer) else None


def write_project_markdown(project_id: str, out: TextIO) -> bool:
    project = projects.get_project(project_id)
    if project is None:
        return False
    bundle = {"project": project, "exported_at": _now(), "entries": projects.list_entries(project_id),
              "documents": projects.list_documents(project_id),
              "conversations": _project_conversations(project_id)}
    p = bundle["project"]
    lines = [f"# Project: {p['name']}", "", f"- Project ID: `{p['id']}`", f"- Created: {p['created_at']}",
             f"- Exported: {bundle['exported_at']}", ""]
    if p.get("description"):
        lines += [p["description"], ""]
    lines += ["## Project instructions (owner)", ""]
    lines += [_fence(p["instructions"]) if p.get("instructions") else "_None._", ""]
    if len(p.get("instructions_history") or []) > 1:
        lines.append(f"_Instructions have {len(p['instructions_history'])} saved versions; see the JSON export for all of them._")
        lines.append("")

    lines += ["## Knowledge register", ""]
    entries = bundle["entries"]
    if not entries:
        lines += ["_No entries._", ""]
    for kind, label in projects.ENTRY_KINDS.items():
        group = [e for e in entries if e["kind"] == kind]
        if not group:
            continue
        lines += [f"### {label}s", ""]
        for e in group:
            who = "Owner" if e["author"] == "owner" else "AI output (quoted verbatim)"
            meta = [f"{who}", e["created_at"]]
            if e["kind"] == "recommendation":
                meta.append(f"status: {e.get('status', 'open')}")
            src = e.get("source") or {}
            if src.get("model"):
                meta.append(f"from {src.get('label')} by {src['model']} in “{src.get('conversation_title')}” (message {src.get('message_index')})")
            if e.get("based_on"):
                meta.append(f"based on entry {e['based_on'][:8]}")
            lines += [f"- **{e['id'][:8]}** — " + "; ".join(meta), ""]
            lines += ["  " + line for line in _fence(e["text"]).split("\n")]
            if e.get("note"):
                lines += ["", f"  Owner note: {e['note']}"]
            lines.append("")

    lines += ["## Original documents", ""]
    if not bundle["documents"]:
        lines += ["_No documents._", ""]
    out.write("\n".join(lines) + "\n")
    lines = []
    for d in bundle["documents"]:
        latest = d["versions"][-1]
        out.write("\n".join([f"### {d['filename']} (v{latest['version']} of {len(d['versions'])})", "",
                             f"- Imported: {latest['uploaded_at']}"
                             + (f"; file dated {latest['source_modified_at']}" if latest.get("source_modified_at") else ""),
                             f"- SHA-256: `{latest['sha256']}`", "", ""]))
        path = projects.text_path(project_id, d["id"], latest["version"])
        if d["kind"] in projects.BINARY_KINDS:
            out.write("_Original file: use the JSON export or download it. The text below was taken from it._\n\n")
        if path is None:
            out.write("_No readable text is stored._\n\n")
            continue
        # Same fence rule as _fence, worked out without loading the file
        fence = "`" * max(3, _longest_backtick_run(path) + 1)
        out.write(f"{fence}text\n")
        for chunk in _read_text_chunks(path):
            out.write(chunk)
        out.write(f"\n{fence}\n\n")
    lines += ["## Conversations", ""]
    for c in bundle["conversations"]:
        body = conversation_markdown(c)
        lines += ["#" + line if line.startswith("#") else line for line in body.split("\n")]
    out.write("\n".join(lines).rstrip() + "\n")
    return True
