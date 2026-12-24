#!/usr/bin/env python3
"""Unit and live-environment verification tests for chatgpt-auto-continue."""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import chatgpt_auto_continue as cac


class TestTranscriptAnalysis(unittest.TestCase):
    def _write_jsonl(self, path: Path, lines: list[dict]) -> None:
        with open(path, "w", encoding="utf-8") as f:
            for obj in lines:
                f.write(json.dumps(obj, ensure_ascii=False) + "\n")

    def test_detects_five_hour_usage_limit_with_curly_apostrophe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "rollout.jsonl"
            self._write_jsonl(
                p,
                [
                    {
                        "timestamp": "2026-12-23T10:49:26.774Z",
                        "ordinal": 1742,
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "rate_limits": {
                                "limit_id": "codex",
                                "primary": {
                                    "used_percent": 100.0,
                                    "window_minutes": 300,
                                    "resets_at": 1798037354,
                                },
                                "secondary": {
                                    "used_percent": 59.0,
                                    "window_minutes": 10080,
                                    "resets_at": 1798329878,
                                },
                            },
                        },
                    },
                    {
                        "timestamp": "2026-12-23T10:49:27.376Z",
                        "ordinal": 1746,
                        "type": "event_msg",
                        "payload": {
                            "type": "task_complete",
                            "completed_at": 1798022967,
                            "error": {
                                "message": "You\u2019ve hit your usage limit. Upgrade to Pro, or try again at 10:49 PM.",
                                "codex_error_info": "usage_limit_exceeded",
                            },
                        },
                    },
                ],
            )
            lt = cac.analyze_transcript_for_limit(p, "thread-1", title="Test Chat")
            self.assertIsNotNone(lt)
            assert lt is not None
            self.assertTrue(lt.is_five_hour_limit)
            self.assertEqual(lt.primary_resets_at, 1798037354)
            self.assertEqual(lt.limit_event_ordinal, 1746)

    def test_ignores_thread_already_continued(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "rollout.jsonl"
            self._write_jsonl(
                p,
                [
                    {
                        "timestamp": "2026-12-23T10:49:27.376Z",
                        "ordinal": 10,
                        "type": "event_msg",
                        "payload": {
                            "type": "task_complete",
                            "completed_at": 1798022967,
                            "error": {
                                "message": "You've hit your usage limit.",
                                "codex_error_info": "usage_limit_exceeded",
                            },
                        },
                    },
                    {
                        "timestamp": "2026-12-23T14:50:00.000Z",
                        "ordinal": 11,
                        "type": "event_msg",
                        "payload": {"type": "user_message", "message": "Continue"},
                    },
                ],
            )
            lt = cac.analyze_transcript_for_limit(p, "thread-2")
            self.assertIsNone(lt)

    def test_distinguishes_weekly_limit_from_5h(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "rollout.jsonl"
            self._write_jsonl(
                p,
                [
                    {
                        "timestamp": "2026-12-23T10:49:26.774Z",
                        "ordinal": 1,
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "rate_limits": {
                                "limit_id": "codex",
                                "primary": {"used_percent": 40.0, "window_minutes": 300, "resets_at": 1798037354},
                                "secondary": {"used_percent": 100.0, "window_minutes": 10080, "resets_at": 1798329878},
                            },
                        },
                    },
                    {
                        "timestamp": "2026-12-23T10:49:27.376Z",
                        "ordinal": 2,
                        "type": "event_msg",
                        "payload": {
                            "type": "task_complete",
                            "completed_at": 1798022967,
                            "error": {"message": "You've hit your usage limit.", "codex_error_info": "usage_limit_exceeded"},
                        },
                    },
                ],
            )
            lt = cac.analyze_transcript_for_limit(p, "thread-weekly")
            self.assertIsNotNone(lt)
            assert lt is not None
            self.assertFalse(lt.is_five_hour_limit)


class TestRateLimitRecoveryLogic(unittest.TestCase):
    def test_limited_snapshot_is_not_recovered(self) -> None:
        snap = cac.RateLimitSnapshot(
            ok=True,
            fetched_at=time.time(),
            ordinary_usage_allowed=False,
            primary_used_percent=100,
            primary_window_mins=300,
            primary_resets_at=int(time.time()) + 3600,
            secondary_used_percent=59,
            rate_limit_reached_type="rate_limit_reached",
        )
        self.assertTrue(snap.is_five_hour_limited)
        self.assertFalse(snap.is_five_hour_recovered(recorded_resets_at=snap.primary_resets_at))

    def test_recovered_snapshot_triggers(self) -> None:
        old_reset = int(time.time()) - 10
        snap = cac.RateLimitSnapshot(
            ok=True,
            fetched_at=time.time(),
            ordinary_usage_allowed=True,
            primary_used_percent=0,
            primary_window_mins=300,
            primary_resets_at=old_reset + 18000,
            secondary_used_percent=59,
            rate_limit_reached_type=None,
        )
        self.assertFalse(snap.is_five_hour_limited)
        self.assertTrue(snap.is_five_hour_recovered(recorded_resets_at=old_reset))


class TestWatcherEndToEndSimulated(unittest.TestCase):
    def test_simulated_recovery_triggers_send_and_verifies_transcript(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            rollout = td_path / "rollout.jsonl"
            state_path = td_path / "state.json"

            with open(rollout, "w", encoding="utf-8") as f:
                f.write(
                    json.dumps(
                        {
                            "timestamp": "2026-12-23T10:49:26Z",
                            "ordinal": 100,
                            "type": "event_msg",
                            "payload": {
                                "type": "token_count",
                                "rate_limits": {
                                    "limit_id": "codex",
                                    "primary": {"used_percent": 100, "window_minutes": 300, "resets_at": int(time.time()) - 5},
                                    "secondary": {"used_percent": 59, "window_minutes": 10080, "resets_at": int(time.time()) + 100000},
                                },
                            },
                        }
                    )
                    + "\n"
                )
                f.write(
                    json.dumps(
                        {
                            "timestamp": "2026-12-23T10:49:27Z",
                            "ordinal": 101,
                            "type": "event_msg",
                            "payload": {
                                "type": "task_complete",
                                "completed_at": int(time.time()) - 300,
                                "error": {
                                    "message": "You\u2019ve hit your usage limit.",
                                    "codex_error_info": "usage_limit_exceeded",
                                },
                            },
                        }
                    )
                    + "\n"
                )

            lt = cac.analyze_transcript_for_limit(rollout, "sim-thread-1", title="Sim Chat")
            assert lt is not None

            def fake_deliver(thread_id: str, message: str, dry_run: bool = False, force: bool = False, nudge_refresh: bool = False):
                # Simulate ChatGPT writing a user_message event to the rollout file!
                with open(rollout, "a", encoding="utf-8") as f:
                    f.write(
                        json.dumps(
                            {
                                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                "ordinal": 102,
                                "type": "event_msg",
                                "payload": {"type": "user_message", "message": message},
                            }
                        )
                        + "\n"
                    )
                return {"ok": True, "method": "click-send", "submitted": True}

            recovered_rpc = cac.RateLimitSnapshot(
                ok=True,
                fetched_at=time.time(),
                ordinary_usage_allowed=True,
                primary_used_percent=0,
                primary_window_mins=300,
                primary_resets_at=int(time.time()) + 18000,
                secondary_used_percent=59,
                rate_limit_reached_type=None,
            )

            watcher = cac.AutoContinueWatcher(
                message="Continue",
                grace_seconds=0.1,
                state_path=state_path,
                log_path=None,
            )

            with mock.patch.object(cac, "is_chatgpt_app_running", return_value=True), \
                 mock.patch.object(cac, "find_limited_threads", return_value=[lt]), \
                 mock.patch.object(cac, "read_rate_limits_rpc", return_value=recovered_rpc), \
                 mock.patch.object(cac, "deliver_via_ui", side_effect=fake_deliver), \
                 mock.patch.object(cac, "send_macos_notification"):
                res = watcher.tick()
                self.assertEqual(res["status"], "triggered")
                self.assertTrue(res["results"]["sim-thread-1"])

                # Second tick must NOT double-send (idempotency check)
                res2 = watcher.tick()
                self.assertEqual(res2["status"], "watching_no_limited_threads")


if __name__ == "__main__":
    unittest.main(verbosity=2)
