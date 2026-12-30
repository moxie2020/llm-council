"""Decides what a question needs when the owner leaves the mode on Automatic.

Plain rules over the wording: free, instant and predictable, and shown with the
reason before anything is spent. A mode the owner picks by hand is never
overridden. Rules are in order; the first that fits wins.
"""

import re
from typing import Any, Dict, List, Optional

from .config import base_model
from .intelligence import assess, is_english, stakes

_RESEARCH = re.compile(
    r"\b(research|investigate|look into|dig into|find (?:sources|evidence|out)|fact[- ]?check|verify (?:whether|that|if)"
    r"|cite sources|with sources|overlooked)\b", re.I)
# "Investigate our entire repository": the owner's own material, not the web
_OWN_SOURCES = re.compile(
    r"\b(?:our|my|the|this)\s+(?:\w+\s+){0,2}(?:repo(?:sitor(?:y|ies)|s)?|codebase|source code|code|archives?|documents?|files|project|decisions?"
    r"|(?:previous|past|earlier) \w+)\b|\b(?:previous|past|earlier|prior) (?:decisions?|discussions?|investigations?)\b", re.I)
_EXAMINE = re.compile(r"\b(investigate|audit|review|examine|inspect|evaluate|assess|analy[sz]e|look (?:into|through)|dig into|check)\b", re.I)
_ALTERNATIVES = re.compile(r"\b(?:compare|weigh|evaluate|rank)\b[^.?!]{0,60}\b(?:alternatives?|options?|approaches|proposals?)\b", re.I)
_OVERLOOKED = re.compile(r"\b(?:opportunit(?:y|ies)|ideas?|possibilit(?:y|ies))\b[^.?!]{0,50}\b(?:overlook\w*|miss(?:ed|ing)|nobody|no one)\b"
                         r"|\boverlook\w*\b[^.?!]{0,40}\bopportunit(?:y|ies)\b", re.I)
_CURRENT = re.compile(
    r"\b(latest|currently|current (?:price|pricing|rate|rates|law|rules|version|status)|as of (?:today|now)|today'?s|"
    r"this (?:week|month|year)|recent(?:ly)?|news|up[- ]to[- ]date)\b", re.I)
# Rules, prices and what others do change, and models remember them from some time ago
_OUTSIDE = re.compile(
    r"\b(?:laws?\b(?! of)|legal(?:ly)?\b|illegal\b|sued?\b|lawsuits?\b|overtime\b|regulat\w*|licen[cs]\w*|permits?\b|statut\w*|tax(?:es|ation)?\b|competitors?\b"
    r"|market (?:size|share|rates?|prices?)\b|how much (?:is|are|does|do)\b[^.?!]{1,80}\b(?:cost|charge|pay)"
    r"|(?:costs?|price[sd]?|rates?|open|available|worth|weather)\b[^.?!]{0,60}\b(?:today|now|at the moment)\b"
    r"|(?:must|do) (?:we|i) (?:have to )?(?:keep|retain|report|register|file)\b|(?:are|am) (?:we|i) (?:required|obliged|allowed)\b|mandatory\b"
    r"|medications?\b|medicines?\b|dosages?\b|side effects?\b|symptoms?\b|vaccin\w*"
    r"|(?:compare|choos\w+|pick|switch|which|best|better)\b[^.?!]{0,60}\b(?:providers?|vendors?|suppliers?|software|platforms?|insurers?|banks?)\b)", re.I)
_AGENCY = re.compile(r"\b(?:FMCSA|DOT|OSHA|IRS|FTC|FCC|FDA|EPA|NHTSA|TSA|FAA|DMV|TNC|ADA|HIPAA|HMRC|SEC (?:rules?|filings?))\b")
# Questions of fact about places, people, companies and prices. Models remember an old answer, or none, and give it all the same
_FACTUAL = re.compile(
    r"(?:^|[.?!:,\n]\s*|\b(?:and|but|also|know|tell me|give me|wonder)\s+)(?:who|whose|when|where|what|which|how (?:much|many|long|far|often|big|old)|is|are|was|were"
    r"|does|do|did|has|have|the)(?:['’]?s)?\b(?!\s+(?:should|could|can|would|shall|might) (?:we|i|you)\b)([^.?!\n]*)", re.I)
_NAMED = re.compile(r"\b(?:(?!(?:English|Spanish|French|German|Portuguese|Italian|Creole|Python|Java|JavaScript|Excel|Word)\b)[A-Z][a-z]{2,}|U\.?S\.?A?\b|UK\b|EU\b|NYC\b)")
_ABOUT_NAMED = re.compile(r"(?:^|[.?!:,\n]\s*|\b(?:and|but|also|please)\s+)(?i:how|why|tell me about|compare|describe|and)\b"
                          r"(?!\s+(?i:do|can|should|could|would|might) (?i:i|we|you)\b)[^.?!\n]*?" + _NAMED.pattern)
