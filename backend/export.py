"""Exports of conversations and whole projects.

Exports reproduce stored text exactly. Markdown exports add headings and
attribution around the text but never summarise or rewrite it. JSON
exports are the stored records themselves, plus document bytes as text.
"""

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from . import projects, storage

EXPORT_FORMAT_VERSION = 1
MODE_LABELS = {"single": "Single model", "comparison": "Comparison", "council": "Full council", "extended": "Extended council"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fence(text: str) -> str:
    """Quote text verbatim inside a fence that cannot be closed by its content."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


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
        s3 = m.get("stage3")
        if s3:
            lines += [f"### Chairman synthesis — {s3.get('model')}", "", s3.get("response", ""), ""]
        for rnd in m.get("rounds") or []:
            lines += [f"### Round {rnd.get('number')}: {rnd.get('kind')}", ""]
            for r in rnd.get("responses") or []:
                lines += [f"#### {r['model']}", "", r["response"], ""]
            syn = rnd.get("synthesis")
            if syn:
                lines += [f"#### Updated synthesis — {syn.get('model')}", "", syn.get("response", ""), ""]
    if costs:
        total = sum((c.get("actual_usd") or 0) for c in costs)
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


def _document_export(project_id: str, meta: Dict[str, Any]) -> Dict[str, Any]:
    versions = []
    for v in meta["versions"]:
        data = projects.read_version(project_id, meta["id"], v["version"])
        versions.append({**v, "text": data.decode("utf-8-sig") if data is not None else None})
    return {**{k: v for k, v in meta.items() if k != "versions"}, "versions": versions}


def project_json(project_id: str, cost_lookup=None) -> Optional[Dict[str, Any]]:
    project = projects.get_project(project_id)
    if project is None:
        return None
    conversations = []
    for c in storage.list_conversations():
        if c.get("project_id") == project_id:
            full = storage.get_conversation(c["id"])
            if full:
                conversations.append({**full, "costs": cost_lookup(c["id"]) if cost_lookup else []})
    return {
        "export_format": EXPORT_FORMAT_VERSION,
        "exported_at": _now(),
        "type": "project",
        "project": project,
        "entries": projects.list_entries(project_id),
        "documents": [_document_export(project_id, d) for d in projects.list_documents(project_id)],
        "conversations": conversations,
    }


def project_markdown(project_id: str) -> Optional[str]:
    bundle = project_json(project_id)
    if bundle is None:
        return None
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
    for d in bundle["documents"]:
        latest = d["versions"][-1]
        lines += [f"### {d['filename']} (v{latest['version']} of {len(d['versions'])})", "",
                  f"- Imported: {latest['uploaded_at']}"
                  + (f"; file dated {latest['source_modified_at']}" if latest.get("source_modified_at") else ""),
                  f"- SHA-256: `{latest['sha256']}`", ""]
        lines += [_fence(latest["text"] or ""), ""]
    lines += ["## Conversations", ""]
    for c in bundle["conversations"]:
        body = conversation_markdown(c)
        lines += ["#" + line if line.startswith("#") else line for line in body.split("\n")]
    return "\n".join(lines).rstrip() + "\n"
