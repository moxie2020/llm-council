# Predeployment audit and readiness report (Part 6)

> **Superseded in part.** This is the Part 6 record. Later work added semantic search, web research, external assistants
> and new models; see [PROGRESS.md](PROGRESS.md) and [DEPLOY.md](../DEPLOY.md).

Date: 2026-12-17. Branch `claude/jolly-turing-60rnln`, draft PR #1. Scope: everything built in Parts 1–5, plus the Part 6 changes.

## How this audit was done

- **Inline review, not separate agents.** Separate review agents were requested "where available". Launching them was declined in this session, so the review was done inline by the same assistant that wrote Parts 1–5. Treat it as a self-review: a truly independent reviewer, human or separate agent, would still add value, especially on authentication and spending.
- **Truncated instruction.** The resume message ended mid-sentence at "Implement automated GitHub Actions testing,". The CI requirements were taken from the original Part 6 list.
- **Synthetic data only.** No Joyride document was accessed, imported or modified. No Google Drive or other external data was touched. Every test document is generated.
- **Nothing live.** No deploy, no purchase, no real API key, no paid model call, no request for credentials.

### Simulated vs live: what each check is

| Check | Kind | Result |
|---|---|---|
| Backend suite `uv run pytest` (121 tests) | **Simulated.** Model provider and catalog are mocked (`httpx.MockTransport`). | 121 passed |
| Frontend `npm run lint`, `npm run build` | Real tooling, local | Passed |
| Docker image build | **Real build, locally adapted.** This sandbox can't reach `ghcr.io` blobs or verify TLS inside builds. The local build therefore used a copy of the Dockerfile that installs the same uv series from PyPI and trusts the sandbox proxy CA. The unmodified Dockerfile is built by CI. | Built |
| Container smoke test (`scripts/container-smoke.sh`) | **Real container**, dummy settings, Docker volume as the "disk" | 12/12 checks passed |
| Docker `HEALTHCHECK` | Real container | Healthy after ~9 s |
| 90 MB synthetic archive through the real container | Real container | See below |
| Phone-sized browser check (Playwright Chromium, Galaxy-class viewport) | Real browser, local server | Passed after fixing a defect it found (C1) |
| GitHub Actions run 50163700958 (push) and 50163701048 (pull request) on commit `e648925` | **Real CI** on GitHub-hosted runners. Builds the **unmodified** Dockerfile (including the `ghcr.io` uv image). | All jobs passed: 121 tests on Python 3.10 and 3.12, lint, build, Docker build, 12/12 container checks, HEALTHCHECK healthy |
| Render deploy, Render disk, Render proxy headers, OpenRouter calls, Android device | **Not verified.** Needs a live deploy. | — |

Large-file measurement on the real image, with a 90 MB synthetic transcript of 1,349,000 lines:

- Upload and indexing took 20 s.
- The server process peaked at **72 MB** resident memory (`VmHWM`) across upload, indexing, JSON export, Markdown export and a full backup download.
- Search found the line; the downloaded bytes matched the SHA-256 of the original; the export text matched the original exactly.

## Findings by severity

Status: **Fixed** (with a regression test), **Mitigated** (risk reduced, some remains), **Open** (documented, owner decision or later work).

### Critical

| # | Finding | Status |
|---|---|---|
| C1 | **Found in this audit's own change, before commit.** The new cross-site check refused the real browser login. Chromium sends `Origin: null` on same-origin form posts under the app's `Referrer-Policy: no-referrer`, so the owner could not have signed in. Unit tests and curl had passed; a real browser caught it. | Fixed. `Origin: null` now falls back to `Sec-Fetch-Site`, and the referrer policy is `same-origin`. Covered by a regression test and the container smoke test. |

### High

| # | Finding | Status |
|---|---|---|
| H1 | **Login lockout bypass.** uvicorn runs with `--forwarded-allow-ips='*'`, so `request.client.host` is the *leftmost* `X-Forwarded-For` entry, which the client controls. Changing that header per attempt gave unlimited password guesses. | Fixed. The lockout uses the hop Render's proxy appends (`TRUSTED_PROXY_HOPS`), and a global limit of 30 failures per 15 minutes applies across all addresses. |
| H2 | **Silent settings loss.** A settings file that parsed but had no councils was replaced with the seed, erasing perspectives, spending limits and UI preferences. | Fixed. The file is backed up, then repaired in place; other keys are kept. |
| H3 | **Updates could erase data unnoticed.** Nothing checked the disk was mounted, there were no snapshots and no backup or restore. A Blueprint or plan change that dropped the disk would have run on temporary storage and lost everything at the next deploy. | Fixed. Added the `REQUIRE_PERSISTENT_DISK` start guard, an automatic snapshot before each new version runs, a full verified backup download and restore without deletion. |
| H4 | **Large archives.** The 2 MB limit read whole files into memory. Raising it naively would risk running out of memory on a 512 MB instance. | Fixed. Uploads stream to disk in 1 MB chunks and are indexed line by line. The limit is configurable (default 100 MB), with a free-space reserve, viewer paging and streamed exports. |