_CHANGES = re.compile(
    r"\b(?:owns|founded|fees?|pric(?:es?|ing)|rates?|fares?|tolls?|wages?|salar(?:y|ies)|commissions?|premiums?|tariffs?|costs?|charges?|pay|rents?|insurance|diesel|gasoline"
    r"|mayor|governor|president|senator|c[ef]o|chair(?:man|woman|person)|minister|commissioner|director|sheriff|population|inflation|unemployment"
    r"|(?:opening|business|office) hours|phone number|e-?mail address|address|website|nearest|closest|weather|forecast|holiday|election|timetable|traffic"
    r"|today|tonight|tomorrow|yesterday|right now|these days|nowadays|(?:last|next|this) (?:night|week(?:end)?|month|quarter|year|spring|summer|fall|autumn|winter))\b", re.I)
_DEFINITION = re.compile(r"\b(?:difference between|mean(?:s|ing)?|definition|stands? for|formula|what(?:['’]?s| is| are) (?:an? )?(?:\w+ ){1,3}\w+\s*$)", re.I)
# What the owner did, agreed or has: only the owner's own records know
_OWN_PAST = re.compile(r"\b(?:did|have|had|were) (?:we|i)\b|\bdo (?:we|i) (?:have|pay|own|use|know)\b(?! to\b)"
                       r"|\b(?:we|i) (?:decided|agreed|signed|said|discussed|promised|paid|bought)\b", re.I)
_OURS = re.compile(r"\b(?:our|my)\b(?![^.?!]*\b(?:compar\w*|compet\w*|market|than|versus|vs|industry|others?)\b)", re.I)
_OWN_FIGURES = re.compile(r"\b(?:our|my)\b|\b(?:this|these|those)\b(?! (?:days|morning|evening|week|weekend|month|quarter|year|spring|summer|fall|autumn|winter)\b)|\b(?:do|did|are|were|have|had|am|was|should|could|can|would|shall|might|will|may) (?:we|i)\b"
                          r"|\bis it (?:better|worth|smart|wise|good|a good|ok(?:ay)?|normal|right|wrong|fair)\b", re.I)
_PLACE = re.compile(r"\b(?:in|at|near|around|across|into|outside) (?:the )?(?!(?:January|February|March|April|May|June|July|August|September|October|November"
                    r"|December|English|Spanish|French|German|Portuguese|Italian|Creole|Python|Java|Excel|Word)\b)[A-Z][a-z]{2,}")
_WRITING = re.compile(r"^\W*(?:please\s+|(?:can|could|would) you\s+(?:please\s+)?)?(?:re-?)?(?:write|word|phrase|translate|draft|summari[sz]e|proofread|shorten|compose"
                      r"|polish|paraphrase|rephrase|reply|correct|fix|move|format|edit|improve|convert|make (?:this|it)|turn (?:this|it)"
                      r"|(?:give me |any )?feedback on|is this (?:sentence|text|paragraph))\b", re.I)
_DECISION = re.compile(r"\b(?:should|shall|can|may|could) (?:we|i)\b|\bis it (?:legal|safe|wise|worth|realistic)\b|\bdo we (?:need|have) to\b"
                       r"|\b(?:decide|recommend|evaluate|assess)\b", re.I)
# The owner is choosing, not just asking
_CHOICE = re.compile(r"\b(?:should|shall) (?:we|i)\b|\bis it (?:a good idea|wise|smart|better|worth)\b|\b(?:would|are) (?:we|i) (?:be )?better off\b"
                     r"|\b(?:what|which) (?:would|should) (?:you|we|i) (?:do|choose|pick)\b", re.I)
# Open-ended work, where different proposals are worth more than one
_PROPOSAL = re.compile(
    r"\b(?:design|develop|create|devise|draft|propose|outline|write|build|need)\b[^.?!]{0,40}\b(?:strateg\w*|plan|standards?|polic(?:y|ies)|program(?:me)?"
    r"|roadmap|business model|framework|pricing model)\b|\bbest (?:way|approach|strategy|options?|route)\b", re.I)
_WEB = re.compile(r"\b(web|online|internet|sources|competitors?|market|latest)\b", re.I)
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
    r"|app|technical|refactor\w*|schema|infrastructure|algorithm|codebase|repositor(?:y|ies)|login|sql|postgres\w*|mysql|mongodb|redis|kubernetes"
    r"|docker|python|javascript|typescript|react)\b", re.I)
