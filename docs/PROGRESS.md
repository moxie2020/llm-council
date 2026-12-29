# Progress: comprehensive amendment (draft PR #3)

Durable record of the work on this branch, so it can be picked up from any session.
How things work is in `CLAUDE.md`; setup is in `DEPLOY.md`, `CONNECTIONS.md` and `EXTERNAL-ASSISTANTS.md`.

| Part | Built and tested automatically | Seen working for real |
|---|---|---|
| Blind ballots, self-vote exclusion, one vote per model | yes | simulated models only |
| Combined proposal, alternative, independent challenge | yes | simulated models only |
| PDF, Word, Excel, CSV, image, code files | yes, with generated files | real parsers, synthetic files |
| GitHub and Google Drive, read-only | yes | no: simulated services only |
| Independent investigation, evidence packets | yes | simulated models only |
| Context size and depth by question, automatic committees | yes | rules run for real, wording coverage limited |
| Saved progress and resuming | yes, plus a killed server in a browser run | yes, locally |
| OAuth for external assistants | yes | no: no real client connected |
| Transcription, track records, ratings | yes | simulated models only |
| Phone interface | browser run at 412 x 883 | not on a physical phone |

## Not done, on purpose

- No unattended or scheduled work, no paid autonomous consultation (allowance stays $0).
- No NotebookLM integration (official interface is enterprise-only).
- No second server instance, database service or off-site backup: each needs a purchase or account decision.

## Known mismatch

With the prices reported in December 2026, a full council that investigates sources beyond a quick look exceeds the
$5 per-request limit. The app says so and reduces the depth; the limits were not changed. Figures are in `DEPLOY.md`.
