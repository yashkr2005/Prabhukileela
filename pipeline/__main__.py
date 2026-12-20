"""Command line entry point:  python -m pipeline <command> [options]

  generate        make today's video (script → images → clips → voice → edit) and stage it for delivery
  deliver         send the staged video to Telegram / WhatsApp (waits until its slot time unless --now)
  run             generate + deliver immediately (manual test of the whole chain)
  script          only write and review a script (cheap test of the writer, ~$0.3)
  topics          list story-bank topics and when they were last used
  preview         REAL 3D preview of a sample story (Bal Hanuman) with AI art + motion; needs only FAL_KEY
  smoke           pipeline self-test with PLACEHOLDER art (no AI): checks ffmpeg, captions and audio only
  telegram-setup  check the Telegram bot token, find your chat id (press Start in your bot first), send a test
  whatsapp-test   send WhatsApp's built-in hello_world template, or your template with --video FILE
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .config import ConfigError, load_config, parse_day, run_dir_for, setup_logging

log = logging.getLogger("pipeline")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m pipeline", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", help="path to config.yaml")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate")
    g.add_argument("--date", default="today", help="YYYY-MM-DD, today or tomorrow (IST)")
    g.add_argument("--topic", help="story_bank id to force")
    g.add_argument("--fresh", action="store_true",
                   help="start this date over with a new story (a finished video is kept as output/<date>_previous_<story>)")
    g.add_argument("--no-upload", action="store_true", help="do not stage the video for delivery (pending.json)")
    g.add_argument("--kenburns", action="store_true", help="skip AI video clips (cheap test)")
    g.add_argument("--slot", type=int, choices=[1, 2, 3], default=1,
                   help="video slot (1=15:00 IST, 2=17:00 IST, 3=19:00 IST)")

    d = sub.add_parser("deliver")
    d.add_argument("--now", action="store_true", help="send immediately instead of waiting for the slot time")
    d.add_argument("--force", action="store_true", help="send even if already sent or stale")
    d.add_argument("--slot", type=int, choices=[1, 2, 3], default=1,
                   help="video slot (1=15:00 IST, 2=17:00 IST, 3=19:00 IST)")

    r = sub.add_parser("run")
    r.add_argument("--topic")
    r.add_argument("--kenburns", action="store_true")
    r.add_argument("--slot", type=int, choices=[1, 2, 3], default=1,
                   help="video slot (1=15:00 IST, 2=17:00 IST, 3=19:00 IST)")

    s = sub.add_parser("script")
    s.add_argument("--date", default="today")
    s.add_argument("--topic")

    sub.add_parser("topics")

    pv = sub.add_parser("preview")
    pv.add_argument("--clips", default="all",
                    help="how many scenes get AI motion: a number, 0 for zoom/pan only, or 'all' (default)")
    pv.add_argument("--fresh", action="store_true", help="discard the previous preview's images and clips")
    pv.add_argument("--script", help="path to a script JSON (default: tests/fixtures/sample_script.json)")

    sm = sub.add_parser("smoke")
    sm.add_argument("--offline", action="store_true", help="use silence instead of the edge-tts voice")

    sub.add_parser("telegram-setup")

    w = sub.add_parser("whatsapp-test")
    w.add_argument("--video", help="send this MP4 with your approved template")

    a = p.parse_args(argv)
    setup_logging(verbose=a.verbose)
    try:
        cfg = load_config(a.config)
        if getattr(a, "kenburns", False):
            cfg["motion"]["mode"] = "kenburns"

        if a.cmd == "generate":
            from .run import generate

            generate(cfg, parse_day(a.date), topic_id=a.topic, fresh=a.fresh,
                     upload=not a.no_upload, slot=a.slot)
        elif a.cmd == "deliver":
            from .deliver import deliver

            deliver(cfg, wait=not a.now, force=a.force, slot=a.slot)
        elif a.cmd == "run":
            from .deliver import deliver
            from .run import generate

            generate(cfg, parse_day("today"), topic_id=a.topic, slot=a.slot)
            deliver(cfg, wait=False, force=True, slot=a.slot)
        elif a.cmd == "script":
            from .llm import make_llm
            from .run import get_script
            from .state import load_history  # noqa: F401

            day = parse_day(a.date)
            topic, script = get_script(cfg, day, run_dir_for(day), a.topic, make_llm(cfg))
            print(json.dumps(script, ensure_ascii=False, indent=2))
        elif a.cmd == "topics":
            from .state import load_history
            from .topics import load_bank

            last = {}
            for h in load_history():
                last[h.get("topic_id")] = h.get("date")
            bank = load_bank()
            for t in bank:
                print(f"{t['id']:<28} {t['deity']:<8} {last.get(t['id'], '-'):<11} {t['title_hi']}")
            print(f"\n{len(bank)} topics")
        elif a.cmd == "preview":
            from .run import SAMPLE_SCRIPT, preview

            clips = None if a.clips == "all" else int(a.clips)
            preview(cfg, ai_clips=clips, fresh=a.fresh, script_path=Path(a.script) if a.script else SAMPLE_SCRIPT)
        elif a.cmd == "smoke":
            from .smoke import run as smoke_run

            smoke_run(cfg, offline_voice=a.offline)
        elif a.cmd == "telegram-setup":
            from .telegram import setup

            return setup(cfg)
        elif a.cmd == "whatsapp-test":
            from .deliver import WhatsApp, body_params

            wa = WhatsApp(cfg)
            if a.video:
                mid = wa.upload_video(Path(a.video))
                wa.send_template(mid, body_params(cfg, {
                    "title": "परीक्षण", "youtube_title": "परीक्षण वीडियो #shorts",
                    "caption": "यह एक परीक्षण संदेश है।", "hashtags": ["test"],
                    "source": "test", "hd_url": "https://example.com", "date": "test"}))
            else:
                print(wa.send_hello_world())
        return 0
    except ConfigError as e:
        log.error("%s", e)
        return 2
    except Exception as e:  # noqa: BLE001
        # visuals is only loaded by commands that make pictures; the delivery job doesn't even install its packages
        vis = sys.modules.get("pipeline.visuals")
        if vis is not None and isinstance(e, (vis.FalAccountError, vis.VisualsUnavailable)):
            log.error("%s", e)  # an account or setup problem: the message says what to do
            return 3
        log.exception("Failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
