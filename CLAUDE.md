# CLAUDE.md - Technical Notes for LLM Council

This file contains technical details, architectural decisions, and important implementation notes for future development sessions.

## Project Overview

LLM Council is a 3-stage deliberation system where multiple LLMs collaboratively answer user questions. The key innovation is anonymized peer review in Stage 2, preventing models from playing favorites.

## Architecture

### Backend Structure (`backend/`)

**`config.py`**
- Contains `COUNCIL_MODELS` (list of OpenRouter model identifiers)
- Contains `CHAIRMAN_MODEL` (model that synthesizes final answer)
- `COUNCIL_MODELS` / `CHAIRMAN_MODEL` are only the **seed** for the first saved council configuration; at runtime the active configuration comes from `settings_store`
- Every setting can be overridden by environment variable (`COUNCIL_MODELS` comma-separated, `CHAIRMAN_MODEL`, `TITLE_MODEL`, `DATA_DIR`, `SETTINGS_PATH`, ...)
- Uses environment variable `OPENROUTER_API_KEY` from `.env`
- Backend runs on **port 8001** locally (NOT 8000 - user had another app on 8000); `$PORT` overrides it in the container

**`auth.py`**
- Single-owner password auth: `COUNCIL_PASSWORD` env var, HMAC-signed expiring cookie (`council_session`)
- Signing key mixes `SESSION_SECRET` and the password, so changing either invalidates all sessions
- Fails closed: no password configured means no login possible
- In-memory per-IP lockout after 5 failed attempts / 15 min

**`openrouter.py`**
- `query_model()`: one streamed model call. Refuses (returns None, sends nothing) unless a spending tracker is active. Sends `max_tokens`, `usage: {include: true}`, a `session_id` and `provider.max_price` (the price the estimate assumed, +10%). Silence for `IDLE_SECONDS` ends it
- Never resends a request, except once after HTTP 429 (nothing was generated), inside the same reservation
- The generation ID is stored as soon as it is known, so a lost call can be settled later. `served_other()` flags an answer from another model than the one asked
- Reasoning is handed back unaltered between steps (`replayable()`)

**`council.py`** - The Core Logic
- Modes (`MODES`, chosen per question): `single`, `comparison` (stage 1 only), `council` (stages 1-3), `extended` (council + optional rounds), `brainstorm` (ideas, then the chairman organises without culling), `research` (web research only). `auto` is resolved to one of these by `router.py` before anything runs
- Members are identified by **member key**: the model ID, or `model#2`..`model#16` for further seats. Use `config.base_model(key)` for catalog lookups and API calls
- `stage1_collect_responses()`: Parallel queries to all council models; each gets only `MEMBER_RULES` (no fabricated evidence, state assumptions, owner decides) + its assigned perspective + the question (+ the common sources, if any), never another answer
- Prompts state the goal, the constraints with their reasons, the quality wanted and the real limits. Don't add step-by-step procedures, length caps, countdowns or "double-check" rituals: they make strong models worse
- `parse_further()`: the chairman may end with one recommendation to look further. It is only shown; running it is a new, approved question in the same assignment
- `stage2_collect_rankings()` (ballots built and checked by `voting.py`, see below):
  - Anonymizes responses as "Response A, B, C, etc."
  - Creates `label_to_model` mapping for de-anonymization
  - Prompts models to evaluate and rank (with strict format requirements)
  - Returns tuple: (rankings_list, label_to_model_dict)
  - Each ranking includes both raw text and `parsed_ranking` list
