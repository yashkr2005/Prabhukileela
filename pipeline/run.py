"""End-to-end generation for one day. Every step re-uses files already in output/<date>/,
so a failed run can be re-started without paying for finished steps again."""
from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import date
from pathlib import Path

from . import assemble, captions, deliver, music, state, timeline, voice
from .config import (
    OUTPUT, ROOT, cloudflare_for_slot, gemini_key_for_slot, run_dir_for_slot, setup_logging,
)
from .llm import LLM, llm_key_name, llm_ready, make_llm

log = logging.getLogger(__name__)
SAMPLE_SCRIPT = ROOT / "tests" / "fixtures" / "sample_script.json"


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _dump(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def start_over(run_dir: Path) -> None:
    """Empties a date's folder for a new story. A finished video is never deleted: the folder is renamed to
    output/<date>_previous_<story> first. Unfinished work is simply discarded."""
    if not run_dir.exists():
        return
    if (run_dir / "final_master.mp4").exists():
        story = (_load(run_dir / "topic.json") or {}).get("id", "video")
        dest, n = run_dir.with_name(f"{run_dir.name}_previous_{story}"), 2
        while dest.exists():
            dest, n = run_dir.with_name(f"{run_dir.name}_previous_{story}_{n}"), n + 1
        run_dir.rename(dest)
        log.info("Kept the earlier video for %s in %s", run_dir.name, dest)
    else:
        shutil.rmtree(run_dir)


def get_script(cfg: dict, day: date, run_dir: Path, topic_id: str | None, llm: LLM) -> tuple[dict, dict]:
    from .story import create_script

    script, topic = _load(run_dir / "script.json"), _load(run_dir / "topic.json")
    if script and topic and (not topic_id or topic.get("id") == topic_id):
        log.info("Re-using script: %s", script.get("title_hi"))
        return topic, script
    topic, script = create_script(llm, cfg, day, state.load_history(), run_dir, topic_id=topic_id)
    _dump(run_dir / "topic.json", topic)
    _dump(run_dir / "script.json", script)
    log.info("Approved script: %s (%d scenes)", script["title_hi"], len(script["scenes"]))
    return topic, script


def produce(cfg: dict, script: dict, run_dir: Path, llm: LLM | None, voice_provider: str | None = None) -> dict:
    """Voice → art → motion → edit. Returns paths and stats."""
    from .visuals import Fal, Visuals

    speech = voice.synthesize(cfg, script, run_dir, provider=voice_provider)
    timings = timeline.plan(cfg, [d for _, d in speech])
    _dump(run_dir / "timings.json", [t.to_dict() for t in timings])

    fal = Fal() if os.environ.get("FAL_KEY") else None  # without fal.ai the free route is used
    vis = Visuals(cfg, llm, fal, run_dir)
    refs = vis.character_refs(script)
    _dump(run_dir / "script.json", script)  # ids may have been normalised
    images = vis.scene_images(script, refs)
    clips = vis.animate(script, images, [t.clip_length for t in timings])

    scenes = assemble.scene_videos(cfg, images, clips, timings, run_dir)
    bg = music.make_music(cfg, script, run_dir, timeline.total(timings), fal=fal if vis.fal_ok else None,
                          use_fal=vis.fal_ok)
    mix = assemble.narration_and_mix(cfg, [p for p, _ in speech], timings, bg, run_dir)
    ass = captions.build_ass(cfg, script, timings, run_dir / "captions.ass")
    master = assemble.render_master(cfg, scenes, timings, ass, mix, run_dir)
    wa_file = assemble.whatsapp_copy(cfg, master, run_dir)
    return {"master": master, "whatsapp": wa_file, "fal": fal, "timings": timings,
            "ai_clips": sum(1 for c in clips if c is not None), "scenes": len(scenes),
            "visuals": vis.summary(len(scenes))}


def generate(cfg: dict, day: date, topic_id: str | None = None, fresh: bool = False,
             upload: bool = True, slot: int = 1) -> dict:
    run_dir = run_dir_for_slot(day, slot)
    earlier = _load(run_dir / "topic.json")
    # A new story must not reuse the earlier story's voice and images, which are kept by file name
    if fresh or (topic_id and earlier and earlier.get("id") != topic_id):
        start_over(run_dir)
        run_dir = run_dir_for_slot(day, slot)
    setup_logging(run_dir / "run.log")
    log.info("═══ Generating video for %s (slot %d) in %s ═══", day, slot, run_dir)

    # Switch to the slot's Gemini API key before creating the LLM
    os.environ["GEMINI_API_KEY"] = gemini_key_for_slot(slot)
    # Switch to the slot's Cloudflare credentials before Visuals initialises
    cf_account, cf_token = cloudflare_for_slot(slot)
    if cf_account:
        os.environ["CLOUDFLARE_ACCOUNT_ID"] = cf_account
    if cf_token:
        os.environ["CLOUDFLARE_API_TOKEN"] = cf_token

    llm = make_llm(cfg)
    topic, script = get_script(cfg, day, run_dir, topic_id, llm)
    out = produce(cfg, script, run_dir, llm)
    master, wa_file, fal = out["master"], out["whatsapp"], out["fal"]

    manifest = {
        "date": day.isoformat(),
        "slot": slot,
        "topic": topic,
        "title": script["title_hi"],
        "duration_seconds": timeline.total(out["timings"]),
        "scenes": out["scenes"],
        "ai_clips": out["ai_clips"],
        "visuals": out["visuals"],
        "files": {"master": master.name, "whatsapp": wa_file.name},
        "estimated_cost_usd": {"fal": round(fal.spend if fal else 0.0, 2),
                               "llm": {"provider": llm.provider, "tokens": llm.usage}},
    }
    _dump(run_dir / "manifest.json", manifest)
    state.archive_script(day.isoformat() if slot == 1 else f"{day.isoformat()}_slot{slot}", script)
    state.record_history({"date": day.isoformat(), "topic_id": topic["id"], "deity": topic.get("deity"),
                          "title": script["title_hi"]})
    if upload:
        deliver.prepare(cfg, day.isoformat(), script, wa_file, master, fal=fal, slot=slot)
    log.info("✔ Done: %s (%.0fs, %d AI clips, route: %s, fal spend ≈ $%.2f)", master,
             manifest["duration_seconds"], out["ai_clips"], out["visuals"]["route"], fal.spend if fal else 0.0)
    return manifest


def preview(cfg: dict, ai_clips: int | None = None, fresh: bool = False,
            script_path: Path = SAMPLE_SCRIPT) -> Path:
    """Real AI art + motion for a ready-made script (default: Bal Hanuman and Surya Dev).
    Needs only FAL_KEY. Uses the text model (Gemini or Claude) for image checks and ElevenLabs for the voice when their keys are set."""
    run_dir = OUTPUT / "preview"
    if fresh and run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    setup_logging(run_dir / "run.log")
    if ai_clips is not None:
        cfg["motion"]["max_ai_scenes"] = ai_clips
        if ai_clips == 0:
            cfg["motion"]["mode"] = "kenburns"
    script = _load(run_dir / "script.json") or json.loads(script_path.read_text(encoding="utf-8"))
    llm = make_llm(cfg) if llm_ready(cfg) else None
    if llm is None:
        log.warning("No %s: images are not quality-checked and character looks are not saved", llm_key_name(cfg))
    out = produce(cfg, script, run_dir, llm)
    log.info("✔ Preview: %s (%.0fs, %d AI clips, fal spend ≈ $%.2f)", out["master"],
             timeline.total(out["timings"]), out["ai_clips"], (out["fal"].spend if out["fal"] else 0.0))
    return out["master"]
