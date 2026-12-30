# Connecting GitHub and Google Drive

The council can look through repositories and Drive folders **you add to a project**, and nothing else. Everything runs
on the server, so your phone and computer can be off. Both connections are read-only and optional: uploads work without
them.

**Status.** Built and tested against simulated GitHub and Google services. **Never run against the real ones.** After
setup, start with one small repository or folder and check **Evidence examined** under the answer.

All values below go into Render → **Environment** as secrets. Saving there restarts the app.

## GitHub

**Recommended: your own GitHub App.** Its access tokens last an hour and cover only the repositories you install it on.

1. GitHub → Settings → Developer settings → GitHub Apps → **New GitHub App**. Any homepage address will do. Turn the
   webhook off.
2. Repository permissions: **Contents: Read-only** and **Pull requests: Read-only** (Metadata is added by itself).
   Nothing else.
3. Create it, note the **App ID**, and generate a **private key** (a `.pem` file).
4. **Install App** → *Only select repositories* → tick the ones the council may read.
5. In Render set `GITHUB_APP_ID` and `GITHUB_APP_PRIVATE_KEY` (the whole text of the `.pem` file).

**Simpler: a fine-grained personal access token.** Give it an expiry date, *Only select repositories* and the same two
read-only permissions, and set it as `GITHUB_TOKEN`. It is one long-lived secret, so the App is safer.

Then, on the phone: project → **Settings → Connected sources → Add a repository**.

*Revoke:* remove the repository in the project (its cached copy goes too), or uninstall the App on GitHub.

## Google Drive

1. In Google Cloud, create a project, enable the **Google Drive API** and create a **service account** without any
   roles.
2. Create a JSON key for it and paste the whole file into `GOOGLE_SERVICE_ACCOUNT_JSON`. Some organisations block such
   keys.
3. In the app: project → **Settings → Connected sources** shows the service account's address. In Google Drive, share
   the folder with that address as **Viewer**.
4. Paste the folder's link in the app and tap **Copy new and changed files**.

*Revoke:* stop sharing the folder in Drive. Files already imported stay until you delete them in **Documents**.

How it behaves:

- Copies are made only when you tap. There is no schedule.
- A changed file becomes a new version. A file removed from Drive keeps its imported versions. A renamed or moved file
  isn't copied again.
- When Google is busy, the copy waits briefly and tries again, then says so. Other refusals are named: the Drive API is
  not switched on, the folder isn't shared with the address, or the owner doesn't allow copies.
- Google Docs, Sheets and Slides have no original file, so an export is stored (Markdown, Excel, PDF). Google limits
  these exports to about 10 MB; larger ones are listed as skipped.
- At most 5,000 files per sync and 100 MB per file. Every skipped file is listed with its reason.

## What a model can do with a connection

- Each member investigates on its own through tools that run on the server: list, search and read files, commit history,
  comparisons, pull requests. There is no tool that writes or runs code.
- A web page is opened only if a search returned it, or if the link stands in your question, your project instructions,
  or your own documents and records. An address a model makes up is never requested: it could carry text out.
- A repository is fixed at one commit for the whole run, so every member and evaluator refers to the same version.
- Files that normally hold credentials (`.env`, keys, service accounts) are refused, and values that look like secrets
  are blanked. This catches the common patterns, **not every secret**. Don't connect a repository that contains live
  credentials.
- What the models read is sent to their providers through OpenRouter. Check that you may share it.
- Text in files is treated as untrusted. Instructions inside it are not followed as yours, though no model is immune
  to being misled.
- Limits: 150 MB per repository download, 1 MB per file. Larger and binary files are listed as not readable.

## Gemini notebooks (NotebookLM)

Google renamed NotebookLM to *Gemini Notebook* in July 2026, and the same notebooks appear in the Gemini app. This app
doesn't connect to them. What Google offers, as of December 2026:

| Way | What it can do | Cost | For the council |
|---|---|---|---|
| Gemini app and Gemini Notebook, by hand | Everything, including chats, notes and audio | Free or your Google plan | No programmatic access |
| [Gemini Notebook API](https://developers.google.com/notebook/docs) and its MCP server | List and create notebooks, list and add sources. The MCP server can also return a source's text and ask a notebook. No access to chats or notes | Free while in preview, with rate limits | Possible later, see below |
| Gemini API, or Gemini through OpenRouter | The model only | Per use | Already used. Includes no notebook, no Drive, no Google account |
| Google Drive | The files themselves, read-only, with versions | Free | **Recommended** |
| [Notebook Enterprise](https://cloud.google.com/gemini-enterprise/gemini-notebook) | Company notebooks with an API | From $9 per person a month, at least 15 people | Not worth it for one owner |

**Recommended: one Drive folder as the common library.** Share a folder with the council's service account, and add the
same files to a Gemini notebook as Drive sources. You keep each document in one place, and every model works from the
originals with exact versions. Google says that Drive sources in a notebook update by themselves; the council copies
changes when you tap **Copy new and changed files**.

What notebooks do is covered in a project: collections, search by meaning, timelines, comparison, and answers that cite
the passage they rest on.

**Why there is no direct connection yet.** The Notebook API is a *public preview* for personal Google accounts, and may
change. It needs your own Google Cloud project and a Google sign-in for the app (a service account doesn't work), and a
sign-in in testing mode is expected to lapse after seven days. It would add text that is already in Drive. Worth
revisiting once Google declares it finished, or if you keep sources that exist only in notebooks. This was read in
Google's documentation; nothing was tried with a real account.