- **Anonymous deliberation (owner decision, Part 6)**: no prompt in stage 2, stage 3, rounds or round syntheses names a model. `_label_heading` has no model option; `_evaluations_block` numbers evaluations; the chairman prompt says identities are withheld and it may be a member; `MEMBER_RULES` asks members not to state their identity; `knowledge.reference(..., anonymous=True)` names roles in excerpts sent to models. Identities stay in stored results and `metadata.label_to_model`; the UI shows an identity key under each synthesis. Tests: `tests/test_anonymity.py`
- `stage3_synthesize_final()`: Chairman writes the 10 required sections (`CHAIRMAN_SECTIONS`) under `CHAIRMAN_RULES` (consensus is not proof, no fabricated citations, preserve dissent, owner decides); `missing_sections()` flags omissions (never retried)
- `dissent_record()`: rank spread / first- and last-place votes per response, computed from the raw rankings so the chairman cannot smooth dissent away
- `run_round()`: extended council rebuttal / reconsideration round (each stage 1 member responds to the anonymized evaluations and earlier rounds, then the chairman updates the synthesis); `MAX_ROUNDS` = 4. Kinds per mode are in `ROUND_MODES` (rebuttal, cross-examination, reconsideration, minority; `develop` for brainstorms)
- Evaluators (stage 2) never get a perspective, and nobody is told which answer was written with which: only that some had an assigned emphasis. `voting.conceal()` takes model names, products, companies and roles out of everything one model gets to see of another (answers, evaluations, syntheses, reports, challenges, earlier answers); a member's own answer is handed back to it unaltered
- `parse_ranking_from_text()`: Extracts "FINAL RANKING:" section, handles both numbered lists and plain format
- `calculate_aggregate_rankings()`: Computes average rank position across all peer evaluations

**`storage.py`**
- JSON-based conversation storage in `data/conversations/`
- Each conversation: `{id, created_at, messages[]}`
- Assistant messages contain: `{role, mode, stage1, stage2, stage3, metadata, council, failed_models, created_at, context?, rounds?}`; `stage3` is null for single/comparison; user messages have `created_at`; conversations may have `project_id`
- `metadata` (label_to_model, aggregate_rankings, dissent) is persisted for new messages; older messages lack it
- `append_round()` only appends: original stages are never modified

**`settings_store.py`**
- Persistent JSON (`SETTINGS_PATH`, default next to `DATA_DIR`): multiple named council configs `{id, name, council_models, chairman_model, reasoning}`, `active_config_id`, and `ui` prefs (theme, stage expansion)
- `reasoning` maps member key (or `chairman`) -> effort; `profile` is the council's intelligence level. Efforts a model doesn't support are refused on save
- Settings version 2: the migration ADDS an "Updated council" (current models) and an `offer`; it never edits or switches a saved council. `specialists` = preferred model per area

**`models_catalog.py`**
- Fetches and caches the OpenRouter `/api/v1/models` catalog (TTL `MODEL_CATALOG_TTL`; failures back off 60s)
- Prices normalized to USD per 1M tokens; `supports_reasoning` from `supported_parameters`
- `check_models()` reports missing IDs. **Never substitute models**: callers refuse or report, never swap

**`estimates.py`** / **`spending.py`** / **`funds.py`** / **`resources.py`** / **`run_context.py`** - Money
- Keep these apart: money (`resources.py` profiles), reasoning effort (`intelligence.py`), output length, how much may be looked up (`resources.TIERS`), the mode. Never lower one because another is short
- `estimates.Plan` prices every call from the real prompt. `required_usd`: least that must be reserved (per step: likely cost of the steps before it + its own worst case). `room_usd`: most the run could sensibly use. `useful_usd`: what more money would be good for. `typical_usd`: display only, corrected by `spending.experience()` after 5 finished runs of a kind. `authorise()` fixes `total_usd` between required and room. Tests that compare sizes compare `required_usd`
- `CostBoundError` if any price is unknown or variable, or the catalog can't be reached -> run refused
- `spending.reserve()`: duplicate key / busy conversation / assignment, day, month, research, project and assistant limits / confirmation, checked and inserted atomically (process RLock + SQLite `BEGIN IMMEDIATE`)
- An *assignment* is a question with its rounds, resume and follow-ups (`continues`), or an assistant's task. The per-request limit covers all of it, so splitting doesn't help
- `RunTracker` (in the `current_run` ContextVar): every paid call goes through `begin_call` (worst case from the real messages against what is left; output limit from its fair share) and `finish_call` (provider `usage.cost` -> confirmed, tokens only -> computed, unknown outcome -> counted at the bound). `pot()` sets one investigator's share aside, and `top_up()` adds what others of the same step left over, never what later steps need. After its first turn, a model leaves what later steps count on getting back (`pot.due`). Money for longer answers is only what stays spare if every step costs its worst case: models that write more than planned give nothing back
- `reconcile()`: read-only `/generation` and `/key` lookups, only when the owner asks
- `Funds`: the lower of the resource profile and the limits. Automatic Economy/Balanced money stays below the confirmation threshold if nothing useful is lost by it; Deep/Exceptional asks for what it may need. One-time approvals (`exception_usd`, at most `EXCEPTION_CEILING_USD`) only for the owner and only if `exceptions_enabled`
- SQLite at `SPENDING_DB_PATH`, tables `runs` and `calls`; `recover_interrupted()` on startup (single-worker assumption)
- Limits live in `settings_store` under `spending`: confirm $1, assignment $5, day $5, month $25, exceptions off, research $5/day, external assistants $0 = off. `PROPOSED_SPENDING`/`PROPOSED_AUTONOMOUS` only fill the form in. Never raise a default without the owner's approval

