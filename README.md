# Homework Helper Squad

A Flask single-page study assistant powered by three persistent Backboard assistants: Explainer, Quizmaster, and Coach.

## Run locally

1. Create a virtual environment and install dependencies:
   ```bash
   python3 -m venv .venv  # Install python3-venv first if your system requires it.
   .venv/bin/python -m pip install -r requirements.txt
   ```
2. Copy `.env.example` to `.env` and set `BACKBOARD_API_KEY`.
3. Start the app:
   ```bash
   python app.py
   ```
4. Open `http://127.0.0.1:5000`.

On its first Backboard-backed request, the app creates the three assistants and persists their IDs in `agents.json`. Quiz answer keys remain in the server-side Flask session. Learning attempts are stored locally for the current browser session, and Coach uses Backboard assistant memory for persistent learning context.
