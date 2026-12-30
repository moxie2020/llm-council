# LLM Council

![llmcouncil](header.jpg)

The idea of this repo is that instead of asking a question to your favorite LLM provider (e.g. OpenAI GPT 5.1, Google Gemini 3.0 Pro, Anthropic Claude Sonnet 4.5, xAI Grok 4, eg.c), you can group them into your "LLM Council". This repo is a simple, local web app that essentially looks like ChatGPT except it uses OpenRouter to send your query to multiple LLMs, it then asks them to review and rank each other's work, and finally a Chairman LLM produces the final response.

In a bit more detail, here is what happens when you submit a query:

1. **Stage 1: First opinions**. The user query is given to all LLMs individually, and the responses are collected. The individual responses are shown in a "tab view", so that the user can inspect them all one by one.
2. **Stage 2: Review**. Each individual LLM is given the responses of the other LLMs. Under the hood, the LLM identities are anonymized so that the LLM can't play favorites when judging their outputs. The LLM is asked to rank them in accuracy and insight.
3. **Stage 3: Final response**. The designated Chairman of the LLM Council takes all of the model's responses and compiles them into a single final answer that is presented to the user.

## Vibe Code Alert

This project was 99% vibe coded as a fun Saturday hack because I wanted to explore and evaluate a number of LLMs side by side in the process of [reading books together with LLMs](https://x.com/karpathy/status/1990577951671509438). It's nice and useful to see multiple responses side by side, and also the cross-opinions of all LLMs on each other's outputs. I'm not going to support it in any way, it's provided here as is for other people's inspiration and I don't intend to improve it. Code is ephemeral now and libraries are over, ask your LLM to change it in whatever way you like.

## Setup

### 1. Install Dependencies

The project uses [uv](https://docs.astral.sh/uv/) for project management.

**Backend:**
```bash
uv sync
```

**Frontend:**
```bash
cd frontend
npm install
cd ..
```

### 2. Configure API Key

Create a `.env` file in the project root:

```bash
OPENROUTER_API_KEY=sk-or-v1-...
```

Get your API key at [openrouter.ai](https://openrouter.ai/). Make sure to purchase the credits you need, or sign up for automatic top up.

### 3. Configure Models (Optional)

Choose models in the app under **Settings**. The first council is seeded with GPT-6.3 Astra (chairman), Claude Opus 5.6 and Gemini 4 Neon; `COUNCIL_MODELS` and `CHAIRMAN_MODEL` in `.env` change that seed.

## Running the Application

**Option 1: Use the start script**
```bash
./start.sh
```

**Option 2: Run manually**

Terminal 1 (Backend):
```bash
uv run python -m backend.main
```

Terminal 2 (Frontend):
```bash
cd frontend
npm run dev
```

Then open http://localhost:5173 in your browser.

## Tech Stack

- **Backend:** FastAPI (Python 3.10+), async httpx, OpenRouter API
- **Frontend:** React + Vite, react-markdown for rendering
- **Storage:** JSON files in `data/conversations/`
- **Package Management:** uv for Python, npm for JavaScript

## Cloud deployment

This fork can be deployed to Render with password-protected access. See [DEPLOY.md](DEPLOY.md).

For local use, set `COUNCIL_PASSWORD` in `.env` (see `.env.example`). The app now requires sign-in even locally.

## Modes and perspectives

Ask in plain language and **Automatic** picks the smallest process that suits the question, says why, and shows the usual and the highest cost first. Or choose **Single**, **Compare** (independent answers only), **Council** (the original three stages, with a structured chairman synthesis), **Extended** (council plus further rounds, each with its own approved estimate), **Brainstorm** or **Web research**.

Three more choices are independent of the mode, and of each other:

- **Intelligence**: Economy, Balanced, High or Maximum, for a question, a project, a council or one model.
- **Research**: *economical* (one model investigates for all), *hybrid* (one gathers sources; each member judges them and looks further) or *fully independent* (nothing is shared until all have answered).
- **Budget**: Economy, Balanced, Deep or Exceptional, the most an assignment may use. Unused money is released.

Members can be given a perspective from an editable library, such as Financial analyst or Devil's advocate. Identities stay hidden from the models during review, synthesis and every further round, and are shown to you afterwards. Nobody votes on their own answer, and each distinct model has one vote however many seats it holds. The chairman must report disagreements, the strongest dissent and unsupported assumptions, and the final decision stays with you. See [DEPLOY.md](DEPLOY.md#operating-modes-council-tab).

## Other AI assistants

Tools that speak MCP can consult the council within budgets you set. This is off until you set an allowance. See [docs/EXTERNAL-ASSISTANTS.md](docs/EXTERNAL-ASSISTANTS.md).

## Projects

Projects keep separate conversations, original documents (PDF, Word, Excel, CSV, images, source code, Markdown, text and JSON, stored verbatim with versions), persistent instructions and a knowledge register. The register separates owner decisions (with reasons, conditions and what replaced them) from AI recommendations, assumptions, risks, open questions and more; AI output is never promoted to a decision automatically. Questions in a project draw on that project's material through local search by words and by meaning (no extra service or cost), with every excerpt labelled and referenced. Conversations and projects export to Markdown or JSON. See [DEPLOY.md](DEPLOY.md#projects-projects-tab).

Members can also look through a project's documents and connected GitHub repositories themselves, each independently and read-only, before answering. The answer records what each one examined and what it could not. Google Drive folders can be copied into a project on request. See [docs/CONNECTIONS.md](docs/CONNECTIONS.md).

## Spending controls

Every run is estimated before it is sent, and its maximum is reserved against limits enforced on the server: per assignment, day and month. Runs above your approval limit ($1 at first) need confirmation. Before each call its worst case is checked against what is left, so a run can't grow past what was approved. A single run may go above the limits only with a one-time approval for an amount you type in, if you have switched that on. The costs OpenRouter reports are recorded by model, stage and conversation, and can be compared with OpenRouter's own totals. The app never buys credits. Details and their limits: [DEPLOY.md](DEPLOY.md#spending-controls-spending-tab).

## Backups and verification

Everything is stored on one persistent disk. A snapshot is taken automatically before each new version first runs, and **Settings → Backups** offers a full download (a zip with a SHA-256 manifest) and a restore that never deletes the data it replaces. See [DEPLOY.md](DEPLOY.md#backups-and-recovery-settings--backups).

GitHub Actions (`.github/workflows/ci.yml`) runs the backend tests, frontend lint and build, builds the Docker image and smoke-tests the container. It uses no secrets and makes no paid API calls. The predeployment audit and readiness report are in [docs/READINESS-PART6.md](docs/READINESS-PART6.md).