**`projects.py`** / **`knowledge.py`** / **`export.py`** - Project workspaces (Part 5)
- `projects.py`: files under `PROJECTS_DIR/{id}/` (`project.json` with `instructions_history`, `entries.json`, `documents/{doc}/meta.json` + `v{n}` verbatim bytes, read-only). Same filename -> new version; identical sha256 -> `unchanged`. Accepted types and text extraction are in `extract.py`; <= `MAX_DOCUMENT_BYTES` (100 MB)
- Uploads stream in 1 MB chunks into `PROJECTS_DIR/.incoming` (hash, incremental UTF-8 check, line count; never whole in memory), refused if free space would drop below `MIN_FREE_DISK_BYTES` (`StorageFull` -> 507). JSON is parsed only up to `MAX_JSON_PARSE_BYTES`; larger JSON is stored with `json_validated: false` and indexed as text. Version meta has `lines` and `origin` (`{"type": "upload"}`; or `google_drive` with file_id, revision_id, modified_time, web_link)
- `iter_lines`/`read_lines`: windows of exact text by line number (the viewer pages 1,000 lines; an over-long line is cut and listed in `truncated_lines`)
- Exports (`export.write_project_json/markdown`) stream documents from disk into a temp file under the data root, then `FileResponse`
- Entry kinds: decision, recommendation, hypothesis, rejected, question, founder_statement, assumption, parked, conflict, risk, priority. Decisions have `decision_type` (final/conditional/delegated) and may `supersedes` another (kept, derived status `superseded`). `add_entry` enforces: AI author only recommendation/hypothesis/question/assumption/conflict/risk; owner never "recommendation"; decision needs `owner_confirmed: true`. AI text is immutable (note only). A recommendation's `status` (open/decided/rejected) is derived from owner entries `based_on` it, never stored. Nothing promotes automatically
- The search index is built in the background (`IndexBuilding` -> 503 for questions in projects meanwhile); table `indexed(source, stamp)` says which state of each source the passages come from, and `_catch_up()` adds what is missing at every start. WAL: `_lock` only for writers, searches read alongside
- `knowledge.py`: SQLite FTS5 (`porter unicode61`) at `KNOWLEDGE_DB_PATH`, derived and rebuilt from files when missing/schema changes. Passages keep refs (doc version + line range / JSON path, speaker, date; entry; conversation message part). `search()` quotes terms (no FTS syntax injection), AND then OR fallback, bm25, fused with vector similarity (`matched`: words/meaning). Also `chronology()`, `possible_conflicts()`, collections and `linked_projects` (one-way, owner-set). `build_context()` = instructions + labelled `[S#]` excerpts + rules
- Context injection: `run_context.current_project_text` set in `_tracked`; `openrouter.query_model` merges it into the system message via `with_project_context` BEFORE `begin_call` (so per-call bounds include it), for every stage except `title`. `_Plan(project_text)` adds the same tokens to every non-title estimate item. Context is computed once per run (`_project_context`) for estimate + run, stored as `context` (sources, not text) on the message / round
- Rounds exclude the current conversation from retrieval; question runs don't. Earlier answers to nearly the same question are left out and only counted (`fresh_for`, `earlier_answers`), so asking again gives a fresh opinion
- `export.py`: conversation markdown/json, project json bundle (all document versions verbatim) and markdown; text reproduced exactly (fences sized to content)