_PERSPECTIVE = re.compile(r"\b(?:from|through|take)\s+(?:the|a|an|our)\s+([\w /&-]{3,40}?)(?:'s|s'|’s)?\s+"
                          r"(?:perspective|point of view|viewpoint|standpoint|side|eyes|lens)\b", re.I)
_PROFILES = [
    (re.compile(r"\b(maximum (?:intelligence|effort|reasoning)|think as hard as)\b", re.I), "maximum"),
    (re.compile(r"\b(high intelligence|think (?:very )?(?:hard|deeply)|thorough(?:ly)?|rigorous(?:ly)?)\b", re.I), "high"),
    (re.compile(r"\b(balanced intelligence)\b", re.I), "balanced"),
    (re.compile(r"\b(quick(?:ly)? answer|briefly|economy|cheap(?:ly|est)?(?: as possible)? answer)\b", re.I), "economy"),
]
# Everyday names -> what must appear in the model ID. Company names are left out: "ask Google" may well mean the company
_NICKNAMES = {"gemini": "gemini", "neon": "neon", "claude": "claude", "opus": "opus", "sonnet": "sonnet", "gpt": "gpt", "chatgpt": "gpt",
              "astra": "astra", "grok": "grok"}
_NAME = rf"({'|'.join(_NICKNAMES)})(?:[- ]?(?:\d[\d.]*\d|\d|neon|opus|sonnet|astra|pro))*\b"
# An instruction to this council, not a question about a model ("should we use Claude or GPT?")
_ADDRESS = re.compile(
    r"(?:^|[.!?;:,\n]\s*|\b(?:please|then|and|can you|could you|would you|i want you to)\s+)(?:please\s+)?"
    rf"(?:ask|have|get|let|tell|use)\s+(?:only\s+|just\s+)?{_NAME}(?=\s*(?:$|[,:?.!]|(?!or\b|and\b|vs\b|versus\b)[a-z]))"
    rf"|(?:^|[.!?\n]\s*){_NAME}(?=\s*[,:])"
    rf"|\bi(?:'d like|’d like| would like| want| need)\s+{_NAME}(?=\s+to\b)"
    rf"|\bwhat (?:does|would|do)\s+{_NAME}\s+(?:think|say|make of|recommend|advise|suggest)\b", re.I)

CHALLENGE_ROLE = "devils-advocate"


def named_model(question: str, known: List[str]) -> Optional[str]:
    """A model the owner addresses by name ("ask Opus ..."), among the models in use here."""
    m = _ADDRESS.search(question)
    part = _NICKNAMES[next(g for g in m.groups() if g).lower()] if m else None
    return next((base_model(k) for k in known if part in k.lower()), None) if part else None


def asks_facts(question: str) -> bool:
    """Whether a question asks for facts about the world that a model would have to remember."""
    if _WRITING.search(question) or _OWN_PAST.search(question):
        return False
    if _ABOUT_NAMED.search(question) and not _OURS.search(question):
        return True
    for m in _FACTUAL.finditer(question):
        rest = m.group(1)
        if (_NAMED.search(rest) and not _OURS.search(rest)) or (_CHANGES.search(rest) and not _DEFINITION.search(m.group(0)) and not _OWN_FIGURES.search(m.group(0))):
            return True
    return False


def needs_web(question: str) -> bool:
    """Whether the answer depends on information outside the models and the owner's own material."""
    if _OWN_SOURCES.search(question) and not _WEB.search(question):
        return False
    if not is_english(question):
        return True  # these words tell nothing then, so the models can look and decide for themselves
    return (any(p.search(question) for p in (_CURRENT, _RESEARCH, _OUTSIDE, _AGENCY)) or asks_facts(question)
            or bool(_PLACE.search(question) and not _WRITING.search(question) and not _OWN_PAST.search(question)))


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


# Subject of a question -> roles that usually see different things in it, most useful first
_ROLE_RULES = [
    (re.compile(r"\b(legal\w*|laws?|lawsuit\w*|sued?|litigat\w*|overtime|misclassif\w*|regulat\w*|licen[cs]\w*|complian\w*|liab\w*|contract\w*"
                r"|agreement|permit\w*)\b", re.I),
     ["legal-regulatory", "operations-specialist"]),
    (re.compile(r"\b(price\w*|pricing|cost\w*|revenue|invest\w*|fund\w*|budget|margin\w*|profit\w*|cash)\b|[$£€]\s?\d", re.I),
     ["financial-analyst", "business-advocate"]),
    (_ENGINEERING, ["principal-software-architect", "security-privacy", "operations-specialist"]),
    (re.compile(r"\b(driver\w*|fleet|chauffeur\w*|dispatch\w*)\b", re.I), ["driver-advocate", "operations-specialist"]),
    (re.compile(r"\b(customer\w*|rider\w*|passenger\w*|user experience|brand)\b", re.I), ["customer-advocate"]),
    (re.compile(r"\b(strateg\w*|compet\w*|market\w*|expan\w*|partner\w*|acqui\w*|launch\w*)\b", re.I),
     ["corporate-strategist", "vision-innovation"]),
]


