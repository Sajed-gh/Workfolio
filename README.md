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

## Install and open the web app

Requires Python 3.11 or newer. From this project folder:

```
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m playwright install chromium
workfolio web
```

On Windows, activate the environment with `.venv\Scripts\activate`.

The app opens in your browser at **http://127.0.0.1:8765**. Keep the terminal  
running while using the app; press **Ctrl+C** to stop it.

To open it again later, activate the environment and run:

```
workfolio web
```

In **Profile & setup**, add your profile, resume, search preferences, and AI  
provider settings. Use **Check setup** to check installed dependencies. Browser  
applications also require Chrome or Chromium, Node.js/npm, and an installed,  
authenticated Claude Code CLI.

## What you can do in the web app

*   **Find jobs:** discover roles from configured sources or import a posting URL.
*   **Prepare documents:** analyze your resume, score fit, tailor resumes, and generate PDFs and cover letters.
*   **Review and apply:** approve resume versions and screening answers, preview forms, and start applications.
*   **Track progress:** manage application stages, notes, reminders, receipts, and follow-ups.
*   **Manage your workspace:** view analytics and task activity, set attempt and spending limits, export records, and back up or restore data.