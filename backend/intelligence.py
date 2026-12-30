"""Reasoning effort and intelligence profiles.

A *profile* says how hard the models should think; the *operating mode* says
which steps run. They are independent: one model at maximum, or a full council
at balanced.

Effort for each member is decided by the first of these that has an opinion:

1. this question: effort chosen for the model, then the profile chosen
2. the project:   effort for the model, then its profile
3. the council:   effort for the model, then its profile
4. nothing set -> no reasoning setting is sent (the model's own default)

A level a model doesn't offer is mapped to the nearest level it does offer and
the mapping is always reported (``note``); it is never changed silently.
"""

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import models_catalog
from .config import base_model
from .models_catalog import EFFORT_ORDER

PROFILES = ("economy", "balanced", "high", "maximum")

PROFILE_INFO = {
    "economy": ("Economy", "Low reasoning effort. For simple tasks at the lowest cost."),
    "balanced": ("Balanced", "Medium reasoning effort. A compromise between quality, speed and cost."),
    "high": ("High intelligence", "High reasoning effort. Thorough analysis; slower and dearer."),
    "maximum": ("Maximum intelligence",
                "The highest effort each model offers. Can take many minutes and cost several times as much."),
}

_PROFILE_EFFORT = {"economy": "low", "balanced": "medium", "high": "high", "maximum": "max"}

# Used only when the live catalog doesn't list a model's levels.
# Collected from provider and OpenRouter pages on 2026-12-28.
KNOWN_EFFORTS = {
    "google/gemini-4-neon": ["low", "medium", "high", "xhigh"],
    "anthropic/claude-opus-5.6": ["low", "medium", "high", "xhigh", "max"],
    "openai/gpt-6.3-astra": ["low", "medium", "high", "xhigh", "max"],
}
GENERIC_EFFORTS = ["low", "medium", "high"]

# Key in a reasoning map for the chairman's own calls, when they should differ
# from what the same model uses as an ordinary member
CHAIRMAN_KEY = "chairman"


def supported_efforts(model: str) -> Tuple[List[str], str]:
    """(levels weakest first, where that comes from: catalog | known | assumed | none)."""
    model_id = base_model(model)
    entry = models_catalog.get_model(model_id)
    if entry and entry.get("efforts") is not None:
        return entry["efforts"], "catalog"
    if entry and not entry["supports_reasoning"]:
        return [], "none"
    if model_id in KNOWN_EFFORTS:
        return KNOWN_EFFORTS[model_id], "known"
    return GENERIC_EFFORTS, "assumed"


def fit(model: str, requested: str) -> Tuple[Optional[str], Optional[str]]:
    """(level to send, note if it differs from what was asked)."""
    levels, _source = supported_efforts(model)
    name = base_model(model)
    if not levels:
        return None, f"{name} has no adjustable reasoning effort, so none is sent."
    if requested in levels:
        return requested, None
    want = EFFORT_ORDER.index(requested)
    below = [e for e in levels if EFFORT_ORDER.index(e) <= want]
    chosen = below[-1] if below else levels[0]
    kind = "highest" if below else "lowest"
    return chosen, f"{name} does not offer “{requested}”; “{chosen}” is its {kind} available level and is used instead."


