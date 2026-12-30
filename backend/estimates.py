"""What a run can cost, worked out before anything is sent.

Every call has a true worst case: its real prompt, the full output it is allowed
to write, the dearest price that can apply, and a margin. From those come:

- required: the least that must be reserved for the run to be sure to finish if
  each completed step costs no more than a high but realistic amount. For every
  step that is what was likely spent before it plus the step's own worst case.
  (Adding up all worst cases instead would assume every call hits its limit at
  once, and would refuse most useful work for no gain in safety.)
- room: how much the run could sensibly use, with deeper lookups and longer
  answers. What is reserved and approved lies between the two (``authorise``).
- typical: what such a run usually costs. For orientation only; never a limit.
  It can be more than what is required: lookups go on while they are useful and
  the approved money lasts.

The protection itself doesn't rest on these figures: spending.RunTracker checks
the worst case of every single call against what is left of the approved
maximum, so a run can never be started into costing more than that.
"""

import json
import math
import re
import string
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from . import models_catalog, settings_store, voting
from .config import SEARCH_MODEL, TITLE_MODEL, WEB_SEARCH_MAX_PRICE_USD, base_model
from .council import (
    ROUND_KINDS, build_brainstorm_prompt, build_chairman_prompt, build_challenge_prompt, build_ranking_prompt,
    build_title_prompt, round_messages, stage1_messages,
)
from .intelligence import CHAIRMAN_KEY
from .openrouter import SEARCH_RESULTS, json_tokens
from .resources import STEP_GROWTH, STEP_TOKENS, TIERS, TOOLS_TOKENS
from .run_context import NO_CONTEXT_STAGES, with_project_context

# Extra output tokens planned when a reasoning effort is set for a model.
# Reasoning tokens are billed as output and count against max_tokens.
REASONING_ALLOWANCE = {
    "none": 0, "minimal": 1024, "low": 2048, "medium": 8192, "high": 12288, "xhigh": 32768, "max": 49152,
}
# Most output a call may be given when money is left over: a backstop against answers being cut off, not a target
ROOM = {"none": 16_000, "minimal": 16_000, "low": 16_000, "medium": 24_000, "high": 40_000, "xhigh": 64_000, "max": 96_000}
DEFAULT_ROOM = 24_000  # no effort sent: the model's own default applies

# Input tokens are estimated from characters, so their cost gets a wide margin.
# Output is capped exactly by max_tokens; its margin only covers a provider
# charging somewhat more than the listed price.
SAFETY_MARGIN = 1.25
OUTPUT_MARGIN = 1.1
# Providers priced above the list by more than this are refused by OpenRouter (see openrouter.py)
PROVIDER_PRICE_MARGIN = 1.1

# Models billed at a higher rate once the prompt passes a size: (input tokens,
# input multiplier, output multiplier). Used when the price list doesn't say so itself.
LONG_CONTEXT_PRICING = {"openai/gpt-6.3-astra": (272_000, 2.0, 1.5)}

SEARCH_RESULT_TOKENS = 2000       # of page text assumed per web search result
SEARCH_OUTPUT_TOKENS = 600        # all a search call may write; nobody reads it
MESSAGE_OVERHEAD_TOKENS = 32      # framing added on top of the text estimate
IMAGE_TOKENS = 6000               # one picture; providers count a few hundred to a few thousand
EVIDENCE_OVERHEAD_TOKENS = 3000   # source list and checks around a research report

# An earlier answer pasted into a later prompt can count more tokens there than
# when it was written (tokenizers differ). With SAFETY_MARGIN this allows 1.5 times.
REUSED_TEXT_FACTOR = 1.2

# "High but realistic" cost of a finished call: this share of its planned output, no extra margin on input
LIKELY_SHARE = 0.6

# First guesses of what calls write, until this app's own records say otherwise (spending.experience)
TYPICAL_TEXT = {"stage1": 1500, "stage2": 1200, "stage3": 2500, "challenge": 1000, "research": 2500, "research_check": 1500,
                "round_synthesis": 2500, "transcribe": 1500, "title": 12, "search": 150}
TYPICAL_REASONING = {"none": 0, "minimal": 200, "low": 600, "medium": 2000, "high": 5000, "xhigh": 10_000, "max": 20_000}
TYPICAL_STEP = {"none": 400, "minimal": 500, "low": 700, "medium": 1500, "high": 2500, "xhigh": 4000, "max": 7000}

