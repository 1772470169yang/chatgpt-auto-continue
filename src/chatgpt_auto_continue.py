#!/usr/bin/env python3
"""
ChatGPT / Codex Desktop (com.openai.codex) Usage Limit Auto-Continue Watcher.

Adapted for ChatGPT.app / Codex Desktop (tested on 26.1218.42203 & 26.1218.51550,
codex-cli 0.180.0-alpha.5 / 0.180.0-alpha.5.1):
- Detects usage limit stops ("You've hit your usage limit" / usage_limit_exceeded)
  across BOTH 5-hour and weekly limits (including automation/heartbeat threads whose
  first turn hits a limit with `limit_id: "premium"` and no prior `codex` token_count).
- Tracks un-resumed limited threads for up to 7 days (`lookback_hours=168`) so
  multi-day weekly pauses or sleep/wake periods are never silently dropped.
- Queries live `account/rateLimits/read` JSON-RPC via `codex app-server --stdio` and
  detects recovery from 5-hour reset, weekly reset, added credits, or account switch.
- Resumes all affected threads sequentially via deep-link (`codex://threads/<id>`)
  + native Swift ProseMirror UI helper (avoiding Desktop `thread-store conflict`),
  falling back to `codex exec resume` when Desktop is closed and unlocked, then
  verifies in each thread's transcript that a new turn actually started.
"""

from __future__ import annotations

import argparse
import datetime
import fcntl
import json
import os
import re
import select
import signal
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Optional

# Default paths
HOME = Path.home()
CODEX_HOME = Path(os.environ.get("CODEX_HOME", HOME / ".codex"))
CHATGPT_APP = Path("/Applications/ChatGPT.app")
DEFAULT_CODEX_BIN = CHATGPT_APP / "Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
APP_STATE_DIR = Path(os.environ.get("CHATGPT_AUTO_CONTINUE_HOME", HOME / ".chatgpt-auto-continue"))
STATE_FILE = APP_STATE_DIR / "state.json"
LOG_FILE = APP_STATE_DIR / "watcher.log"
PID_FILE = APP_STATE_DIR / "watcher.pid"
LOCK_FILE = APP_STATE_DIR / "watcher.lock"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
APP_BUNDLE_HELPER = Path("/Applications/ChatGPTAutoContinue.app/Contents/MacOS/ChatGPTAutoContinue")


def resolve_ui_helper_bin() -> Path:
    env_bin = os.environ.get("CHATGPT_UI_HELPER_BIN")
    if env_bin and Path(env_bin).is_file():
        return Path(env_bin)
    if APP_BUNDLE_HELPER.is_file():
        return APP_BUNDLE_HELPER
    return PROJECT_ROOT / "bin" / "chatgpt-ui-helper"


UI_HELPER_BIN = resolve_ui_helper_bin()

USAGE_LIMIT_TEXT_RE = re.compile(
    r"(you['\u2019]ve\s+hit\s+your\s+usage\s+limit|usage_limit_exceeded|out\s+of\s+usage\s+until)",
    re.IGNORECASE,
)

# Matches e.g. "try again at Dec 27th, 2026 8:04 AM."
TRY_AGAIN_DATE_RE = re.compile(
    r"try\s+again\s+at\s+([A-Za-z]{3,9})\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\s+(\d{1,2}:\d{2}\s*[AP]M)",
    re.IGNORECASE,
)
# Matches e.g. "try again at 10:49 PM."
TRY_AGAIN_TIME_RE = re.compile(
    r"try\s+again\s+at\s+(\d{1,2}:\d{2}\s*[AP]M)",
    re.IGNORECASE,
)


def now_ts() -> float:
    return time.time()


def fmt_local_time(ts: Optional[float]) -> str:
    if not ts:
        return "N/A"
    return datetime.datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def parse_iso_ts(iso_str: Optional[str]) -> Optional[float]:
    if not iso_str:
        return None
    try:
        s = iso_str.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.datetime.fromisoformat(s).timestamp()
    except Exception:
        return None


def parse_try_again_from_error(msg: str, ref_ts: Optional[float] = None) -> Optional[int]:
    """Best-effort parse of 'try again at ...' in local timezone when token_count lacked resets_at."""
    if not msg:
        return None
    local_tz = datetime.datetime.now().astimezone().tzinfo
    m_full = TRY_AGAIN_DATE_RE.search(msg)
    if m_full:
        mon, day, year, hm_ampm = m_full.groups()
        hm_norm = re.sub(r"\s+", " ", hm_ampm.strip().upper())
        norm = f"{mon[:3]} {int(day)} {year} {hm_norm}"
        try:
            dt = datetime.datetime.strptime(norm, "%b %d %Y %I:%M %p").replace(tzinfo=local_tz)
            return int(dt.timestamp())
        except Exception:
            pass

    m_time = TRY_AGAIN_TIME_RE.search(msg)
    if m_time:
        hm_ampm = re.sub(r"\s+", " ", m_time.group(1).strip().upper())
        try:
            base = datetime.datetime.fromtimestamp(ref_ts or now_ts(), tz=local_tz)
            t = datetime.datetime.strptime(hm_ampm, "%I:%M %p").time()
            cand = base.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
            if cand.timestamp() < (ref_ts or now_ts()) - 300:
                cand += datetime.timedelta(days=1)
            return int(cand.timestamp())
        except Exception:
            pass
    return None


def log(msg: str, log_path: Optional[Path] = LOG_FILE) -> None:
    line = f"[{fmt_local_time(now_ts())}] {msg}"
    print(line, flush=True)
    if log_path:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


