# Progress: council amendments (draft PR #3)

Durable record of the work on this branch, so it can be picked up from any session. How things work is in `CLAUDE.md`;
setup and costs are in `DEPLOY.md`, `CONNECTIONS.md` and `EXTERNAL-ASSISTANTS.md`.

**State:** built, reviewed and tested against simulated services. Not merged, not deployed, no paid call ever made.

## What exists, and how far it is proven

| Part | Tested automatically | Seen working for real |
|---|---|---|
| Resource profiles, assignments, one-time approvals, comparison with OpenRouter's totals | yes, incl. parallel requests and lost calls | no: simulated OpenRouter only |
| Economical, hybrid and fully independent research | yes | simulated models only |
| Automatic choice of mode, depth, approach and money | yes, on about 200 worded questions | rules run for real; unusual wording can still be misread |
| Blind ballots, one vote per model, withheld identities | yes | simulated models only |
| Combined proposal, independent challenge, recommended further investigation | yes | simulated models only |
| Saved progress, resuming, finishing a failed synthesis | yes, incl. a killed server | yes, locally |
| PDF, Word, Excel, CSV, image and code files | yes, incl. hostile and damaged files | real parsers, synthetic files |
| GitHub and Google Drive, read-only | yes | no: simulated services only |
| OAuth and tools for external assistants | yes, with the official client library | no: no real assistant connected |
| Backups and restores | yes, killed at every step | yes, locally |
| Phone interface | browser runs at 412 x 883 | not on a physical phone |

## Independent review

Three reviewers looked at the branch with fresh eyes: money and execution, security and data safety, and quality of
decisions. Everything material they found is fixed and has a test. The largest findings were:

- A lookup that broke could end the whole run, and a failed synthesis meant paying for everything again.
- Texts full of numbers were counted at a third to half of their real size, so such a call could cost more than its bound.
- A web address written by a misled model was requested, which could have carried private text out.
- A hostile document could exhaust memory, and a request body had no limit before sign-in.
- Asking again in a project showed the models their earlier answer, so it was no second opinion.
- Consequential questions in plain words got one answer instead of the council; plain facts were answered from memory.
- Ways of naming oneself got past the anonymity of the evaluation.

To check the tests themselves, 96 behaviours were broken on purpose, one at a time. Six went unnoticed and got a new or
sharper test; now each of the 96 makes a test fail.

## Not done, on purpose

- No unattended or scheduled work. Paid use by external assistants stays off ($0) until the owner activates it.
- No connection to Gemini notebooks: the official interface is a preview for personal accounts, and a shared Drive folder
  does the same job (see `CONNECTIONS.md`).
- No second server instance, database service or off-site backup: each needs a purchase or an account.
- An interrupted *extended round* is asked for again; only questions can be resumed.

## Waiting for the owner

1. Merging PR #3, which deploys it if the Blueprint is connected.
2. The first paid test: model names, prices, web search and settlement have never met the real OpenRouter.
3. Raising the limits (**Spending → Proposed budget → Fill in this budget**, then save) and, later, the allowance for
   assistants.
4. Connecting GitHub, Drive and a first assistant.

## Picking it up

`uv sync && uv run pytest -n 4` (no network, no keys, nothing spent), then `npm ci && npm run lint && npm run build` in
`frontend/`. The live limits in the code are the owner's ($1 / $5 / $5 / $25 / assistants $0) and must not be raised.