# Lookup turns belong to the step whose answer they prepare; the money is shared
GROUP = {"investigate": "stage1", "gather": "research", "verify": "research_check"}
STAGES = ("gather", "research", "verify", "research_check", "search", "investigate", "stage1", "stage2", "stage3", "challenge",
          *ROUND_KINDS, "round_synthesis", "transcribe", "title")

# Which output setting (spending limits key prefix) each stage uses
CAP_KEY = {**{kind: "round" for kind in ROUND_KINDS}, "round_synthesis": "stage3", "research_check": "research", "gather": "research",
           "verify": "research", "investigate": "stage1", "challenge": "stage1", "transcribe": "stage1"}

# Calls made by the chairman, whose effort can differ from the same model's as a member
CHAIR_STAGES = ("stage3", "round_synthesis")


class CostBoundError(Exception):
    """A safe upper bound on cost cannot be established; nothing may be sent."""


# --- Tokens and prices --------------------------------------------------------------

_DIGITS, _SYMBOLS = string.digits.encode(), string.punctuation.encode()
_CODE_LETTERS = re.compile(rb"(?<=[0-9])[A-Za-z]+|[A-Za-z]+(?=[0-9])")  # as in hashes, keys, part numbers
# Accents, Greek, Cyrillic, typographic signs, currencies, Chinese, Japanese, Korean
_ONE_TOKEN = re.compile("[\u00a0-\u024f\u0370-\u052f\u2000-\u206f\u20a0-\u20bf\u3000-\u30ff\u4e00-\u9fff\uac00-\ud7a3]")
_counted: Dict[tuple, int] = {}


def estimate_tokens(text: str) -> int:
    """
    Generous token estimate without a tokenizer, checked against published
    vocabularies of three model families: prose and program code come out about
    a third too high. Some models split numbers into single digits, so every
    digit counts as a token; tables and exports would otherwise cost more than
    their "worst case". Rare scripts and emoji count one token per byte, which
    no tokenizer exceeds.
    """
    if len(text or "") < 2000:
        return _count(text) if text else 0
    # A conversation with lookups is counted again before every step. Remembered by hash, not kept in memory
    key = (hash(text), len(text))
    if key not in _counted:
        if len(_counted) >= 4096:
            _counted.clear()
        _counted[key] = _count(text)
    return _counted[key]


def _count(text: str) -> int:
    plain = text.encode("ascii", "ignore")
    letters = plain.translate(None, _DIGITS + _SYMBOLS)  # and spaces
    digits = len(plain) - len(plain.translate(None, _DIGITS))
    symbols = len(plain) - len(letters) - digits
    coded = sum(len(m) for m in _CODE_LETTERS.findall(plain)) if digits else 0
    count = digits + symbols / 2 + coded / 1.5 + (len(letters) - coded) / 3
    if len(plain) < len(text):
        rest = _ONE_TOKEN.sub("", text)
        count += len(text) - len(rest) + len(rest.encode("utf-8", "surrogatepass")) - len(plain)
    return math.ceil(count)


def messages_tokens(messages: List[Dict[str, Any]]) -> int:
    total = MESSAGE_OVERHEAD_TOKENS
    for m in messages:
        content = m.get("content") or ""
        if isinstance(content, list):
            total += sum(IMAGE_TOKENS if p.get("type") == "image_url" else estimate_tokens(p.get("text") or "") for p in content)
        else:
            total += estimate_tokens(content)
        # Lookups asked for, and reasoning handed back to the provider that wrote it
        total += estimate_tokens(json.dumps(m["tool_calls"])) if m.get("tool_calls") else 0
        total += json_tokens(m["reasoning_details"]) if m.get("reasoning_details") else 0
        total += 8 if m.get("role") == "tool" else 0
    return total


