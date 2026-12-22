"""Decides what one GitHub Actions run does: generate or deliver, and for which video slot.

Three kinds of run:
- Outside clock (cron-job.org asks GitHub for a run with action "outside-clock" at 13:37, 15:37 and 17:37 IST).
  GitHub starts these within seconds. The run makes the slot's video and sends it at its time in config.yaml →
  schedule.slots (straight away if that time has passed).
- GitHub's own cron lines below: only a backup, because GitHub starts them hours late (7–10 hours on
  2026-12-21/22) and sometimes drops them.
- Manual runs (Run workflow button, any other action): always do what was asked and send right away.

The two automatic kinds are guarded, so they never make extras or send at night:
- a slot whose video for today (IST) was already made, by hand or by another run, is not made again; if it was
  not sent yet, it is sent at its time;
- nothing starts after LATEST (22:00 IST), and a GitHub run that only arrives after midnight (before its own
  time of day) belongs to the previous day and does nothing.

The cron lines in .github/workflows/daily-video.yml must be exactly the keys below; a test checks that they match,
and that each slot is generated before its delivery starts. Times are UTC (IST = UTC + 5:30).

Standard library only: the workflow runs it before installing anything.
    EVENT=schedule SCHEDULE="7 8 * * *" python3 -m pipeline.plan    → generate=true deliver=true slot=1 now=
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

GENERATE = {
    "7 8 * * *": 1,     # 13:37 IST: make video 1 (sent at 15:00 IST)
    "7 10 * * *": 2,    # 15:37 IST: make video 2 (sent at 17:00 IST)
    "7 12 * * *": 3,    # 17:37 IST: make video 3 (sent at 19:00 IST)
}
DELIVER = {
    "12 9 * * *": 1,    # 14:42 IST: send video 1 at 15:00 IST
    "12 11 * * *": 2,   # 16:42 IST: send video 2 at 17:00 IST
    "12 13 * * *": 3,   # 18:42 IST: send video 3 at 19:00 IST
}
SLOTS = (1, 2, 3)
MANUAL = ("generate-and-send-now", "generate", "deliver-now")
CLOCK = "outside-clock"   # the action the outside clock asks for
LATEST = "22:00"          # IST: automatic runs start nothing from this time
CLOCK_EARLIEST = "06:00"  # IST: an outside-clock run before this does nothing

IST = timezone(timedelta(hours=5, minutes=30))
STATE = Path(__file__).resolve().parents[1] / "state"


def _minutes(hhmm: str) -> int:
    h, m = (int(x) for x in hhmm.split(":"))
    return h * 60 + m


def cron_ist(cron: str) -> str:
    """'7 8 * * *' → '13:37' (the IST time of day the cron line is due)."""
    minute, hour = (int(x) for x in cron.split()[:2])
    t = (hour * 60 + minute + 330) % 1440
    return f"{t // 60:02d}:{t % 60:02d}"


def load_pending(slot: int) -> dict | None:
    """The slot's last made video, as pipeline/state.py saves it (slot 1 keeps the older name pending.json)."""
    path = STATE / ("pending.json" if slot == 1 else f"pending_{slot}.json")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _run(generate: bool, deliver: bool, slot: int, now: bool, why: str) -> dict:
    return {"generate": generate, "deliver": deliver, "slot": slot, "now": now, "why": why}


def _automatic(slot: int, make: bool, earliest: str, now: datetime, pending: Callable[[int], dict | None],
               early_why: str) -> dict:
    clock = now.strftime("%H:%M")
    if _minutes(clock) < _minutes(earliest):
        return _run(False, False, slot, False, f"started at {clock} IST, before {earliest}: {early_why}")
    if _minutes(clock) >= _minutes(LATEST):
        return _run(False, False, slot, False, f"started at {clock} IST, at or after {LATEST}: too late for today")
    made = pending(slot) or {}
    if made.get("date") == now.date().isoformat():
        if made.get("sent"):
            return _run(False, False, slot, False, f"video {slot} for today was already made and sent")
        return _run(False, True, slot, False, f"video {slot} for today was already made: send it at its time")
    if make:
        return _run(True, True, slot, False, f"make video {slot}, then send it at its time")
    return _run(False, True, slot, False, f"backup send of video {slot} (only if not sent yet)")


def plan(event: str, schedule: str = "", action: str = "", slot: str = "", now: datetime | None = None,
         pending: Callable[[int], dict | None] | None = None) -> dict:
    """now: the time the run started (default: the real time); pending: slot → its last made video (default:
    the state files)."""
    now = (now or datetime.now(IST)).astimezone(IST)
    pending = pending or load_pending
    if event == "schedule":
        if schedule in GENERATE:
            n, make = GENERATE[schedule], True
        elif schedule in DELIVER:
            n, make = DELIVER[schedule], False
        else:
            raise ValueError(f"cron '{schedule}' is not listed in pipeline/plan.py (GENERATE or DELIVER)")
        return _automatic(n, make, cron_ist(schedule), now, pending,
                          "this is the previous day's GitHub run arriving late")
    if event == "workflow_dispatch":
        n = int(slot or 1)
        if n not in SLOTS:
            raise ValueError(f"slot must be 1, 2 or 3, not {slot!r}")
        action = action or "generate-and-send-now"
        if action == CLOCK:
            return _automatic(n, True, CLOCK_EARLIEST, now, pending, "not a time the outside clock uses")
        if action not in MANUAL:
            raise ValueError(f"unknown action {action!r}")
        # a manual run from the Actions tab is never guarded: it does what was asked and sends right away
        return _run(action != "deliver-now", action != "generate", n, True, f"manual run: {action}, video {n}")
    raise ValueError(f"unexpected trigger {event!r}")


def main() -> int:
    p = plan(os.environ.get("EVENT", ""), os.environ.get("SCHEDULE", ""), os.environ.get("ACTION", ""),
             os.environ.get("SLOT_INPUT", ""))
    lines = [f"generate={str(p['generate']).lower()}", f"deliver={str(p['deliver']).lower()}",
             f"slot={p['slot']}", f"now={'--now' if p['now'] else ''}"]
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    print("This run:", ", ".join(lines))
    print("Why:", p["why"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
