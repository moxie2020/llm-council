"""Blind ballots: who may judge what, reading the ballots, and counting them.

- Every evaluator gets its own random codes and its own random order, so
  neither a label nor a position means anything across evaluators.
- An evaluator never votes on a proposal written by its own underlying model,
  whichever seat wrote it. It may criticise its own proposal; that is stored
  apart and never counted.
- Ballots are checked by rules, not by a model. A ballot that is malformed,
  incomplete, or names an unknown or repeated proposal is kept but not counted.
- Seats of one model share one vote. Proposals are compared pair by pair, using
  only evaluators eligible for both, so different eligible sets don't skew the
  result, and several proposals by one model don't dilute the others.
- With too few independent voters no ranking is given.

Blindness has limits: a model may still recognise a style of writing.
"""

import random
import re
from functools import lru_cache
from itertools import combinations
from typing import Any, Dict, List, Optional

from .config import base_model
from .intelligence import assess

rng: random.Random = random.SystemRandom()

METHOD = ("Head-to-head share: how often a proposal was placed above each other proposal by independent evaluators. "
          "Each distinct model has one vote in total, however many seats it holds.")


# --- Criteria -------------------------------------------------------------------------

BASE_CRITERIA = ["factual correctness", "evidence quality", "feasibility"]
_EXTRA = [
    (r"\b(code|software|architect\w*|api|database|deploy\w*|system|technical|integration|app)\b",
     ["complexity", "scalability", "security"]),
    (r"\b(legal\w*|law|laws|regulat\w*|licen[cs]\w*|complian\w*|liab\w*|contract\w*|permit\w*)\b", ["legal exposure"]),
    (r"\b(customer\w*|rider\w*|passenger\w*|user|users|client\w*)\b", ["customer impact"]),
    (r"\b(driver\w*|worker\w*|staff|employee\w*)\b", ["impact on drivers and staff"]),
    (r"\b(idea\w*|creative|innovat\w*|novel|original|invent\w*|overlooked)\b", ["originality"]),
]


def criteria_for(question: str, limit: int = 6) -> List[str]:
    """Judging criteria that fit the question, from its wording."""
    chosen = list(BASE_CRITERIA)
    scores = assess(question)
    if scores["financial"]:
        chosen.append("economics")
    if scores["strategic"]:
        chosen += ["strategic alignment", "competitive advantage"]
    for pattern, names in _EXTRA:
        if re.search(pattern, question, re.I):
            chosen += names
    return (chosen if len(chosen) > 3 else [*chosen, "originality", "long-term implications"])[:limit]


# --- Concealing authorship ---------------------------------------------------------------

# Only plain statements of who is writing are withheld. An answer about these products keeps every word of its content.
_FAMILIES = ["Claude", "ChatGPT", "GPT", "Gemini", "Grok", "Llama", "Mistral", "DeepSeek", "Qwen", "Kimi", "Command", "Copilot"]
_COMPANIES = ["Anthropic", "OpenAI", "Google(?: DeepMind)?", "xAI", "Meta(?: AI)?", "Mistral AI", "DeepSeek", "Alibaba(?: Cloud)?", "Moonshot(?: AI)?",
              "Cohere", "Amazon", "Microsoft"]
_TIERS = "Opus|Sonnet|Haiku|Fable|Mythos|Astra|Neon|Pro|Flash|Ultra|Mini|Nano|Turbo|Max|Large|Medium|Small|A|R"
_AI = r"(?:an? )?(?:(?:large |multimodal )?(?:AI|language) )?(?:model|assistant|AI)"
_START = r"(?:^|(?<=[.!?:;(,]\s)|(?<=\n))"  # of a sentence, clause or line


