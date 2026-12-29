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
    result = {
        "project": {k: project.get(k) for k in ("id", "name", "description")},
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "attention": attention,
        "priorities": of("priority"),
        "decisions": decisions,
        "awaiting_decision": waiting,
        "questions": questions,
        "risks": of("risk"),
        "conflicts": conflicts,
        "assumptions": of("assumption") + of("hypothesis"),
        "parked": of("parked"),
        "superseded_count": sum(1 for e in entries if e["status"] == "superseded"),
        "research": [research.summary(r) for r in reports[:10]],
        "recent_conversations": conversations[:8],
        "linked": [],
    }
    if include_linked:
        for other in project["linked_projects"]:
            if projects.get_project(other):
                b = brief(other)
                result["linked"].append({k: b[k] for k in ("project", "attention", "priorities", "decisions", "conflicts")})
    return result


SECTIONS = [
    ("priorities", "Approved priorities"), ("decisions", "Owner decisions in force"),
    ("awaiting_decision", "AI recommendations awaiting the owner's decision (not decisions)"),
    ("questions", "Open questions"), ("risks", "Risks"), ("conflicts", "Unresolved conflicts"),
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
    if b["research"]:
        lines += ["## Research on file", "", *(
            f"- {r['created_at'][:10]}: {' '.join(r['question'].split())[:200]}{' (may be out of date)' if r['stale'] else ''}"
            for r in b["research"]), ""]
    for other in b["linked"]:
        lines += [f"## Linked project: {other['project']['name']}", ""]
        section(other, "###")
    return "\n".join(lines).rstrip() + "\n"
