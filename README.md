# Workfolio

Workfolio is a local web app for finding jobs, checking fit, preparing resumes,  
and tracking applications. Its AI pipeline enriches job descriptions, scores  
matches against your profile, tailors resumes, and generates cover letters.

The application agent uses Claude Code and browser automation to navigate job  
sites, fill forms with your profile and reviewed answers, and upload your  
prepared documents. You can preview the workflow with a dry run and explicitly  
start real submissions after approving your materials. Submission results are  
checked for confirmation evidence; ambiguous results are held for review.

Profiles, documents, settings, and application history stay in your local  
workspace. AI requests send relevant job and resume content to your configured  
provider.

## Step 1: Open the project

Download or clone this project, then open the **Workfolio** folder in your editor
(for example, VS Code: **File → Open Folder**). Open a terminal in that folder
(**Terminal → New Terminal** in VS Code).

If your terminal opens somewhere else, change to the project folder first:

```sh
cd /path/to/Workfolio
```

Replace `/path/to/Workfolio` with the actual folder location. You should see
`README.md`, `pyproject.toml`, and `src` inside it.

## Step 2: Check Python

You need **Python 3.11 or newer**. Check your installed version:

```sh
python3 --version
```

On Windows, use `py --version`. If Python is missing or older than 3.11,
install a supported version from [python.org](https://www.python.org/downloads/),
then reopen your terminal. Use `py` instead of `python3` in the next step on Windows.

## Step 3: Create and activate a virtual environment

Run this once from the project folder to create an isolated environment for
Workfolio's dependencies:

```sh
python3 -m venv .venv
```

Activate it on Linux or macOS:

```sh
source .venv/bin/activate
```

On Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

On Windows Command Prompt:

```bat
.venv\Scripts\activate.bat
```

Your terminal will usually show `(.venv)` when the environment is active.
Keep using this terminal for the following installation and startup commands.

## Step 4: Install Workfolio

Install the project and its browser automation dependency:

```sh
python -m pip install -e .
python -m playwright install chromium
```

Wait for both commands to finish before continuing. You only need to install
once per environment, unless the project's dependencies change.

## Step 5: Open the web app

Start Workfolio:

```sh
workfolio web
```

The app opens in your browser at **http://127.0.0.1:8765**. If no browser window
opens, visit that address manually. Keep the terminal running while using the app.
You can open the app before configuring an API key.

## Step 6: Get a Gemini API key

1. Open the [Gemini API key page in Google AI Studio](https://aistudio.google.com/apikey).
2. Sign in with your Google account and complete any first-time setup or terms prompts.
3. If a key has already been created for you, open it. Otherwise, choose **Create API key** and select a project, creating or importing one if prompted.
4. Copy the API key. You will paste it into Workfolio in the next step.

Google's [API key setup guide](https://ai.google.dev/gemini-api/docs/api-key)
explains project creation and importing an existing Google Cloud project.
Keep your key private; do not put it in the README or commit it to the repository.

## Step 7: Connect Gemini in Workfolio

1. Return to the Workfolio browser tab.
2. Open **Profile & setup**, then **API keys & runtime**.
3. Paste your key into **GEMINI API KEY** (`GEMINI_API_KEY`).
4. Set **LLM MODEL** (`LLM_MODEL`) to the exact Gemini model ID you want to use, available to your account in Google AI Studio. This overrides the project's bundled default if that model is no longer available.
5. Leave **LLM URL** (`LLM_URL`) empty when using Gemini directly; a configured local endpoint takes priority over Gemini.
6. Click **Save runtime settings**. The key is encrypted and saved on your laptop; the key field stays blank afterward and shows a configured placeholder.
7. Click **Check setup** and review the results. This checks setup requirements; your first AI task will also confirm whether the key and selected model can make requests successfully.

If an AI task reports an invalid key, copy the key again and save it. For a
model-access error, check the model ID and your account's access in Google AI
Studio. For quota errors, check your project's usage and limits there.

## Step 8: Complete your profile and start using the app

In **Profile & setup**, complete these tabs:

- **Profile:** enter your experience, skills, contact details, and application information.
- **Resume:** paste or upload your resume text; optionally add a PDF copy.
- **Search preferences:** add target roles and locations, then save them.

Review screening answers and attempt or spending limits in **Answers & limits**.
Then use the web app to find jobs, prepare documents, review them, and track applications.

Gemini powers the AI document and matching features. Automated browser applications
also require Chrome or Chromium, Node.js/npm, and an installed, authenticated
Claude Code CLI. A Gemini API key alone does not configure that application agent.
Use **Check setup** to see which requirements are still missing.

## Stop and reopen the app

To stop the server, press **Ctrl+C** in its terminal.

Next time, open a terminal in the project folder, activate the existing environment
using the command for your operating system in Step 3, and run:

```sh
workfolio web
```

Your saved profile and API settings remain in your local workspace, so you do
not need to reinstall the app or create a new key each time.

## What you can do in the web app

*   **Find jobs:** discover roles from configured sources or import a posting URL.
*   **Prepare documents:** analyze your resume, score fit, tailor resumes, and generate PDFs and cover letters.
*   **Review and apply:** approve resume versions and screening answers, preview forms, and start applications.
*   **Track progress:** manage application stages, notes, reminders, receipts, and follow-ups.
*   **Manage your workspace:** view analytics and task activity, set attempt and spending limits, export records, and back up or restore data.

## Local API key storage

Keys entered in **API keys & runtime** are saved on the computer running Workfolio,
in `~/.workfolio/settings.enc` by default (or the workspace selected by
`WORKFOLIO_DIR`). The encryption key is stored beside it in `.settings.key`.
Both files are created with owner-only permissions on Unix. On Windows, access
also depends on the permissions of your Windows user folder.

Workfolio uses authenticated encryption rather than hashing: it must recover the
original API key to authenticate requests to Gemini. The saved key value is never
returned by the settings API or filled back into the web form. Entered keys use
password fields, and leaving a key blank preserves the saved value.

Existing workspace and project `.env` files are imported on startup and deleted
only after the encrypted settings have been written and verified. You no longer
need a project `.env`. Environment variables supplied to the process can still
override saved settings.

The encryption key stays on the same computer, so someone who can read both
files can decrypt the settings. This does not replace your laptop's account
security or disk encryption. Keys are sent to their configured provider when
making API requests. Ordinary backups exclude the encrypted settings and key;
explicit backups that include secrets contain both and must be kept private.

## Development checks

Install development tools in the activated virtual environment:

```sh
python -m pip install -e ".[dev]"
```

Run the same Python lint check used by GitHub before pushing:

```sh
python -m ruff check src/
```

To apply safe automatic fixes, run `python -m ruff check src/ --fix`, review
its changes, and rerun the check. Ruff checks syntax, unused code, import order,
and common Python mistakes. Its version and rules are pinned in this repository
so local checks and GitHub use the same configuration.

Optionally enable automatic checks before each commit:

```sh
pre-commit install
pre-commit run --all-files
```

The hook runs the same source check as CI. To run the separate test suite, use
`python -m pytest tests/ -q`.