### Medium

| # | Finding | Status |
|---|---|---|
| M1 | No cross-site request defence beyond the SameSite=Lax cookie. | Fixed: Origin / Sec-Fetch-Site check on every state-changing request. |
| M2 | A call costing more than its bound was only counted up to the bound, so a run could exceed its reservation. | Fixed: the full overrun is deducted, so later calls in the run are refused instead. |
| M3 | Token estimates undercounted emoji and non-Latin text by up to about 4×. | Fixed: non-ASCII text is counted per UTF-8 byte. |
| M4 | Prompt injection: document text could imitate `[S#]` labels or "OWNER DECISION". | Mitigated: excerpts are fenced with a random per-run code, and models are told that only fenced headers are labels. Models can still be misled; the owner checks citations. |
| M5 | Writes had no fsync, used a shared fixed temp name, and concurrent updates to one conversation could be lost. | Fixed: unique temp file, fsync, atomic rename and per-store locks. |
| M6 | Project exports and the document viewer held entire files in memory. | Fixed: streamed to a temp file on the data disk; the viewer pages 1,000 lines at a time. |
| M7 | On Android, a dropped stream (screen off, app switch, network change) needed a manual refresh. | Fixed: the page polls while a run is active and refreshes on return to the tab or reconnect. The run itself already continued on the server. |
| M8 | The health check did not cover storage. | Fixed: `/api/health` returns 503 if the data disk is not writable. |
| M9 | No automated verification. | Fixed: GitHub Actions workflow (below). |
| M10 | **Chairman neutrality.** The chairman saw which model wrote each response and each evaluation (inherited from the original design). When the chairman is also a member (the current default), it could recognise its own answer, a known self-preference risk. | **Fixed (owner decision).** No deliberation prompt names a model: evaluations are numbered, and the chairman is told identities are withheld and that it may be a member. Members are asked not to state their identity. Identities stay stored, and an identity key is shown to the owner after deliberation. Residual: a model may still recognise its own writing style. |

### Low

| # | Finding | Status |
|---|---|---|
| L1 | One corrupt conversation file hid the whole history list. | Fixed: it is skipped and logged. |
| L2 | Sign-out deletes the cookie but cannot revoke a copied token (stateless sessions). | Open. Rotate `SESSION_SECRET` to sign out everywhere. |
| L3 | SQLite calls in the spending and search code run on the event loop. | Open. Fine for one owner; revisit only if latency is seen. |
| L4 | Earlier AI answers in a project were retrieved with their model names, including into stage 2 prompts. | Fixed with M10: excerpts sent to models say "a council member" or "the chairman"; the owner's source list keeps the model names. |
| L5 | The reasoning-token bound relies on providers honouring `max_tokens`. | Mitigated: overruns are now deducted (M2), and real costs come from the provider. |
| L6 | Snapshots live on the same disk as the data. | Open, documented: download a full backup regularly and keep it off Render. |
| L7 | The 1 GB disk was small for archives. | Fixed (owner decision): the Blueprint now creates a 10 GB disk (about $2.50 a month). |
| L8 | `TRUSTED_PROXY_HOPS=1` assumes Render adds exactly one `X-Forwarded-For` hop. | Unverified. If wrong, it fails safe: more lockout, not less, plus the global limit. |
| L9 | A search-index schema change rebuilds the index at startup; this deploy bumps the schema. With a near-full disk of archives, startup could take minutes. | Open. Empty on first deploy; measured at ~20 s per 90 MB. |

## Corrections made (Part 6)