def pick_roles(question: str, members: List[str], perspectives: List[Dict[str, Any]], brainstorm: bool = False,
               general: Optional[str] = None) -> Dict[str, str]:
    """
    member -> role for a council without assigned roles, or {} if the subject
    suggests fewer than two or there are fewer than three members. One member,
    `general` if it has a seat, always answers without a role.
    """
    available = {p["id"] for p in perspectives}
    wanted = ["vision-innovation"] if brainstorm else []
    groups = [ids for pattern, ids in _ROLE_RULES if pattern.search(question)]
    for depth in range(3):  # one role per subject first, then seconds
        wanted += [ids[depth] for ids in groups if len(ids) > depth]
    if not brainstorm:
        wanted.insert(min(1, len(wanted)), CHALLENGE_ROLE)
    wanted = [w for w in dict.fromkeys(wanted) if w in available]
    if not groups or len(wanted) < 2 or len(members) < 3:
        return {}
    free = general if general in members else members[-1]
    return dict(zip([m for m in members if m != free], wanted))


def route(question: str, config: Dict[str, Any], specialists: Dict[str, str],
          perspectives: List[Dict[str, Any]], material: bool = True) -> Dict[str, Any]:
    """{'mode', 'model', 'role', 'profile', 'reason'} for an automatic question. `material`: the models can open documents or code of the owner's."""
    known = [*specialists.values(), *config["council_models"], config["chairman_model"]]
    model, role = named_model(question, known), named_role(question, perspectives)
    profile = next((p for pattern, p in _PROFILES if pattern.search(question)), None)
    plan = {"model": model, "role": role, "profile": profile}

    about_own = bool(_OWN_SOURCES.search(question) and _EXAMINE.search(question) and not _WEB.search(question))
    # A long question probably brings the text along
    note = " No document or repository is connected here, so models see only what you write." if about_own and not material and len(question) < 600 else ""

    def pick(mode: str, reason: str, **more: Any) -> Dict[str, Any]:
        return {**plan, "mode": mode, "reason": reason + note, **more}

    if _EXTENDED.search(question):
        return pick("extended", "You asked for rebuttal or reconsideration.", model=None, role=None)
    if _COUNCIL.search(question):
        return pick("council", "You asked for the council.", model=None, role=None)
    if _COMPARE.search(question):
        return pick("comparison", "You asked for several independent answers.", model=None, role=None)
    if _BRAINSTORM.search(question):
        return pick("single" if model else "brainstorm", "You asked for ideas.")
    if _CHALLENGE.search(question):
        return pick("single", "You asked for a critical challenge.", role=role or CHALLENGE_ROLE,
                    model=model or specialists["strategy"])
    if _OVERLOOKED.search(question):
        return pick("brainstorm", "You asked for overlooked opportunities, so ideas come first and nothing is ranked away.", model=None)
    if about_own and material:
        if model:
            return pick("single", "You asked this model to examine your own material.")
        return pick("council", "You asked to examine your own material, so several models investigate it independently.", role=None)
    if _ALTERNATIVES.search(question) and not model:
        return pick("council", "You asked to weigh alternatives, which benefits from independent proposals and blind evaluation.", role=None)
    if model and _RESEARCH.search(question):
        return pick("research", "You asked this model to research.", role=None)
    if model:
        return pick("single", "You asked for this model by name.")

    if not is_english(question):
        return pick("single", "How much depends on a question can only be judged automatically in English. If this one matters, choose Full council.",
                    model=specialists["strategy"])
    scores = assess(question)
    weighty = sum(scores.values()) >= 5 or stakes(scores) >= 4 or (stakes(scores) >= 3 and _DECISION.search(question))
    if role is None and weighty:
        return pick("council", "Consequential and complex enough to benefit from independent answers and peer review.")
    if role is None and stakes(scores) and _CHOICE.search(question):
        return pick("council", "A choice with something at stake, which benefits from independent answers and peer review.")
    if role is None and scores["strategic"] and _PROPOSAL.search(question):
        return pick("council", "An open strategic question, which benefits from different proposals.")
    if _RESEARCH.search(question):
        return pick("research", "You asked for research.", role=None)
    if _ENGINEERING.search(question):
        return pick("single", "A single engineering opinion should be enough.", model=specialists["engineering"])
    if asks_facts(question) and not scores["legal"] and not _DECISION.search(question):
        return pick("single", "A question of fact, which suits the research specialist.", model=specialists["research"])
    return pick("single", "A single general opinion should be enough.", model=specialists["strategy"])
