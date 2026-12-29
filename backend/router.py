"""Decides what a question needs when the owner leaves the mode on Automatic.

Plain rules over the wording: free, instant and predictable, and shown with the
reason before anything is spent. A mode the owner picks by hand is never
overridden. Rules are in order; the first that fits wins.
"""

import re
from typing import Any, Dict, List, Optional

from .config import base_model
from .intelligence import assess

_RESEARCH = re.compile(
    r"\b(research|investigate|look into|dig into|find (?:sources|evidence|out)|fact[- ]?check|verify (?:whether|that|if)"
    r"|cite sources|with sources|overlooked)\b", re.I)
_CURRENT = re.compile(
    r"\b(latest|currently|current (?:price|pricing|rate|rates|law|rules|version|status)|as of (?:today|now)|today'?s|"
    r"this (?:week|month|year)|recent(?:ly)?|news|up[- ]to[- ]date)\b", re.I)
_COUNCIL = re.compile(r"\b(full council|whole council|convene|entire council|council'?s (?:view|opinion|advice)|deliberate)\b", re.I)
_EXTENDED = re.compile(r"\b(rebut\w*|reconsider\w*|cross[- ]examin\w*|debate (?:this|it)|extended (?:council|deliberation))\b", re.I)
_COMPARE = re.compile(
    r"\b(compare (?:the )?(?:models|answers)|(?:all|each|every) (?:of the )?models?|independent (?:answers|opinions)"
    r"|separate(?:ly)? (?:answers|opinions)|second opinions?)\b", re.I)
_BRAINSTORM = re.compile(
    r"\b(brainstorm\w*|wild ideas|ideas (?:for|about|on)|come up with (?:some )?(?:ideas|names|concepts)|without criticizing"
    r"|without criticising)\b", re.I)
_CHALLENGE = re.compile(
    r"\b(challenge|devil'?s advocate|oppos(?:e|ing) argument|strongest (?:opposing |counter-?)?(?:argument|case) against"
    r"|counter-?arguments?|poke holes|argue against|what'?s wrong with|stress[- ]test)\b", re.I)
_ENGINEERING = re.compile(
    r"\b(code|software|architect\w*|api|database|deploy\w*|server|bug|framework|library|integration|backend|frontend"
    r"|app|technical|refactor\w*|schema|infrastructure|algorithm)\b", re.I)
_PERSPECTIVE = re.compile(r"\b(?:from|through|take)\s+(?:the|a|an|our)\s+([\w /&-]{3,40}?)(?:'s|s'|’s)?\s+"
                          r"(?:perspective|point of view|viewpoint|standpoint|side|eyes|lens)\b", re.I)
_PROFILES = [
    (re.compile(r"\b(maximum (?:intelligence|effort|reasoning)|think as hard as)\b", re.I), "maximum"),
    (re.compile(r"\b(high intelligence|think (?:very )?(?:hard|deeply)|thorough(?:ly)?|rigorous(?:ly)?)\b", re.I), "high"),
    (re.compile(r"\b(balanced intelligence)\b", re.I), "balanced"),
    (re.compile(r"\b(quick(?:ly)? answer|briefly|economy|cheap(?:ly|est)?(?: as possible)? answer)\b", re.I), "economy"),
]
# Everyday names -> what must appear in the model ID
_NICKNAMES = {
    "gemini": "gemini", "neon": "neon", "google": "google/", "claude": "claude", "opus": "opus", "sonnet": "sonnet",
    "anthropic": "anthropic/", "gpt": "gpt", "chatgpt": "gpt", "astra": "astra", "openai": "openai/", "grok": "grok",
}
_ADDRESS = re.compile(r"\b(?:ask|have|get|let|want|use|tell|need)\s+(?:only\s+|just\s+)?(\w+)\b", re.I)

CHALLENGE_ROLE = "devils-advocate"


def named_model(question: str, known: List[str]) -> Optional[str]:
    """A model the owner addresses by name ("ask Opus ..."), among the models in use here."""
    for m in _ADDRESS.finditer(question):
        part = _NICKNAMES.get(m[1].lower())
        if part:
            return next((base_model(k) for k in known if part in k.lower()), None)
    return None


def named_role(question: str, perspectives: List[Dict[str, Any]]) -> Optional[str]:
    """Role in the library matching "from the driver's perspective"."""
    m = _PERSPECTIVE.search(question)
    if not m:
        return None
    words = {w.rstrip("s") for w in re.findall(r"[a-z]+", m[1].lower())}
    best = max(perspectives, default=None, key=lambda p: len(words & _name_words(p)))
    return best["id"] if best and words & _name_words(best) else None


def _name_words(p: Dict[str, Any]) -> set:
    return {w.rstrip("s") for w in re.findall(r"[a-z]+", p["name"].lower())} - {"advocate", "and", "advisor", "analyst"}


def route(question: str, config: Dict[str, Any], specialists: Dict[str, str],
          perspectives: List[Dict[str, Any]]) -> Dict[str, Any]:
    """{'mode', 'model', 'role', 'research', 'profile', 'reason'} for an automatic question."""
    known = [*specialists.values(), *config["council_models"], config["chairman_model"]]
    model, role = named_model(question, known), named_role(question, perspectives)
    profile = next((p for pattern, p in _PROFILES if pattern.search(question)), None)
    plan = {"model": model, "role": role, "research": "none", "profile": profile}
    wants_research = bool(_RESEARCH.search(question))

    def pick(mode: str, reason: str, **more: Any) -> Dict[str, Any]:
        return {**plan, "mode": mode, "reason": reason, **more}

    if _EXTENDED.search(question):
        return pick("extended", "You asked for rebuttal or reconsideration.", model=None, role=None)
    if _COUNCIL.search(question):
        return pick("council", "You asked for the council.", model=None, role=None,
                    research="brief" if wants_research else "none")
    if _COMPARE.search(question):
        return pick("comparison", "You asked for several independent answers.", model=None, role=None)
    if _BRAINSTORM.search(question):
        return pick("single" if model else "brainstorm", "You asked for ideas.")
    if _CHALLENGE.search(question):
        return pick("single", "You asked for a critical challenge.", role=role or CHALLENGE_ROLE,
                    model=model or specialists["strategy"])
    if wants_research:
        return pick("research", "You asked for research.", research="independent", role=None)
    if model:
        return pick("single", "You asked for this model by name.")

    current = bool(_CURRENT.search(question))
    research = "brief" if current else "none"
    note = " It depends on current information, so the web is searched first." if current else ""
    scores = assess(question)
    if role is None and (sum(scores.values()) >= 5 or scores["financial"] + scores["strategic"] >= 4):
        return pick("council", "Consequential and complex enough to benefit from independent answers and peer review."
                    + note, research=research)
    field = "engineering" if _ENGINEERING.search(question) else "strategy"
    return pick("single", f"A single {'engineering' if field == 'engineering' else 'general'} opinion should be enough." + note,
                model=specialists[field], research=research)