- `backend/auth.py`, `backend/main.py`: forwarded-IP handling, global login limit, cross-site refusal (with the `Origin: null` fix), early 413 for oversized uploads, storage-aware health check, backup endpoints, streamed export.
- `backend/spending.py`: byte-aware token estimate; overruns deducted.
- `backend/knowledge.py`: nonce-fenced excerpts; streaming line chunker; index schema v2.
- `backend/projects.py`: streamed import with sha256, UTF-8 and size checks; free-space check; read-only originals; line windows; `origin` metadata on every version; cleanup of partial uploads.
- `backend/export.py`: streamed JSON and Markdown project exports.
- `backend/durable.py` (new): atomic, fsynced writes. Used by `storage.py`, `settings_store.py` and `projects.py`.
- `backend/backup.py` (new): disk guard, version snapshots, archive with manifest, verified restore queued for the next start (previous data moved aside, never deleted), CLI.
- `backend/settings_store.py`: repair without loss. `backend/storage.py`: locks and tolerance of corrupt files.
- Frontend: document pager, Backups card, automatic recovery of in-progress runs.
- `docker-entrypoint.sh`: temp files on the data disk.
- `render.yaml`: `REQUIRE_PERSISTENT_DISK`, size and space limits, `BACKUP_KEEP`.
- New: `.github/workflows/ci.yml`, `scripts/container-smoke.sh`, `tests/test_audit.py` (26 regression tests).
- Finalisation (owner decisions): anonymous deliberation in `backend/council.py` and `backend/knowledge.py`, identity key in `Stage3.jsx`, 10 GB disk in `render.yaml`, `tests/test_anonymity.py` (8 tests).

## Areas reviewed with no new defect found

- **Session cookies.** HMAC-signed, expiring, HttpOnly, Secure over HTTPS, SameSite=Lax. Comparison is constant-time. The app fails closed without a password.
- **Private data isolation.** Every route except `/login` and `/api/health` needs a session. IDs are validated as UUIDs (no path traversal). Project retrieval is scoped by project id; the existing isolation tests still pass.
- **Duplicate submissions, busy conversations, concurrent spending, interrupted runs.** Covered by the Part 3 tests, which still pass. Runs continue server-side after a client disconnect, and interrupted runs are marked at startup.
- **Council independence.** Stage 1 members see only the rules, their perspective, the question and project context, never another answer. Stage 2 is anonymised. The dissent record is computed from raw rankings, not by the chairman. Originals are never modified by rounds.
- **Document integrity.** Originals are stored byte for byte, read-only, with SHA-256. Downloads are the stored bytes. New uploads create new versions; nothing is overwritten.
- **Container.** Runs as uid 10001. The data directory is chowned at start. No secrets in the image or the repository (scanned).

## Semantic retrieval: recommendation (nothing implemented)

Current retrieval is SQLite FTS5 keyword search (BM25 with stemming). It is free, fast, and exact about what matched. It misses paraphrases: "staff turnover" does not find "driver retention fell".

| Option | Recurring cost | Privacy | Fit |
|---|---|---|---|
| A. Hosted embeddings through a paid API | Per token for indexing and each query; re-embedding on model change | Sends the archive to another provider | Not recommended now: a new paid service and a new data recipient. |
| **B. Local embeddings + hybrid ranking** | No API cost. Needs memory: roughly 150–300 MB with ONNX Runtime and a small model (e.g. `bge-small-en-v1.5`, 384 dimensions). | Stays on the server | **Recommended**, in steps below. |
| C. Have the council model rewrite queries before search | One cheap model call per question, inside the existing estimates | Question only | Possible stop-gap, but it adds spend to every run. |

Recommended path for option B, each step needing owner approval:

1. Add an optional embeddings table next to FTS (e.g. the `sqlite-vec` extension, or a plain BLOB column with brute-force cosine search; ~60k passages per 90 MB is fine brute-force).
2. Combine keyword and vector results with reciprocal rank fusion. Keep showing which passages matched and why.
3. Run embedding as a background job after import, with progress. Keyword search works immediately.
4. **Measure memory on the Starter instance (512 MB) first.** The app uses ~70 MB. If the model doesn't fit, the next instance size is a recurring cost increase (check Render pricing). Do not upgrade without approval.
5. Pin the model by hash and store the model id with each vector, so results are reproducible and re-indexing is explicit.

## Future Google Drive integration: readiness (nothing implemented)

Google Drive is the authoritative source for the Joyride reconstruction; GitHub holds a secondary copy. The design keeps Drive authoritative and the council's copies as read-only, versioned snapshots.

Already in place:

- Every stored version records `origin`. Today that is `{"type": "upload"}`. Reserved for Drive: `{"type": "google_drive", "file_id", "revision_id", "modified_time", "web_link"}`.
- `import_document` accepts a stream, an `origin` and the source's modification time.
- Identical bytes are detected by SHA-256 (no duplicate version). Changed bytes become a new version; nothing is overwritten or deleted.
- References already cite file, version, line range or JSON path, and import and source dates.