def price_for(model_id: str) -> Dict[str, Any]:
    """
    {"input", "output"} in USD per 1M tokens, "request" fee, "cache_read",
    "cache_write", and "steps": dearer prices above a prompt size. Raises
    CostBoundError if the price is missing or variable.
    """
    model = models_catalog.get_model(model_id)
    if model is None:
        raise CostBoundError(f"{model_id} is not in the OpenRouter price list, so its cost can't be bounded.")
    p = model["pricing"]
    if p.get("prompt") is None or p.get("completion") is None or p.get("request") is None:
        raise CostBoundError(f"{model_id} has variable pricing on OpenRouter, so its cost can't be bounded.")
    base_in, base_out = p["prompt"], max(p["completion"], p.get("internal_reasoning") or 0.0)
    write = max(p.get("cache_write") or 0.0, base_in)
    steps = []
    for o in p.get("overrides") or []:
        dear_in, dear_out = max(o.get("prompt") or 0.0, base_in), max(o.get("completion") or 0.0, base_out)
        if o["above"]:
            steps.append((o["above"], dear_in, dear_out))
        else:  # a condition we can't foresee, such as the hour: assume it applies
            base_in, base_out, write = dear_in, dear_out, max(write, o.get("cache_write") or 0.0, dear_in)
    if not steps and base_model(model_id) in LONG_CONTEXT_PRICING:
        above, in_x, out_x = LONG_CONTEXT_PRICING[base_model(model_id)]
        steps = [(above, base_in * in_x, base_out * out_x)]
    return {"input": base_in, "output": base_out, "request": p["request"], "cache_read": p.get("cache_read"), "cache_write": write,
            "steps": sorted(steps)}


def rates(price: Dict[str, Any], input_tokens: int) -> tuple:
    """(input, output) price per 1M tokens for a prompt of this size."""
    found = [(i, o) for above, i, o in price.get("steps") or [] if input_tokens > above]
    return (max(i for i, _ in found), max(o for _, o in found)) if found else (price["input"], price["output"])


def call_bound(price: Dict[str, Any], input_tokens: int, max_output_tokens: int, searches: int = 0, cached: bool = False) -> float:
    """
    Upper bound in USD for one call. With web search the model may be run once
    per search plus once to answer, each time re-reading the results so far
    and able to write up to the output cap, so every such turn is counted.
    `cached`: the provider stores the prompt for re-reading, which costs more the first time.
    """
    turns = searches + 1
    results = SEARCH_RESULTS * SEARCH_RESULT_TOKENS
    total_in = turns * input_tokens + results * searches * (searches + 1) // 2
    total_out = turns * max_output_tokens
    rate_in, rate_out = rates(price, input_tokens + results * searches)
    if cached and price["input"]:
        rate_in *= price["cache_write"] / price["input"]
    return round(
        total_in * rate_in * SAFETY_MARGIN / 1_000_000 + total_out * rate_out * OUTPUT_MARGIN / 1_000_000
        + turns * price["request"] * SAFETY_MARGIN + searches * WEB_SEARCH_MAX_PRICE_USD, 6)


def affordable_output(price: Dict[str, Any], input_tokens: int, usd: float, cached: bool = False) -> int:
    """Most output tokens for which a call's worst case stays within `usd`."""
    rate_out = rates(price, input_tokens)[1]
    if rate_out <= 0:
        return 10**9
    return int((usd - call_bound(price, input_tokens, 0, cached=cached)) * 1_000_000 / (rate_out * OUTPUT_MARGIN)) - 1


def _model_limit(tokens: int, model: Optional[str]) -> int:
    limit = (models_catalog.get_model(model) or {}).get("max_output_tokens") if model else None
    return min(tokens, int(limit)) if limit else tokens


def output_cap(limits: Dict[str, Any], stage: str, effort: Optional[str], model: Optional[str] = None) -> int:
    """Planned max_tokens for a call: the stage's setting plus any reasoning allowance, within the model's own maximum."""
    if stage == "search":
        return _model_limit(SEARCH_OUTPUT_TOKENS, model)
    cap = int(limits[f"{CAP_KEY.get(stage, stage)}_max_tokens"])
    if stage != "title" and effort in REASONING_ALLOWANCE:
        cap += REASONING_ALLOWANCE[effort]
    return _model_limit(cap, model)


def output_room(planned: int, stage: str, effort: Optional[str], model: Optional[str] = None) -> int:
    """Most output a call may get if there is money left."""
    if stage in ("title", "search", "transcribe"):
        return planned
    return max(planned, _model_limit(ROOM.get(effort or "", DEFAULT_ROOM), model))


