# Connecting other AI assistants to the council

Other AI applications can consult the council, or read projects you choose, through the app's own
[MCP](https://modelcontextprotocol.io) endpoint: `https://YOUR-APP.onrender.com/mcp`.

**Paid use is off until you set an allowance.** Without one, an assistant can still read projects you gave it and ask
for estimates.

## What has and has not been verified

| | Status |
|---|---|
| Protocol, permissions, budgets, duplicate and loop protection | Automated tests |
| Official MCP Python SDK client over real HTTP, revisions 2026-07-28 and 2025-11-25 | Tested locally, with simulated models |
| OAuth sign-in (consent page, PKCE, client metadata documents or registration, token rotation, revocation) | Automated tests with a simulated client |
| ChatGPT, claude.ai and other apps using OAuth | **Not tested live.** Built from their published connector requirements |
| Claude Code, Codex, Gemini CLI | **Not tested live.** The setups below follow their documented options for HTTP servers with a bearer token |
| Consumer Gemini app | No official way to add a custom connector was found |

## Apps that sign in (ChatGPT, claude.ai)

Works from a phone browser; nothing runs on your own devices.

1. In the app's connector settings, add `https://YOUR-APP.onrender.com/mcp`. ChatGPT may require developer mode, and
   some plans don't offer custom connectors.
2. It opens a page of this app. Sign in, choose what the assistant may do and which projects it may see, and approve.
3. The assistant then appears under **Settings → External assistants**, with a $0 budget. Change or revoke it there.

Access tokens last an hour and renew themselves. Reusing an old renewal token ends the connection. On a host other than
Render, set `PUBLIC_URL` to the app's address.

## Tools that use a token

1. **Settings → External assistants → Add assistant.** Name it, choose what it may do, tick the projects it may see and
   set its budgets.
   - *Ask models and convene the council* (paid)
   - *Commission web research* (paid)
   - *Read the projects you select* (free)
2. Copy the token. It is shown once; the server keeps only a hash of it.
3. To allow paid consultations, open **Spending → Edit limits** and set **External assistants per day** and **per month**.
   Both must be above $0, and so must the assistant's own three budgets.
4. Add the server to the assistant. Keep the token in an environment variable, never in a file you commit.

**Claude Code**

```bash
claude mcp add --transport http llm-council https://YOUR-APP.onrender.com/mcp \
  --header "Authorization: Bearer $COUNCIL_TOKEN"
```

**Codex** (`~/.codex/config.toml`)

```toml
[mcp_servers.llm_council]
url = "https://YOUR-APP.onrender.com/mcp"
bearer_token_env_var = "COUNCIL_TOKEN"
```

**Gemini CLI** (`~/.gemini/settings.json`)

```json
{"mcpServers": {"llm-council": {"httpUrl": "https://YOUR-APP.onrender.com/mcp",
  "headers": {"Authorization": "Bearer $COUNCIL_TOKEN"}}}}
```

Check the connection with a free call first: ask the assistant to use `council_status`.

## Tools

| Tool | Cost | Purpose |
|---|---|---|
| `council_status` | free | What this token may do and what is left of its allowance |
| `estimate_consultation` | free | Maximum cost, and whether it would be allowed |
| `ask_model` | paid | One model's opinion, optionally in a role |
| `compare_models` | paid | Independent answers without synthesis |
| `convene_council` | paid | Answers, anonymous peer review and synthesis |
| `request_challenge` | paid | The strongest case against a plan |
| `commission_research` | paid | Web research checked by a second model |
| `get_consultation`, `list_consultations` | free | Results of this token's own consultations |
| `search_knowledge`, `review_decisions` | free | Permitted projects only |

`convene_council` also accepts a depth for looking through the project's sources; it is part of the estimate.

Paid tools return an ID at once. The assistant collects the result with `get_consultation`.

## Safeguards

- **Money.** A consultation must fit the assistant's per-consultation, daily and monthly budgets, the total for all
  assistants, any project budget and your overall limits. The strictest one decides. The confirmation step cannot be
  shown to an assistant, so these budgets replace it: set them no higher than you would approve unseen.
- **Loops and repeats.** An identical question within 24 hours returns the earlier result. Each token may start 10
  consultations an hour and make 200 requests an hour. Council models have no tool for calling the council.
- **Reach.** A token cannot read or change settings, limits, keys, other projects or other assistants' consultations. It
  cannot record a decision.
- **Authority.** Every result says that it is advice, not your decision, and permits nothing new.
- **Records.** Each call is listed under **Recent activity**, and each consultation appears in your History.
- **Revoking** takes effect at once. Tokens are left out of backups, so a restore cannot revive a revoked one.
