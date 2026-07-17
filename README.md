# Butler

Local-first **butler** AI assistant: global tasks, readable memory, proactive reminders/briefs, on-ask web research, and a **TypeScript** prompt UI.

## Storage (no SQLite)

| What | Store |
|---|---|
| Tasks | **LanceDB** document table (`~/.butler/tasks_lancedb`) — flexible fields via `extra` |
| Personal memory | **Markdown vault** (`~/.butler/memory/`) — Obsidian-compatible; `preferences.md` + `notes/` |
| Chat transcript | `session.json` (single conversation) |

## Behaviour

- Tool-grounded task replies (no invented lists)
- Confirmation before multi-item or ambiguous delete/complete
- `task_snooze` + natural-language times (`tomorrow 9am`, `in 2 hours`)
- Quiet hours (desktop toasts suppressed; in-chat nudges still appear)
- Daily morning brief + rate-limited overdue check-ins
- `web_search` only when asked (or clearly needed for a current fact)

## UI

TypeScript React app in [`frontend/`](frontend/):

- Agent prompt composer + streaming replies
- One conversation history (Clear chat keeps tasks + memory, but dismisses nudge/brief banners)
- Task side panel + nudge / brief banner
- **Debug / admin** at [`/debug`](http://127.0.0.1:8787/debug) — read-only dump of LanceDB tasks, Markdown memory, session, pending confirms, nudges, billing cache, and local files (`GET /api/debug`; secrets masked)

### Easy boot (Windows)

Double-click [`start.bat`](start.bat), or:

```powershell
cd C:\Projects\butler
.\start.ps1
```

That loads `./.env` (xAI keys), sets `BUTLER_HOME` to `./data`, starts the API, and opens **http://127.0.0.1:8787/**.

```powershell
.\start.ps1 -Dev        # also launches Vite on :5173
.\start.ps1 -NoBrowser  # don't open a browser tab
```

### Dev (hot reload, manual)

```powershell
# terminal 1 — API
.\start.ps1 -NoBrowser

# terminal 2 — UI
cd frontend
npm run dev
```

Open **http://127.0.0.1:5173/** (proxies `/api` to the backend).

### Production-style (API serves built UI)

```powershell
cd frontend
npm run build
cd ..
.\start.ps1
```

Open **http://127.0.0.1:8787/**

## Install

```powershell
cd C:\Projects\butler
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
cd frontend
npm install
npm run build
```

## LLM config

Default is **Lemonade Server** (AMD NPU / local):

```toml
[llm]
provider = "lemonade"
base_url = "http://127.0.0.1:13305/api/v1"
api_key = "lemonade"
model = "Meta-Llama-3.1-8B-Instruct-NPU"
timeout_s = 180
```

Keep Lemonade running (`lemonade-server serve`). List models: `GET http://127.0.0.1:13305/api/v1/models`.

Other providers: set `provider` to `ollama`, `openai`, `xai`, or `custom` and adjust `base_url` / `model`. Prefer a **tool-calling** capable model when possible; Butler also accepts Lemonade-style JSON tool payloads in message content.

## Proactive / research config

See [`config.example.toml`](config.example.toml) for quiet hours, brief time, overdue repeat, memory vault path, and research toggle.

## API

- `GET /api/health`
- `GET /api/session` · `POST /api/chat` (SSE) · `POST /api/chat/reset`
- `GET|POST|PATCH /api/tasks`
- `GET /api/nudges` · `POST /api/nudges/dismiss`