**`durable.py`** / **`backup.py`** - Data safety (Part 6)
- `durable.atomic_write_json/bytes`: unique temp file in the same dir, fsync, `os.replace`, fsync dir. All JSON stores use it; `storage` serialises read-modify-write with an RLock
- `backup.startup_checks()` (first thing in `lifespan`): `REQUIRE_PERSISTENT_DISK` -> refuse to start unless the data root is a mount point; apply a queued restore; snapshot all data into `BACKUP_DIR` when `APP_VERSION` (`RENDER_GIT_COMMIT`, else a hash of `backend/*.py`) differs from the `.council-data.json` marker
- Snapshots hard-link original document versions (mode 0444, detected by mode bits not `os.access`, which is always true for root), copy JSON, use the SQLite backup API for `spending.db`; newest `BACKUP_KEEP` automatic ones kept, `before-restore-*` never pruned
- `build_archive()`: zip + `manifest.json` of SHA-256s (no knowledge.db: derived). `verify_archive()` checks paths (allow-list, no traversal), hashes, size (`MAX_RESTORE_BYTES`), data format. Restores are queued (`stage_restore`) and applied at the next start; `_swap_in` moves current data into `backups/*-before-restore-*` (nothing deleted) and drops the search index. Every move is journalled in `.restore-moves.json`; if a restore fails or is killed, all moves are undone, at once or at the next start. The app refuses to start on data it could not put back (`MixedData`)
- `durable.JsonCache`: parsed files by (inode, mtime, size). Its results are shared: never modify them (`projects.get_document` gives a fresh copy)
- CLI: `python -m backend.backup list|snapshot|archive|restore-snapshot NAME|restore-archive PATH`

**`planning.py`** / **`intelligence.py`** / **`router.py`** / **`runs.py`** - Orchestration
- `planning.plan_question()` is the single path from a question to a priced plan; the UI, the estimate endpoint and MCP all use it. `runs.start_run()` reserves and launches. Options that aren't understood are refused (422), never dropped
- Effort precedence: question > project > council; within a layer an explicit effort beats a profile. `fit()` maps an unsupported level to the nearest supported one and returns a note that is always shown. Levels come from the catalog, else `KNOWN_EFFORTS`, else generic
- Only automatic choices may step down to fit the money (excerpts, challenge, reasoning level), with a warning. Less research independence than the question called for always asks first (`plan["ask"]`). Anything the owner chose explicitly runs as asked or is refused
- `router.route()` is deterministic (regex), makes no paid call, and always returns a `reason`. Its word lists are English: `is_english()` False -> one strong model that may look things up, and the reason says so. `material` False (no documents or repository the models could open) -> no council just to "review our code". `needs_web()` includes plain questions of fact (`asks_facts`), which a model would otherwise answer from memory. `pick_roles()` always leaves one member without a role. When changing a rule, check questions it wasn't written for

**`research.py`**
- Three approaches (`resources.APPROACHES`): *economical* (one investigates, all get the findings, optional check by another model), *hybrid* (one gathers; members get exact passages without its conclusions and look further by themselves), *independent* (nothing shared before all have answered). What members found themselves is pooled only for stages 2 and 3
- Web searches run through a small model (`SEARCH_MODEL`) with the web search server tool; the investigating model writes the query and reads the results. `check_claims()` looks for each quote in what the researcher was shown, then opens cited pages (public addresses only, SSRF-safe, no model)
- `claim_status()` never shows a "verified fact" whose quote wasn't found. Records live in `RESEARCH_DIR`, scoped to a project; `find_similar()` offers reuse
- All web text is untrusted: it reaches models only inside the nonce fence
- A page is opened only if a search returned it or the owner's own words or material hold the link (`planning._links`, `Kit.links`, `found_pages`). A model's own address is never requested: it could carry text out

**`voting.py`**
- Per-evaluator random labels and order, own answers excluded, ballots validated deterministically (invalid ones are dropped, never repaired or retried), one vote per distinct base model, pairwise share, `insufficient` when there are too few independent voters. Ballots are translated back to canonical labels before anyone else reads them. Components rated separately (`combine|conflict|standalone|drop`)

**`investigate.py`** / **`packets.py`** / **`scope.py`** - Independent investigation
- One tool loop for the researcher, the checker and every member (`resources.TIERS`: quick/standard/deep). Read-only tools over project documents, register, pinned repositories and, if allowed, the web. Each step is a paid call through the tracker; before each, the worst case of that step and of the final answer must still fit. The model is told its real limits once, and when one is reached
- Every result goes into the evidence packet (content-addressed texts, manifest hash) and is redistributed to evaluators and the chairman under neutral labels; packets record per member what was opened, failed or cut. `examined` ranges must reflect what was really delivered: coverage claims depend on them
- `scope.py` picks context size and depth from the question (regex, free); limits may shrink both, always with a visible note