def send_macos_notification(title: str, subtitle: str, body: str) -> None:
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")

    script = f'display notification "{esc(body)}" with title "{esc(title)}" subtitle "{esc(subtitle)}"'
    try:
        subprocess.run(["osascript", "-e", script], capture_output=True, timeout=5)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class RateLimitSnapshot:
    ok: bool
    fetched_at: float
    ordinary_usage_allowed: Optional[bool] = None
    limit_id: Optional[str] = None
    primary_used_percent: Optional[float] = None
    primary_window_mins: Optional[int] = None
    primary_resets_at: Optional[int] = None
    secondary_used_percent: Optional[float] = None
    secondary_window_mins: Optional[int] = None
    secondary_resets_at: Optional[int] = None
    rate_limit_reached_type: Optional[str] = None
    plan_type: Optional[str] = None
    has_credits: Optional[bool] = None
    error: Optional[str] = None

    @property
    def is_five_hour_limited(self) -> bool:
        if not self.ok:
            return False
        primary_5h = (self.primary_window_mins in (None, 300))
        if not primary_5h:
            return False
        if self.primary_used_percent is not None and self.primary_used_percent >= 100:
            return True
        if self.ordinary_usage_allowed is False and (self.secondary_used_percent or 0) < 100:
            return True
        return False

    @property
    def is_weekly_limited(self) -> bool:
        if not self.ok:
            return False
        return (self.secondary_used_percent is not None and self.secondary_used_percent >= 100)

    @property
    def is_any_limited(self) -> bool:
        if not self.ok:
            return False
        if self.ordinary_usage_allowed is False:
            return True
        if self.rate_limit_reached_type:
            return True
        return self.is_five_hour_limited or self.is_weekly_limited

    @property
    def active_resets_at(self) -> Optional[int]:
        if self.is_weekly_limited and self.secondary_resets_at:
            return self.secondary_resets_at
        if self.is_five_hour_limited and self.primary_resets_at:
            return self.primary_resets_at
        return self.primary_resets_at or self.secondary_resets_at

    def is_five_hour_recovered(self, recorded_resets_at: Optional[int] = None) -> bool:
        return self.is_recovered(
            limit_kind="5h",
            recorded_resets_at=recorded_resets_at,
            confirmed_limited_once=True,
        )

    def is_recovered(
        self,
        limit_kind: str = "unknown",
        limit_event_ts: Optional[float] = None,
        recorded_resets_at: Optional[int] = None,
        confirmed_limited_once: bool = False,
    ) -> bool:
        """
        Return True when live RPC confirms usage is allowed again (5h reset, weekly reset,
        credits added, or account switched), with a short anti-lag guard right after a limit hit.
        """
        if not self.ok:
            return False
        if self.ordinary_usage_allowed is not True:
            return False
        if self.rate_limit_reached_type:
            return False
        if self.primary_used_percent is not None and self.primary_used_percent >= 100:
            return False
        if self.secondary_used_percent is not None and self.secondary_used_percent >= 100:
            return False

        # Guard against brief RPC staleness right after a transcript records a limit event
        if limit_event_ts is not None and not confirmed_limited_once:
            if recorded_resets_at and self.fetched_at >= recorded_resets_at:
                return True
            if (self.fetched_at - limit_event_ts) < 15.0:
                return False

        if limit_kind == "5h" and recorded_resets_at:
            window_rolled = (self.primary_resets_at is not None and self.primary_resets_at != recorded_resets_at)
            time_passed = self.fetched_at >= recorded_resets_at
            usage_dropped = (self.primary_used_percent is not None and self.primary_used_percent < 90)
            return window_rolled or time_passed or usage_dropped or bool(self.has_credits)

        if limit_kind == "weekly" and recorded_resets_at:
            window_rolled = (self.secondary_resets_at is not None and self.secondary_resets_at != recorded_resets_at)
            time_passed = self.fetched_at >= recorded_resets_at
            usage_dropped = (self.secondary_used_percent is not None and self.secondary_used_percent < 90)
            return window_rolled or time_passed or usage_dropped or bool(self.has_credits)

        return True


@dataclass
class LimitedThread:
    thread_id: str
    title: str
    cwd: str
    rollout_path: str
    limit_event_ts: float
    limit_event_ordinal: int
    error_message: str
    primary_used_percent: Optional[float]
    primary_window_mins: Optional[int]
    primary_resets_at: Optional[int]
    secondary_used_percent: Optional[float]
    secondary_resets_at: Optional[int]
    limit_kind: str  # "5h" | "weekly" | "unknown"
    effective_resets_at: Optional[int]
    is_five_hour_limit: bool
    has_active_desktop_lock: bool

    @property
    def event_key(self) -> str:
        return f"{self.thread_id}:{self.limit_event_ordinal}:{int(self.limit_event_ts)}"


# ---------------------------------------------------------------------------
# ChatGPT / Codex Process & Lock Detection
# ---------------------------------------------------------------------------

def is_chatgpt_app_running() -> bool:
    try:
        out = subprocess.check_output(["pgrep", "-f", "/Applications/ChatGPT.app/Contents/MacOS/ChatGPT"], text=True)
        return bool(out.strip())
    except subprocess.CalledProcessError:
        return False
    except Exception:
        return False


def is_thread_locked(thread_id: str, codex_home: Path = CODEX_HOME) -> bool:
    """Check if another Codex process (e.g. ChatGPT Desktop) holds an flock on this thread."""
    lock_path = codex_home / "thread-writer-locks" / f"{thread_id}.lock"
    if not lock_path.exists():
        return False
    try:
        with open(lock_path, "r+b") as f:
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                return False
            except BlockingIOError:
                return True
    except PermissionError:
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Official Rate Limit JSON-RPC Reader (`codex app-server --stdio`)
# ---------------------------------------------------------------------------

