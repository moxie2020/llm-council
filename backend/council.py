"""LLM Council orchestration: modes, prompts, perspectives and deliberation rounds.

Modes
- single:      one selected model answers (stage 1 only)
- comparison:  every member answers independently (stage 1 only)
- council:     stage 1 answers, stage 2 anonymous peer evaluation, stage 3 chairman
- extended:    council, then optional rebuttal / reconsideration rounds, each
               separately estimated and approved (see main.py)

Stage 1 answers are always produced in parallel from the question alone, so
initial opinions are independent. Original answers and evaluations are never
modified; later rounds and syntheses are stored alongside them.
"""

import asyncio
import re
from collections import defaultdict
from typing import List, Dict, Any, Tuple, Optional

from .openrouter import query_models_parallel, query_model
from .config import COUNCIL_MODELS, CHAIRMAN_MODEL, TITLE_MODEL

MODES = ("single", "comparison", "council", "extended")
ROUND_KINDS = ("rebuttal", "reconsideration")
MAX_ROUNDS = 4

# Sections the chairman must produce, in order.
CHAIRMAN_SECTIONS = [
    ("Executive recommendation",
     "The recommended course of action and how confident the council is, in a few sentences. "
     "Phrase it as a recommendation to the owner, who makes the decision."),
    ("Supporting evidence",
     "The reasoning and evidence behind the recommendation, attributed to the responses it came from "
     "(e.g. \"Response B\"). Distinguish established facts from members' claims."),
    ("Areas of agreement",
     "Where members broadly agree. Agreement is not proof: note where shared assumptions may explain it."),
    ("Significant disagreements",
     "Where members materially disagree, what each side argues, and why it matters for the decision."),
    ("Strongest dissenting argument",
     "The strongest argument against the executive recommendation, stated fairly and in its best form, "
     "with the response(s) it came from, even if it was ranked low or held by one member."),
    ("Unsupported assumptions",
     "Claims, figures or citations that are assumed, unverified or possibly wrong, and how to check them."),
    ("Unresolved questions",
     "What the council could not answer and what information would resolve it."),
    ("Recommended next actions",
     "Concrete next steps for the owner, including what to verify before deciding."),
]

MEMBER_RULES = """You are one member of an advisory council. Answer the question independently and on its merits.
- Do not fabricate facts, figures, quotes, sources or citations. Only name a source if you are confident it exists, and say when a claim needs verification.
- State the key assumptions your answer depends on.
- The final decision belongs to the human owner; give advice, not orders.
- Do not say which AI model, product or company you are: the council's deliberation is anonymous."""


def perspective_text(perspective: Optional[Dict[str, Any]]) -> str:
    if not perspective:
        return ""
    return (f"\n\nYour assigned perspective: {perspective['name']}.\n{perspective['instructions']}\n"
            "Stay within this perspective, but be honest when the evidence cuts against it.")


def member_system_message(perspective: Optional[Dict[str, Any]]) -> Dict[str, str]:
    return {"role": "system", "content": MEMBER_RULES + perspective_text(perspective)}


def stage1_messages(user_query: str, perspective: Optional[Dict[str, Any]] = None) -> List[Dict[str, str]]:
    """Messages for an independent answer: the question only, never other answers."""
    return [member_system_message(perspective), {"role": "user", "content": user_query}]


def response_labels(stage1_results: List[Dict[str, Any]]) -> Dict[str, str]:
    """Anonymous label for each stage 1 model, in stage 1 order: model -> "Response A"."""
    return {r["model"]: f"Response {chr(65 + i)}" for i, r in enumerate(stage1_results)}


def _label_heading(label: str, result: Dict[str, Any]) -> str:
    """Anonymous heading: the label and, if assigned, the perspective. Never the model."""
    parts = []
    if result.get("perspective"):
        parts.append(f"perspective: {result['perspective']['name']}")
    return f"{label} ({', '.join(parts)})" if parts else label