def uses_cache(model: str) -> bool:
    """Whether repeated prompts are stored on request. Other providers do it by themselves, at no extra price."""
    return base_model(model).startswith("anthropic/")


def search_bound() -> float:
    """Worst case of one web search made for a council member."""
    return call_bound(price_for(SEARCH_MODEL), 600, SEARCH_OUTPUT_TOKENS, 1)


# --- Planning a run -----------------------------------------------------------------------

@dataclass(frozen=True)
class Tokens:
    """Size of a text that may not exist yet: what to budget for, and what to expect."""
    most: int = 0
    usual: int = 0

    def __add__(self, other: "Tokens") -> "Tokens":
        return Tokens(self.most + other.most, self.usual + other.usual)

    def times(self, n: int) -> "Tokens":
        return Tokens(self.most * n, self.usual * n)


def known(tokens: int) -> Tokens:
    """A text that exists. Our count is generous, so expect somewhat less."""
    return Tokens(tokens, int(tokens / 1.3))


def of_text(text: str) -> Tokens:
    return known(estimate_tokens(text) + MESSAGE_OVERHEAD_TOKENS)


def required(groups: List[tuple]) -> float:
    """Least money for steps run one after the other: (worst case, likely cost) of each, in order."""
    spent = peak = 0.0
    for worst, likely in groups:
        peak = max(peak, spent + worst)
        spent += likely
    return peak