def resolve_codex_bin() -> Path:
    env_bin = os.environ.get("CODEX_CLI_PATH")
    if env_bin and Path(env_bin).is_file():
        return Path(env_bin)
    if DEFAULT_CODEX_BIN.is_file():
        return DEFAULT_CODEX_BIN
    for candidate in ["/usr/local/bin/codex", "/opt/homebrew/bin/codex"]:
        if Path(candidate).is_file():
            return Path(candidate)
    return DEFAULT_CODEX_BIN


def read_rate_limits_rpc(timeout_sec: float = 12.0, codex_bin: Optional[Path] = None) -> RateLimitSnapshot:
    cli = codex_bin or resolve_codex_bin()
    if not cli.is_file():
        return RateLimitSnapshot(ok=False, fetched_at=now_ts(), error=f"codex binary not found: {cli}")

    proc: Optional[subprocess.Popen[str]] = None
    try:
        proc = subprocess.Popen(
            [str(cli), "app-server", "--stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert proc.stdin and proc.stdout
        reqs = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "clientInfo": {"name": "chatgpt-auto-continue", "version": "1.1.0"},
                    "capabilities": {},
                },
            },
            {"jsonrpc": "2.0", "method": "initialized", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read", "params": {}},
        ]
        for r in reqs:
            proc.stdin.write(json.dumps(r) + "\n")
        proc.stdin.flush()

        deadline = time.time() + timeout_sec
        resp_msg: Optional[dict[str, Any]] = None
        while time.time() < deadline:
            remaining = max(0.1, deadline - time.time())
            rlist, _, _ = select.select([proc.stdout], [], [], min(0.5, remaining))
            if not rlist:
                if proc.poll() is not None:
                    break
                continue
            line = proc.stdout.readline()
            if not line:
                break
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == 2:
                resp_msg = msg
                break

        if not resp_msg:
            err_tail = ""
            try:
                if proc.stderr:
                    proc.terminate()
                    _, err_tail = proc.communicate(timeout=2)
            except Exception:
                pass
            return RateLimitSnapshot(
                ok=False,
                fetched_at=now_ts(),
                error=f"no response to account/rateLimits/read ({err_tail.strip()[:200]})",
            )

        if "error" in resp_msg:
            return RateLimitSnapshot(ok=False, fetched_at=now_ts(), error=str(resp_msg["error"]))

        result = resp_msg.get("result") or {}
        rl_by_id = result.get("rateLimitsByLimitId") or {}
        rl = rl_by_id.get("codex") or result.get("rateLimits") or {}
        primary = rl.get("primary") or {}
        secondary = rl.get("secondary") or {}
        credits_obj = rl.get("credits") or {}

        return RateLimitSnapshot(
            ok=True,
            fetched_at=now_ts(),
            ordinary_usage_allowed=result.get("ordinaryUsageAllowed"),
            limit_id=rl.get("limitId"),
            primary_used_percent=primary.get("usedPercent"),
            primary_window_mins=primary.get("windowDurationMins"),
            primary_resets_at=primary.get("resetsAt"),
            secondary_used_percent=secondary.get("usedPercent"),
            secondary_window_mins=secondary.get("windowDurationMins"),
            secondary_resets_at=secondary.get("resetsAt"),
            rate_limit_reached_type=rl.get("rateLimitReachedType"),
            plan_type=rl.get("planType"),
            has_credits=bool(credits_obj.get("hasCredits") or credits_obj.get("unlimited")),
        )
    except Exception as e:
        return RateLimitSnapshot(ok=False, fetched_at=now_ts(), error=str(e))
    finally:
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Transcript & SQLite Inspection
# ---------------------------------------------------------------------------

