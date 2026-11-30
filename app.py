from __future__ import annotations

import json
import os
import queue
import threading
from typing import Any

from flask import Flask, jsonify, render_template, request

from db import EventStore


def create_app(
    db_path: str | None = None,
    max_age_days: float | None = None,
    cleanup_interval: int | None = None,
    start_cleanup: bool = False,
) -> Flask:
    app = Flask(__name__)

    retention_days = (
        max_age_days
        if max_age_days is not None
        else float(os.environ.get("EVENT_RETENTION_DAYS", "7"))
    )
    interval_seconds = (
        cleanup_interval
        if cleanup_interval is not None
        else int(os.environ.get("CLEANUP_INTERVAL_SECONDS", "3600"))
    )

    store = EventStore(db_path=db_path)
    listeners: list[queue.Queue[dict[str, Any]]] = []
    listeners_lock = threading.Lock()
    cleanup_stop_event = threading.Event()
    cleanup_thread_lock = threading.Lock()
    cleanup_state: dict[str, threading.Thread | None] = {"thread": None}

    def broadcast(message: dict[str, Any]) -> None:
        with listeners_lock:
            active_listeners = list(listeners)
        for q in active_listeners:
            q.put(message)

    def cleanup_old_events(days: float | None = None) -> list[str]:
        target_days = retention_days if days is None else days
        deleted_ids = store.delete_older_than(days=target_days)
        if deleted_ids:
            broadcast(
                {
                    "action": "cleanup",
                    "deleted_ids": deleted_ids,
                    "deleted_count": len(deleted_ids),
                }
            )
        return deleted_ids

    def start_background_cleanup() -> None:
        with cleanup_thread_lock:
            if cleanup_state["thread"] is not None and cleanup_state["thread"].is_alive():
                return

            cleanup_stop_event.clear()
            cleanup_old_events()

            def _worker() -> None:
                while not cleanup_stop_event.wait(timeout=max(1, interval_seconds)):
                    try:
                        cleanup_old_events()
                    except Exception as exc:  # pragma: no cover - defensive logging
                        print(f"Background cleanup error: {exc}")

            thread = threading.Thread(
                target=_worker, name="event-cleanup-worker", daemon=True
            )
            thread.start()
            cleanup_state["thread"] = thread

    def stop_background_cleanup() -> None:
        cleanup_stop_event.set()
        with cleanup_thread_lock:
            thread = cleanup_state["thread"]
            cleanup_state["thread"] = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2)

    @app.route("/webhook", methods=["POST"])
    def webhook():
        # Receive the incoming JSON payload from Apprise or any webhook
        data = request.get_json(force=True, silent=True)
        if not data:
            return jsonify({"error": "No JSON provided"}), 400

        saved_event = store.add_event(data)
        print(f"Received message [{saved_event['id']}]: {data}")

        # Broadcast this event to all active browser dashboards
        broadcast({"action": "created", "event": saved_event})

        return jsonify({"status": "success", "event": saved_event}), 200

    @app.route("/events", methods=["GET"])
    def list_events():
        return jsonify({"events": store.list_events()}), 200

    @app.route("/events/older-than-week", methods=["DELETE"])
    def delete_older_than_week():
        raw_days = request.args.get("days")
        days = retention_days
        if raw_days is not None:
            try:
                days = float(raw_days)
            except ValueError:
                return jsonify({"error": "Invalid 'days' query parameter"}), 400
            if days < 0:
                return jsonify({"error": "'days' must be non-negative"}), 400

        deleted_ids = cleanup_old_events(days=days)
        return (
            jsonify(
                {
                    "status": "success",
                    "deleted_count": len(deleted_ids),
                    "deleted_ids": deleted_ids,
                }
            ),
            200,
        )

    @app.route("/events/<string:event_id>", methods=["DELETE"])
    def delete_single_event(event_id: str):
        removed = store.delete_event(event_id)
        if not removed:
            return jsonify({"error": "Event not found"}), 404

        broadcast({"action": "deleted", "id": event_id})
        return jsonify({"status": "deleted", "id": event_id}), 200

    @app.route("/stream")
    def stream():
        # Server-Sent Events (SSE) generator for real-time browser updates
        def event_stream():
            q: queue.Queue[dict[str, Any]] = queue.Queue()
            with listeners_lock:
                listeners.append(q)
            # Yield initial SSE comment immediately so response headers are sent right away
            yield ": connected\n\n"
            try:
                while True:
                    try:
                        # Wait for message with a timeout for keep-alive pings
                        payload = q.get(timeout=15)
                        yield f"data: {json.dumps(payload)}\n\n"
                    except queue.Empty:
                        # Send periodic keep-alive comment to keep connection alive
                        yield ": keep-alive\n\n"
            finally:
                with listeners_lock:
                    if q in listeners:
                        listeners.remove(q)

        response = app.response_class(event_stream(), mimetype="text/event-stream")
        response.headers["Cache-Control"] = "no-cache"
        response.headers["X-Accel-Buffering"] = "no"
        return response

    @app.route("/")
    def index():
        return render_template("index.html")

    app.store = store  # type: ignore[attr-defined]
    app.cleanup_old_events = cleanup_old_events  # type: ignore[attr-defined]
    app.start_background_cleanup = start_background_cleanup  # type: ignore[attr-defined]
    app.stop_background_cleanup = stop_background_cleanup  # type: ignore[attr-defined]

    if start_cleanup:
        start_background_cleanup()

    return app


app = create_app(start_cleanup=False)


if __name__ == "__main__":
    debug_mode = os.environ.get("FLASK_DEBUG", "true").lower() == "true"
    port = int(os.environ.get("PORT", "5000"))
    # Avoid starting duplicate cleanup threads in the Werkzeug reloader parent process
    if not debug_mode or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        app.start_background_cleanup()  # type: ignore[attr-defined]
    app.run(host="0.0.0.0", port=port, debug=debug_mode)