Proposed design for later:

- **Access.** Prefer a Google service account that the owner shares the Joyride folder with as **Viewer** only. This is read-only, revocable by unsharing, and needs no OAuth consent screen. (OAuth apps left in "testing" status issue refresh tokens that expire after 7 days, which would break unattended sync.) The service-account key would be a Render secret (`sync: false`), never committed. This repository is public.
- **Sync.**
  - List the folder with `files.list`, requesting `id, name, mimeType, modifiedTime, md5Checksum, headRevisionId, webViewLink`.
  - Skip files whose revision is unchanged.
  - Download the bytes. Export Google Docs as Markdown or plain text, and record that it is an export.
  - Import through the existing path with `origin` filled in.
  - A file removed in Drive is marked "removed at source", never deleted locally.
- **Version tracking.** Flag when Drive has a newer revision than the indexed one. Never let a sync rewrite the owner's register or decisions.
- **Attribution.** Show "Google Drive · revision · modified" with a link in `[S#]` references and in the Sources panel.
- **Cost.** The Drive API has no charge within normal quotas (verify at the time).

## Recurring hosting expenses

Prices are as last known and **not verified live**; check render.com/pricing and openrouter.ai before deploying.

| Item | Estimate | Notes |
|---|---|---|
| Render Starter web service | ~US$7 / month | Smallest instance that supports a disk |
| Render persistent disk | ~US$0.25 / GB / month | 10 GB in the Blueprint ≈ $2.50. Disks can grow, not shrink. |
| OpenRouter usage | Pay per use | Capped by the app: defaults $5/day, $25/month; confirmation above $1 per run |
| GitHub Actions | $0 | Public repository: standard runners are free |
| **Baseline total** | **~US$9.50 / month + model usage** | |

## Exact environment variables

Set in Render (the Blueprint creates them):

| Variable | Value | Required |
|---|---|---|
| `OPENROUTER_API_KEY` | Your OpenRouter key (entered in the dashboard, `sync: false`) | Yes |
| `COUNCIL_PASSWORD` | Your sign-in passphrase (`sync: false`) | Yes |
| `SESSION_SECRET` | Generated by Render | Yes |
| `SESSION_DAYS` | `30` | No |
| `DATA_DIR` | `/var/data/conversations` | Yes (must be on the disk) |
| `REQUIRE_PERSISTENT_DISK` | `true` | Strongly recommended |
| `MAX_DOCUMENT_BYTES` | `104857600` (100 MB) | No |
| `MIN_FREE_DISK_BYTES` | `134217728` (128 MB) | No |
| `BACKUP_KEEP` | `5` | No |

Optional, with defaults (normally leave unset):

- Paths, all next to `DATA_DIR`: `SETTINGS_PATH`, `SPENDING_DB_PATH`, `PROJECTS_DIR`, `KNOWLEDGE_DB_PATH`, `BACKUP_DIR` (`/var/data/backups`).
- Limits and login: `MAX_JSON_PARSE_BYTES` (16 MB), `MAX_RESTORE_BYTES` (5 GB), `TRUSTED_PROXY_HOPS` (1), `LOGIN_GLOBAL_MAX_FAILURES` (30), `MODEL_CATALOG_TTL`.
- Seeds and network: `COUNCIL_MODELS` and `CHAIRMAN_MODEL` (first start only), `TITLE_MODEL`, `CORS_ORIGINS`.
- Render sets `PORT` and `RENDER_GIT_COMMIT` itself.

## Backup and recovery procedure

1. **Automatic.** Each new version snapshots all data before first use. The newest 5 automatic snapshots are kept; pre-restore snapshots are never pruned.
2. **Off-site (owner, at least weekly and before risky changes).** Settings → Backups → **Download full backup**. Keep the zip outside Render. Its `manifest.json` lists a SHA-256 for every file.
3. **Restore.**
   1. Settings → Backups → **Restore…** (snapshot) or **Restore from a backup file…** (zip, verified first).
   2. Render → service → **Manual Deploy → Restart service**.
   3. Confirm the notice in Settings → Backups. The replaced data is in `backups/*-before-restore-*`.
4. **Shell alternative.** `python -m backend.backup list | snapshot | archive | restore-snapshot NAME | restore-archive PATH`, then restart.
5. **Recommended drill after first deploy.** Create a test conversation, download a backup, restore it, confirm the conversation is back. A restore has not yet been tried on Render itself.

## Step-by-step Android deployment

All steps work in Chrome on the Galaxy S24+.

