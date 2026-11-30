# apprise-json-dashboard

A real-time Flask dashboard that receives Apprise JSON webhook notifications, persists them to a TinyDB NoSQL database, groups them by date with event timestamps, and updates connected browsers automatically over Server-Sent Events (SSE).

## Features

- **TinyDB NoSQL persistence**: Incoming `/webhook` JSON payloads are saved to `data/events.json` (configurable via `DB_PATH`).
- **Date-grouped dashboard**: Events are grouped by local calendar date with the exact event time shown on each card.
- **Dismiss / delete events**: Dismiss any individual event from the dashboard (`DELETE /events/<id>`), synced live across open tabs.
- **7-day retention cleanup**: Delete events older than one week manually from the dashboard (`DELETE /events/older-than-week`) or automatically via a background cleanup worker (on startup and every `CLEANUP_INTERVAL_SECONDS`, default `3600`).
- **Live UI updates**: New events, dismissals, and cleanups stream to connected browsers automatically via `/stream`.

## Running Locally

```bash
pip install -r requirements.txt
python app.py
```

Open `http://localhost:5000` in your browser and send a test webhook:

```bash
curl -X POST http://localhost:5000/webhook \
  -H "Content-Type: application/json" \
  -d '{"title": "Backup Complete", "body": "Nightly backup finished.", "type": "success"}'
```

## Docker

```bash
docker build -t apprise-json-dashboard .
docker run -p 5000:5000 -v $(pwd)/data:/app/data apprise-json-dashboard
```

## Environment Variables

- `DB_PATH` (default: `data/events.json`): Path to the TinyDB JSON database file.
- `EVENT_RETENTION_DAYS` (default: `7`): Age threshold in days for old-event cleanup.
- `CLEANUP_INTERVAL_SECONDS` (default: `3600`): Interval between automatic background cleanups.
- `FLASK_DEBUG` (default: `true`): Enable/disable Flask debug mode.
