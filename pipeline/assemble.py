"""Edit: per-scene video, narration + music mix, crossfades, captions, HD master and WhatsApp copy."""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

import numpy as np

from .config import ROOT
from .media import media_duration, run_ffmpeg
from .music import SR, read_wav, write_wav
from .timeline import SceneTiming, total

log = logging.getLogger(__name__)
COLOR_TAGS = ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]


def _finish(cfg: dict) -> str:
    """Sharpening + light grade applied to every scene, then broadcast-safe pixel format."""
    v = cfg["video"]
    steps = [x for x in (v.get("sharpen", "unsharp=5:5:0.65:5:5:0.0"), v.get("grade", "")) if x]
    return ",".join(steps + ["format=yuv420p"])


def _scale_crop(w: int, h: int) -> str:
    return (f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos:out_color_matrix=bt709:out_range=tv,"
            f"crop={w}:{h},setsar=1")


def ken_burns(cfg: dict, image: Path, seconds: float, out: Path, variant: int) -> Path:
    v = cfg["video"]
    W, H, fps = v["width"], v["height"], v["fps"]
    N = max(2, int(round(seconds * fps)))
    p = f"(on/{N})"
    ease = f"(1-(1-{p})*(1-{p}))"  # ease-out: starts moving immediately, settles at the end
    moves = [
        (f"1+0.18*{ease}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),                  # push-in
        (f"1.18-0.18*{ease}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),               # pull-out
        ("1.14", "iw/2-(iw/zoom/2)", f"(ih-ih/zoom)*(1-{ease})"),                    # tilt up
        ("1.14", f"(iw-iw/zoom)*{ease}", "ih/2-(ih/zoom/2)"),                        # pan right
    ]
    z, x, y = moves[variant % len(moves)]
    vf = (f"{_scale_crop(W * 3, H * 3)},"
          f"zoompan=z='{z}':x='{x}':y='{y}':d={N}:s={W}x{H}:fps={fps},{_finish(cfg)}")
    run_ffmpeg(["-i", str(image), "-vf", vf, "-frames:v", str(N), "-r", str(fps), "-an",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "14", *COLOR_TAGS, str(out)], desc=f"kenburns {out.name}")
    return out


def fit_clip(cfg: dict, clip: Path, seconds: float, out: Path) -> Path:
    v = cfg["video"]
    W, H, fps = v["width"], v["height"], v["fps"]
    have = media_duration(clip)
    chain = [_scale_crop(W, H)]
    if have < seconds:
        slow = min(seconds / have, 1.35)
        chain.append(f"setpts={slow:.4f}*PTS")
        if have * slow < seconds:
            chain.append(f"fps={fps},tpad=stop_mode=clone:stop_duration={seconds - have * slow + 0.2:.3f}")
    elif have > seconds * 1.05:
        # play a longer clip slightly faster so more of its motion is seen: livelier pacing
        fast = min(have / seconds, float(cfg["motion"].get("max_speedup", 1.2)))
        chain.append(f"setpts=PTS/{fast:.4f}")
    chain += [f"fps={fps}", _finish(cfg)]
    run_ffmpeg(["-i", str(clip), "-vf", ",".join(chain), "-t", f"{seconds:.3f}", "-an",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "14", *COLOR_TAGS, str(out)], desc=f"fit {out.name}")
    return out


def scene_videos(cfg: dict, images: list[Path], clips: list[Path | None], timings: list[SceneTiming],
                 run_dir: Path) -> list[Path]:
    sdir = run_dir / "scenes"
    sdir.mkdir(exist_ok=True)
    outs = []
    for i, (img, clip, tm) in enumerate(zip(images, clips, timings)):
        out = sdir / f"scene_{i:02d}.mp4"
        if not out.exists():
            if clip is not None:
                fit_clip(cfg, clip, tm.clip_length, out)
            else:
                ken_burns(cfg, img, tm.clip_length, out, i)
        outs.append(out)
    return outs


def narration_and_mix(cfg: dict, speech: list[Path], timings: list[SceneTiming], music: Path | None,
                      run_dir: Path) -> Path:
    n = int(total(timings) * SR) + SR // 2
    voice = np.zeros(n, dtype=np.float32)
    for wav, tm in zip(speech, timings):
        x = read_wav(wav)[:, 0]
        s = int(tm.speech_start * SR)
        voice[s:s + len(x)] += x[: max(0, n - s)]
    write_wav(run_dir / "narration.wav", voice)
    mix = np.repeat(voice[:, None], 2, axis=1)
    if music is not None:
        m = read_wav(music)
        if m.shape[1] == 1:
            m = np.repeat(m, 2, axis=1)
        m = np.pad(m, ((0, max(0, n - len(m))), (0, 0)))[:n]
        mc = cfg["music"]
        # ducking: music dips while the narrator speaks
        win = int(SR * 0.3)
        env = np.convolve(np.abs(voice), np.ones(win) / win, mode="same")
        active = np.clip(env / 0.02, 0, 1)
        smooth = np.convolve(active, np.ones(int(SR * 0.4)) / int(SR * 0.4), mode="same")
        gain = float(mc.get("volume", 0.28)) * (1 - float(mc.get("duck", 0.55)) * smooth)
        mix = mix + m * gain[:, None]
    peak = float(np.abs(mix).max()) or 1.0
    if peak > 0.97:
        mix *= 0.97 / peak
    return write_wav(run_dir / "mix.wav", mix)


def render_master(cfg: dict, scenes: list[Path], timings: list[SceneTiming], ass: Path, mix: Path,
                  run_dir: Path) -> Path:
    v = cfg["video"]
    out = run_dir / "final_master.mp4"
    fonts = run_dir / "fonts"
    fonts.mkdir(exist_ok=True)
    src_font = ROOT / cfg["captions"]["font_file"]
    for f in src_font.parent.glob("*.ttf"):
        shutil.copy(f, fonts / f.name)
    T = float(v.get("transition_seconds", 0.4))
    trans = v.get("transition", "fade")
    args: list[str] = []
    for s in scenes:
        args += ["-i", str(s.relative_to(run_dir))]
    args += ["-i", mix.name]
    parts, last = [], "0:v"
    for k in range(1, len(scenes)):
        label = f"x{k}"
        parts.append(f"[{last}][{k}:v]xfade=transition={trans}:duration={T}:offset={timings[k].start:.3f}[{label}]")
        last = label
    parts.append(f"[{last}]ass=filename={ass.name}:fontsdir=fonts,format=yuv420p,"
                 "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709[v]")
    parts.append(f"[{len(scenes)}:a]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]")
    dur = total(timings)
    args += ["-filter_complex", ";".join(parts), "-map", "[v]", "-map", "[a]",
             "-c:v", "libx264", "-preset", "slow", "-crf", str(v.get("master_crf", 17)),
             "-profile:v", "high", "-level", "4.2", "-pix_fmt", "yuv420p", "-r", str(v["fps"]), *COLOR_TAGS,
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart",
             "-t", f"{dur:.3f}", out.name]
    log.info("Rendering HD master (%d scenes, %.1fs)…", len(scenes), dur)
    run_ffmpeg(args, cwd=run_dir, desc="render master")
    return out


def _fit_copy(master: Path, out: Path, target_bytes: float, hard_limit: float, audio: list[str], what: str,
              fill: float = 0.95) -> Path:
    """Full-resolution H.264 copy that uses the whole size budget (two-pass bitrate targeting)."""
    run_dir = out.parent
    if master.stat().st_size <= target_bytes:
        shutil.copy(master, out)
        return out
    dur = media_duration(master)
    audio_k = 200 if "copy" in audio else 128
    video_k = int((target_bytes * 8 / 1000) * fill / dur - audio_k)
    log.info("%s copy: master is %.1f MB, re-encoding at %d kbps", what, master.stat().st_size / 1e6, video_k)
    common = ["-c:v", "libx264", "-preset", "slow", "-b:v", f"{video_k}k", "-maxrate", f"{int(video_k * 1.4)}k",
              "-bufsize", f"{video_k * 2}k", "-profile:v", "high", "-level", "4.1", "-pix_fmt", "yuv420p", *COLOR_TAGS,
              "-passlogfile", "x264pass"]
    run_ffmpeg(["-i", master.name, *common, "-pass", "1", "-an", "-f", "mp4", "/dev/null"],
               cwd=run_dir, desc=f"{what} pass 1")
    run_ffmpeg(["-i", master.name, *common, "-pass", "2", *audio, "-movflags", "+faststart", out.name],
               cwd=run_dir, desc=f"{what} pass 2")
    for f in run_dir.glob("x264pass*"):
        f.unlink()
    size = out.stat().st_size
    if size > hard_limit:
        raise RuntimeError(f"{what} copy is still {size / 1e6:.1f} MB")
    log.info("%s copy: %.1f MB", what, size / 1e6)
    return out


def whatsapp_copy(cfg: dict, master: Path, run_dir: Path) -> Path:
    """H.264/AAC MP4 under WhatsApp's 16 MB limit, at full 1080x1920."""
    limit = float(cfg["video"].get("whatsapp_max_mb", 15.5)) * 1024 * 1024
    return _fit_copy(master, run_dir / "final_whatsapp.mp4", limit, 16 * 1024 * 1024,
                     ["-c:a", "aac", "-b:a", "128k"], "WhatsApp")


def telegram_copy(cfg: dict, master: Path, run_dir: Path) -> Path:
    """The file Telegram delivers byte for byte: the master itself when it fits the bot limit (50 MB), otherwise
    a full-resolution copy that uses the whole limit (today's 54 MB master fits as a visually identical 49 MB)."""
    limit = float((cfg.get("telegram") or {}).get("max_upload_mb", 50)) * 1e6
    out = run_dir / "final_telegram.mp4"
    if out.exists() and out.stat().st_mtime >= master.stat().st_mtime and 0 < out.stat().st_size <= limit:
        return out  # made by an earlier attempt from this same master
    return _fit_copy(master, out, limit * 0.98, limit, ["-c:a", "copy"], "Telegram", 0.97)
