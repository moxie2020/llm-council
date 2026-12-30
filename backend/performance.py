"""How models have done on this owner's own questions, by kind of work, and how they judge.

Worked out from stored answers, so it needs no extra calls. Peer votes measure
what other models prefer, not what is right; the owner's ratings are the better
evidence. Small samples are marked as such and nothing is changed automatically.
"""

from itertools import combinations
from typing import Any, Dict, List

from . import settings_store, storage
from .config import base_model
from .router import _ENGINEERING, _RESEARCH

ENOUGH = 10
ENOUGH_PAIRS = 100  # below this, a coin would often look biased too


def area_of(question: str, mode: str) -> str:
    if mode == "research" or _RESEARCH.search(question):
        return "research"
    return "engineering" if _ENGINEERING.search(question) else "strategy"


def _count_habits(message: Dict[str, Any], habits: Dict[str, List[int]]) -> None:
    """Add one vote to the counts: how often the answer shown first, and the longer answer, was put above the other."""
    length = {r.get("label"): len(r.get("response") or "") for r in message.get("stage1") or []}
    for ballot in message.get("stage2") or []:
        if ballot.get("status") != "valid" or not ballot.get("codes"):
            continue
        place = {label: i for i, tier in enumerate(ballot["tiers"]) for label in tier}
        for first, second in combinations([label for label in ballot["codes"].values() if label in place], 2):  # in the order shown
            if place[first] == place[second]:
                continue
            habits["order"][0] += place[first] < place[second]
            habits["order"][1] += 1
            a, b = length.get(first) or 0, length.get(second) or 0
            if max(a, b) > 1.1 * min(a, b) > 0:
                habits["length"][0] += (place[first] < place[second]) == (a > b)
                habits["length"][1] += 1


def _habits(counts: Dict[str, List[int]]) -> Dict[str, Any]:
    def share(kind):
        won, total = counts[kind]
        return {"share": round(won / total, 3) if total else None, "comparisons": total}
    order, length = share("order"), share("length")
    notes = []
    if order["comparisons"] < ENOUGH_PAIRS:
        notes.append(f"Too few comparisons to judge ({order['comparisons']} of {ENOUGH_PAIRS}).")
    elif abs(order["share"] - 0.5) > 0.1:
        notes.append("Evaluators seem to be influenced by the order in which answers are shown. The order is random for each of them, "
                     "so this makes votes noisier but favours no model.")
    if length["comparisons"] >= ENOUGH_PAIRS and length["share"] > 0.65:
        notes.append("Evaluators mostly prefer longer answers. Those can be better, but compare a few yourself before trusting the votes.")
    return {"first_shown_preferred": order, "longer_preferred": length,
            "note": " ".join(notes) or "Neither the order nor the length of answers seems to decide votes."}


def report() -> Dict[str, Any]:
    stats: Dict[tuple, Dict[str, Any]] = {}
    habits = {"order": [0, 0], "length": [0, 0]}

    def row(area: str, model: str) -> Dict[str, Any]:
        return stats.setdefault((area, base_model(model)), {"votes": [], "wins": 0, "asked": 0, "failed": 0, "up": 0, "down": 0, "best": 0})

    for meta in storage.list_conversations():
        question = ""
        for m in (storage.get_conversation(meta["id"]) or {"messages": []})["messages"]:
            if m.get("role") == "user":
                question = m.get("content", "")
                continue
            area, answers = area_of(question, m.get("mode") or "council"), m.get("stage1") or []
            for model in {base_model(r["model"]) for r in answers}:
                row(area, model)["asked"] += 1
            for model in {base_model(f) for f in m.get("failed_models") or []}:
                r = row(area, model)
                r["asked"] += 1
                r["failed"] += 1
            _count_habits(m, habits)
            votes = (m.get("metadata") or {}).get("votes") or {}
            best_of: Dict[str, Dict[str, Any]] = {}
            for v in votes.get("ranking") or []:  # a model's best seat stands for it
                best_of.setdefault(base_model(v["model"]), v)
            for model, v in best_of.items():
                r = row(area, model)
                r["votes"].append(v["score"])
                r["wins"] += v["rank"] == 1 and not v["tied"]
            rating = m.get("owner_rating") or {}
            if rating.get("best"):
                row(area, rating["best"])["best"] += 1
            if rating.get("value") and len(answers) == 1:
                row(area, answers[0]["model"])["up" if rating["value"] > 0 else "down"] += 1

    preferred = settings_store.load()["specialists"]
    areas: List[Dict[str, Any]] = []
    for area in ("research", "engineering", "strategy"):
        models = [{
            "model": model, "asked": s["asked"], "failed": s["failed"], "ranked": len(s["votes"]),
            "peer_score": round(sum(s["votes"]) / len(s["votes"]), 3) if s["votes"] else None, "first_places": s["wins"],
            "owner_best": s["best"], "owner_helpful": s["up"], "owner_unhelpful": s["down"], "preferred": model == preferred.get(area),
        } for (a, model), s in stats.items() if a == area]
        models.sort(key=lambda r: (-r["owner_best"], -(r["peer_score"] or 0)))
        samples = next((r["ranked"] for r in models if r["preferred"]), 0)  # nothing can be said about a specialist nobody ranked
        ranked = [r for r in models if r["ranked"] >= ENOUGH]
        leader = max(ranked, key=lambda r: r["peer_score"], default=None)
        current = next((r for r in ranked if r["preferred"]), None)
        note = f"Too few ranked answers to judge ({samples} of {ENOUGH})." if samples < ENOUGH else (
            f"Peers preferred {leader['model']} more often than the current specialist. Consider comparing them yourself."
            if current and leader["peer_score"] - current["peer_score"] > 0.1 else "Nothing here argues against the current specialist.")
        areas.append({"area": area, "models": models, "note": note})
    return {"areas": areas, "habits": _habits(habits), "caution": "Votes show what other models preferred, which is not proof of quality. Your own ratings count for more."}