@lru_cache(maxsize=64)
def _identity(author: str) -> List[re.Pattern]:
    """How an answer says who wrote it. `author`: its model ID, whose own names are added to the well-known ones."""
    vendor, _, name = base_model(author).partition("/")
    word = re.match(r"[a-z]{3,}", name)
    families = "|".join([*_FAMILIES, *([word[0]] if word else [])])
    companies = "|".join([*_COMPANIES, *([re.escape(vendor)] if len(vendor) > 3 else [])])
    maker = rf"(?:{companies})"
    named = rf"(?:{maker}['’]s )?(?:{families})(?:[- ]?(?:\d+(?:\.\d+)*[a-z]?|{_TIERS})(?!\w))*"
    product = named + r"(?![\w'’])"
    made = rf"(?:(?:made|built|created|developed|trained|provided) (?:by|at)|from|by) {maker}"
    who = rf"(?:{product}(?:,? (?:{_AI} )?{made})?|(?:{_AI},? )?{made}|an? {maker} {_AI})"
    return [re.compile(p, re.I | re.M) for p in (
        rf"\b(I am|I'm|I’m|my name is|I,) (?:{_AI} (?:called|named|based on) )?{product}(?:,? (?:{_AI} )?{made})?",
        rf"\b(I am|I'm|I’m|I was) (?:{_AI},? (?:and )?(?:was )?)?(?:made|built|created|developed|trained) (?:by|at) {maker}",
        rf"\b(I am|I'm|I’m) (?:{_AI} (?:from|by) {maker}|an? {maker} {_AI})",
        rf"{_START}(this is) {product}(?=\s*(?:[.!\n]|$|speaking\b|here\b))",
        rf"{_START}()(?:{product}) here\b",
        rf"{_START}((?:speaking |writing |answering )?as|being) {who}(?=,? (?:I|my)\b)",
        rf"\b((?:answer|response|reply|knowledge|training|position|role|view|speaking|writing) as) {who}",
        rf"\b(my (?:training|creators?|developers?|makers?)(?: (?:is|are|by|at|from))?,?) {maker}",
        # Headings and signatures, which stand on a line of their own
        rf"^(\W*(?:assistant|author|(?:answer|response|written|review(?:ed)?) (?:by|from)|signed)\W+){product}\W*$",
        rf"^(\W*){named}['’]s (?=(?:answer|response|view|proposal|take|review|evaluation|recommendation)\W*$)",
        rf"(\n\s*(?:[—–]|--|(?:best|kind|warm)? ?regards,|sincerely,)\s*){product}(?: \({maker}\))?\W*\Z",
    )]


def conceal(result: Dict[str, Any]) -> str:
    """An answer as other members see it: without statements of who wrote it or in which role. The original is kept."""
    text = result["response"]
    for pattern in _identity(result.get("model") or ""):
        text = pattern.sub(lambda m: f"{m[1].rstrip(' ')} [identity withheld]".lstrip(" ") + (" " if m[0].endswith(" ") else ""), text)
    role = (result.get("perspective") or {}).get("name")
    if role:
        role = re.escape(role).replace("'", "['’]")
        name = r"(?:the|an?|your) (?:council['’]s )?" + role
        text = re.sub(rf"\b(speaking as|in my role as) {name}\b|\b(as) {name}(?=,? I\b)",
                      lambda m: f"{m[1] or m[2]} [role withheld]", text, flags=re.I)
        text = re.sub(rf"\b(from|through) (?:the|an?|my) {role}(?:['’]s)? (?:perspective|point of view|viewpoint|standpoint|side|lens)\b",
                      lambda m: f"{m[1]} [role withheld]", text, flags=re.I)
        text = re.sub(rf"^(\W*)(?:(?:assigned )?(?:perspective|role|view)\W+)?{role}(?:['’]s)?(?: (?:perspective|view|response|answer|analysis))?(\W*)$",
                      lambda m: f"{m[1]}[role withheld]{m[2]}", text, flags=re.I | re.M)
    return re.sub(r"\bmy (?:assigned )?(?:perspective|role)\b", "my view", text, flags=re.I)


# --- Ballot papers -------------------------------------------------------------------------

CODE = re.compile(r"\bP-\d{3}\b")


def label_responses(results: List[Dict[str, Any]]) -> None:
    """Give answers their "Response A" labels in random order (used by the chairman, rounds and the owner's view)."""
    if any(r.get("label") for r in results):
        return
    letters = [f"Response {chr(65 + i)}" for i in range(len(results))]
    rng.shuffle(letters)
    for r, label in zip(results, letters):
        r["label"] = label


def label_of(results: List[Dict[str, Any]]) -> Dict[str, str]:
    """member -> label; answers stored before labels were random are lettered in stored order."""
    return {r["model"]: r.get("label") or f"Response {chr(65 + i)}" for i, r in enumerate(results)}