def build_ranking_prompt(
    user_query: str,
    stage1_results: List[Dict[str, Any]]
) -> Tuple[str, Dict[str, str]]:
    """Build the Stage 2 ranking prompt and the label -> model mapping."""
    # Create anonymized labels for responses (Response A, Response B, etc.)
    labels = [chr(65 + i) for i in range(len(stage1_results))]  # A, B, C, ...

    # Create mapping from label to model name
    label_to_model = {
        f"Response {label}": result['model']
        for label, result in zip(labels, stage1_results)
    }

    # Build the ranking prompt. Perspectives (if any) are shown; model names never are.
    responses_text = "\n\n".join([
        f"{_label_heading(f'Response {label}', result)}:\n{result['response']}"
        for label, result in zip(labels, stage1_results)
    ])

    ranking_prompt = f"""You are evaluating different responses to the following question:

Question: {user_query}

Here are the responses from different models (anonymized):

{responses_text}

Your task:
1. First, evaluate each response individually. For each response, explain what it does well and what it does poorly. Point out any claims, figures or citations that appear unsupported or possibly fabricated. Agreement between responses is not evidence that they are correct.
2. Then, at the very end of your response, provide a final ranking.

IMPORTANT: Your final ranking MUST be formatted EXACTLY as follows:
- Start with the line "FINAL RANKING:" (all caps, with colon)
- Then list the responses from best to worst as a numbered list
- Each line should be: number, period, space, then ONLY the response label (e.g., "1. Response A")
- Do not add any other text or explanations in the ranking section

Example of the correct format for your ENTIRE response:

Response A provides good detail on X but misses Y...
Response B is accurate but lacks depth on Z...
Response C offers the most comprehensive answer...

FINAL RANKING:
1. Response C
2. Response A
3. Response B

Now provide your evaluation and ranking:"""

    return ranking_prompt, label_to_model


# Model identities are withheld from every deliberation prompt (stage 2, the
# chairman, rounds). They stay in the stored results and in metadata
# (label_to_model) for the owner to inspect after deliberation.

def _responses_block(stage1_results: List[Dict[str, Any]]) -> str:
    labels = response_labels(stage1_results)
    return "\n\n".join(
        f"{_label_heading(labels[r['model']], r)}:\n{r['response']}" for r in stage1_results
    )


def _evaluations_block(stage2_results: List[Dict[str, Any]]) -> str:
    return "\n\n".join(
        f"Evaluation {i}:\n{r['ranking']}" for i, r in enumerate(stage2_results, start=1)
    ) or "(No peer evaluations were received.)"


def _rounds_block(stage1_results: List[Dict[str, Any]], rounds: List[Dict[str, Any]]) -> str:
    labels = response_labels(stage1_results)
    blocks = []
    for i, rnd in enumerate(rounds, start=1):
        entries = "\n\n".join(
            f"Author of {labels.get(r['model'], 'an unlabelled response')}:\n{r['response']}" for r in rnd["responses"]
        ) or "(No responses.)"
        blocks.append(f"ROUND {i} ({rnd['kind'].upper()}):\n{entries}")
    return "\n\n".join(blocks)


def _sections_spec() -> str:
    return "\n".join(f"## {title}\n{guide}\n" for title, guide in CHAIRMAN_SECTIONS)


CHAIRMAN_RULES = """Rules:
- Consensus is not proof. Models can share training data and blind spots, so agreement is weak evidence. Judge claims by their reasoning and support, not by how many members hold them.
- Peer rankings are the members' opinions, not measurements of correctness.
- Never fabricate evidence, data, sources or citations. Use only what is in the material below and well-established knowledge. If a member cites a source, report it as "cited by Response X, not verified".
- Preserve dissent. Present minority and low-ranked positions fairly and in their strongest form. Do not omit, soften or misrepresent a disagreement because most members took the other side.
- Refer to responses by their labels (Response A, B, ...) so the owner can check the originals.
- You advise; the human owner retains final decision authority."""