class Plan:
    """The calls of a run, each with its worst case, likely, useful, sensible and typical cost."""

    def __init__(self, reasoning: Dict[str, str], project_text: Optional[str] = None):
        self.limits = settings_store.get_spending_limits()
        self.reasoning = reasoning or {}
        # Background sent with every call except titles and searches
        self.background = of_text(with_project_context([], "stage1", project_text)[0]["content"]) if project_text else Tokens()
        self.items: List[Dict[str, Any]] = []
        self.notes: List[str] = []

    def effort(self, model: str, stage: str) -> Optional[str]:
        if stage in NO_CONTEXT_STAGES:
            return None
        if stage in CHAIR_STAGES and CHAIRMAN_KEY in self.reasoning:
            return self.reasoning[CHAIRMAN_KEY]
        return self.reasoning.get(model)

    def longest(self, cap: int, stage: str, effort: Optional[str], model: str) -> int:
        """Most an answer may grow to with money to spare, if the owner allows that."""
        return output_room(cap, stage, effort, model) if self.limits["flexible_output"] else cap

    def written(self, stage: str) -> Tokens:
        """An answer still to be written, once it is pasted into a later prompt. Hidden reasoning never is."""
        return Tokens(math.ceil(output_cap(self.limits, stage, None) * REUSED_TEXT_FACTOR), TYPICAL_TEXT.get(stage, 900))

    def _add(self, model: str, stage: str, tokens: int, cap: int, worst: float, likely: float, useful: float, room: float,
             typical: float, **extra: Any) -> None:
        self.items.append({
            "model": base_model(model), "member": model, "stage": stage, "effort": self.effort(model, stage),
            "input_tokens": tokens, "max_output_tokens": cap,
            **{k: round(v, 6) for k, v in (("max_cost_usd", worst), ("likely_usd", likely), ("useful_usd", max(worst, useful)),
                                           ("room_usd", max(worst, room)), ("typical_usd", min(typical, max(worst, room))))}, **extra})

    def add(self, model: str, stage: str, prompt: Tokens) -> None:
        """One call."""
        price, effort = price_for(model), self.effort(model, stage)
        cap = output_cap(self.limits, stage, effort, model)
        prompt = prompt if stage in NO_CONTEXT_STAGES else prompt + self.background
        worst = call_bound(price, prompt.most, cap)
        rate_in, rate_out = rates(price, prompt.most)
        # A title is so small, and runs beside the first step, that it is simply counted in full
        likely = worst if stage == "title" else (
            prompt.most * rate_in + LIKELY_SHARE * cap * rate_out) / 1e6 + price["request"]
        out = TYPICAL_TEXT.get(stage, 900) + (0 if stage in NO_CONTEXT_STAGES else TYPICAL_REASONING.get(effort or "medium", 2000))
        self._add(model, stage, prompt.most, cap, worst, likely, worst,
                  call_bound(price, prompt.most, self.longest(cap, stage, effort, model)),
                  (prompt.usual * price["input"] + min(out, cap) * price["output"]) / 1e6 + price["request"])

    def add_lookups(self, model: str, stage: str, prompt: Tokens, tier: str, web: bool) -> None:
        """
        A step in which the model looks things up before it answers. Required is
        one turn of lookups and the answer; how far it goes beyond that depends
        on the money there is, and the tool loop stops in time to pay for the
        answer (investigate.py).
        """
        t, price, effort, cached = TIERS[tier], price_for(model), self.effort(model, stage), uses_cache(model)
        turn_stage = next(k for k, v in GROUP.items() if v == stage)
        prompt = prompt + self.background + known(TOOLS_TOKENS)
        turn_cap, cap = output_cap(self.limits, turn_stage, effort, model), output_cap(self.limits, stage, effort, model)
        search = search_bound() if web else 0.0
        turn_out = TYPICAL_STEP.get(effort or "medium", 1500)

        def reserve_at(context: int, final: int) -> float:
            """Worst case of one more turn and then the answer."""
            return (call_bound(price, context, turn_cap, cached=cached) + search
                    + call_bound(price, context + turn_cap + STEP_TOKENS, final, cached=cached))

        def turns_cost(start: int, turns: int) -> float:
            """Realistic cost of turns on a growing conversation, most of which is re-read from the provider's cache."""
            if turns <= 0:
                return 0.0
            rate_in, rate_out = rates(price, start + turns * STEP_GROWTH)
            again = rate_in if price["cache_read"] is None else price["cache_read"]
            fresh = start + (turns - 1) * STEP_GROWTH
            old = (turns - 1) * start + STEP_GROWTH * (turns - 1) * (turns - 2) / 2
            return (fresh * (price["cache_write"] if cached else rate_in) + old * again + turns * turn_out * rate_out) / 1e6 + (
                turns * (price["request"] + min(1.0, t["searches"] / t["steps"]) * search))

        worst = reserve_at(prompt.most, cap)
        full, usual = min(t["steps"], t["evidence"] // STEP_GROWTH), t["usual"]
        self._add(
            model, stage, prompt.most, cap, worst, LIKELY_SHARE * worst,
            turns_cost(prompt.usual, usual) + reserve_at(prompt.usual + usual * STEP_GROWTH, cap),
            turns_cost(prompt.usual, full) + reserve_at(prompt.usual + full * STEP_GROWTH, self.longest(cap, stage, effort, model)),
            turns_cost(prompt.usual, usual) + (
                (prompt.usual + usual * STEP_GROWTH) * price["input"]
                + (TYPICAL_TEXT.get(stage, 1500) + TYPICAL_REASONING.get(effort or "medium", 2000)) * price["output"]) / 1e6,
            lookups=tier, web=web)

    def add_title(self, content: str) -> bool:
        """Optional: skipped rather than unbounded."""
        try:
            self.add(TITLE_MODEL, "title", of_text(build_title_prompt(content)))
            return True
        except CostBoundError as e:
            self.notes.append(f"The conversation title will not be generated: {e}")
            return False

    def result(self, catalog: Dict[str, Any], **extra: Any) -> Dict[str, Any]:
        total = round(required(groups_of(self.items)), 6)
        sums = {k: round(sum(i[f"{k}_usd"] for i in self.items), 6) for k in ("room", "typical")}
        by: Dict[str, Dict[str, float]] = {"model": {}, "stage": {}}
        for i in self.items:
            for key, amounts in by.items():
                amounts[i[key]] = round(amounts.get(i[key], 0) + i["typical_usd"], 6)
        hidden = sum(TYPICAL_REASONING.get(i["effort"], 0) * price_for(i["model"])["output"] / 1e6 for i in self.items if i["effort"])
        research = [i for i in self.items if i.get("web")]
        return {
            # What is reserved and approved. Set by authorise(); until then the least that is needed
            "total_usd": total, "required_usd": total,
            "useful_usd": max(total, sums["typical"], round(required([(i["useful_usd"], LIKELY_SHARE * i["useful_usd"]) for i in self.items]), 6)),
            "room_usd": max(total, sums["room"]), "typical_usd": sums["typical"], "typical_runs": 0,
            "items": self.items,
            # Usual cost, for display
            "by_model": [{"model": m, "typical_usd": c} for m, c in by["model"].items()],
            "by_stage": [{"stage": s, "typical_usd": c} for s, c in by["stage"].items()],
            "reasoning_usd": round(min(hidden, sums["typical"]), 6),
            # Most that steps with web access may take, held against the daily research limit
            "research_usd": round(sum(i["max_cost_usd"] for i in research), 6),
            "research_room_usd": round(sum(i["room_usd"] for i in research), 6),
            "notes": self.notes, "price_list_fetched_at": catalog.get("fetched_at"), **extra,
        }


def group_of(stage: str) -> str:
    return GROUP.get(stage, stage)


def groups_of(items: List[Dict[str, Any]]) -> List[tuple]:
    """(worst case, likely cost) per step, in order. Calls of one step run at the same time, so their worst cases add up."""
    order: Dict[str, List[float]] = {}
    for i in sorted(items, key=lambda i: i["stage"] != "title"):  # beside the first step
        g = order.setdefault(group_of(i["stage"]), [0.0, 0.0])
        g[0] += i["max_cost_usd"]
        g[1] += i["likely_usd"]
    return [tuple(g) for g in order.values()]


def authorise(estimate: Dict[str, Any], available_usd: float, without_asking_usd: Optional[float] = None,
              research_left_usd: Optional[float] = None) -> Dict[str, Any]:
    """
    Fix the maximum of a run: at least what is required, at most what it could
    use and the money available. A run that can do without the owner's
    confirmation isn't enlarged past the amount that needs one.
    """
    most = min(estimate["room_usd"], available_usd)
    if without_asking_usd is not None and estimate["required_usd"] <= without_asking_usd:
        most = min(most, without_asking_usd)
    total = max(estimate["required_usd"], math.floor(most * 100) / 100)
    research = min(estimate["research_room_usd"], total)
    if research_left_usd is not None:
        research = max(estimate["research_usd"], min(research, research_left_usd))
    return {**estimate, "total_usd": total, "flexible_usd": round(total - estimate["required_usd"], 6),
            "research_usd": round(research, 6) if estimate["research_usd"] else 0.0}


async def require_catalog() -> Dict[str, Any]:
    catalog = await models_catalog.get_catalog()
    if not catalog["available"]:
        raise CostBoundError(
            "The OpenRouter price list could not be loaded, so a safe cost limit can't be "
            "worked out. No paid request was sent."
        )
    return catalog


def _blank_results(models: List[str], perspectives: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for m in models:
        r = {"model": m, "response": ""}
        if perspectives.get(m):
            r["perspective"] = perspectives[m]
        out.append(r)
    return out


async def estimate_run(
    content: str,
    members: List[str],
    chairman: Optional[str],
    efforts: Dict[str, str],
    include_title: bool,
    mode: str = "council",
    perspectives: Optional[Dict[str, Any]] = None,
    project_text: Optional[str] = None,
    research: Optional[Dict[str, Any]] = None,
    lookups: Optional[Dict[str, Any]] = None,
    no_tools: Optional[List[str]] = None,
    challenger: Optional[str] = None,
    progress: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Cost of a question in the given mode, itemised by model and stage.
    `research` = {"researcher", "checker", "tier", "web", "findings": whether
    members get the report or only the sources}; `lookups` = {"tier", "web"} if
    members look things up themselves (except those in `no_tools`);
    `progress` = what an interrupted run already has ("report", "packet",
    "stage1", "stage2", "stage3"), which is then not paid for again.
    """
    from .investigate import rules_tokens
    from .research import check_messages, gather_messages, research_messages

    catalog = await require_catalog()
    perspectives, research, progress = perspectives or {}, research or {}, progress or {}
    plan = Plan(efforts, project_text)

    if research.get("researcher") and not (progress.get("report") or progress.get("stage1")):
        tier, web, findings = research["tier"], research["web"], research.get("findings", True)
        prompt = messages_tokens((research_messages if findings else gather_messages)(content)) + rules_tokens()
        plan.add_lookups(research["researcher"], "research", known(prompt), tier, web)
        evidence = known(TIERS[tier]["common"])
        if findings:
            evidence += plan.written("research") + known(EVIDENCE_OVERHEAD_TOKENS)
        if research.get("checker"):
            plan.add_lookups(research["checker"], "research_check", known(messages_tokens(check_messages(content, "")) + rules_tokens()) + evidence,
                             tier, web)
            evidence += plan.written("research_check")
        if mode != "research":
            plan.background += evidence  # every later call reads it

    if mode != "research":
        # Stage 1: every answering model sees the question (and its own perspective)
        done = {r["model"] for r in progress.get("stage1") or []}
        for model in members if not progress.get("stage1_done") else []:
            if model in done:
                continue
            prompt = known(messages_tokens(stage1_messages(content, perspectives.get(model), mode)))
            if lookups and model not in (no_tools or []):
                plan.add_lookups(model, "stage1", prompt + known(rules_tokens()), lookups["tier"], lookups["web"])
            else:
                plan.add(model, "stage1", prompt)
        if lookups:
            plan.background += known(TIERS[lookups["tier"]]["shared"] + 1500)  # later calls also read what members found

    if mode in ("council", "extended", "brainstorm"):
        blank1 = _blank_results(members, perspectives)
        voting.label_responses(blank1)
        answers = plan.written("stage1").times(len(members))
        if mode == "brainstorm":
            if not progress.get("stage3"):
                plan.add(chairman, "stage3", of_text(build_brainstorm_prompt(content, blank1)) + answers)
        else:
            # Stage 2: every member reads the answers it may judge, and its own
            papers = voting.ballot_papers(members, blank1)
            for model in members if progress.get("stage2") is None else []:
                if papers[model]["codes"]:
                    plan.add(model, "stage2", of_text(build_ranking_prompt(content, blank1, model, papers[model])) + answers)
            # Stage 3: the chairman reads all answers and all evaluations
            blank2 = [{"model": m, "ranking": ""} for m in members]
            template = build_chairman_prompt(content, blank1, blank2, votes=voting.tally(blank1, [], members))
            ballots = plan.written("stage2").times(len(members)) + known(60 * len(members))  # and a line of the vote count each
            if not progress.get("stage3"):
                plan.add(chairman, "stage3", of_text(template) + answers + ballots)
            if challenger:
                plan.add(challenger, "challenge", of_text(build_challenge_prompt(content, blank1, "")) + answers + plan.written("stage3"))

    title_enabled = plan.add_title(content) if include_title else False
    return plan.result(catalog, title_enabled=title_enabled, mode=mode)


async def estimate_calls(calls: List[tuple], efforts: Dict[str, str]) -> Dict[str, Any]:
    """Cost of a fixed list of (model, stage, messages). The whole worst case is reserved."""
    catalog = await require_catalog()
    plan = Plan(efforts)
    for model, stage, messages in calls:
        plan.add(model, stage, known(messages_tokens(messages)))
    result = plan.result(catalog, title_enabled=False)
    worst = round(sum(i["max_cost_usd"] for i in plan.items), 6)
    return {**result, "total_usd": worst, "required_usd": worst, "useful_usd": worst, "room_usd": worst}


async def estimate_round(
    kind: str,
    content: str,
    stage1_results: List[Dict[str, Any]],
    stage2_results: List[Dict[str, Any]],
    rounds: List[Dict[str, Any]],
    previous_synthesis: str,
    chairman: str,
    reasoning: Dict[str, str],
    project_text: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Cost of one more round. Everything already written is known exactly; only
    this round's new outputs are budgeted at their planned size.
    """
    catalog = await require_catalog()
    plan = Plan(reasoning, project_text)
    members = [r["model"] for r in stage1_results]
    for model in members:
        msgs = round_messages(kind, content, model, stage1_results, stage2_results, rounds, metadata)
        plan.add(model, kind, known(messages_tokens(msgs)))
    blank_round = {"kind": kind, "responses": [{"model": m, "response": ""} for m in members]}
    template = build_chairman_prompt(content, stage1_results, stage2_results, [*rounds, blank_round], previous_synthesis)
    plan.add(chairman, "round_synthesis", of_text(template) + plan.written(kind).times(len(members)))
    return plan.result(catalog, title_enabled=False, mode="extended", round_kind=kind)