**`github_source.py`** / **`drive_source.py`** / **`safety.py`** / **`extract.py`** / **`transcribe.py`** - Sources
- Only repositories/folders listed on the project are reachable; GET only (plus token exchange). Repositories are pinned to a commit and unpacked to a SQLite cache, never to paths. Drive syncs only on request; no schedule
- `safety.py` refuses credential files and redacts secret-looking values before anything reaches a model or a packet; its patterns must stay linear in time. `whole()` cleans halves of characters, which can't be stored or sent
- `extract.py` derives text next to the untouched original, one file at a time in a child process (`python -m backend.extract`) with limits on memory and time and without the app's secrets; unread pages are recorded, never silently skipped. `transcribe.py` is an explicit, estimated, paid step
- Tests must fake both services (`tests/test_sources.py`); conftest clears any real `GITHUB_TOKEN`

**`checkpoints.py`** (with `runs.py`): progress saved after each step; `POST /conversations/{id}/resume` finishes the latest interrupted run, pricing only missing steps. Never resumes by itself

**`oauth.py`**: OAuth 2.1 for `/mcp` only (PKCE S256, CIMD, dynamic registration, resource, `iss`, rotating refresh tokens). Approval creates an `agents.py` entry with a $0 budget. `sources_api.py` holds the routes for connections, packets, resume, transcription, ratings and track record

**`performance.py`**: track record per model and area from votes and owner ratings, and whether evaluators favoured answers for being shown first or being longer (after 100 comparisons); informs, never changes assignments

**`semantic.py`**
- Static word vectors from the bundled `wordllama` weights read directly (no torch, no network). `available()` False -> keyword search only. Vectors are stored in the derived knowledge.db

**`chief_of_staff.py`**: project brief assembled from the register, no model

**`agents.py`** / **`mcp_server.py`** - External assistants (`docs/EXTERNAL-ASSISTANTS.md`)
- `/mcp`: stateless, tools-only MCP (2026-07-28 plus the older initialize handshake). Tokens stored as hashes in `AGENTS_PATH`, left out of backups and exports
- Scopes, project list and three budgets per token, plus the global `autonomous_*` allowance per assignment and month (default 0 = off) enforced inside `spending.reserve`. `agents.assignment()` puts similar or same-named requests under one allowance. Runs carry `source = agent:<id>`; identical requests within 24 h return the earlier result
- Questions in a project need the `knowledge` scope: the answer rests on its documents. Links in an assistant's text are not opened
- Never add a tool that changes settings, limits or the decision register