def ballot_papers(evaluators: List[str], results: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """
    evaluator -> {"codes": {code: label} in presentation order, "counted": bool}.
    Codes are unique across the whole vote. If every proposal is by the
    evaluator's own model it may comment on the other seats' work, uncounted.
    """
    labels = label_of(results)
    needed = len(evaluators) * len(results)
    pool = iter(rng.sample(range(100, 1000), min(needed, 900)))
    papers = {}
    for e in evaluators:
        eligible = [r for r in results if base_model(r["model"]) != base_model(e)]
        counted = bool(eligible)
        shown = eligible or [r for r in results if r["model"] != e]
        shown = list(shown)
        rng.shuffle(shown)
        papers[e] = {"codes": {f"P-{next(pool)}": labels[r["model"]] for r in shown}, "counted": counted}
    return papers


def translate(text: str, codes: Optional[Dict[str, str]]) -> str:
    """An evaluation with its private codes replaced by the shared labels."""
    return CODE.sub(lambda m: (codes or {}).get(m[0], m[0]), text)


# --- Reading a ballot --------------------------------------------------------------------------

_TIED = r"P-\d{3}(?:\W*(?:=|&|and|tied with)\W*P-\d{3})*"
_RANK_LINE = re.compile(rf"^\W*(\d+)(?:st|nd|rd|th)?\W+({_TIED})\b", re.M | re.I)  # a remark may follow
_PLAIN_LINE = re.compile(rf"^\W*({_TIED})\W*$", re.M | re.I)
_CHAIN = re.compile(rf"^\W*({_TIED}(?:\W*>\W*{_TIED})+)\W*$", re.M | re.I)  # P-111 > P-222 = P-333
_COMPONENT = re.compile(r"^\W*(P-\d{3})\W*\|(?P<name>[^|\n]+)\|\s*(?P<rating>[1-5])(?:\s*/\s*5)?\s*\|(?P<use>[^|\n]+)(?:\|(?P<why>[^\n]*))?$", re.M)
USES = ("combine", "conflict", "standalone", "drop")


def _section(text: str, title: str) -> Optional[str]:
    """Text after the last line that is this heading, up to the next ballot heading."""
    found = list(re.finditer(rf"^\W*{title}\W*(?:\([^)\n]*\)\W*)?$", text, re.M | re.I))
    if not found:
        return None
    rest = text[found[-1].end():]
    end = re.search(r"^\W*(?:SELF-REVIEW|SCORES|COMPONENTS|FINAL RANKING)\W*$", rest, re.M | re.I)
    return rest[:end.start()] if end else rest


def _order(ranking: str) -> tuple[List[List[str]], Optional[str]]:
    """(codes best first, tied ones together; what makes the order unclear). The numbers count, not the order of the lines."""
    lines = [(int(m[1]), CODE.findall(m[2])) for m in _RANK_LINE.finditer(ranking)]
    if not lines:
        chain = _CHAIN.search(ranking)
        parts = chain[1].split(">") if chain else [m[1] for m in _PLAIN_LINE.finditer(ranking)]
        return [CODE.findall(p) for p in parts], None
    places = sorted({n for n, _ in lines})
    tiers = [[c for n, codes in lines if n == place for c in codes] for place in places]
    return tiers, "Gives every proposal the same number, so its order can't be told." if len(lines) > 1 and len(places) == 1 else None


def read_ballot(text: str, paper: Dict[str, Any], truncated: bool = False) -> Dict[str, Any]:
    """
    {"status", "problems", "tiers" (best first, tied labels together), "scores", "components"}.
    status: valid | abstained | incomplete | invalid | malformed | uncounted.
    """
    codes = paper["codes"]
    out: Dict[str, Any] = {"status": "valid", "problems": [], "tiers": [], "scores": {}, "components": []}

    for line in (_section(text, "SCORES") or "").splitlines():
        m = CODE.search(line)
        if m and m[0] in codes:
            for name, value in re.findall(r"\|\s*([A-Za-z][A-Za-z \-]+?)\s*[:=]?\s*([1-5])\b", line):
                out["scores"].setdefault(codes[m[0]], {})[name.lower()] = int(value)
    for m in _COMPONENT.finditer(_section(text, "COMPONENTS") or ""):
        if m[1] in codes and len(out["components"]) < 40:
            use = next((u for u in USES if u in m["use"].lower()), "standalone")
            out["components"].append({
                "label": codes[m[1]], "name": m["name"].strip()[:160], "rating": int(m["rating"]), "use": use,
                "with": [codes[c] for c in dict.fromkeys(CODE.findall(m["use"])) if c in codes and c != m[1]],
                "reason": translate((m["why"] or "").strip(), codes)[:400]})

    ranking = _section(text, "FINAL RANKING")
    if ranking is None:
        return {**out, "status": "incomplete" if truncated else "malformed",
                "problems": ["The answer was cut off before the ranking." if truncated else "No “FINAL RANKING” section."]}
    if re.match(r"\W*ABSTAIN\b", ranking, re.I):
        return {**out, "status": "abstained", "problems": [" ".join(ranking.split())[:200]]}
    tiers, unclear = _order(ranking)
    named = [c for tier in tiers for c in tier]
    unknown = [c for c in dict.fromkeys(named) if c not in codes]
    repeated = [c for c in dict.fromkeys(named) if named.count(c) > 1]
    missing = [label for c, label in codes.items() if c not in named]
    out["tiers"] = [[codes[c] for c in tier if c in codes] for tier in tiers]
    out["tiers"] = [t for t in out["tiers"] if t]
    if not named:
        return {**out, "status": "malformed", "problems": ["The ranking has no readable lines."]}
    if unknown or repeated or unclear:
        out["status"] = "invalid"
        out["problems"] = ([unclear] if unclear else []) + ([f"Names a proposal that wasn't on its ballot ({', '.join(unknown)})."] if unknown else []) + (
            [f"Lists {', '.join(codes.get(c, c) for c in repeated)} more than once."] if repeated else [])
    elif missing:
        out.update(status="incomplete", problems=[f"Leaves out {', '.join(missing)}."])
    elif not paper["counted"]:
        out.update(status="uncounted", problems=["All proposals come from this evaluator's own model."])
    return out


def split_self_review(text: str) -> tuple[str, str]:
    """(evaluation without the reviewer's comments on its own proposal, those comments)."""
    own = _section(text, "SELF-REVIEW")
    if not own or not own.strip():
        return text, ""
    body = re.sub(r"^\W*SELF-REVIEW\W*$\n?", "", text.replace(own, "\n", 1), flags=re.M | re.I)
    return body, own.strip()


# --- Counting ----------------------------------------------------------------------------------

STATUS_TEXT = {
    "valid": "counted", "abstained": "abstained", "incomplete": "not counted: incomplete", "invalid": "not counted: invalid",
    "malformed": "not counted: unreadable", "uncounted": "not counted: own model only", "failed": "no evaluation received",
}


def tally(results: List[Dict[str, Any]], evaluations: List[Dict[str, Any]], evaluators: List[str]) -> Dict[str, Any]:
    """The vote record: results if there were enough independent voters, and every ballot's fate either way."""
    labels = label_of(results)
    author = {label: base_model(m) for m, label in labels.items()}
    model_of = {label: m for m, label in labels.items()}
    by_evaluator = {e["model"]: e for e in evaluations}
    ballots = [{
        "model": m, "status": (by_evaluator.get(m) or {}).get("status", "failed"),
        "problems": (by_evaluator.get(m) or {}).get("problems", []),
        "tiers": (by_evaluator.get(m) or {}).get("tiers", []),
        "excluded": [label for label in sorted(author) if author[label] == base_model(m)],
    } for m in evaluators]
    counted = [b for b in ballots if b["status"] == "valid" and all(author[x] != base_model(b["model"]) for t in b["tiers"] for x in t)]
    seats: Dict[str, int] = {}
    for b in counted:
        seats[base_model(b["model"])] = seats.get(base_model(b["model"]), 0) + 1
    for b in ballots:
        b["weight"] = round(1 / seats[base_model(b["model"])], 4) if b in counted else 0
        b["outcome"] = STATUS_TEXT[b["status"]]

    share: Dict[tuple, float] = {}
    judges: Dict[str, set] = {label: set() for label in author}
    per_pair: List[int] = []
    unjudged = []
    for x, y in combinations(sorted(author), 2):
        if author[x] == author[y]:
            continue  # beating another answer by one's own model says nothing about the rest
        won = total = 0.0
        pair = set()
        for b in counted:
            place = {label: i for i, tier in enumerate(b["tiers"]) for label in tier}
            if x in place and y in place:
                total += b["weight"]
                won += b["weight"] * (0.5 if place[x] == place[y] else float(place[x] < place[y]))
                pair.add(base_model(b["model"]))
        for label in (x, y):
            judges[label] |= pair
        per_pair.append(len(pair))
        if total:
            share[x, y], share[y, x] = won / total, 1 - won / total
        else:
            unjudged.append([x, y])

    voters = sorted(seats)
    reason = None
    if len(author) < 2:
        reason = "There was only one proposal, so there was nothing to compare."
    elif len(voters) < 2:
        reason = (f"Only {len(voters)} independent model(s) cast a countable ballot. At least two are needed, and a model can't "
                  "judge its own proposals.")
    elif unjudged:
        reason = ("No independent evaluator compared " + "; ".join(f"{a} with {b}" for a, b in unjudged[:3])
                  + ". Three distinct models that all vote are the minimum for a full comparison.")

    rows = []
    for label in sorted(author):
        opponents: Dict[str, List[float]] = {}
        for other in author:
            if (label, other) in share:
                opponents.setdefault(author[other], []).append(share[label, other])
        means = [sum(v) / len(v) for v in opponents.values()]  # several proposals by one model count as one opponent
        places = [next(i for i, t in enumerate(b["tiers"], 1) if label in t) for b in counted if any(label in t for t in b["tiers"])]
        rows.append({"label": label, "model": model_of[label], "score": round(sum(means) / len(means), 4) if means else None,
                     "independent_voters": len(judges[label]), "positions": places,
                     "average_rank": round(sum(places) / len(places), 2) if places else None})
    ranked: List[Dict[str, Any]] = []
    if reason is None:
        ranked = sorted((r for r in rows if r["score"] is not None), key=lambda r: (-r["score"], r["label"]))
        for i, r in enumerate(ranked):
            r["rank"] = ranked[i - 1]["rank"] if i and ranked[i - 1]["score"] == r["score"] else i + 1
            r["tied"] = sum(1 for o in ranked if o["score"] == r["score"]) > 1
            r["rankings_count"] = len(r["positions"])

    fewest = min(per_pair, default=0)
    caution = None
    if ranked and fewest == 1:
        caution = ("At least one comparison was decided by a single independent model, so this order is a few separate opinions, not a consensus. "
                   "With three distinct models every pair has only one neutral judge; a fourth distinct model gives each pair two.")

    criteria: Dict[str, Dict[str, Dict[str, List[int]]]] = {}  # label -> criterion -> model -> its seats' scores
    components = []
    for e in evaluations:
        if e.get("status") not in ("valid", "abstained", "incomplete"):
            continue
        for label, given in (e.get("scores") or {}).items():
            for name, value in given.items():
                criteria.setdefault(label, {}).setdefault(name, {}).setdefault(base_model(e["model"]), []).append(value)
        components += [{**c, "by": e["model"]} for c in e.get("components") or []]
    components.sort(key=lambda c: (-c["rating"], c["label"]))
    return {
        "method": METHOD, "sufficient": reason is None, "reason": reason, "caution": caution, "judges_per_pair": fewest,
        "independent_voters": voters,
        "distinct_models": len(set(author.values())), "seats": len(evaluators), "ballots": ballots, "ranking": ranked,
        "criteria": {label: {n: round(sum(sum(v) / len(v) for v in by.values()) / len(by), 2) for n, by in c.items()} for label, c in criteria.items()},
        "components": components,
    }


def dissent_record(results: List[Dict[str, Any]], votes: Dict[str, Any]) -> Dict[str, Any]:
    """How the counted ballots were spread, computed from them (not written by the chairman, so it can't be smoothed over)."""
    counted = [b for b in votes["ballots"] if b["weight"]]
    labels = label_of(results)
    top = {b["model"]: set(b["tiers"][0]) for b in counted if b["tiers"]}
    rows = []
    for r in results:
        label = labels[r["model"]]
        places = [(i, len(b["tiers"])) for b in counted for i, t in enumerate(b["tiers"], 1) if label in t]
        pos = [p for p, _ in places]
        rows.append({
            "label": label, "model": r["model"], "perspective": (r.get("perspective") or {}).get("name"), "positions": pos,
            "average_rank": round(sum(pos) / len(pos), 2) if pos else None,
            "best_rank": min(pos) if pos else None, "worst_rank": max(pos) if pos else None,
            "first_place_votes": sum(1 for p, n in places if p == 1), "last_place_votes": sum(1 for p, n in places if p == n and n > 1),
            "eligible_ballots": len(pos),
        })
    # Unanimous: every ballot that could choose it put it alone in first place
    winners = [r["label"] for r in rows if r["eligible_ballots"] > 1 and all(
        t == {r["label"]} for m, t in top.items() if r["label"] in {x for b in counted if b["model"] == m for tier in b["tiers"] for x in tier})]
    return {
        "evaluations": len(counted), "sufficient": votes["sufficient"],
        "top_choice_split": votes["sufficient"] and not winners,
        "unanimous_top": winners[0] if votes["sufficient"] and len(winners) == 1 else None, "responses": rows,
    }
