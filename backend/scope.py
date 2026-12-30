"""How much material a question needs: size of the project context and depth of investigation.

Plain rules over the wording and the sources available. The result is shown
before anything is spent and is reduced, visibly, when it doesn't fit the
owner's spending limits.
"""

import re
from typing import Any, Dict, List, Optional, Tuple

from .intelligence import assess
from .models_catalog import get_model

MIN_CHARS = 12_000
BROAD_CHARS = 72_000

_BROAD = re.compile(r"\b(entire|whole|full(?! council)|all (?:of )?(?:our|the|my|previous|past|earlier)|every|complete(?:ly)?|comprehensive(?:ly)?|"
                    r"history|chronolog\w*|timeline|over time|across (?:our|the|all))\b", re.I)
_REPO = re.compile(r"\b(repo(?:s|sitor(?:y|ies))?|codebase|source code|our code|the code|pull requests?|commits?|branch(?:es)?|implementation)\b", re.I)
_ARCHIVE = re.compile(r"\b(archives?|documents?|files?|(?:previous|past|earlier|prior) (?:decisions?|discussions?|conversations?|investigations?|work)"
                      r"|decision (?:history|records?)|contradict\w*|what (?:did|have) we)\b", re.I)
_EXAMINE = re.compile(r"\b(investigat\w*|audit\w*|review\w*|examin\w*|inspect\w*|evaluat\w*|assess\w*|analy[sz]e\w*|trace|find (?:where|out|every|all)"
                      r"|check (?:whether|if|that|against)|compare\w*)\b", re.I)
_ENGINEERING = re.compile(r"\b(code|bug|refactor\w*|architect\w*|api|schema|module|function|endpoint|dependenc\w*|deploy\w*|test(?:s|ing)?)\b", re.I)


def context_chars(question: str, models: List[str], generous: bool = False) -> Tuple[int, str]:
    """(characters of project material to aim for, reason). `generous`: the owner allows a large budget for this question."""
    total = sum(assess(question).values())
    if _BROAD.search(question) and (_ARCHIVE.search(question) or _EXAMINE.search(question) or total >= 3):
        want, why = BROAD_CHARS, "the question is broad"
    elif total >= 5 or _ARCHIVE.search(question) and _EXAMINE.search(question):
        want, why = 40_000, "the question is demanding or concerns earlier material"
    elif total >= 3:
        want, why = 24_000, "the question is moderately demanding"
    else:
        want, why = MIN_CHARS, "the question is narrow"
    if generous:
        want, why = want * 2, f"{why}, and its resource profile leaves room for more"
    # At most a quarter of the smallest context among the models that read it (about 3 characters a token)
    room = min(((get_model(m) or {}).get("context_length") or 128_000 for m in models), default=128_000) * 3 // 4
    return (want, why) if room >= want else (max(2_000, room), "limited by the smallest model's context size")


def investigation(question: str, project: Optional[Dict[str, Any]], documents: int, web: bool = False) -> Tuple[Optional[str], str]:
    """
    (tier or None, reason): how deep to look for an answer when that is left to
    the council. `project`: whose own sources may be used; `web`: whether the
    question needs the web.
    """
    total = sum(assess(question).values())
    repos = bool(((project or {}).get("connections") or {}).get("github"))
    if project and (repos or documents):
        about_repo, about_archive = repos and _REPO.search(question), _ARCHIVE.search(question)
        if (about_repo or about_archive) and _EXAMINE.search(question):
            return ("deep", "You asked for a broad examination of your sources.") if _BROAD.search(question) else (
                "standard", "The question asks to examine your sources.")
        if not web:
            if repos and (about_repo or _ENGINEERING.search(question)):
                return "quick", "The question concerns software and a repository is connected."
            if about_archive or total >= 6:
                return "quick", "Your project material may hold relevant evidence."
    if web:
        if _BROAD.search(question) and total >= 4:
            return "deep", "It asks for a broad picture that depends on outside information."
        return ("standard", "A demanding question that depends on outside information.") if total >= 4 else (
            "quick", "It depends on outside or current information.")
    return None, "The question can be answered from the material already found." if project else "Nothing suggests that it needs to be looked up."
