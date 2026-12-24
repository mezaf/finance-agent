# Finance Agent Web App

This folder contains the Flask backend and static frontend (`web_app/frontend_static/`) for the Finance Agent project.

## Running the application

From the project root:

```bash
pip install -r web_app/requirements.txt
export FLASK_APP=web_app/app.py
flask run
```

Flask serves `web_app/frontend_static/index.html` directly at `/` — no separate Node.js or React build step is required. The static dashboard communicates with the Flask backend via `/api/*` endpoints.

## Notes

- Uploaded PDFs are stored in `uploaded_pdfs` (configurable via `UPLOAD_FOLDER`).
- Processed uploads are moved to `uploaded_pdfs/processed`.
- The backend reuses the existing statement ingestion, categorization, and analysis modules.
- The frontend (`web_app/frontend_static/index.html`) uses vanilla HTML/CSS/JS and Plotly.js for interactive charts, PDF statement upload, and the Finance Assistant side panel.

## Governance

All changes to this web application follow the project's Intent-Driven Development (IDD) workflow and role ownership rules defined in the root [`INTENT.md`](../INTENT.md) and [`AGENTS.md`](../AGENTS.md).