def build_chairman_prompt(
    user_query: str,
    stage1_results: List[Dict[str, Any]],
    stage2_results: List[Dict[str, Any]],
    rounds: Optional[List[Dict[str, Any]]] = None,
    previous_synthesis: Optional[str] = None,
) -> str:
    """Build the chairman prompt (stage 3, or the updated synthesis after a round)."""
    rounds_part = ""
    if rounds:
        rounds_part = f"""

DELIBERATION ROUNDS (members responded to the evaluations and to each other):
{_rounds_block(stage1_results, rounds)}

YOUR PREVIOUS SYNTHESIS (before the latest round):
{previous_synthesis or "(none)"}

Update the synthesis in light of the latest round. Say what changed and why. A member changing position is only meaningful if it was persuaded by an argument or evidence, not by the majority. Keep every disagreement that still stands."""

    return f"""You are the Chairman of an LLM Council. Several AI models answered the owner's question independently, then evaluated each other's anonymized answers. Give the owner an honest synthesis to support their decision. Do not decide for them and do not manufacture consensus.

The deliberation is anonymous: you are not told which model wrote any answer or evaluation, and you may be one of the members. Judge every answer on its content alone. Do not guess at authorship or favour an answer because it resembles your own style.

Original Question: {user_query}

STAGE 1 - Individual Responses:
{_responses_block(stage1_results)}

STAGE 2 - Peer Evaluations and Rankings:
{_evaluations_block(stage2_results)}{rounds_part}

{CHAIRMAN_RULES}

Structure your answer with exactly these Markdown headings, in this order, and fill every one (write "None identified." only if a section is genuinely empty):

{_sections_spec()}
Now write the synthesis:"""


def missing_sections(text: str) -> List[str]:
    """Required chairman headings that are absent from the text."""
    found = {m.strip().lower().rstrip(":") for m in re.findall(r"^\s*#{1,4}\s*(.+?)\s*$", text or "", re.M)}
    return [title for title, _ in CHAIRMAN_SECTIONS if title.lower() not in found]


ROUND_TASKS = {
    "rebuttal": """This is a REBUTTAL round. Read the evaluations of your answer and the other answers.
- Respond to the criticisms of your answer: concede points that are correct and explain why; contest points that are wrong, with reasons.
- Challenge the weakest claims in the other answers.
- Do not change your view merely because other members disagree with you; only arguments and evidence should move you.
- Do not introduce new facts or citations unless you are confident they are accurate, and flag anything that needs verification.""",
    "reconsideration": """This is a RECONSIDERATION round. Considering everything above, including the latest round, state your reconsidered position.
Begin your reply with exactly one line: "POSITION: UNCHANGED" or "POSITION: CHANGED".
Then explain what, if anything, changed and which argument or evidence caused it. Agreement from other members is not a reason to change. Keep any disagreement you still hold, and say what would change your mind.""",
}


def build_round_prompt(
    kind: str,
    user_query: str,
    own_model: str,
    stage1_results: List[Dict[str, Any]],
    stage2_results: List[Dict[str, Any]],
    rounds: List[Dict[str, Any]],
) -> str:
    labels = response_labels(stage1_results)
    own_label = labels[own_model]
    answers = "\n\n".join(
        f"{_label_heading(labels[r['model']], r)}{' (YOUR ORIGINAL ANSWER)' if r['model'] == own_model else ''}:\n{r['response']}"
        for r in stage1_results
    )
    evaluations = "\n\n".join(
        f"Evaluation {i}:\n{r['ranking']}" for i, r in enumerate(stage2_results, start=1)
    ) or "(No peer evaluations were received.)"
    earlier = f"\n\nEARLIER ROUNDS:\n{_rounds_block(stage1_results, rounds)}" if rounds else ""
    return f"""The council is deliberating on this question:

Question: {user_query}

ANSWERS (anonymized; yours is {own_label}):
{answers}

PEER EVALUATIONS (anonymized):
{evaluations}{earlier}

{ROUND_TASKS[kind]}"""


def round_messages(kind, user_query, own_model, stage1_results, stage2_results, rounds) -> List[Dict[str, str]]:
    own = next(r for r in stage1_results if r["model"] == own_model)
    return [
        member_system_message(own.get("perspective")),
        {"role": "user", "content": build_round_prompt(kind, user_query, own_model, stage1_results, stage2_results, rounds)},
    ]


