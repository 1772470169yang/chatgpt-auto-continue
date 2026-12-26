#!/usr/bin/env python3
"""Unit and regression tests for chatgpt-auto-continue (v1.1.0)."""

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
            self.assertEqual(lt.limit_kind, "5h")
            self.assertEqual(lt.effective_resets_at, 1798037354)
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

    def test_detects_weekly_limit_accurately(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "rollout.jsonl"
            self._write_jsonl(
                p,
                [
                    {
                        "timestamp": "2026-12-25T05:03:46.000Z",
                        "ordinal": 3409,
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "rate_limits": {
                                "limit_id": "codex",
                                "primary": {"used_percent": 9.0, "window_minutes": 300, "resets_at": 1798192651},
                                "secondary": {"used_percent": 100.0, "window_minutes": 10080, "resets_at": 1798329878},
                            },
                        },
                    },
                    {
                        "timestamp": "2026-12-25T05:03:47.627Z",
                        "ordinal": 3410,
                        "type": "event_msg",
                        "payload": {
                            "type": "task_complete",
                            "completed_at": 1798175027,
                            "error": {
                                "message": "You\u2019ve hit your usage limit. Upgrade to Pro, or try again at Dec 27th, 2026 8:04 AM.",
                                "codex_error_info": "usage_limit_exceeded",
                            },
                        },
                    },
                ],
            )
            lt = cac.analyze_transcript_for_limit(p, "thread-weekly", title="抢票脚本")
            self.assertIsNotNone(lt)
            assert lt is not None
            self.assertFalse(lt.is_five_hour_limit)
            self.assertEqual(lt.limit_kind, "weekly")
            self.assertEqual(lt.effective_resets_at, 1798329878)

    def test_detects_automation_first_turn_limit_with_premium_null_token_count(self) -> None:
        """Regression test for 每日检查群消息 hitting weekly limit on turn 1 with limit_id=premium."""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "rollout.jsonl"
            self._write_jsonl(
                p,
                [
                    {
                        "timestamp": "2026-12-25T05:04:24.228Z",
                        "ordinal": 8283,
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "rate_limits": {
                                "limit_id": "premium",
                                "primary": None,
                                "secondary": None,
                            },
                        },
                    },
                    {
                        "timestamp": "2026-12-25T05:04:24.233Z",
                        "ordinal": 8284,
                        "type": "event_msg",
                        "payload": {
                            "type": "task_complete",
                            "completed_at": 1798175064,
                            "error": {
                                "message": "You\u2019ve hit your usage limit. Upgrade to Pro, or try again at Dec 27th, 2026 8:04 AM.",
                                "codex_error_info": "usage_limit_exceeded",
                            },
                        },
                    },
                ],
            )
            lt = cac.analyze_transcript_for_limit(p, "thread-auto", title="每日检查群消息")
            self.assertIsNotNone(lt)
            assert lt is not None
            self.assertEqual(lt.limit_kind, "weekly")
            self.assertIsNotNone(lt.effective_resets_at)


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
        self.assertTrue(snap.is_any_limited)
        self.assertFalse(snap.is_five_hour_recovered(recorded_resets_at=snap.primary_resets_at))

    def test_recovered_5h_snapshot_triggers(self) -> None:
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
        self.assertFalse(snap.is_any_limited)
        self.assertTrue(snap.is_five_hour_recovered(recorded_resets_at=old_reset))

    def test_weekly_early_recovery_on_account_switch_triggers(self) -> None:
        """Regression test: weekly limit hit yesterday (reset tomorrow), user switches account today."""
        now = time.time()
        old_weekly_reset = int(now) + 24 * 3600
        new_weekly_reset = int(now) + 7 * 24 * 3600
        snap = cac.RateLimitSnapshot(
            ok=True,
            fetched_at=now,
            ordinary_usage_allowed=True,
            primary_used_percent=4,
            primary_window_mins=300,
            primary_resets_at=int(now) + 18000,
            secondary_used_percent=3,
            secondary_window_mins=10080,
            secondary_resets_at=new_weekly_reset,
            rate_limit_reached_type=None,
        )
        self.assertTrue(
            snap.is_recovered(
                limit_kind="weekly",
                limit_event_ts=now - 25 * 3600,
                recorded_resets_at=old_weekly_reset,
                confirmed_limited_once=False,
            )
        )

    def test_does_not_false_trigger_within_15s_without_prior_limit_confirmation(self) -> None:
        now = time.time()
        snap = cac.RateLimitSnapshot(
            ok=True,
            fetched_at=now,
            ordinary_usage_allowed=True,
            primary_used_percent=10,
            primary_window_mins=300,
            primary_resets_at=int(now) + 10000,
            secondary_used_percent=10,
            secondary_resets_at=int(now) + 100000,
            rate_limit_reached_type=None,
        )
        self.assertFalse(
            snap.is_recovered(
                limit_kind="weekly",
                limit_event_ts=now - 3.0,
                recorded_resets_at=int(now) + 50000,
                confirmed_limited_once=False,
            )
        )