def _choice(key: str, layer: Optional[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    """(requested effort, 'model' | profile name) from one layer of settings."""
    if not layer:
        return None
    efforts = layer.get("efforts") or {}
    for k in (key, base_model(key)):
        if efforts.get(k):
            return efforts[k], "model"
    profile = layer.get("profile")
    if profile in _PROFILE_EFFORT:
        return _PROFILE_EFFORT[profile], profile
    return None


def resolve(key: str, model: str, layers: Iterable[Tuple[str, Optional[Dict[str, Any]]]]) -> Dict[str, Any]:
    """
    Decide the effort for one member. ``layers`` are (name, {"efforts", "profile"})
    from most to least specific. ``key`` is the member, or "chairman".
    """
    for name, layer in layers:
        found = _choice(key, layer)
        if found is None and key == CHAIRMAN_KEY:
            found = _choice(model, layer)
        if found is None:
            continue
        requested, how = found
        effort, note = fit(model, requested)
        if how == "maximum" and effort and note:
            note = f"{base_model(model)}: maximum is “{effort}”, the highest level it offers."
        return {"model": base_model(model), "requested": requested, "effort": effort, "note": note,
                "source": f"{name} setting" if how == "model" else f"{name} profile: {PROFILE_INFO[how][0]}"}
    return {"model": base_model(model), "requested": None, "effort": None, "note": None,
            "source": "model default (no reasoning setting sent)"}


def resolve_all(members: List[str], chairman: Optional[str], layers) -> Dict[str, Dict[str, Any]]:
    out = {m: resolve(m, m, layers) for m in members}
    if chairman:
        out[CHAIRMAN_KEY] = resolve(CHAIRMAN_KEY, chairman, layers)
    return out


def efforts_of(resolved: Dict[str, Dict[str, Any]]) -> Dict[str, str]:
    """{member or "chairman": effort} for those with an effort to send."""
    return {k: r["effort"] for k, r in resolved.items() if r["effort"]}


def params_of(efforts: Dict[str, str]) -> Dict[str, Dict[str, Any]]:
    """OpenRouter `reasoning` parameter per member."""
    return {k: {"effort": e} for k, e in efforts.items() if e in EFFORT_ORDER}


# Long reasoning takes minutes; a timeout is still billed, so allow for it.
TIMEOUTS = {"high": 420.0, "xhigh": 900.0, "max": 1500.0}


def timeout_for(effort: Optional[str], searches: int = 0) -> float:
    return TIMEOUTS.get(effort or "", 240.0) + 60.0 * searches


# --- Automatic selection --------------------------------------------------------

_SIGNALS = {
    "complexity": [
        r"\barchitect", r"\btrade-?offs?\b", r"\bintegrat", r"\bmigrat", r"\bdesign\b", r"\bcompare\b",
        r"\banaly[sz]", r"\bscal(e|ing|ab)", r"\bdependenc", r"\bmulti", r"\broadmap\b", r"\bstep[- ]by[- ]step\b",
        r"\bsecurity\b", r"\boptimi[sz]", r"\bplan\b",
    ],
    "uncertainty": [
        r"\bshould (we|i)\b", r"\bwhat if\b", r"\brisk", r"\buncertain", r"\bforecast", r"\bpredict", r"\blikely\b",
        r"\bfuture\b", r"\bassum", r"\bviab", r"\bfeasib", r"\bbest (way|option|approach)\b", r"\bworth\b",
        r"\bif (we|i)('re| are| am)? wrong\b", r"\bis it (legal|safe|wise|realistic|possible)\b", r"\b(un|not )(clear|sure)\b", r"\bconsequence",
    ],
    "financial": [
        r"[$£€]\s?\d+([,.]?\d{3})+|[$£€]\s?\d+(\.\d+)?\s?(k|m|bn|thousand|million|billion)\b", r"\b\d+(\.\d+)?\s?(k|m|bn|million|billion)\b", r"\binvest", r"\bbudget", r"\bpric(e|es|ed|ing)\b", r"\bcosts?\b",
        r"\brevenue", r"\bprofit", r"\bmargin", r"\bfund(ing|rais)", r"\b(loan|debt|equity|valuation)\b", r"\bcash ?flow",
        r"\bpay(roll|out)?\b|\bwages?\b|\bsalar", r"\b(commissions?|fares?|fees?|rent|lease|landlord|discounts?)\b",
    ],
    "strategic": [
        r"\bstrateg", r"\bcompetit", r"\bexpan(d|sion)", r"\bacqui(re|ring|sition)", r"\bpartner", r"\blaunch",
        r"\bbusiness model", r"\bhire\b|\bhiring\b|\blay ?offs?\b", r"\blong[- ]term", r"\bmarkets?\b", r"\bfranchis",
        r"\bmerg(e|er|ing)\b", r"\bpilot\b", r"\b(national|nationwide|industry|worldwide)\b", r"\b(co-?founders?|investors?|shareholders?)\b",
        # Commitments that are hard to take back, in plain words
        r"\b(buy(ing)?|purchas(e|ing)|order(ing)?|leas(e|ing)|open(ing)?|mov(e|ing)|relocat(e|ing)|switch(ing)?|outsourc(e|ing)|stop(ping)?|start(ing)?"
        r"|build(ing)?|replac(e|ing)|drop(ping)?|clos(e|ing)|add(ing)?|enter(ing)?|leav(e|ing)|serv(e|ing))\b[^.?!]{0,40}"
        r"\b(vans?|vehicles?|cars?|bus(es)?|trucks?|fleet|depots?|branch(es)?|locations?|offices?|headquarters|warehouses?|garages?|stores?|our own app"
        r"|platforms?|dispatch\w*|night shifts?|services?|routes?|cit(y|ies)|regions?|airports?|suppliers?|insurers?|staffing)\b",
        r"\bgrow(ing)? (our|my|the) \w+|\bgrowth\b", r"\b(owner-operators?|(sub)?contractors?|freelancers?|employees?)\b", r"\b(rebrand|rename|chang(e|ing) (our|the company'?s?|my company'?s?) name)",
    ],
    "legal": [
        r"\b(il)?legal", r"\blaws?\b(?! of)|\b(un)?lawful", r"\bregulat", r"\blicen[cs]", r"\bcomplian", r"\bliab", r"\bcontract|\bagreement\b",
        r"\blawsuit|\bsued?\b|\blitigat", r"\bpermits?\b", r"\btax(es|ation)?\b", r"\binsur", r"\bpenalt|\bfine[ds]\b", r"\b(mis)?classif",
        r"\bsafety\b", r"\bprivacy\b|\bgdpr\b|\bccpa\b", r"\bpatent|\btrademark|\bintellectual property\b",
    ],
}
# One of these alone makes a decision hard to undo, however briefly it is asked
_MAJOR = re.compile(
    r"\b(acqui(re|ring|sition)|merg(e|er|ing)|bankrupt\w*|insolven\w*|lawsuits?|sued?|litigation|misclassif\w*|lay ?offs?|raise (money|funding|capital)"
    r"|(sell|close|shut(ting)? down|wind down|leave|exit) (the|our|my|an?|this) (\w+ ){0,2}(company|business|branch|office|depot|division|market|city|location)"
    r"|co-?founders?|equity|shareholders?|dilut\w*|exclusiv\w*|non-?compete|personal guarantee"
    r"|(fire|dismiss|let go of|terminate) (\w+ ){0,3}(manager|employee|driver|staff|partner|director|worker|him|her|them)s?|(quit|leave) my (day )?job"
    r"|accident|injur(y|ies|ed)|killed|died|fatal\w*|assault\w*|harass\w*|discriminat\w*|data breach"
    r"|hit (a|an|my|our|someone)\b.{0,20}\b(pedestrian|cyclist|person|child|car|passenger))\b")
_ENGLISH = re.compile(r"\b(the|an?|is|are|do|does|did|what|how|why|when|where|which|who|should|can|could|would|will|we|i|you|our|my|your|to|of|for|in|on"
                      r"|and|or|with|it|this|that|be|have|has|me|us|from|at|by|if|not|as)\b", re.I)
_OTHER = re.compile(r"\b(el|la|los|las|del?|que|por|para|con|una?|nos|le|les|des|est|une|pour|avec|nous|vous|der|die|das|den|und|wir|ich|ist|sind|nicht"
                    r"|für|oder|ein|eine|het|een|van|voor|niet|ik|wij|onze|os|uma?|não|com|il|gli|che|per|sono|och|att|som|är|jest|nie|czy)\b|[^\W\d_a-z]", re.I)


def is_english(text: str) -> bool:
    """Whether the word lists of this module and of router.py say anything about a text. Too short to tell counts as English."""
    letters = re.findall(r"[^\W\d_]", text[:4000])
    foreign = sum(1 for c in letters if ord(c) > 0x24F)  # another script altogether
    if foreign > 0.3 * len(letters):
        return False
    words = [w for w in re.findall(r"[^\W\d_]+", text[:4000])]
    known, other = (sum(1 for w in words if p.fullmatch(w)) for p in (_ENGLISH, _OTHER))
    return len(words) < 4 or other < 2 or known >= other


def assess(question: str) -> Dict[str, int]:
    """
    Rough 0-3 scores for how demanding a question is, from its wording alone.
    Free and predictable; it is a heuristic, which is why the result is always
    shown with its reasons and can be overridden.
    """
    text = question.lower()
    scores = {name: min(3, sum(1 for p in patterns if re.search(p, text))) for name, patterns in _SIGNALS.items()}
    words = len(text.split())
    if words > 60 or text.count("?") > 2:
        scores["complexity"] = min(3, scores["complexity"] + 1)
    if words > 250:
        scores["complexity"] = 3
    if _MAJOR.search(text):
        scores["strategic"] = 3
    return scores


def stakes(scores: Dict[str, int]) -> int:
    """How much hangs on the answer, 0-9."""
    return scores["financial"] + scores["strategic"] + scores["legal"]


def suggest_profile(scores: Dict[str, int]) -> Tuple[str, str]:
    """(profile, one-sentence reason) for an assessed question."""
    total = sum(scores.values())
    raised = [name for name, v in scores.items() if v]
    why = f"signals: {', '.join(raised)}" if raised else "a simple question with no sign of high stakes"
    if total >= 8 and stakes(scores) >= 4:
        return "maximum", f"Demanding and high-stakes ({why})."
    if total >= 4:
        return "high", f"Complex or consequential ({why})."
    if total >= 2:
        return "balanced", f"Moderately demanding ({why})."
    return "economy", f"Low demands ({why})."


def cheaper_profiles(profile: str) -> List[str]:
    """This profile and every cheaper one, dearest first."""
    return list(reversed(PROFILES[: PROFILES.index(profile) + 1]))


def describe_models(models: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """Supported levels per model, for the settings screens."""
    out = {}
    for m in models:
        levels, source = supported_efforts(m)
        out[base_model(m)] = {"efforts": levels, "source": source}
    return out