**`main.py`**
- `require_login` middleware gates every route except `PUBLIC_PATHS` (`/login`, `/api/health`, two static icons) and `/mcp` (its own bearer tokens); `/api/*` gets 401, pages redirect to `/login`. It first refuses non-GET requests from other sites (403, Origin / Sec-Fetch-Site)
- `body_limit.py` counts every request body while it arrives (413): 64 KB for whatever needs no sign-in, `MAX_DOCUMENT_BYTES` for documents, 8 MB otherwise. A new public path belongs in `allowed()`
- `CONTENT_POLICY` is sent with every response: no images, scripts or connections to other sites (an answer could otherwise leak text through an image URL). No inline scripts: the theme script is `frontend/public/theme-init.js`
- Login lockout keys on `auth.client_ip()` (the rightmost `TRUSTED_PROXY_HOPS` entry of X-Forwarded-For: uvicorn with `--forwarded-allow-ips='*'` would give the client-forgeable leftmost one) plus a global failure limit
- `/api/health` also probes that the data disk is writable (503 otherwise)
- Backups API: `GET /api/backups`, `POST /api/backups/snapshot`, `GET /api/backups/download`, `POST /api/backups/restore {name}`, `POST /api/backups/restore-upload` (zip, verified now, applied at restart), `DELETE /api/backups/restore`
- Health check is `/api/health` (not `/`); `/` serves the built SPA from `frontend/dist` when it exists
- Admin API: `GET /api/settings`, `POST/PUT/DELETE /api/configs[/{id}]`, `POST /api/configs/{id}/activate`, `PUT /api/settings/ui`, `GET /api/models`, `POST /api/models/validate`
- Before every council run `_prepare_council()` validates the active config against the catalog; any missing model -> HTTP 409 `model_unavailable`, nothing stored. Catalog unreachable -> no cost bound -> HTTP 503 `no_cost_bound`
- Modes: `mode` (+ `single_model`) on `/estimate` and `/message[/stream]`; `_prepare_council(mode)` validates only the models that mode calls
- Extended rounds: `POST /api/conversations/{id}/rounds/estimate` and `/rounds/stream` (`kind`: rebuttal | reconsideration) on the latest extended answer; reserved with `force_confirmation=True`, run kind recorded in `runs.kind`
- Perspectives: `GET/POST /api/perspectives`, `PUT/DELETE /api/perspectives/{id}`, `POST /api/perspectives/restore-defaults`
- Projects API: `GET/POST /api/projects`, `GET/PATCH/DELETE /api/projects/{id}` (delete only when empty), documents (multipart upload with `last_modified`, `GET` text, `/download` original bytes, `DELETE`), entries (`POST` owner, `POST /entries/from-ai` verbatim quote check, `PATCH`, `DELETE`), `GET /search?q=&types=`, `GET /export?format=json|markdown`; `POST /api/conversations {project_id}`, `GET /api/conversations?project_id=<id>|none`, `PATCH /api/conversations/{id}`, `GET /api/conversations/{id}/export`
- Spending API: `POST /api/conversations/{id}/estimate` (free preview), `GET /api/spending?period=`, `GET /api/spending/balance`, `PUT /api/spending/limits`
- `/message` and `/message/stream` require `idempotency_key` (+ `approved_max_usd` above the threshold); blocked runs return structured `detail: {code, message}` (402 limits, 409 confirmation/duplicate/busy). After reserving, the council runs as a background task that survives client disconnects; the stream ends with a `cost` event. Conversations include `costs` (per run) and `active_run`
- Stream emits a `council` event first; `stage1_complete`/`stage2_complete` include `failed_models`; the assistant message stores a `council` record of the config used
- FastAPI app with CORS enabled for localhost:5173 and localhost:3000 (`CORS_ORIGINS`)
- POST `/api/conversations/{id}/message` returns metadata in addition to stages
- Metadata includes: label_to_model mapping and aggregate_rankings

### Frontend Structure (`frontend/src/`)

**`App.jsx`**
- Main orchestration: manages conversations list, current conversation, settings, and the view (`chat` | `history` | `settings`)
- Mobile (<=768px): top bar + bottom tab nav, one view at a time; desktop: sidebar always visible
- The question draft lives in App so it survives tab switches and is restored if the council refuses to run
- Handles message sending and metadata storage
- Mode selector in the composer (remembered as `ui.default_mode`); rounds are requested from the answer, each opens the cost sheet in `round` mode (always requires approval)
- Composer: `QuestionOptions.jsx` (mode, intelligence, budget, research, one-off options) with data in `questionOptions.js`; `Further.jsx` (recommended investigation), `Marks.jsx`, `answers.js`; `ResearchReport.jsx`, `RunDetails.jsx` (why this route, efforts), `ExternalAssistants.jsx`, `IntelligenceSettings.jsx`
- Projects tab: `ProjectWorkspace.jsx` (Overview with `ProjectBrief`, Documents, Knowledge, Research, Explore, Settings with `ProjectIntelligence`); `SaveToProjectSheet.jsx` saves verbatim AI quotes; `ProjectSources.jsx` shows what was sent; history scope (all / none / project) is kept in localStorage
- `AssistantMessage.jsx` renders by mode; `Deliberation.jsx` holds the dissent record and rounds; `PerspectiveLibrary.jsx` edits the library

- `Stage2.jsx` (result, components, criteria, ballots, raw text), `Evidence.jsx`, `AnswerFeedback.jsx`, `TrackRecord.jsx`, `ProjectConnections.jsx`; `idempotency.js` makes keys

**`components/ChatInterface.jsx`**
- Multiline textarea (3 rows, resizable)
- Enter to send, Shift+Enter for new line; on touch devices Enter inserts a new line and only the Send button submits
- User messages wrapped in markdown-content class for padding