class TestWatcherEndToEndSimulated(unittest.TestCase):
    def test_simulated_multi_thread_weekly_recovery_resumes_both_threads(self) -> None:
        """Regression test: both 抢票脚本 and 每日检查群消息 resume sequentially when quota recovers."""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            r1 = td_path / "r1.jsonl"
            r2 = td_path / "r2.jsonl"
            state_path = td_path / "state.json"
            past_limit_ts = int(time.time()) - 25 * 3600  # 25 hours ago!

            for rp, ord_v in [(r1, 3410), (r2, 8284)]:
                with open(rp, "w", encoding="utf-8") as f:
                    f.write(
                        json.dumps(
                            {
                                "timestamp": "2026-12-25T05:04:00Z",
                                "ordinal": ord_v,
                                "type": "event_msg",
                                "payload": {
                                    "type": "task_complete",
                                    "completed_at": past_limit_ts,
                                    "error": {
                                        "message": "You\u2019ve hit your usage limit. Try again at Dec 27th, 2026 8:04 AM.",
                                        "codex_error_info": "usage_limit_exceeded",
                                    },
                                },
                            }
                        )
                        + "\n"
                    )

            lt1 = cac.analyze_transcript_for_limit(r1, "thread-ticket", title="抢票脚本")
            lt2 = cac.analyze_transcript_for_limit(r2, "thread-qq", title="每日检查群消息")
            assert lt1 is not None and lt2 is not None

            sent_to: list[str] = []

            def fake_deliver(thread_id: str, message: str, dry_run: bool = False, force: bool = False, nudge_refresh: bool = False):
                sent_to.append(thread_id)
                rp = r1 if thread_id == "thread-ticket" else r2
                ord_next = 3411 if thread_id == "thread-ticket" else 8285
                with open(rp, "a", encoding="utf-8") as f:
                    f.write(
                        json.dumps(
                            {
                                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                "ordinal": ord_next,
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
                primary_used_percent=4,
                primary_window_mins=300,
                primary_resets_at=int(time.time()) + 18000,
                secondary_used_percent=3,
                secondary_window_mins=10080,
                secondary_resets_at=int(time.time()) + 600000,
                rate_limit_reached_type=None,
            )

            watcher = cac.AutoContinueWatcher(
                message="Continue",
                five_hour_only=False,
                lookback_hours=168.0,
                grace_seconds=0.05,
                state_path=state_path,
                log_path=None,
            )

            with mock.patch.object(cac, "is_chatgpt_app_running", return_value=True), \
                 mock.patch.object(cac, "find_limited_threads", return_value=[lt1, lt2]), \
                 mock.patch.object(cac, "read_rate_limits_rpc", return_value=recovered_rpc), \
                 mock.patch.object(cac, "deliver_via_ui", side_effect=fake_deliver), \
                 mock.patch.object(cac, "send_macos_notification"), \
                 mock.patch.object(cac.time, "sleep"):
                res = watcher.tick()
                self.assertEqual(res["status"], "triggered")
                self.assertEqual(sent_to, ["thread-ticket", "thread-qq"])
                self.assertTrue(res["results"]["thread-ticket"])
                self.assertTrue(res["results"]["thread-qq"])

                # Second tick must NOT double-send
                res2 = watcher.tick()
                self.assertEqual(res2["status"], "watching_no_limited_threads")


if __name__ == "__main__":
    unittest.main(verbosity=2)
