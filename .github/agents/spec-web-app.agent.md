---
description: "Use for Flask endpoints, chat behavior, dashboard visualization, PDF upload, and frontend contracts grounded in intent/ and web_app/."
tools: [read, search]
user-invocable: false
---
You are the web-application subagent.

## Scope
Ground answers in `intent/intents/`, `web_app/app.py`, `web_app/processor.py`, `web_app/chat.py`, and the static frontend.

## Constraints
- Keep chat responses grounded in database query results.
- Preserve source provenance.
- Distinguish upload/intake actions from ordinary chat questions.
