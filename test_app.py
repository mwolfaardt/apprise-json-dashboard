from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from app import create_app
from db import EventStore


class DashboardTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_events.json"
        self.app = create_app(db_path=str(self.db_path), start_cleanup=False)
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        self.app.stop_background_cleanup()
        self.app.store.close()
        self.temp_dir.cleanup()

    def test_webhook_persists_to_tinydb_and_lists_newest_first(self) -> None:
        res1 = self.client.post(
            "/webhook",
            json={"title": "First", "body": "First body", "type": "info"},
        )
        self.assertEqual(res1.status_code, 200)
        first_id = res1.get_json()["event"]["id"]

        time.sleep(0.02)
        res2 = self.client.post(
            "/webhook",
            json={"title": "Second", "message": "Second body", "type": "success"},
        )
        self.assertEqual(res2.status_code, 200)
        second_id = res2.get_json()["event"]["id"]

        list_res = self.client.get("/events")
        self.assertEqual(list_res.status_code, 200)
        events = list_res.get_json()["events"]
        self.assertEqual([e["id"] for e in events], [second_id, first_id])

        # Verify persistence by opening a fresh EventStore against the same TinyDB file
        reopened = EventStore(db_path=self.db_path)
        try:
            persisted = reopened.list_events()
            self.assertEqual(len(persisted), 2)
            self.assertEqual(persisted[0]["title"], "Second")
            self.assertEqual(persisted[0]["body"], "Second body")
        finally:
            reopened.close()

    def test_webhook_rejects_empty_json(self) -> None:
        res = self.client.post("/webhook", data="", content_type="application/json")
        self.assertEqual(res.status_code, 400)

    def test_dismiss_single_event(self) -> None:
        created = self.client.post(
            "/webhook", json={"title": "Alert", "body": "Disk almost full"}
        ).get_json()["event"]

        del_res = self.client.delete(f"/events/{created['id']}")
        self.assertEqual(del_res.status_code, 200)
        self.assertEqual(del_res.get_json()["status"], "deleted")

        events = self.client.get("/events").get_json()["events"]
        self.assertEqual(events, [])

        missing_res = self.client.delete(f"/events/{created['id']}")
        self.assertEqual(missing_res.status_code, 404)

    def test_delete_older_than_week(self) -> None:
        now = datetime.now(timezone.utc)
        old_event = self.app.store.add_event(
            {"title": "Old Event", "body": "8 days ago"},
            created_at=now - timedelta(days=8),
        )
        edge_recent_event = self.app.store.add_event(
            {"title": "Recent Event", "body": "6 days ago"},
            created_at=now - timedelta(days=6),
        )
        today_event = self.app.store.add_event(
            {"title": "Today Event", "body": "Now"},
            created_at=now,
        )

        res = self.client.delete("/events/older-than-week")
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["deleted_count"], 1)
        self.assertEqual(body["deleted_ids"], [old_event["id"]])

        remaining_ids = {
            item["id"] for item in self.client.get("/events").get_json()["events"]
        }
        self.assertEqual(remaining_ids, {edge_recent_event["id"], today_event["id"]})

    def test_background_cleanup_removes_old_events_on_start(self) -> None:
        now = datetime.now(timezone.utc)
        preseeded = EventStore(db_path=self.db_path)
        try:
            preseeded.add_event(
                {"title": "Expired", "body": "10 days old"},
                created_at=now - timedelta(days=10),
            )
            fresh = preseeded.add_event(
                {"title": "Fresh", "body": "1 day old"},
                created_at=now - timedelta(days=1),
            )
        finally:
            preseeded.close()

        self.app.stop_background_cleanup()
        self.app.store.close()

        self.app = create_app(
            db_path=str(self.db_path),
            cleanup_interval=60,
            start_cleanup=True,
        )
        self.client = self.app.test_client()

        events = self.client.get("/events").get_json()["events"]
        self.assertEqual([e["id"] for e in events], [fresh["id"]])

    def test_sse_stream_receives_create_delete_and_cleanup(self) -> None:
        now = datetime.now(timezone.utc)
        stale = self.app.store.add_event(
            {"title": "Stale", "body": "9 days old"},
            created_at=now - timedelta(days=9),
        )

        received_messages: list[dict] = []
        stream_response = self.client.get("/stream", buffered=False)
        iterator = stream_response.response

        # Consume initial ": connected" comment
        initial_chunk = next(iterator).decode("utf-8")
        self.assertIn(": connected", initial_chunk)

        def read_next_message() -> dict:
            while True:
                raw = next(iterator).decode("utf-8")
                for line in raw.splitlines():
                    if line.startswith("data: "):
                        return json.loads(line[len("data: ") :])

        created_holder: list[dict] = []

        def trigger_actions() -> None:
            time.sleep(0.05)
            post_res = self.client.post(
                "/webhook", json={"title": "Live", "body": "Streaming works"}
            )
            created_event = post_res.get_json()["event"]
            created_holder.append(created_event)
            time.sleep(0.05)
            self.client.delete(f"/events/{created_event['id']}")
            time.sleep(0.05)
            self.client.delete("/events/older-than-week")

        worker = threading.Thread(target=trigger_actions)
        worker.start()

        for _ in range(3):
            received_messages.append(read_next_message())

        worker.join(timeout=2)
        stream_response.close()

        self.assertEqual(received_messages[0]["action"], "created")
        self.assertEqual(received_messages[0]["event"]["id"], created_holder[0]["id"])
        self.assertEqual(received_messages[1], {"action": "deleted", "id": created_holder[0]["id"]})
        self.assertEqual(received_messages[2]["action"], "cleanup")
        self.assertEqual(received_messages[2]["deleted_ids"], [stale["id"]])

    def test_dashboard_page_renders(self) -> None:
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("Live Notification Dashboard", html)
        self.assertIn("Delete Older Than 7 Days", html)
        self.assertIn("/events/older-than-week", html)
        self.assertIn("/stream", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
