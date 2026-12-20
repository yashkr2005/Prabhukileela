"""Offline smoke test: builds a full video from a sample script with placeholder art,
the free edge-tts voice and the synthesised music. Needs no API keys, only ffmpeg and internet for TTS."""
from __future__ import annotations

import json
import logging
import shutil
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from . import assemble, captions, music, timeline, voice
from .config import OUTPUT, ROOT

log = logging.getLogger(__name__)
FIXTURE = ROOT / "tests" / "fixtures" / "sample_script.json"


def _placeholder(path: Path, i: int, label: str) -> Path:
    W, H = 1080, 1920
    rng = np.random.default_rng(i)
    top, bottom = rng.integers(40, 200, 3), rng.integers(120, 255, 3)
    grad = np.linspace(0, 1, H)[:, None, None]
    arr = (top * (1 - grad) + bottom * grad).repeat(W, axis=1).astype(np.uint8)
    im = Image.fromarray(arr, "RGB")
    d = ImageDraw.Draw(im)
    for k in range(14):
        x, y, r = rng.integers(0, W), rng.integers(0, H), rng.integers(40, 220)
        d.ellipse([x - r, y - r, x + r, y + r], outline=(255, 230, 150), width=6)
    d.ellipse([W / 2 - 260, 520, W / 2 + 260, 1040], fill=(255, 210, 90))
    im = im.filter(ImageFilter.GaussianBlur(1.2))
    d = ImageDraw.Draw(im)
    big = ImageFont.truetype(str(ROOT / "assets/fonts/Mukta-ExtraBold.ttf"), 64)
    small = ImageFont.truetype(str(ROOT / "assets/fonts/Mukta-Bold.ttf"), 40)
    d.text((W / 2, 1090), "PLACEHOLDER ART", font=big, fill=(255, 255, 255), anchor="mm",
           stroke_width=4, stroke_fill=(0, 0, 0))
    d.text((W / 2, 1150), "self-test only: real runs use AI 3D images", font=small, fill=(255, 240, 200),
           anchor="mm", stroke_width=3, stroke_fill=(0, 0, 0))
    d.text((W / 2, 1205), f"scene {i + 1}: {label}", font=small, fill=(255, 255, 255), anchor="mm",
           stroke_width=3, stroke_fill=(0, 0, 0))
    im.save(path, "JPEG", quality=92)
    return path


def _silence(path: Path, seconds: float) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(b"\x00\x00" * int(48000 * seconds))
    return path


def run(cfg: dict, offline_voice: bool = False) -> Path:
    run_dir = OUTPUT / "smoke-test"
    if run_dir.exists():
        shutil.rmtree(run_dir)
    (run_dir / "images").mkdir(parents=True)
    script = json.loads(FIXTURE.read_text(encoding="utf-8"))

    if offline_voice:
        adir = run_dir / "audio"
        adir.mkdir()
        speech = []
        for i, s in enumerate(script["scenes"]):
            secs = len(s["narration_hi"].split()) / 2.4
            speech.append((_silence(adir / f"scene_{i:02d}.wav", secs), secs))
    else:
        speech = voice.synthesize(cfg, script, run_dir, provider="edge")
    timings = timeline.plan(cfg, [d for _, d in speech])
    images = [_placeholder(run_dir / "images" / f"scene_{i:02d}.jpg", i, s["visual_prompt"][:40])
              for i, s in enumerate(script["scenes"])]
    clips = [None] * len(images)  # Ken Burns motion
    scenes = assemble.scene_videos(cfg, images, clips, timings, run_dir)
    cfg = {**cfg, "music": {**cfg["music"], "source": "synth"}}
    bg = music.make_music(cfg, script, run_dir, timeline.total(timings))
    mix = assemble.narration_and_mix(cfg, [p for p, _ in speech], timings, bg, run_dir)
    ass = captions.build_ass(cfg, script, timings, run_dir / "captions.ass")
    master = assemble.render_master(cfg, scenes, timings, ass, mix, run_dir)
    wa = assemble.whatsapp_copy(cfg, master, run_dir)
    log.info("Smoke test OK: %s (%.1f MB) and %s (%.1f MB)", master, master.stat().st_size / 2**20,
             wa.name, wa.stat().st_size / 2**20)
    return master