def tail_jsonl_lines(path: Path, max_bytes: int = 1024 * 1024) -> list[dict[str, Any]]:
    """Read tail of a rollout JSONL file safely and parse valid JSON lines."""
    if not path.is_file():
        return []
    size = path.stat().st_size
    with open(path, "rb") as f:
        if size > max_bytes:
            f.seek(size - max_bytes)
            f.readline()  # discard partial first line
        raw = f.read().decode("utf-8", errors="ignore")
    out: list[dict[str, Any]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                out.append(obj)
        except json.JSONDecodeError:
            continue
    return out


def analyze_transcript_for_limit(
    rollout_path: Path,
    thread_id: str,
    title: str = "",
    cwd: str = "",
    codex_home: Path = CODEX_HOME,
) -> Optional[LimitedThread]:
    """
    Inspect a rollout JSONL file and return LimitedThread if the thread's latest turn
    ended due to a usage limit and has NOT yet been resumed/continued afterward.
    """
    events = tail_jsonl_lines(rollout_path)
    if not events:
        return None

    last_limit_idx: Optional[int] = None
    last_limit_ts: float = 0.0
    last_limit_ord: int = -1
    last_limit_msg: str = ""

    # Track the most recent codex 5h/weekly token_count BEFORE the limit event
    primary_used: Optional[float] = None
    primary_window: Optional[int] = None
    primary_resets_at: Optional[int] = None
    secondary_used: Optional[float] = None
    secondary_resets_at: Optional[int] = None
    last_codex_rl_ts: Optional[float] = None

    for idx, ev in enumerate(events):
        etype = ev.get("type")
        payload = ev.get("payload")
        if not isinstance(payload, dict):
            continue

        if etype == "event_msg":
            ptype = payload.get("type")
            if ptype == "token_count":
                rl = payload.get("rate_limits")
                if isinstance(rl, dict) and rl.get("limit_id") in (None, "codex"):
                    prim = rl.get("primary")
                    sec = rl.get("secondary")
                    # Ignore unrelated monthly/non-5h limit records if window_minutes > 1440 and secondary is None
                    if isinstance(prim, dict):
                        w = prim.get("window_minutes")
                        if w in (None, 300) or isinstance(sec, dict):
                            primary_used = prim.get("used_percent")
                            primary_window = w
                            primary_resets_at = prim.get("resets_at")
                            last_codex_rl_ts = parse_iso_ts(ev.get("timestamp"))
                    if isinstance(sec, dict):
                        secondary_used = sec.get("used_percent")
                        secondary_resets_at = sec.get("resets_at")

            elif ptype == "task_complete":
                err = payload.get("error")
                if isinstance(err, dict):
                    code = str(err.get("codex_error_info") or "")
                    msg = str(err.get("message") or "")
                    if code == "usage_limit_exceeded" or USAGE_LIMIT_TEXT_RE.search(msg):
                        last_limit_idx = idx
                        last_limit_ord = int(ev.get("ordinal") or idx)
                        last_limit_ts = (
                            float(payload.get("completed_at"))
                            if payload.get("completed_at") is not None
                            else (parse_iso_ts(ev.get("timestamp")) or rollout_path.stat().st_mtime)
                        )
                        last_limit_msg = msg
                    else:
                        last_limit_idx = None
                else:
                    last_limit_idx = None

            elif ptype in ("user_message", "task_started"):
                if last_limit_idx is not None and idx > last_limit_idx:
                    last_limit_idx = None

        elif etype == "response_item":
            if payload.get("type") == "message" and payload.get("role") == "user":
                if last_limit_idx is not None and idx > last_limit_idx:
                    last_limit_idx = None

    if last_limit_idx is None:
        return None

    # Ignore stale token_count from days before this limit event (e.g. automation turn failing on first request)
    rl_fresh = (last_codex_rl_ts is not None and abs(last_limit_ts - last_codex_rl_ts) <= 3600)
    parsed_err_reset = parse_try_again_from_error(last_limit_msg, ref_ts=last_limit_ts)

    # Classify limit_kind accurately ("5h" | "weekly" | "unknown")
    limit_kind = "unknown"
    effective_resets_at: Optional[int] = None

    if rl_fresh and secondary_used is not None and secondary_used >= 100:
        limit_kind = "weekly"
        effective_resets_at = secondary_resets_at or parsed_err_reset
    elif rl_fresh and primary_used is not None and primary_used >= 100 and primary_window in (None, 300):
        limit_kind = "5h"
        effective_resets_at = primary_resets_at or parsed_err_reset
    elif parsed_err_reset is not None:
        effective_resets_at = parsed_err_reset
        # If the error message specifies a reset more than 6 hours out, it is a weekly/long-window limit
        if (parsed_err_reset - last_limit_ts) > 6 * 3600:
            limit_kind = "weekly"
        else:
            limit_kind = "5h"
    elif rl_fresh and primary_window in (None, 300):
        limit_kind = "5h"
        effective_resets_at = primary_resets_at

    is_5h = (limit_kind == "5h")

    return LimitedThread(
        thread_id=thread_id,
        title=title or thread_id,
        cwd=cwd,
        rollout_path=str(rollout_path),
        limit_event_ts=last_limit_ts,
        limit_event_ordinal=last_limit_ord,
        error_message=last_limit_msg,
        primary_used_percent=primary_used if rl_fresh else None,
        primary_window_mins=primary_window if rl_fresh else None,
        primary_resets_at=primary_resets_at if rl_fresh else None,
        secondary_used_percent=secondary_used if rl_fresh else None,
        secondary_resets_at=secondary_resets_at if rl_fresh else None,
        limit_kind=limit_kind,
        effective_resets_at=effective_resets_at,
        is_five_hour_limit=is_5h,
        has_active_desktop_lock=is_thread_locked(thread_id, codex_home),
    )


def find_limited_threads(
    codex_home: Path = CODEX_HOME,
    lookback_hours: float = 168.0,
    five_hour_only: bool = False,
) -> list[LimitedThread]:
    """Scan recent unarchived threads (default 7 days) for un-resumed usage_limit_exceeded stops."""
    cutoff = now_ts() - lookback_hours * 3600
    candidates: dict[str, tuple[str, str, Path]] = {}  # thread_id -> (display_name, cwd, rollout_path)

    state_db = codex_home / "state_5.sqlite"
    if state_db.is_file():
        for attempt in range(3):
            try:
                con = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True, timeout=3)
                cur = con.cursor()
                rows = cur.execute(
                    "SELECT id, COALESCE(NULLIF(name, ''), title), cwd, rollout_path, updated_at "
                    "FROM threads WHERE archived = 0 AND updated_at >= ? "
                    "ORDER BY updated_at DESC LIMIT 60",
                    (int(cutoff),),
                ).fetchall()
                con.close()
                for tid, display_name, cwd, rpath, _upd in rows:
                    if tid and rpath:
                        candidates[str(tid)] = (str(display_name or ""), str(cwd or ""), Path(rpath))
                break
            except Exception:
                if attempt < 2:
                    time.sleep(0.3)

    # Also include any thread currently locked in thread-writer-locks (picking newest rotated rollout)
    locks_dir = codex_home / "thread-writer-locks"
    if locks_dir.is_dir():
        for lf in locks_dir.glob("*.lock"):
            tid = lf.stem
            if tid.startswith(".") or tid in candidates:
                continue
            matches = sorted(
                (codex_home / "sessions").rglob(f"*{tid}*.jsonl"),
                key=lambda p: p.stat().st_mtime if p.is_file() else 0.0,
                reverse=True,
            )
            if matches:
                candidates[tid] = (tid, "", matches[0])

    results: list[LimitedThread] = []
    for tid, (title, cwd, rpath) in candidates.items():
        if not rpath.is_file():
            continue
        lt = analyze_transcript_for_limit(rpath, tid, title=title, cwd=cwd, codex_home=codex_home)
        if lt is None:
            continue
        if five_hour_only and not lt.is_five_hour_limit:
            continue
        results.append(lt)

    # Most recent limit event first
    results.sort(key=lambda x: x.limit_event_ts, reverse=True)
    return results


