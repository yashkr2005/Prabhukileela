"""Decides what one GitHub Actions run does: generate or deliver, and for which video slot.

The cron lines in .github/workflows/daily-video.yml must be exactly the keys below; a test checks that they match,
and that each slot is generated before its delivery starts. Times are UTC (IST = UTC + 5:30).

Each video is generated about 1 h 20 min before its time, at 7 minutes past the hour (GitHub delays or drops
scheduled runs at the busy start of each hour). The same run then sends it at the exact time in
config.yaml → schedule.slots (straight away if it is already past), so a late or dropped send run can't hold it back.
The separate send run (18 minutes early) is a backup: it sends only if the video was not sent yet, for example when
the make run's send step failed. If the video is still being made then, it waits for it (same concurrency group).

Standard library only: the workflow runs it before installing anything.
    EVENT=schedule SCHEDULE="7 8 * * *" python3 -m pipeline.plan    → generate=true deliver=true slot=1 now=
"""
from __future__ import annotations

import os
import sys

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


def plan(event: str, schedule: str = "", action: str = "", slot: str = "") -> dict:
    if event == "schedule":
        if schedule in GENERATE:
            # make it, then send it at its time in the same run (the separate send run is only a backup)
            return {"generate": True, "deliver": True, "slot": GENERATE[schedule], "now": False}
        if schedule in DELIVER:
            return {"generate": False, "deliver": True, "slot": DELIVER[schedule], "now": False}
        raise ValueError(f"cron '{schedule}' is not listed in pipeline/plan.py (GENERATE or DELIVER)")
    if event == "workflow_dispatch":  # a manual run from the Actions tab: sends right away
        n = int(slot or 1)
        if n not in SLOTS:
            raise ValueError(f"slot must be 1, 2 or 3, not {slot!r}")
        action = action or "generate-and-send-now"
        if action not in ("generate-and-send-now", "generate", "deliver-now"):
            raise ValueError(f"unknown action {action!r}")
        return {"generate": action != "deliver-now", "deliver": action != "generate", "slot": n, "now": True}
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
