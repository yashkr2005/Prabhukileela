"""Decides what one GitHub Actions run does: generate or deliver, and for which video slot.

The cron lines in .github/workflows/daily-video.yml must be exactly the keys below; a test checks that they match,
and that each slot is generated before its delivery starts. Times are UTC (IST = UTC + 5:30).

Each video is generated 1 h 30 min before its time. Its delivery job starts 18 minutes early, because GitHub
often starts scheduled jobs a few minutes late, and waits until the exact time in config.yaml → schedule.slots.
If the video is still being made then, the delivery waits for it (same concurrency group) and sends it right after.

Standard library only: the workflow runs it before installing anything.
    EVENT=schedule SCHEDULE="0 8 * * *" python3 -m pipeline.plan    → generate=true deliver=false slot=1 now=
"""
from __future__ import annotations

import os
import sys

GENERATE = {
    "0 8 * * *": 1,     # 13:30 IST: make video 1 (sent at 15:00 IST)
    "0 10 * * *": 2,    # 15:30 IST: make video 2 (sent at 17:00 IST)
    "0 12 * * *": 3,    # 17:30 IST: make video 3 (sent at 19:00 IST)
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
            return {"generate": True, "deliver": False, "slot": GENERATE[schedule], "now": False}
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
