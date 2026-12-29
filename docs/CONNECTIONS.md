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
- A changed file becomes a new version. A file removed from Drive keeps its imported versions.
- Google Docs, Sheets and Slides have no original file, so an export is stored (Markdown, Excel, PDF). Google limits
  these exports to about 10 MB; larger ones are listed as skipped.
- At most 5,000 files per sync and 100 MB per file. Every skipped file is listed with its reason.

## What a model can do with a connection

- Each member investigates on its own through tools that run on the server: list, search and read files, commit history,
  comparisons, pull requests. There is no tool that writes, runs code or opens other addresses.
- A repository is fixed at one commit for the whole run, so every member and evaluator refers to the same version.
- Files that normally hold credentials (`.env`, keys, service accounts) are refused, and values that look like secrets
  are blanked. This catches the common patterns, **not every secret**. Don't connect a repository that contains live
  credentials.
- What the models read is sent to their providers through OpenRouter. Check that you may share it.
- Text in files is treated as untrusted. Instructions inside it are not followed as yours, though no model is immune
  to being misled.
- Limits: 150 MB per repository download, 1 MB per file. Larger and binary files are listed as not readable.

## Not available

- **NotebookLM.** Google offers an official interface only in NotebookLM Enterprise, a paid Google Cloud product
  reported as a preview. Projects do the comparable work here: collections, search, timelines, comparison and cited
  answers.
- **Calling Gemini through OpenRouter** does not include your Google account, Drive or NotebookLM.