**`components/CouncilSettings.jsx` / `ModelPicker.jsx`**
- Mobile-first admin screen: saved councils, members, chairman, per-model reasoning, appearance
- `ModelPicker` is a full-screen sheet searching the live catalog (sort by price/context/newest, reasoning filter); manual ID entry only when the catalog is unreachable

**`components/SpendingDashboard.jsx` / `CostSheet.jsx` / `CostSummary.jsx` / `money.js`**
- Send flow in `App.jsx`: estimate -> blocked message, or confirmation sheet, or run; the idempotency key is stable per draft text until the server accepts it; the draft is cleared only on acceptance
- Spending tab: limit progress, balance, period breakdowns, per-conversation costs, editable limits

**`components/Collapsible.jsx`**
- Stage cards are collapsible; stages 1-2 start collapsed unless UI pref `expand_stages` is `all`

**`components/Stage1.jsx`**
- Tab view of individual model responses
- ReactMarkdown rendering with markdown-content wrapper

**`components/Stage2.jsx`**
- **Critical Feature**: Tab view showing RAW evaluation text from each model
- De-anonymization happens CLIENT-SIDE for display (models receive anonymous labels)
- Shows "Extracted Ranking" below each evaluation so users can validate parsing
- Aggregate rankings shown with average position and vote count
- Explanatory text clarifies that boldface model names are for readability only

**`components/Stage3.jsx`**
- Final synthesized answer from chairman
- Green-tinted background (`--success-soft`) to highlight conclusion

**Styling (`*.css`)**
- Light and dark themes via CSS variables in `index.css` (`:root` / `:root[data-theme='dark']`); `theme.js` resolves system/light/dark and `public/theme-init.js` applies it before first paint
- Use the CSS variables, never hard-coded colors; touch targets are >= 44px (`--touch` is 48px); inputs are 16px to avoid mobile zoom
- Primary color: #4a90e2 (blue)
- Global markdown styling in `index.css` with `.markdown-content` class
- 12px padding on all markdown content to prevent cluttered appearance

## Key Design Decisions

### Perspectives
- Library in settings (`perspectives`: id, name, instructions, builtin), seeded with 15 roles; editable/deletable/restorable; independent of models
- Each config maps member model -> perspective id (`perspectives`); a snapshot is stored in the message's `council` record so later library edits don't rewrite history

### Stage 2 Prompt Format
The Stage 2 prompt is very specific to ensure parseable output:
```
1. Evaluate each response individually first
2. Provide "FINAL RANKING:" header
3. Numbered list format: "1. Response C", "2. Response A", etc.
4. No additional text after ranking section
```

This strict format allows reliable parsing while still getting thoughtful evaluations. Step 1 also asks evaluators to flag unsupported or fabricated claims and says that agreement is not evidence. Rankings are read leniently (`voting._order`: remarks, ties, chains such as `P-1 > P-2`), but what is ambiguous is not counted.

### De-anonymization Strategy
- Models receive: "Response A", "Response B", etc.
- Backend creates mapping: `{"Response A": "openai/gpt-5.1", ...}`
- Frontend displays model names in **bold** for readability
- Users see explanation that original evaluation used anonymous labels
- This prevents bias while maintaining transparency

### Error Handling Philosophy
- Continue with successful responses if some models fail (graceful degradation)
- Never fail the entire request due to single model failure
- Log errors; the UI names the models that did not respond and why (e.g. HTTP 403 for a model the account may not use); ballots that were not counted are listed with the reason, and the cost details show a short error for each failed call

### UI/UX Transparency
- All raw outputs are inspectable via tabs
- Parsed rankings shown below raw text for validation
- Users can verify system's interpretation of model outputs
- This builds trust and allows debugging of edge cases

## Important Implementation Details

### Relative Imports
All backend modules use relative imports (e.g., `from .config import ...`) not absolute imports. This is critical for Python's module system to work correctly when running as `python -m backend.main`.

### Port Configuration
- Backend: 8001 (changed from 8000 to avoid conflict)
- Frontend: 5173 (Vite default); Vite proxies `/api`, `/login`, `/logout` to 8001 so dev is same-origin like production
- `frontend/src/api.js` uses relative URLs (`VITE_API_BASE` overrides); update `frontend/vite.config.js` if changing the backend port

