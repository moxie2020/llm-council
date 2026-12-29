"""Project brief: what is decided, open, blocked and next.

Assembled from stored records only: no model, no cost, nothing to keep up to
date by hand. It reports what was recorded and never infers a decision.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List

from . import projects, research, storage

STALE_QUESTION_DAYS = 30


def _age(iso: str) -> int:
    when = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (datetime.now(timezone.utc) - (when if when.tzinfo else when.replace(tzinfo=timezone.utc))).days


def _short(e: Dict[str, Any]) -> Dict[str, Any]:
    keep = ("id", "kind", "text", "created_at", "status", "decision_type", "conditions", "delegate", "reconsider_if", "author")
    return {**{k: e[k] for k in keep if e.get(k)}, "age_days": _age(e["created_at"])}


def _research_gaps(project_id: str, reports: List[Dict[str, Any]], conversations: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """What research and investigations said they could not establish or open. Copied from their records, newest first."""
    gaps = [{"text": c["text"], "created_at": r["created_at"], "source": "Research: " + " ".join(r["question"].split())[:100]}
            for r in reports for c in r["claims"] if c["kind"] == "UNRESOLVED"]
    for c in conversations[:30]:
        for m in (storage.get_conversation(c["id"]) or {}).get("messages", []):
            for member in ((m.get("evidence") or {}).get("members") or {}).values():
                gaps += [{"text": g, "created_at": m.get("created_at") or c["created_at"],
                          "source": "Investigation: " + (c.get("title") or "conversation"), "conversation_id": c["id"]} for g in member["gaps"]]
    unique = {" ".join(g["text"].lower().split()): g for g in sorted(gaps, key=lambda g: g["created_at"])}
    return sorted(unique.values(), key=lambda g: g["created_at"], reverse=True)[:20]


def _unread(project_id: str) -> List[str]:
    """Documents whose latest version could not be read, in whole or part."""
    out = []
    for d in projects.list_documents(project_id):
        text = d["versions"][-1].get("text") or {}
        if text.get("error") or text.get("unread_pages"):
            out.append(d["filename"])
    return out


def brief(project_id: str, include_linked: bool = False) -> Dict[str, Any]:
    project = projects.get_project(project_id)
    entries = projects.list_entries(project_id)

    def of(kind: str, *statuses: str) -> List[Dict[str, Any]]:
        return [_short(e) for e in reversed(entries) if e["kind"] == kind and e["status"] in (statuses or ("open",))]

    decisions = of("decision")
    reports = research.list_records(project_id)
    conversations = [c for c in storage.list_conversations() if c.get("project_id") == project_id]
    questions = of("question")
    attention = []
    waiting = of("recommendation")
    if waiting:
        attention.append(f"{len(waiting)} AI recommendation(s) are waiting for your decision.")
    conditional = [d for d in decisions if d.get("decision_type") == "conditional"]
    if conditional:
        attention.append(f"{len(conditional)} decision(s) depend on conditions you should check.")
    conflicts = of("conflict")
    if conflicts:
        attention.append(f"{len(conflicts)} recorded conflict(s) are unresolved.")
    old = [q for q in questions if q["age_days"] >= STALE_QUESTION_DAYS]
    if old:
        attention.append(f"{len(old)} question(s) have been open for {STALE_QUESTION_DAYS} days or more.")
    stale = [r for r in reports if r["stale"]]
    if stale:
        attention.append(f"{len(stale)} research report(s) may be out of date.")
    unread = _unread(project_id)
    if unread:
        attention.append(f"{len(unread)} document(s) have pages the council can't read yet (see Documents).")
    names = {p["id"]: p for p in projects.list_projects()}
    result = {
        "project": {k: project.get(k) for k in ("id", "name", "description")},
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "attention": attention,
        "priorities": of("priority"),
        "decisions": decisions,
        "awaiting_decision": waiting,
        "questions": questions,
        "risks": of("risk"),
        "dependencies": of("dependency"),
        "opportunities": of("opportunity"),
        "conflicts": conflicts,
        "assumptions": of("assumption") + of("hypothesis"),
        "parked": of("parked"),
        "superseded_count": sum(1 for e in entries if e["status"] == "superseded"),
        "research": [research.summary(r) for r in reports[:10]],
        "research_gaps": _research_gaps(project_id, reports, conversations),
        "relationships": {
            "uses": [names[i]["name"] for i in project["linked_projects"] if i in names],
            "used_by": sorted(p["name"] for p in names.values() if project_id in (p.get("linked_projects") or []))},
        "recent_conversations": conversations[:8],
        "linked": [],
    }
    if include_linked:
        for other in project["linked_projects"]:
            if projects.get_project(other):
                b = brief(other)
                result["linked"].append({k: b[k] for k in ("project", "attention", *(key for key, _ in SECTIONS))})
    return result


SECTIONS = [
    ("priorities", "Approved priorities"), ("decisions", "Owner decisions in force"),
    ("awaiting_decision", "AI recommendations awaiting the owner's decision (not decisions)"),
    ("questions", "Open questions"), ("dependencies", "Dependencies"), ("risks", "Risks"),
    ("opportunities", "Opportunities (not commitments)"), ("conflicts", "Unresolved conflicts"),
    ("assumptions", "Working assumptions and hypotheses (unverified)"), ("parked", "Parked ideas (not the plan)"),
]


def brief_markdown(project_id: str, include_linked: bool = False) -> str:
    b = brief(project_id, include_linked)
    lines = [f"# {b['project']['name']}: project brief", "", f"Generated {b['generated_at']} from recorded entries.", ""]
    if b["project"]["description"]:
        lines += [b["project"]["description"], ""]
    if b["attention"]:
        lines += ["## Needs attention", "", *(f"- {a}" for a in b["attention"]), ""]

    def section(source, level="##"):
        for key, title in SECTIONS:
            if source.get(key):
                lines.extend([f"{level} {title}", ""])
                for e in source[key]:
                    extra = [f"{name}: {e[k]}" for k, name in (
                        ("decision_type", "type"), ("conditions", "conditions"), ("delegate", "delegated to"),
                        ("reconsider_if", "reconsider if")) if e.get(k) and e[k] != "final"]
                    lines.append(f"- ({e['created_at'][:10]}) " + " ".join(e["text"].split())
                                 + (f" [{'; '.join(extra)}]" if extra else ""))
                lines.append("")

    section(b)
    if b["research_gaps"]:
        lines += ["## Research gaps", "", *(f"- {' '.join(g['text'].split())} ({g['source']}, {g['created_at'][:10]})"
                                            for g in b["research_gaps"]), ""]
    if any(b["relationships"].values()):
        lines += ["## Related projects", ""]
        lines += [f"- Uses material from: {n}" for n in b["relationships"]["uses"]]
        lines += [f"- Its material is used by: {n}" for n in b["relationships"]["used_by"]] + [""]
    if b["research"]:
        lines += ["## Research on file", "", *(
            f"- {r['created_at'][:10]}: {' '.join(r['question'].split())[:200]}{' (may be out of date)' if r['stale'] else ''}"
            for r in b["research"]), ""]
    for other in b["linked"]:
        lines += [f"## Linked project: {other['project']['name']}", ""]
        section(other, "###")
    return "\n".join(lines).rstrip() + "\n"
