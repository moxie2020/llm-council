"""What an assignment may use.

Money, reasoning effort, room to write, reading, lookups and time are separate
things. A limit on one isn't turned into a limit on another; the only link is
that every paid step must fit the money approved, which spending.py enforces.

- Resource profile: how much money may be used (this module).
- Intelligence profile: how hard the models think (intelligence.py).
- Mode: which steps run. Depth: how much may be looked up (TIERS below).

The amounts are authority, not targets. What a run doesn't need is returned.
"""

from typing import Any, Dict, List, Optional, Tuple

from .intelligence import stakes

PROFILES = ("economy", "balanced", "deep", "exceptional")
ORDINARY = PROFILES[:2]  # chosen automatically, these don't ask for more than runs without a confirmation if that is enough

PROFILE_INFO = {
    "economy": ("Economy", "Routine questions and inexpensive consultation."),
    "balanced": ("Balanced", "Ordinary research and independent evaluation."),
    "deep": ("Deep", "Comprehensive research and deliberation."),
    "exceptional": ("Exceptional", "Major strategic, legal, technical or financial investigations."),
}

DEFAULT_AMOUNTS = {"economy": 1.0, "balanced": 5.0, "deep": 15.0, "exceptional": 25.0}

# Most a single one-time approval can cover: a guard against a slip of the finger, not a budget
EXCEPTION_CEILING_USD = 100.0

# How much one investigator may look up. steps: turns with lookups; evidence: tokens of source text
# it may read; searches: web searches; common: evidence gathered for everyone; shared: what members
# found themselves, passed on to evaluators and the chairman; usual: turns such a job normally takes
TIERS = {
    "quick": {"steps": 8, "evidence": 30_000, "searches": 5, "common": 10_000, "shared": 8_000, "usual": 2},
    "standard": {"steps": 20, "evidence": 90_000, "searches": 15, "common": 24_000, "shared": 16_000, "usual": 6},
    "deep": {"steps": 40, "evidence": 200_000, "searches": 40, "common": 60_000, "shared": 40_000, "usual": 15},
}
TIER_ORDER = ["quick", "standard", "deep"]

STEP_TOKENS = 12_000     # most source text returned in one step
TOOLS_TOKENS = 3_200     # the tool descriptions, sent with every step
STEP_GROWTH = 6_500      # what an ordinary step adds to the conversation

APPROACHES = ("economical", "hybrid", "independent")
APPROACH_INFO = {
    "economical": ("Economical", "One model investigates; the others work from its findings."),
    "hybrid": ("Hybrid", "One model gathers sources. Everyone gets the sources without its conclusions, and can look further."),
    "independent": ("Fully independent", "Every model investigates by itself. Nothing is shared until all have answered."),
}


def member_tier(approach: Optional[str], tier: Optional[str]) -> Optional[str]:
    """How deep members look for themselves. With a common set of sources there is less left to find."""
    if not tier or approach == "economical":
        return None
    return TIER_ORDER[max(0, TIER_ORDER.index(tier) - 1)] if approach == "hybrid" else tier


def suggest_approach(scores: Dict[str, int], several: bool, tier: Optional[str], web: bool) -> Tuple[Optional[str], str]:
    """(approach, reason) for a question that needs evidence. One model alone simply investigates for itself."""
    if not (tier or web):
        return None, ""
    if not several:
        return "independent", "One model answers, so it does its own research."
    total, at_stake = sum(scores.values()), stakes(scores)
    if total >= 8 and at_stake >= 3:
        return "independent", "Consequential and uncertain: separate research lowers the risk that everyone shares one blind spot."
    if tier in ("standard", "deep") or total >= 4:
        return "hybrid", "Substantial: one model gathers the sources, and each member judges them and can look further."
    if web:
        return "economical", "Routine: what one model looks up is enough for everyone."
    return "independent", "A few quick lookups by each member are enough."


def cheaper_approaches(approach: Optional[str]) -> List[str]:
    """Less independent ways to gather evidence that cost less, best first."""
    return {"independent": ["hybrid", "economical"], "hybrid": ["economical"]}.get(approach or "", [])


def suggest_profile(scores: Dict[str, int], mode: str, approach: Optional[str], tier: Optional[str]) -> Tuple[str, str]:
    """(resource profile, reason): how much money this assignment may reasonably need."""
    total, at_stake = sum(scores.values()), stakes(scores)
    several = mode not in ("single", "research")
    if total >= 10 and at_stake >= 5 and several and approach:
        return "exceptional", "A major decision with a lot at stake and much to investigate."
    if tier == "deep" or (approach == "independent" and several and tier != "quick") or (total >= 8 and at_stake >= 3):
        return "deep", "It needs a broad investigation or concerns a consequential decision."
    if several or approach in ("economical", "hybrid") or tier or total >= 4:
        return "balanced", "It needs several opinions or some research."
    return "economy", "A single answer should be enough."


def covering(profile: str, needed_usd: float, amounts: Dict[str, float]) -> str:
    """The smallest profile, from this one up, whose amount covers what is needed (or the largest)."""
    larger = PROFILES[PROFILES.index(profile):]
    return next((p for p in larger if amounts[p] + 1e-9 >= needed_usd), larger[-1])


def lookup_statement(tier: str, web: bool) -> str:
    """
    What an investigator is told about its means: real limits, once, as limits.
    Counting down turns would make a model rush; not mentioning them makes it guess.
    """
    t = TIERS[tier]
    parts = [f"up to about {t['steps']} rounds of lookups, several at once if you like",
             f"about {round(t['evidence'] * 0.75, -3):,.0f} words of source text"]
    if web:
        parts.append(f"{t['searches']} web searches")
    return ("What you have for this: " + ", ".join(parts) + ", and room for as long an answer as the question needs. These are limits, not "
            "targets: use what the question deserves, and stop when more would not change your answer. You will be told if a limit is reached.")


def describe(amounts: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The profiles for the settings and cost screens."""
    return [{"id": p, "name": PROFILE_INFO[p][0], "about": PROFILE_INFO[p][1], "usd": amounts[p]} for p in PROFILES]
