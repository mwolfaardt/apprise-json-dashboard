from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
from typing import Any
import uuid

from tinydb import Query, TinyDB


def _normalize_payload(payload: Any) -> dict[str, Any]:
    """Ensure arbitrary JSON webhook payloads map cleanly to event fields."""
    if isinstance(payload, dict):
        title = payload.get("title") or "Notification"
        body = payload.get("body")
        if body is None:
            body = payload.get("message")
        if body is None:
            body = json.dumps(payload, indent=2)
        event_type = payload.get("type") or "info"
        raw_payload: Any = payload
    else:
        title = "Notification"
        body = json.dumps(payload, indent=2)
        event_type = "info"
        raw_payload = payload

    return {
        "title": str(title),
        "body": body if isinstance(body, str) else json.dumps(body, indent=2),
        "type": str(event_type).lower(),
        "payload": raw_payload,
    }


class EventStore:
    """Thread-safe TinyDB-backed NoSQL store for dashboard events."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        resolved_path = Path(db_path or os.environ.get("DB_PATH", "data/events.json"))
        resolved_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = str(resolved_path)
        self._lock = threading.Lock()
        self._db = TinyDB(self.db_path)
        self._events = self._db.table("events")

    def add_event(
        self, payload: Any, created_at: datetime | None = None
    ) -> dict[str, Any]:
        """Persist a webhook event and return the stored document."""
        now = created_at or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        else:
            now = now.astimezone(timezone.utc)

        normalized = _normalize_payload(payload)
        doc: dict[str, Any] = {
            "id": uuid.uuid4().hex,
            "title": normalized["title"],
            "body": normalized["body"],
            "type": normalized["type"],
            "created_at": now.isoformat(),
            "timestamp": now.timestamp(),
            "payload": normalized["payload"],
        }

        with self._lock:
            self._events.insert(doc)
        return dict(doc)

    def list_events(self) -> list[dict[str, Any]]:
        """Return all stored events ordered newest first."""
        with self._lock:
            docs = [dict(doc) for doc in self._events.all()]
        docs.sort(key=lambda item: float(item.get("timestamp", 0)), reverse=True)
        return docs

    def delete_event(self, event_id: str) -> bool:
        """Delete a single event by its ID. Returns True if removed."""
        event_query = Query()
        with self._lock:
            removed_doc_ids = self._events.remove(event_query.id == event_id)
        return len(removed_doc_ids) > 0

    def delete_older_than(
        self, days: float = 7.0, now: datetime | None = None
    ) -> list[str]:
        """Delete events older than `days` days and return the removed event IDs."""
        reference = now or datetime.now(timezone.utc)
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=timezone.utc)
        else:
            reference = reference.astimezone(timezone.utc)

        cutoff_ts = reference.timestamp() - (days * 86400.0)
        event_query = Query()

        with self._lock:
            stale_docs = self._events.search(event_query.timestamp < cutoff_ts)
            deleted_ids = [
                str(doc["id"]) for doc in stale_docs if doc.get("id") is not None
            ]
            if deleted_ids:
                self._events.remove(event_query.timestamp < cutoff_ts)

        return deleted_ids

    def close(self) -> None:
        """Close the underlying TinyDB handle."""
        with self._lock:
            self._db.close()
