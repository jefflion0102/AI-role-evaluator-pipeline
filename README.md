# Mercor Job Evaluation Agent

Automated cloud pipeline built in Python to monitor job listings on Mercor, evaluate role fit using the Gemini API, generate tailored PDF resumes, and send real-time notifications via Telegram.

## How It Works

1. **Browser Automation (Playwright):** Navigates job listings and extracts role details while handling pagination and dynamic page states.
2. **Deduplication State (`seen_jobs.json`):** Tracks previously evaluated job IDs/URLs so roles are not processed repeatedly across runs.
3. **AI Fit Evaluation & Resume Tailoring (Gemini API):** Evaluates job requirements against a base resume (`cv_base.txt`), assigns a fit score, highlights relevant angles, and generates a tailored PDF resume.
4. **Telegram Alerts:** Sends job summaries, links, and tailored PDF attachments directly to Telegram, with a plain-text fallback if Markdown formatting fails.
5. **Scheduled Execution (GitHub Actions):** Runs automatically on a schedule in the cloud and persists updated state files back to the repository.

## Tech Stack

- **Language:** Python
- **Browser Automation:** Playwright
- **LLM / AI:** Gemini API
- **Notifications:** Telegram Bot API
- **CI/CD & Scheduling:** GitHub Actions

## Security & Configuration

API keys, bot tokens, and chat IDs are managed via environment variables / GitHub Actions Secrets rather than hardcoded in the repository.