### Deployment
- `Dockerfile` (multi-stage: Node builds the frontend, Python serves API + static files) and `render.yaml` Blueprint; see `DEPLOY.md`
- Conversations persist on a 10 GB Render disk at `/var/data` (`DATA_DIR=/var/data/conversations`)
- `storage.py` only accepts canonical UUID conversation IDs (prevents path traversal) and writes atomically

### Markdown Rendering
All ReactMarkdown components must be wrapped in `<div className="markdown-content">` for proper spacing. This class is defined globally in `index.css`.

### Model Configuration
Councils are configured in the app (Settings) and stored by `settings_store`. `backend/config.py` holds only the seed: openai/gpt-6.3-astra, anthropic/claude-opus-5.6, google/gemini-4-neon, with GPT-6.3 Astra as chairman per user preference. Chairman can be same or different from council members.

## Common Gotchas

1. **Module Import Errors**: Always run backend as `python -m backend.main` from project root, not from backend directory
2. **CORS Issues**: Frontend must match allowed origins in `main.py` CORS middleware
3. **Ranking Parse Failures**: If models don't follow format, fallback regex extracts any "Response X" patterns in order
4. **Missing Metadata**: Messages saved before metadata was persisted lack it
5. **Restore while running**: never swap data under a running server; queue it (`stage_restore`) and restart
6. **Tests and root**: tests run as root in CI containers, so permission checks must use mode bits

## Future Enhancement Ideas

- Token-level streaming of model answers (stages already stream as server-sent events)
- Export conversations to PDF (Markdown and JSON exist)
- Model performance analytics over time
- Custom ranking criteria (not just accuracy/insight)

## Testing Notes

CI: `.github/workflows/ci.yml` (pytest on Python 3.10 and 3.12, frontend lint + build, Docker build, `scripts/container-smoke.sh` and the Docker HEALTHCHECK). No secrets, no paid calls. `tests/test_audit.py` holds the Part 6 regression tests (auth, CSRF, cost accounting, prompt fences, persistence, large files, backups); `tests/test_anonymity.py` checks that no deliberation prompt reveals a model identity. `test_intelligence.py`, `test_research.py`, `test_platform.py` and `test_agents.py` cover profiles and routing, research, knowledge and decisions, and MCP; `test_voting.py`, `test_sources.py` and `test_oauth.py` cover ballots, connections/investigation/resume, and assistant sign-in (the official SDK client tests need Python >= 3.11); `test_resources.py` budgets, assignments and one-time approvals; `test_openrouter.py` streaming and the retry rule; `test_data_safety.py` interrupted imports, restores, index builds and Drive copies; `test_recovery.py` failed and unfinished answers, lost calls and what they cost; `test_protection.py` what must not leave the app and what hostile files, texts and requests can't do; `test_judgement.py` what models get to see of each other and what they are told is missing. A new behaviour is only tested if breaking it on purpose makes a test fail. `uv run pytest -n 4` runs in parallel.

Run `uv run pytest` for the backend suite (`tests/`): it mocks the catalog and the OpenRouter HTTP API (`FakeOpenRouter` via `httpx.MockTransport` in `conftest.py`), so it needs no network or API key and spends nothing. `tests/test_spending.py` covers estimates, limits, failures, interrupted runs and concurrent submissions; `tests/test_modes.py` covers every mode, perspectives, the chairman structure, the dissent record and extended rounds; `tests/test_projects.py` covers verbatim documents and versions, entry rules (no automatic promotion), search, retrieval in prompts and estimates, project isolation and exports. Run `npm run lint` and `npm run build` in `frontend/`.

## Data Flow Summary

```
User Query
    ↓
Stage 1: Parallel queries → [individual responses]
    ↓
Stage 2: Anonymize → Parallel ranking queries → [evaluations + parsed rankings]
    ↓
Aggregate Rankings Calculation → [sorted by avg position]
    ↓
Stage 3: Chairman synthesis with full context (10 required sections)
    ↓
Return: {stage1, stage2, stage3, metadata}
    ↓
(Extended only, each separately estimated + approved) Round: members rebut/reconsider → chairman updates synthesis
    ↓
Frontend: Display with tabs + validation UI
```

The entire flow is async/parallel where possible to minimize latency.