def parse_position(text: str) -> Optional[str]:
    m = re.search(r"POSITION:\s*(UNCHANGED|CHANGED)", text or "", re.I)
    return m.group(1).lower() if m else None


def build_title_prompt(user_query: str) -> str:
    """Build the conversation-title prompt."""
    title_prompt = f"""Generate a very short title (3-5 words maximum) that summarizes the following question.
The title should be concise and descriptive. Do not use quotes or punctuation in the title.

Question: {user_query}

Title:"""

    return title_prompt



async def _query_each(
    models: List[str],
    messages_for: Dict[str, List[Dict[str, str]]],
    reasoning: Optional[Dict[str, Dict[str, Any]]],
    stage: str,
) -> Dict[str, Optional[Dict[str, Any]]]:
    """Query several models in parallel, each with its own messages."""
    reasoning = reasoning or {}
    responses = await asyncio.gather(*[
        query_model(m, messages_for[m], reasoning=reasoning.get(m), stage=stage) for m in models
    ])
    return dict(zip(models, responses))


async def stage1_collect_responses(
    user_query: str,
    council_models: Optional[List[str]] = None,
    reasoning: Optional[Dict[str, Dict[str, Any]]] = None,
    perspectives: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Stage 1: Collect independent responses. Each model sees only the question
    (and its own perspective, if assigned), never another model's answer.

    Returns:
        List of dicts with 'model', 'response' and, if assigned, 'perspective'
    """
    models = council_models or COUNCIL_MODELS
    perspectives = perspectives or {}
    messages_for = {m: stage1_messages(user_query, perspectives.get(m)) for m in models}
    responses = await _query_each(models, messages_for, reasoning, "stage1")

    stage1_results = []
    for model in models:
        response = responses[model]
        if response is not None:  # Only include successful responses
            result = {"model": model, "response": response.get('content', '')}
            if perspectives.get(model):
                result["perspective"] = perspectives[model]
            stage1_results.append(result)

    return stage1_results


async def stage2_collect_rankings(
    user_query: str,
    stage1_results: List[Dict[str, Any]],
    council_models: Optional[List[str]] = None,
    reasoning: Optional[Dict[str, Dict[str, Any]]] = None
) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    """
    Stage 2: Each model ranks the anonymized responses. Evaluators get no
    perspective: they judge as neutral reviewers.

    Returns:
        Tuple of (rankings list, label_to_model mapping)
    """
    ranking_prompt, label_to_model = build_ranking_prompt(user_query, stage1_results)

    messages = [{"role": "user", "content": ranking_prompt}]

    # Get rankings from all council models in parallel
    responses = await query_models_parallel(council_models or COUNCIL_MODELS, messages, reasoning, stage="stage2")

    # Format results
    stage2_results = []
    for model, response in responses.items():
        if response is not None:
            full_text = response.get('content', '')
            parsed = parse_ranking_from_text(full_text)
            stage2_results.append({
                "model": model,
                "ranking": full_text,
                "parsed_ranking": parsed
            })

    return stage2_results, label_to_model


async def _chairman(prompt: str, chairman: str, reasoning, stage: str) -> Dict[str, Any]:
    messages = [{"role": "user", "content": prompt}]
    # Never substituted: if the chairman fails, say so
    response = await query_model(chairman, messages, reasoning=(reasoning or {}).get(chairman), stage=stage)
    if response is None:
        return {
            "model": chairman,
            "response": f"Error: Unable to generate final synthesis. The chairman model ({chairman}) did not respond.",
            "error": True,
            "missing_sections": [],
        }
    text = response.get('content', '')
    return {"model": chairman, "response": text, "missing_sections": missing_sections(text)}


async def stage3_synthesize_final(
    user_query: str,
    stage1_results: List[Dict[str, Any]],
    stage2_results: List[Dict[str, Any]],
    chairman_model: Optional[str] = None,
    reasoning: Optional[Dict[str, Dict[str, Any]]] = None
) -> Dict[str, Any]:
    """
    Stage 3: Chairman writes the structured synthesis.

    Returns:
        Dict with 'model', 'response' and 'missing_sections' (required
        headings the chairman left out; reported, never retried)
    """
    prompt = build_chairman_prompt(user_query, stage1_results, stage2_results)
    return await _chairman(prompt, chairman_model or CHAIRMAN_MODEL, reasoning, "stage3")


async def run_round(
    kind: str,
    user_query: str,
    stage1_results: List[Dict[str, Any]],
    stage2_results: List[Dict[str, Any]],
    rounds: List[Dict[str, Any]],
    previous_synthesis: str,
    chairman_model: str,
    reasoning: Optional[Dict[str, Dict[str, Any]]] = None,
    on_members_done=None,
) -> Dict[str, Any]:
    """One extended-council round: every stage 1 member responds, then the chairman updates the synthesis."""
    models = [r["model"] for r in stage1_results]
    messages_for = {
        m: round_messages(kind, user_query, m, stage1_results, stage2_results, rounds) for m in models
    }
    responses = await _query_each(models, messages_for, reasoning, kind)
    entries = []
    for m in models:
        if responses[m] is not None:
            text = responses[m].get("content", "")
            own = next(r for r in stage1_results if r["model"] == m)
            entry = {"model": m, "response": text}
            if own.get("perspective"):
                entry["perspective"] = own["perspective"]
            if kind == "reconsideration":
                entry["position"] = parse_position(text)
            entries.append(entry)
    current = {"kind": kind, "responses": entries, "failed_models": [m for m in models if responses[m] is None]}
    if on_members_done:
        on_members_done(current)
    if not entries:
        current["synthesis"] = {
            "model": chairman_model, "response": "No member responded in this round, so the synthesis was not updated.",
            "error": True, "missing_sections": [],
        }
        return current
    prompt = build_chairman_prompt(
        user_query, stage1_results, stage2_results, [*rounds, current], previous_synthesis
    )
    current["synthesis"] = await _chairman(prompt, chairman_model, reasoning, "round_synthesis")
    return current


def parse_ranking_from_text(ranking_text: str) -> List[str]:
    """
    Parse the FINAL RANKING section from the model's response.

    Args:
        ranking_text: The full text response from the model

    Returns:
        List of response labels in ranked order
    """
    import re

    # Look for "FINAL RANKING:" section
    if "FINAL RANKING:" in ranking_text:
        # Extract everything after "FINAL RANKING:"
        parts = ranking_text.split("FINAL RANKING:")
        if len(parts) >= 2:
            ranking_section = parts[1]
            # Try to extract numbered list format (e.g., "1. Response A")
            # This pattern looks for: number, period, optional space, "Response X"
            numbered_matches = re.findall(r'\d+\.\s*Response [A-Z]', ranking_section)
            if numbered_matches:
                # Extract just the "Response X" part
                return [re.search(r'Response [A-Z]', m).group() for m in numbered_matches]

            # Fallback: Extract all "Response X" patterns in order
            matches = re.findall(r'Response [A-Z]', ranking_section)
            return matches

    # Fallback: try to find any "Response X" patterns in order
    matches = re.findall(r'Response [A-Z]', ranking_text)
    return matches


def calculate_aggregate_rankings(
    stage2_results: List[Dict[str, Any]],
    label_to_model: Dict[str, str]
) -> List[Dict[str, Any]]:
    """
    Calculate aggregate rankings across all models.

    Args:
        stage2_results: Rankings from each model
        label_to_model: Mapping from anonymous labels to model names

    Returns:
        List of dicts with model name and average rank, sorted best to worst
    """
    from collections import defaultdict

    # Track positions for each model
    model_positions = defaultdict(list)

    for ranking in stage2_results:
        ranking_text = ranking['ranking']

        # Parse the ranking from the structured format
        parsed_ranking = parse_ranking_from_text(ranking_text)

        for position, label in enumerate(parsed_ranking, start=1):
            if label in label_to_model:
                model_name = label_to_model[label]
                model_positions[model_name].append(position)

    # Calculate average position for each model
    aggregate = []
    for model, positions in model_positions.items():
        if positions:
            avg_rank = sum(positions) / len(positions)
            aggregate.append({
                "model": model,
                "average_rank": round(avg_rank, 2),
                "rankings_count": len(positions)
            })

    # Sort by average rank (lower is better)
    aggregate.sort(key=lambda x: x['average_rank'])

    return aggregate



def dissent_record(
    stage1_results: List[Dict[str, Any]],
    stage2_results: List[Dict[str, Any]],
    label_to_model: Dict[str, str],
) -> Dict[str, Any]:
    """
    How the peer evaluations were spread, computed from the raw rankings
    (not written by the chairman, so it cannot be smoothed over).
    """
    positions = defaultdict(list)
    first_votes = defaultdict(int)
    last_votes = defaultdict(int)
    for r in stage2_results:
        parsed = [l for l in parse_ranking_from_text(r["ranking"]) if l in label_to_model]
        for pos, label in enumerate(parsed, start=1):
            positions[label].append(pos)
        if parsed:
            first_votes[parsed[0]] += 1
            last_votes[parsed[-1]] += 1
    model_to_label = {m: l for l, m in label_to_model.items()}
    responses = []
    for r in stage1_results:
        label = model_to_label.get(r["model"])
        pos = positions.get(label, [])
        responses.append({
            "label": label,
            "model": r["model"],
            "perspective": (r.get("perspective") or {}).get("name"),
            "positions": pos,
            "average_rank": round(sum(pos) / len(pos), 2) if pos else None,
            "best_rank": min(pos) if pos else None,
            "worst_rank": max(pos) if pos else None,
            "first_place_votes": first_votes.get(label, 0),
            "last_place_votes": last_votes.get(label, 0),
        })
    top_choices = {l for l, v in first_votes.items() if v}
    return {
        "evaluations": len(stage2_results),
        "top_choice_split": len(top_choices) > 1,
        "unanimous_top": next(iter(top_choices)) if len(top_choices) == 1 and len(stage2_results) > 1 else None,
        "responses": responses,
    }


async def generate_conversation_title(user_query: str) -> str:
    """
    Generate a short title for a conversation based on the first user message.

    Args:
        user_query: The first user message

    Returns:
        A short title (3-5 words)
    """
    title_prompt = build_title_prompt(user_query)

    messages = [{"role": "user", "content": title_prompt}]

    # Use a fast, cheap model for title generation (TITLE_MODEL)
    response = await query_model(TITLE_MODEL, messages, timeout=30.0, stage="title")

    if response is None:
        # Fallback to a generic title
        return "New Conversation"

    title = response.get('content', 'New Conversation').strip()

    # Clean up the title - remove quotes, limit length
    title = title.strip('"\'')

    # Truncate if too long
    if len(title) > 50:
        title = title[:47] + "..."

    return title



async def run_full_council(
    user_query: str,
    council_models: Optional[List[str]] = None,
    chairman_model: Optional[str] = None,
    reasoning: Optional[Dict[str, Dict[str, Any]]] = None
) -> Tuple[List, List, Dict, Dict]:
    """Run the complete 3-stage council process (callers must provide a spending tracker)."""
    stage1_results = await stage1_collect_responses(user_query, council_models, reasoning)
    if not stage1_results:
        return [], [], {
            "model": "error",
            "response": "All models failed to respond. Please try again."
        }, {}
    stage2_results, label_to_model = await stage2_collect_rankings(
        user_query, stage1_results, council_models, reasoning
    )
    aggregate_rankings = calculate_aggregate_rankings(stage2_results, label_to_model)
    stage3_result = await stage3_synthesize_final(
        user_query, stage1_results, stage2_results, chairman_model, reasoning
    )
    metadata = {"label_to_model": label_to_model, "aggregate_rankings": aggregate_rankings}
    return stage1_results, stage2_results, stage3_result, metadata