def verify_thread_resumed(
    rollout_path: Path,
    after_ts: float,
    after_ordinal: int,
    timeout_sec: float = 15.0,
) -> tuple[bool, str]:
    """Poll the thread transcript to confirm a new user message or turn actually started."""
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        events = tail_jsonl_lines(rollout_path, max_bytes=256 * 1024)
        for ev in reversed(events):
            ord_val = int(ev.get("ordinal") or -1)
            ev_ts = parse_iso_ts(ev.get("timestamp")) or 0.0
            if ord_val <= after_ordinal and ev_ts <= after_ts:
                break
            etype = ev.get("type")
            payload = ev.get("payload")
            if not isinstance(payload, dict):
                continue
            if etype == "event_msg":
                ptype = payload.get("type")
                if ptype == "task_complete":
                    err = payload.get("error")
                    if isinstance(err, dict) and err.get("codex_error_info") == "usage_limit_exceeded":
                        return False, f"hit usage_limit_exceeded again: {err.get('message', '')}"
                if ptype in ("user_message", "task_started"):
                    return True, f"confirmed via event_msg:{ptype} (ordinal={ord_val})"
            elif etype == "response_item":
                if payload.get("type") == "message" and payload.get("role") == "user":
                    return True, f"confirmed via response_item:user (ordinal={ord_val})"
        time.sleep(1.0)
    return False, "timeout waiting for new turn in transcript"


# ---------------------------------------------------------------------------
# UI Helper & Delivery
# ---------------------------------------------------------------------------