1. **Review and merge.** On github.com: open PR #1. Check the **Checks** tab is green (backend, frontend, Docker). Tap **Ready for review**, then **Merge**. This is the owner's decision; it was not done here.
2. **OpenRouter.**
   1. On openrouter.ai: **Keys → Create key**. Optionally set a credit limit on the key as a second safety net.
   2. Add a small credit.
   3. Copy the key into your password manager.
3. **Password.** Create a passphrase of 4+ random words and save it in your password manager.
4. **Render.**
   1. dashboard.render.com → **New → Blueprint** → connect GitHub → choose `moxie2020/llm-council` (branch `master`).
   2. Enter `OPENROUTER_API_KEY` and `COUNCIL_PASSWORD` when asked.
   3. Check that the plan shows **Starter** and the disk shows **10 GB**.
   4. Tap **Apply**.
5. **Wait for "Live"** (first build takes a few minutes). If it fails with "not a mounted disk", the disk is missing: check the service's **Disks** page.
6. **Sign in** at the `…onrender.com` URL. Chrome menu **⋮ → Add to Home screen**.
7. **First checks** (live verification, a few cents at most):
   1. Settings: the council loads, and each model shows as available.
   2. Spending: lower the limits for the first day if you like (e.g. $1/day).
   3. Ask one short **Single** mode question. Confirm the estimate, the answer and the recorded cost.
   4. Then one **Council** question.
   5. Lock the screen during a run, unlock: the answer should appear without a manual refresh.
8. **Backups.**
   1. Settings → Backups: there must be no "not on a mounted persistent disk" warning.
   2. Tap **Download full backup** and keep the file.
   3. Do the restore drill (above).
9. **Projects.** Create a project with a small synthetic file first. Import real material only once you are satisfied.

## Remaining unverified functionality

- Anything that needs the live service:
  - Render build of the unmodified Dockerfile (CI builds it on GitHub; Render's builder is not exercised);
  - disk mount and ownership on Render;
  - `RENDER_GIT_COMMIT` being present at runtime (a code fingerprint is the fallback);
  - Render's `X-Forwarded-For` layout (L8);
  - Render's limits on 100 MB request bodies and long uploads over mobile networks;
  - restore and restart on Render.
- Real OpenRouter calls: model availability, actual token usage versus estimates, provider-reported `usage.cost`, reasoning-token behaviour, the balance endpoints.
- A real Android device: file picker behaviour for `.md`/`.json`, backgrounding during a stream, Add to Home screen. A Chromium phone emulation was used instead.
- Long-run behaviour: many months of data, an index rebuild over a full disk, many snapshots.
- Pricing figures.

## Finalisation (owner decisions, 2026-12-18)

1. **Anonymous deliberation throughout.**
   - No prompt to an evaluator, the chairman (stage 3 and round syntheses) or a round member names a model.
   - Evaluations are numbered. The chairman is told identities are withheld and that it may be one of the members.
   - Members are asked not to state their own identity.
   - Earlier AI output retrieved from a project is attributed to "a council member" or "the chairman".
   - Identities remain in the stored results and `metadata.label_to_model`. After deliberation the owner sees them in the Stage 2 tabs, the dissent record and a new identity key under each synthesis.
   - Residual risk: a model may recognise its own writing style, and an answer could still name its author despite the instruction. Stored answers are never edited.
2. **10 GB persistent disk** in `render.yaml` (about $2.50 a month).
3. **Regression tests** in `tests/test_anonymity.py`. They check every chairman, evaluator and round prompt of mocked council and extended runs for model IDs, model names and provider names, as well as the prompt builders, the member rule and anonymous project context. They also check that identities are preserved for the owner. Seven of the eight fail against the previous code; the eighth checks owner-side identities, which did not change.
4. **Checks rerun:**
   - Simulated: `uv run pytest` 129 passed.
   - Local: frontend lint and build; the container smoke test passed 12/12 on a fresh local build; a phone-sized Chromium check of the identity key.
   - GitHub Actions on the pushed commit: recorded in the PR description.
5. **Monitoring stopped:** the PR activity subscription was removed and the scheduled check-in deleted.

## Recommendation

**GO**, for an owner-only first deployment on Render, on these conditions:

1. The GitHub Actions run on this branch is green.
2. The owner performs the first-day live checks and the backup/restore drill (steps 7–8) before importing real Joyride material.
3. The two owner decisions (anonymous deliberation, 10 GB disk) are implemented; see the finalisation section above.

It becomes **NO-GO** if CI fails, if the live checks show estimates exceeded by real costs, or if the backup drill does not restore the test conversation.
