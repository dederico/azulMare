import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from app.services.report_state import (
    _json_safe,
    consume_report_draft_resume,
    ensure_report_session_defaults,
    pause_report_draft_for_inactivity,
    purge_expired_paused_report_states,
    report_draft_can_resume,
    report_draft_is_paused_for_inactivity,
    report_draft_resume_is_expired,
)


class ReportStateTests(unittest.TestCase):
    def test_datetime_state_is_json_serializable(self):
        timestamp = datetime(2026, 9, 8, 12, 30, tzinfo=timezone.utc)
        result = _json_safe({"timestamp": timestamp, "images": ["https://example.test/a.jpg"]})
        self.assertEqual(result["timestamp"], timestamp.isoformat())
        self.assertEqual(result["images"], ["https://example.test/a.jpg"])

    def test_pre_report_emergency_state_is_promoted_to_full_session(self):
        timestamp = datetime(2026, 11, 12, 22, 22, tzinfo=timezone.utc)
        session = {
            "declared_emergency": False,
            "report_intent_confirmed": False,
            "channel_id": 43943,
        }

        result = ensure_report_session_defaults(
            session,
            timestamp=timestamp,
            started_at=123.0,
        )

        self.assertIs(result, session)
        self.assertFalse(result["declared_emergency"])
        self.assertIsNone(result["location"])
        self.assertEqual(result["images"], [])
        self.assertEqual(result["image_descriptions"], [])
        self.assertEqual(result["pending_images"], [])
        self.assertEqual(result["pending_image_descriptions"], [])
        self.assertEqual(result["citizen_report_messages"], [])
        self.assertEqual(result["timestamp"], timestamp)
        self.assertEqual(result["started_at"], 123.0)
        self.assertEqual(result["channel_id"], 43943)

    def test_session_promotion_preserves_existing_report_values(self):
        session = {
            "declared_emergency": False,
            "location": "Vasconcelos",
            "images": ["https://example.test/a.jpg"],
            "image_prompted": True,
        }

        result = ensure_report_session_defaults(session, started_at=123.0)

        self.assertEqual(result["location"], "Vasconcelos")
        self.assertEqual(result["images"], ["https://example.test/a.jpg"])
        self.assertTrue(result["image_prompted"])

    def test_inactivity_pause_preserves_report_and_images_with_expiration(self):
        session = {
            "report_intent_confirmed": True,
            "images": ["https://example.test/report.jpg"],
            "pending_images": ["https://example.test/pending.jpg"],
        }

        paused = pause_report_draft_for_inactivity(
            session,
            ttl_seconds=24 * 60 * 60,
            now=100.0,
        )

        self.assertIsNot(paused, session)
        self.assertEqual(paused["images"], session["images"])
        self.assertEqual(paused["pending_images"], session["pending_images"])
        self.assertEqual(paused["inactivity_paused_at"], 100.0)
        self.assertEqual(paused["resume_expires_at"], 86500.0)
        self.assertTrue(report_draft_is_paused_for_inactivity(paused))
        self.assertTrue(report_draft_can_resume(paused, now=86499.0))
        self.assertFalse(report_draft_resume_is_expired(paused, now=86499.0))

    def test_inactivity_draft_expires_at_resume_deadline(self):
        paused = pause_report_draft_for_inactivity(
            {"report_intent_confirmed": True},
            ttl_seconds=60,
            now=100.0,
        )

        self.assertFalse(report_draft_can_resume(paused, now=160.0))
        self.assertTrue(report_draft_resume_is_expired(paused, now=160.0))

    def test_resume_marker_is_one_shot_and_keeps_report_fields(self):
        paused = pause_report_draft_for_inactivity(
            {
                "report_intent_confirmed": True,
                "pending_finalization_field": "selection7",
                "pending_images": ["https://example.test/report.jpg"],
            },
            ttl_seconds=60,
            now=100.0,
        )

        self.assertTrue(consume_report_draft_resume(paused))
        self.assertFalse(report_draft_is_paused_for_inactivity(paused))
        self.assertEqual(paused["pending_finalization_field"], "selection7")
        self.assertEqual(
            paused["pending_images"],
            ["https://example.test/report.jpg"],
        )
        self.assertFalse(consume_report_draft_resume(paused))

    def test_expired_paused_drafts_are_physically_purged(self):
        cursor = MagicMock()
        cursor.rowcount = 2
        connection = MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor

        with (
            patch(
                "app.services.report_state.ensure_report_state_storage",
                return_value=True,
            ),
            patch(
                "app.services.report_state._connect",
                return_value=connection,
            ),
        ):
            removed = purge_expired_paused_report_states(
                MagicMock(),
                now=86500.0,
            )

        self.assertEqual(removed, 2)
        self.assertIn("resume_expires_at", cursor.execute.call_args.args[0])
        self.assertEqual(cursor.execute.call_args.args[1], (86500.0,))
        connection.commit.assert_called_once_with()
        connection.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
