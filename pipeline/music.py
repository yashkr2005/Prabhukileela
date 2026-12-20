"""Background score: your own tracks, AI-generated (fal Lyria 2), or a synthesised tanpura drone."""
from __future__ import annotations

import logging
import os
import random
import wave
from pathlib import Path

import numpy as np

from .config import ASSETS
from .media import download, to_wav

log = logging.getLogger(__name__)
SR = 48000
MUSIC_DIR = ASSETS / "music"
EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}


def read_wav(path: Path) -> np.ndarray:
    """float32 array shaped (n, channels)."""
    with wave.open(str(path)) as w:
        ch, n = w.getnchannels(), w.getnframes()
        data = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
    return data.reshape(-1, ch)


def write_wav(path: Path, data: np.ndarray, rate: int = SR) -> Path:
    if data.ndim == 1:
        data = data[:, None]
    pcm = (np.clip(data, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(pcm.shape[1])
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return path


def loop_to_length(x: np.ndarray, n: int, xfade: int = SR * 2) -> np.ndarray:
    """Loop a stereo buffer to n samples with crossfades at the joins."""
    if len(x) >= n:
        return x[:n]
    xfade = min(xfade, len(x) // 3)
    out = x.copy()
    ramp = np.linspace(0, 1, xfade)[:, None]
    while len(out) < n:
        head = out[:-xfade]
        mix = out[-xfade:] * (1 - ramp) + x[:xfade] * ramp
        out = np.concatenate([head, mix, x[xfade:]])
    return out[:n]


def synth_tanpura(seconds: float, sa_hz: float = 138.59, seed: int = 0) -> np.ndarray:
    """A soft tanpura drone (Pa–Sa–Sa–Sa̱ cycle) with a gentle pad and simple reverb. Stereo float32."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR) + SR * 4
    out = np.zeros((n, 2), dtype=np.float32)
    pluck_len = int(SR * 4.5)
    t = np.arange(pluck_len) / SR

    def pluck(freq: float) -> np.ndarray:
        sig = np.zeros(pluck_len, dtype=np.float32)
        for k in range(1, 24):
            f = freq * k * (1 + 0.0004 * k)  # slight inharmonicity
            if f > SR / 2.2:
                break
            amp = (1.0 / k) * (0.6 + 0.4 * np.sin(k * 1.3))
            # jawari: upper harmonics bloom after the attack, then decay
            bloom = (1 - np.exp(-t * (3 + k * 0.6))) * np.exp(-t * (0.55 + 0.05 * k))
            sig += (amp * bloom * np.sin(2 * np.pi * f * t + rng.uniform(0, 6.28))).astype(np.float32)
        return sig * np.exp(-t * 0.35).astype(np.float32)

    cycle = [sa_hz * 3 / 4, sa_hz, sa_hz, sa_hz / 2]  # Pa (lower), Sa, Sa, low Sa
    notes = {f: pluck(f) for f in set(cycle)}
    step = 1.05
    pos, idx = 0.0, 0
    while pos * SR < n - pluck_len:
        f = cycle[idx % 4]
        start = int(pos * SR)
        pan = 0.35 + 0.3 * (idx % 4) / 3
        out[start:start + pluck_len, 0] += notes[f] * (1 - pan)
        out[start:start + pluck_len, 1] += notes[f] * pan
        pos += step + (0.5 if idx % 4 == 3 else 0.0)
        idx += 1
    # warm pad: Sa, Pa, upper Sa with slow breathing
    tt = np.arange(n) / SR
    lfo = 0.55 + 0.45 * np.sin(2 * np.pi * tt / 9.0)
    pad = sum(np.sin(2 * np.pi * f * tt) * a for f, a in ((sa_hz, 0.05), (sa_hz * 1.5, 0.03), (sa_hz * 2, 0.025)))
    out += (pad * lfo)[:, None].astype(np.float32)
    # cheap reverb: convolve with decaying noise
    ir_len = int(SR * 2.2)
    ir = rng.standard_normal(ir_len).astype(np.float32) * np.exp(-np.arange(ir_len) / (SR * 0.55))
    ir /= np.sqrt((ir ** 2).sum())
    size = 1 << int(np.ceil(np.log2(n + ir_len)))
    IR = np.fft.rfft(ir, size)
    wet = np.stack([np.fft.irfft(np.fft.rfft(out[:, c], size) * IR, size)[:n] for c in range(2)], axis=1)
    mix = 0.7 * out + 0.45 * wet
    mix /= max(1e-6, np.abs(mix).max()) / 0.8
    return mix[: int(seconds * SR)].astype(np.float32)


def synth_pulse(seconds: float, bpm: float = 96) -> np.ndarray:
    """A dhol-like low drum groove (synthesised, copyright-free). Stereo float32."""
    n = int(seconds * SR)
    out = np.zeros(n, dtype=np.float32)
    beat = 60.0 / bpm
    hit_len = int(SR * 0.45)
    t = np.arange(hit_len) / SR

    def hit(f0: float, f1: float, decay: float, amp: float) -> np.ndarray:
        freq = f1 + (f0 - f1) * np.exp(-t * 30)
        phase = 2 * np.pi * np.cumsum(freq) / SR
        return (amp * np.sin(phase) * np.exp(-t / decay)).astype(np.float32)

    bass, mid = hit(140, 55, 0.16, 0.9), hit(320, 180, 0.07, 0.35)
    pattern = [(0.0, bass), (1.0, mid), (1.5, bass), (2.0, mid), (3.0, bass), (3.5, mid)]  # 4-beat bar
    bar = 4 * beat
    k = 0
    while k * bar < seconds:
        for pos, h in pattern:
            s = int((k * bar + pos * beat) * SR)
            if s + hit_len < n:
                out[s:s + hit_len] += h
        k += 1
    out /= max(1e-6, np.abs(out).max()) / 0.55
    return np.repeat(out[:, None], 2, axis=1)


def _from_folder(mood: str, rng: random.Random) -> Path | None:
    if not MUSIC_DIR.exists():
        return None
    mood_dir = MUSIC_DIR / mood
    pool = [p for p in (mood_dir.rglob("*") if mood_dir.is_dir() else []) if p.suffix.lower() in EXTS]
    if not pool:
        pool = [p for p in MUSIC_DIR.rglob("*") if p.suffix.lower() in EXTS]
    return rng.choice(sorted(pool)) if pool else None


def make_music(cfg: dict, script: dict, run_dir: Path, seconds: float, fal=None, use_fal: bool = True) -> Path | None:
    """Writes music.wav (stereo, 48 kHz, exactly `seconds` long) and returns it, or None."""
    out = run_dir / "music.wav"
    if out.exists():
        return out
    mcfg = cfg["music"]
    source = mcfg.get("source", "auto")
    if source == "none":
        return None
    mood = script.get("music_mood", "devotional")
    rng = random.Random(run_dir.name)
    raw: Path | None = None

    if source in ("auto", "folder"):
        track = _from_folder(mood, rng)
        if track:
            log.info("Music: using %s", track.name)
            raw = to_wav(track, run_dir / "music_src.wav", rate=SR, channels=2)
        elif source == "folder":
            log.warning("Music: assets/music is empty; continuing without music")
            return None

    if raw is None and source in ("auto", "fal") and use_fal and (fal is not None or os.environ.get("FAL_KEY")):
        try:
            if fal is None:
                from .visuals import Fal
                fal = Fal()
            prompts_by_mood = mcfg.get("prompts") or {}
            prompt = prompts_by_mood.get(mood) or prompts_by_mood.get("devotional") or mcfg.get("prompt", "")
            res = fal.run(mcfg.get("fal_model", "fal-ai/lyria2"), {"prompt": prompt, "negative_prompt": "vocals, singing, lyrics, harsh drums, low quality"},
                          timeout=600, cost=0.10)
            dl = download(res["audio"]["url"], run_dir / "music_ai.wav")
            raw = to_wav(dl, run_dir / "music_src.wav", rate=SR, channels=2)
            log.info("Music: generated with %s", mcfg.get("fal_model"))
        except Exception as e:  # noqa: BLE001
            log.warning("Music generation failed (%s); using the synthesised drone", e)
            raw = None

    if raw is None:
        log.info("Music: synthesising a tanpura drone with a percussion pulse")
        data = synth_tanpura(seconds, seed=rng.randint(0, 10_000))
        data = data * 0.8 + synth_pulse(seconds, bpm=100 if mood in ("epic", "joyful") else 88)
    else:
        data = read_wav(raw)
        if data.shape[1] == 1:
            data = np.repeat(data, 2, axis=1)
        data = loop_to_length(data, int(seconds * SR))
    n = int(seconds * SR)
    data = data[:n]
    fade_in, fade_out = int(SR * 1.5), int(SR * 2.5)
    data[:fade_in] *= np.linspace(0, 1, fade_in)[:, None]
    data[-fade_out:] *= np.linspace(1, 0, fade_out)[:, None]
    return write_wav(out, data)