def run_ui_inspect(helper_bin: Path = UI_HELPER_BIN) -> dict[str, Any]:
    if not helper_bin.is_file():
        return {"ok": False, "error": f"ui helper not compiled: {helper_bin}"}
    try:
        p = subprocess.run([str(helper_bin), "inspect"], capture_output=True, text=True, timeout=10)
        if p.stdout.strip():
            return json.loads(p.stdout)
        return {"ok": False, "error": f"empty output (rc={p.returncode}, err={p.stderr.strip()})"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def deliver_via_ui(
    thread_id: str,
    message: str,
    dry_run: bool = False,
    force: bool = False,
    nudge_refresh: bool = False,
    helper_bin: Path = UI_HELPER_BIN,
) -> dict[str, Any]:
    if not helper_bin.is_file():
        return {"ok": False, "error": f"ui helper missing: {helper_bin}"}
    cmd = [str(helper_bin), "send", "--thread-id", thread_id, "--message", message]
    if dry_run:
        cmd.append("--dry-run")
    if force:
        cmd.append("--force")
    if nudge_refresh:
        cmd.append("--nudge-refresh")
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        if p.stdout.strip():
            return json.loads(p.stdout)
        return {"ok": False, "error": f"helper rc={p.returncode}: {p.stderr.strip()}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def deliver_via_cli(thread_id: str, message: str, cwd: str = "", codex_bin: Optional[Path] = None) -> dict[str, Any]:
    cli = codex_bin or resolve_codex_bin()
    if not cli.is_file():
        return {"ok": False, "error": f"codex cli missing: {cli}"}
    cmd = [str(cli), "exec", "resume", thread_id, message]
    try:
        p = subprocess.Popen(
            cmd,
            cwd=cwd if cwd and Path(cwd).is_dir() else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            out, err = p.communicate(timeout=4)
            if p.returncode == 0:
                return {"ok": True, "method": "codex-exec-resume", "stdout": out[:300]}
            return {"ok": False, "method": "codex-exec-resume", "error": (err or out).strip()[:400]}
        except subprocess.TimeoutExpired:
            return {"ok": True, "method": "codex-exec-resume", "pid": p.pid}
    except Exception as e:
        return {"ok": False, "method": "codex-exec-resume", "error": str(e)}


# ---------------------------------------------------------------------------
# Persistent State
# ---------------------------------------------------------------------------

def load_state(path: Path = STATE_FILE) -> dict[str, Any]:
    if not path.is_file():
        return {"version": 1, "completed": {}, "attempts": {}, "lastCheckAt": None}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data.setdefault("version", 1)
            data.setdefault("completed", {})
            data.setdefault("attempts", {})
            return data
    except Exception:
        pass
    return {"version": 1, "completed": {}, "attempts": {}, "lastCheckAt": None}


def save_state(state: dict[str, Any], path: Path = STATE_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Watcher Loop
# ---------------------------------------------------------------------------

class AutoContinueWatcher:
    def __init__(
        self,
        message: str = "Continue",
        mode: str = "auto",
        five_hour_only: bool = False,
        lookback_hours: float = 168.0,
        grace_seconds: float = 4.0,
        max_retries: int = 3,
        retry_delay: float = 15.0,
        only_when_chatgpt_running: bool = True,
        state_path: Path = STATE_FILE,
        log_path: Optional[Path] = LOG_FILE,
    ) -> None:
        self.message = message
        self.mode = mode  # auto | ui | cli
        self.five_hour_only = five_hour_only
        self.lookback_hours = lookback_hours
        self.grace_seconds = grace_seconds
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.only_when_chatgpt_running = only_when_chatgpt_running
        self.state_path = state_path
        self.log_path = log_path
        self.stop_requested = False
        self.notified_limits: set[str] = set()
        self.confirmed_limited_keys: set[str] = set()
        self.last_rpc_at: float = 0.0
        self.last_rpc: Optional[RateLimitSnapshot] = None

    def _compute_rpc_interval(self, target_resets_at: Optional[int]) -> float:
        if not target_resets_at:
            return 30.0
        remaining = target_resets_at - now_ts()
        if remaining > 3600:
            return 120.0
        if remaining > 300:
            return 60.0
        if remaining > 30:
            return 15.0
        if remaining >= -120:
            return 5.0
        return 30.0

    def _send_and_verify(self, thread: LimitedThread, state: dict[str, Any]) -> bool:
        ekey = thread.event_key
        attempt_rec = state["attempts"].setdefault(ekey, {"count": 0, "history": []})

        for attempt_idx in range(1, self.max_retries + 1):
            if self.stop_requested:
                return False

            # Re-verify thread wasn't already continued manually
            latest = analyze_transcript_for_limit(
                Path(thread.rollout_path), thread.thread_id, title=thread.title, cwd=thread.cwd
            )
            if latest is None:
                log(f"Thread {thread.thread_id} ({thread.title[:40]}) already resumed manually; skipping send.", self.log_path)
                state["completed"][ekey] = {
                    "threadId": thread.thread_id,
                    "title": thread.title,
                    "resumedAt": now_ts(),
                    "method": "already-resumed",
                    "verified": True,
                }
                save_state(state, self.state_path)
                return True

            app_running = is_chatgpt_app_running()
            locked = is_thread_locked(thread.thread_id)
            use_ui = (self.mode == "ui") or (self.mode == "auto" and (app_running or locked))

            send_start_ts = now_ts()
            log(
                f"Attempt {attempt_idx}/{self.max_retries}: sending {self.message!r} to "
                f"thread={thread.thread_id} ({thread.title[:40]}) via {'UI' if use_ui else 'CLI'} "
                f"(kind={thread.limit_kind}, appRunning={app_running}, locked={locked})",
                self.log_path,
            )

            if use_ui:
                res = deliver_via_ui(
                    thread.thread_id,
                    self.message,
                    dry_run=False,
                    nudge_refresh=(attempt_idx >= 2),
                )
            else:
                res = deliver_via_cli(thread.thread_id, self.message, cwd=thread.cwd)

            attempt_rec["count"] += 1
            attempt_rec["history"].append({"at": now_ts(), "mode": "ui" if use_ui else "cli", "result": res})
            save_state(state, self.state_path)

            log(f"Delivery response: {json.dumps(res, ensure_ascii=False)}", self.log_path)

            if res.get("ok"):
                verified, detail = verify_thread_resumed(
                    Path(thread.rollout_path),
                    after_ts=send_start_ts - 2.0,
                    after_ordinal=thread.limit_event_ordinal,
                    timeout_sec=15.0,
                )
                log(f"Transcript verification: verified={verified} ({detail})", self.log_path)
                if verified:
                    state["completed"][ekey] = {
                        "threadId": thread.thread_id,
                        "title": thread.title,
                        "message": self.message,
                        "limitKind": thread.limit_kind,
                        "resumedAt": now_ts(),
                        "method": res.get("method"),
                        "verified": True,
                        "detail": detail,
                    }
                    save_state(state, self.state_path)
                    send_macos_notification(
                        "ChatGPT Auto-Continue",
                        f"额度已恢复（{thread.title[:24]}）",
                        f"已自动发送 \"{self.message}\" 并确认会话继续运行。",
                    )
                    return True
            else:
                if use_ui and self.mode == "auto" and not locked:
                    log("UI delivery failed and thread is unlocked; trying CLI fallback...", self.log_path)
                    cli_res = deliver_via_cli(thread.thread_id, self.message, cwd=thread.cwd)
                    log(f"CLI fallback response: {json.dumps(cli_res, ensure_ascii=False)}", self.log_path)
                    if cli_res.get("ok"):
                        verified, detail = verify_thread_resumed(
                            Path(thread.rollout_path),
                            after_ts=send_start_ts - 2.0,
                            after_ordinal=thread.limit_event_ordinal,
                            timeout_sec=15.0,
                        )
                        if verified:
                            state["completed"][ekey] = {
                                "threadId": thread.thread_id,
                                "title": thread.title,
                                "message": self.message,
                                "limitKind": thread.limit_kind,
                                "resumedAt": now_ts(),
                                "method": "codex-exec-resume-fallback",
                                "verified": True,
                                "detail": detail,
                            }
                            save_state(state, self.state_path)
                            return True

            if attempt_idx < self.max_retries:
                log(f"Waiting {self.retry_delay}s before retry...", self.log_path)
                time.sleep(self.retry_delay)

        log(f"ERROR: Failed to auto-continue thread {thread.thread_id} after {self.max_retries} attempts.", self.log_path)
        send_macos_notification(
            "ChatGPT Auto-Continue 失败",
            f"会话：{thread.title[:24]}",
            f"尝试 {self.max_retries} 次自动发送 \"{self.message}\" 未能确认恢复，请查看日志。",
        )
        return False

    def tick(self) -> dict[str, Any]:
        state = load_state(self.state_path)
        state["lastCheckAt"] = now_ts()

        app_running = is_chatgpt_app_running()
        if self.only_when_chatgpt_running and not app_running:
            save_state(state, self.state_path)
            return {"status": "idle_chatgpt_not_running"}

        limited = find_limited_threads(
            lookback_hours=self.lookback_hours,
            five_hour_only=self.five_hour_only,
        )
        pending = [t for t in limited if t.event_key not in state["completed"]]

        if not pending:
            state["pendingThreads"] = []
            save_state(state, self.state_path)
            return {"status": "watching_no_limited_threads", "appRunning": app_running}

        # Pick effective reset target (preferring live RPC active reset if currently limited)
        candidate_resets = [t.effective_resets_at for t in pending if t.effective_resets_at]
        earliest_reset = min(candidate_resets, default=None)
        if self.last_rpc and self.last_rpc.ok and self.last_rpc.is_any_limited and self.last_rpc.active_resets_at:
            earliest_reset = self.last_rpc.active_resets_at

        for t in pending:
            if t.event_key not in self.notified_limits:
                self.notified_limits.add(t.event_key)
                log(
                    f"Detected {t.limit_kind} usage limit on thread={t.thread_id} "
                    f"(title={t.title[:45]!r}, resetAt={fmt_local_time(t.effective_resets_at)}, "
                    f"locked={t.has_active_desktop_lock})",
                    self.log_path,
                )
                send_macos_notification(
                    "ChatGPT Auto-Continue 已监测到限额",
                    f"{t.title[:24]}（{t.limit_kind}）",
                    f"预计恢复：{fmt_local_time(t.effective_resets_at)}，恢复后自动发送 \"{self.message}\"。",
                )

        # Adaptive live RPC polling
        rpc_interval = self._compute_rpc_interval(earliest_reset)
        if self.last_rpc is None or (now_ts() - self.last_rpc_at) >= rpc_interval:
            self.last_rpc = read_rate_limits_rpc()
            self.last_rpc_at = now_ts()
            if self.last_rpc.ok:
                if self.last_rpc.is_any_limited:
                    for t in pending:
                        self.confirmed_limited_keys.add(t.event_key)
                log(
                    f"RPC rateLimits: allowed={self.last_rpc.ordinary_usage_allowed} "
                    f"5h={self.last_rpc.primary_used_percent}% "
                    f"5hReset={fmt_local_time(self.last_rpc.primary_resets_at)} "
                    f"weekly={self.last_rpc.secondary_used_percent}% "
                    f"weeklyReset={fmt_local_time(self.last_rpc.secondary_resets_at)}",
                    self.log_path,
                )
            else:
                log(f"RPC rateLimits error: {self.last_rpc.error}", self.log_path)

        state["pendingThreads"] = [asdict(t) for t in pending]
        if self.last_rpc:
            state["lastRateLimits"] = asdict(self.last_rpc)
        save_state(state, self.state_path)

        # Check which pending threads can now be resumed
        ready_threads: list[LimitedThread] = []
        if self.last_rpc and self.last_rpc.ok:
            for t in pending:
                if self.last_rpc.is_recovered(
                    limit_kind=t.limit_kind,
                    limit_event_ts=t.limit_event_ts,
                    recorded_resets_at=t.effective_resets_at,
                    confirmed_limited_once=(t.event_key in self.confirmed_limited_keys),
                ):
                    ready_threads.append(t)

        if ready_threads:
            log(
                f"Usage limit RECOVERED for {len(ready_threads)} thread(s)! "
                f"(allowed={self.last_rpc.ordinary_usage_allowed}, "
                f"5h={self.last_rpc.primary_used_percent}%, weekly={self.last_rpc.secondary_used_percent}%). "
                f"Waiting {self.grace_seconds}s settle time...",
                self.log_path,
            )
            time.sleep(self.grace_seconds)

            results = {}
            for idx_t, t in enumerate(ready_threads):
                if idx_t > 0 and not self.stop_requested:
                    # Brief pause between switching multiple threads in ChatGPT Desktop
                    time.sleep(2.5)
                results[t.thread_id] = self._send_and_verify(t, state)
            return {"status": "triggered", "results": results}

        return {
            "status": "waiting_for_reset",
            "pendingCount": len(pending),
            "earliestResetAt": earliest_reset,
            "secondsRemaining": int(earliest_reset - now_ts()) if earliest_reset else None,
        }

    def run_forever(self, poll_interval: float = 5.0, once: bool = False) -> None:
        APP_STATE_DIR.mkdir(parents=True, exist_ok=True)
        lock_fh = None
        if not once:
            try:
                lock_fh = open(LOCK_FILE, "a+")
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                log("Another ChatGPT Auto-Continue watcher is already running; exiting.", self.log_path)
                return
            try:
                PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
            except Exception:
                pass

        def _handle_sig(signum: int, _frame: Any) -> None:
            log(f"Received signal {signum}; shutting down watcher.", self.log_path)
            self.stop_requested = True

        signal.signal(signal.SIGTERM, _handle_sig)
        signal.signal(signal.SIGINT, _handle_sig)

        ui_check = run_ui_inspect()
        ax_trusted = ui_check.get("axTrusted")
        log(
            f"ChatGPT Auto-Continue watcher started (pid={os.getpid()}, message={self.message!r}, "
            f"mode={self.mode}, five_hour_only={self.five_hour_only}, lookback_hours={self.lookback_hours}, "
            f"helper={UI_HELPER_BIN}, axTrusted={ax_trusted})",
            self.log_path,
        )
        if ax_trusted is False:
            log(
                "WARNING: Accessibility permission (辅助功能) not yet granted to ChatGPTAutoContinue.app! "
                "Please enable it in System Settings -> Privacy & Security -> Accessibility.",
                self.log_path,
            )

        try:
            while not self.stop_requested:
                try:
                    self.tick()
                except Exception as e:
                    log(f"Tick error: {e}", self.log_path)
                if once:
                    break
                for _ in range(int(max(1, poll_interval))):
                    if self.stop_requested:
                        break
                    time.sleep(1.0)
        finally:
            try:
                if not once and PID_FILE.is_file() and PID_FILE.read_text().strip() == str(os.getpid()):
                    PID_FILE.unlink()
            except Exception:
                pass
            if lock_fh is not None:
                try:
                    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                    lock_fh.close()
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def cmd_status(_args: argparse.Namespace) -> int:
    app_running = is_chatgpt_app_running()
    ui = run_ui_inspect()
    rpc = read_rate_limits_rpc()
    limited = find_limited_threads(lookback_hours=168.0, five_hour_only=False)
    state = load_state()

    watcher_pid = None
    watcher_alive = False
    if PID_FILE.is_file():
        try:
            watcher_pid = int(PID_FILE.read_text().strip())
            os.kill(watcher_pid, 0)
            watcher_alive = True
        except Exception:
            watcher_alive = False

    report = {
        "now": fmt_local_time(now_ts()),
        "chatgptAppRunning": app_running,
        "watcher": {"alive": watcher_alive, "pid": watcher_pid},
        "rateLimitsRpc": {
            **asdict(rpc),
            "primaryResetsAtLocal": fmt_local_time(rpc.primary_resets_at),
            "secondaryResetsAtLocal": fmt_local_time(rpc.secondary_resets_at),
            "isFiveHourLimited": rpc.is_five_hour_limited,
            "isWeeklyLimited": rpc.is_weekly_limited,
            "isAnyLimited": rpc.is_any_limited,
        },
        "uiInspect": ui,
        "limitedThreads": [
            {
                **asdict(t),
                "limitEventLocal": fmt_local_time(t.limit_event_ts),
                "primaryResetsAtLocal": fmt_local_time(t.primary_resets_at),
                "secondaryResetsAtLocal": fmt_local_time(t.secondary_resets_at),
                "effectiveResetsAtLocal": fmt_local_time(t.effective_resets_at),
                "alreadyCompletedByWatcher": t.event_key in state.get("completed", {}),
            }
            for t in limited
        ],
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="chatgpt-auto-continue",
        description="Auto-continue ChatGPT/Codex Desktop threads when 5-hour or weekly usage limits recover.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="Show live ChatGPT status, UI banner check, RPC rate limits, and limited threads")
    sub.add_parser("inspect-ui", help="Inspect ChatGPT.app UI via Accessibility helper")
    sub.add_parser("rate-limits", help="Query official codex app-server account/rateLimits/read")

    p_watch = sub.add_parser("watch", help="Run the usage limit watcher daemon")
    p_watch.add_argument("--message", default="Continue", help='Message to send upon recovery (default: "Continue")')
    p_watch.add_argument("--mode", choices=["auto", "ui", "cli"], default="auto")
    p_watch.add_argument("--all-limits", action="store_true", help="(Default) Watch both 5h and weekly limits")
    p_watch.add_argument("--five-hour-only", action="store_true", help="Only watch 5-hour limits and ignore weekly limits")
    p_watch.add_argument("--lookback-hours", type=float, default=168.0, help="Hours to look back for paused threads (default: 168 = 7 days)")
    p_watch.add_argument("--poll-interval", type=float, default=5.0)
    p_watch.add_argument("--grace-seconds", type=float, default=4.0)
    p_watch.add_argument("--once", action="store_true", help="Run a single watch tick and exit")
    p_watch.add_argument("--allow-when-closed", action="store_true", help="Watch even when ChatGPT.app is not running")

    p_send = sub.add_parser("send-now", help="Manually trigger (or dry-run) sending Continue to a thread")
    p_send.add_argument("--thread-id", help="Target thread UUID (defaults to latest limited thread)")
    p_send.add_argument("--message", default="Continue")
    p_send.add_argument("--dry-run", action="store_true")
    p_send.add_argument("--force", action="store_true")

    args = parser.parse_args(argv)

    if args.command == "status":
        return cmd_status(args)
    if args.command == "inspect-ui":
        print(json.dumps(run_ui_inspect(), indent=2, ensure_ascii=False))
        return 0
    if args.command == "rate-limits":
        rl = read_rate_limits_rpc()
        print(
            json.dumps(
                {
                    **asdict(rl),
                    "primaryResetsAtLocal": fmt_local_time(rl.primary_resets_at),
                    "secondaryResetsAtLocal": fmt_local_time(rl.secondary_resets_at),
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0 if rl.ok else 1
    if args.command == "watch":
        w = AutoContinueWatcher(
            message=args.message,
            mode=args.mode,
            five_hour_only=bool(args.five_hour_only and not args.all_limits),
            lookback_hours=args.lookback_hours,
            grace_seconds=args.grace_seconds,
            only_when_chatgpt_running=not args.allow_when_closed,
        )
        w.run_forever(poll_interval=args.poll_interval, once=args.once)
        return 0
    if args.command == "send-now":
        tid = args.thread_id
        if not tid:
            limited = find_limited_threads(lookback_hours=168.0, five_hour_only=False)
            if not limited:
                print(json.dumps({"ok": False, "error": "no limited thread found; pass --thread-id"}, ensure_ascii=False))
                return 1
            tid = limited[0].thread_id
        res = deliver_via_ui(tid, args.message, dry_run=args.dry_run, force=args.force)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
