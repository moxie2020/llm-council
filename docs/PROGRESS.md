# Implementation progress: completion and intelligence platform

Durable record so work can resume after an interruption. Branch: `claude/jolly-turing-60rnln`.
Constraints: no merge, no deploy, no paid or live API calls, spending limits unchanged, synthetic data only.

| Area | Backend | Tests | Mobile UI |
|---|---|---|---|
| Models, reasoning effort, intelligence profiles, automatic selection | done | done | done |
| Several seats per model, committees, 15 built-in roles | done | done | done |
| Automatic routing from natural language | done | done | done |
| Brainstorm; cross-examination, minority and develop rounds; follow-up questions | done | done | done |
| Web research: sources, quote checks, independent check, library, reuse | done | done (simulated) | done |
| Hybrid search, collections, linked projects, timeline, compare, possible conflicts | done | done | done |
| Decision register: types, conditions, supersession, history | done | done | done |
| Chief of staff brief | done | done | done |
| Project, research and assistant budgets | done | done | done |
| MCP endpoint, tokens, activity | done | done (official SDK client, local) | done |
| Settings migration v1 -> v2 (adds, never changes, saved councils) | done | done | done |

## Not verified (needs the owner, a live key or a live deployment)

- Any real model call, price or reasoning level; GPT-6.3 Astra account access; OpenRouter web search with chat completions
- Render deployment and a physical phone (checked in Chromium at 412 x 883 only)
- Claude Code, Codex, Gemini CLI and ChatGPT as clients of `/mcp`

Steps are in [DEPLOY.md](../DEPLOY.md) ("First checks with real models") and
[EXTERNAL-ASSISTANTS.md](EXTERNAL-ASSISTANTS.md).

## Not built

- Google Drive import (the version record reserves an `origin` for it) and NotebookLM (no suitable official API found)
- Images, PDF and other non-text documents
- Direct provider integrations (everything goes through OpenRouter)
- OAuth for assistants that cannot send a fixed bearer token
