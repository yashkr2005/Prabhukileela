"""Hindi voice-over, one audio file per scene (exact durations drive the edit)."""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
import struct
import threading
import time
from pathlib import Path

import requests
import yaml

from .config import CONTENT, ConfigError, env
from .media import media_duration, retry, run_ffmpeg, to_wav

log = logging.getLogger(__name__)


def _pronunciations() -> dict[str, str]:
    path = CONTENT / "pronunciations.yaml"
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        return {str(k): str(v) for k, v in (yaml.safe_load(f) or {}).items()}


def tts_text(text: str, subs: dict[str, str]) -> str:
    for a, b in subs.items():
        text = text.replace(a, b)
    return text.strip()


def _elevenlabs(cfg: dict, text: str, out: Path, prev: str, nxt: str) -> None:
    c = cfg["voice"]["elevenlabs"]
    key = env("ELEVENLABS_API_KEY")
    voice_id = env("ELEVENLABS_VOICE_ID", default=c.get("voice_id"))
    body: dict = {
        "text": text,
        "model_id": c.get("model_id", "eleven_multilingual_v2"),
        "voice_settings": {
            "stability": c.get("stability", 0.45),
            "similarity_boost": c.get("similarity_boost", 0.8),
            "style": c.get("style", 0.3),
            "use_speaker_boost": True,
        },
    }
    if c.get("speed"):
        body["voice_settings"]["speed"] = c["speed"]
    if c.get("language_code"):
        body["language_code"] = c["language_code"]
    if body["model_id"] != "eleven_v3":  # v3 does not take request stitching context
        if prev:
            body["previous_text"] = prev
        if nxt:
            body["next_text"] = nxt

    def _call() -> None:
        r = requests.post(
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
            params={"output_format": c.get("output_format", "mp3_44100_128")},
            headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"},
            json=body, timeout=120)
        if r.status_code >= 400:
            raise RuntimeError(f"ElevenLabs {r.status_code}: {r.text[:300]}")
        out.write_bytes(r.content)

    retry(_call, attempts=3, delay=4, what=f"elevenlabs {out.name}")


def _gemini_key() -> str | None:
    return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")


def _wav_bytes(pcm: bytes, rate: int, channels: int = 1) -> bytes:
    """Wrap raw 16-bit PCM in a WAV header."""
    return (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " +
            struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * channels * 2, channels * 2, 16) +
            b"data" + struct.pack("<I", len(pcm)) + pcm)


_gemini_lock = threading.Lock()
_gemini_last = [0.0]
_gemini_dead: set[str] = set()  # TTS models whose free daily quota ran out (or that no longer exist)


def _gemini(cfg: dict, text: str, out: Path) -> None:
    """Gemini TTS (free tier on a Gemini API key). Writes a WAV file."""
    from google import genai

    c = cfg["voice"].get("gemini", {})
    key = _gemini_key()
    if not key:
        raise ConfigError("GEMINI_API_KEY is not set")
    # attempts=1 turns off the SDK's own retry: it obeys Retry-After without a cap, and when the free daily
    # quota is used up that header says to wait until the reset (hours). The loop below handles 429s itself.
    client = genai.Client(api_key=key, http_options={"api_version": "v1beta", "retry_options": {"attempts": 1}})
    content: dict = {"type": "text", "text": text}
    if c.get("style"):
        content["annotations"] = [{"type": "speech_metadata", "style": c["style"]}]
    speech: dict = {"voice": c.get("voice", "Charon")}
    if c.get("language"):
        speech["language"] = c["language"]
    gap = 60.0 / float(c.get("requests_per_minute", 6) or 60)
    # Same rule as the text models: a busy model (5xx, no answer) gets len(busy_waits) + 1 tries with these waits
    # between, then the next model. Every scene starts again with the first (best) model.
    busy_waits = [float(w) for w in (c.get("busy_waits") or [60, 120])]
    failures: list[str] = []
    for model in c.get("models") or ["gemini-3.8-flash-tts"]:
        if model in _gemini_dead:
            continue
        minute_tries = busy_tries = 0
        while True:
            with _gemini_lock:  # stay under the free per-minute limit
                wait = _gemini_last[0] + gap - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                _gemini_last[0] = time.monotonic()
            try:
                ia = client.interactions.create(
                    model=model,
                    input=[{"type": "user_input", "content": [content]}],
                    response_format={"type": "audio"},
                    generation_config={"speech_config": [speech]},
                    timeout=float(c.get("timeout_seconds", 120)),
                )
                audio = getattr(ia, "output_audio", None)
                data = getattr(audio, "data", None)
                if not data:
                    raise RuntimeError("no audio in the reply")
                raw = data if isinstance(data, (bytes, bytearray)) and bytes(data[:4]) == b"RIFF" else (
                    base64.b64decode(data) if isinstance(data, str) else bytes(data))
                if raw[:4] != b"RIFF":  # headerless 16-bit PCM
                    raw = _wav_bytes(raw, int(getattr(audio, "sample_rate", None) or 24000),
                                     int(getattr(audio, "channels", None) or 1))
                out.write_bytes(raw)
                return
            except Exception as e:  # noqa: BLE001
                code = getattr(e, "status_code", None) or getattr(e, "code", None)
                blob = str(e)
                if code == 429 and re.search(r"PerDay|per[ _-]?day|daily|quota_exceeded", blob, re.I):
                    _gemini_dead.add(model)
                    failures.append(f"{model}: free daily quota used up")
                    break
                if code == 404:
                    _gemini_dead.add(model)
                    failures.append(f"{model}: model not found")
                    break
                if code in (401, 403):
                    raise RuntimeError(f"Gemini TTS rejected the key ({code}): {blob[:200]}") from e
                if code is not None and 400 <= int(code) < 500 and code not in (408, 429):
                    failures.append(f"{model}: {code} {blob[:200]}")
                    break
                if code == 429:  # per-minute limit: a short wait, as the server suggests
                    minute_tries += 1
                    if minute_tries > 3:
                        failures.append(f"{model}: still rate limited: {blob[:200]}")
                        break
                    m = re.search(r'retryDelay"?:\s*"?(\d+)', blob)
                    delay = float(m.group(1)) + 1 if m else 5.0 * minute_tries
                    log.info("Gemini TTS %s rate limited (%s); retrying in %.0fs", model, blob[:120], delay)
                    time.sleep(min(delay, 90))
                    continue
                # busy (5xx), timeout or network error
                busy_tries += 1
                if busy_tries > len(busy_waits):
                    failures.append(f"{model}: still busy after {busy_tries} tries: {blob[:200]}")
                    break
                wait = busy_waits[busy_tries - 1]
                log.info("Gemini TTS %s is busy or not answering (%s); trying it again in %.0fs (try %d of %d)",
                         model, blob[:120], wait, busy_tries + 1, len(busy_waits) + 1)
                time.sleep(wait)
    raise RuntimeError("Gemini TTS failed: " + "; ".join(failures))


def _edge(cfg: dict, text: str, out: Path) -> None:
    import edge_tts

    c = cfg["voice"]["edge"]

    async def _go() -> None:
        com = edge_tts.Communicate(text, c.get("voice", "hi-IN-MadhurNeural"),
                                   rate=c.get("rate", "+0%"), pitch=c.get("pitch", "+0Hz"))
        await com.save(str(out))

    retry(lambda: asyncio.run(_go()), attempts=3, delay=3, what=f"edge-tts {out.name}")


def available(cfg: dict, provider: str) -> bool:
    if provider == "elevenlabs":
        return bool(os.environ.get("ELEVENLABS_API_KEY") and
                    (os.environ.get("ELEVENLABS_VOICE_ID") or cfg["voice"].get("elevenlabs", {}).get("voice_id")))
    if provider == "gemini":
        return bool(_gemini_key())
    return provider == "edge"


def provider_chain(cfg: dict, provider: str | None = None) -> list[str]:
    """Voices to try in order; the first that works voices the whole video (one consistent voice)."""
    v = cfg["voice"]
    if provider:
        chain = [provider]
    else:
        chain = list(v.get("providers") or [v.get("provider", "elevenlabs"), "edge"])
    usable = [p for p in chain if available(cfg, p)]
    skipped = [p for p in chain if p not in usable]
    if skipped:
        log.info("Voice: skipping %s (no key set)", ", ".join(skipped))
    return usable or ["edge"]


def synthesize(cfg: dict, script: dict, run_dir: Path, provider: str | None = None) -> list[tuple[Path, float]]:
    """Returns [(wav_path, seconds)] per scene. Re-uses existing files."""
    adir = run_dir / "audio"
    adir.mkdir(parents=True, exist_ok=True)
    chain = provider_chain(cfg, provider)
    provider = chain[0]
    subs = _pronunciations()
    texts = [tts_text(s["narration_hi"], subs) for s in script["scenes"]]
    marker = adir / "provider.txt"

    def run(p: str) -> list[tuple[Path, float]]:
        if not marker.exists() or marker.read_text().strip() != p:
            for f in adir.glob("scene_*"):  # files from another voice: start over so the voice stays consistent
                f.unlink()
            marker.write_text(p)
        results = []
        for i, text in enumerate(texts):
            wav = adir / f"scene_{i:02d}.wav"
            if not wav.exists():
                src = adir / f"scene_{i:02d}.src.{'wav' if p == 'gemini' else 'mp3'}"
                if p == "elevenlabs":
                    _elevenlabs(cfg, text, src, texts[i - 1] if i else "", texts[i + 1] if i + 1 < len(texts) else "")
                elif p == "gemini":
                    _gemini(cfg, text, src)
                else:
                    _edge(cfg, text, src)
                # trim leading/trailing silence so pacing is controlled by the edit
                tmp = adir / f"scene_{i:02d}.raw.wav"
                to_wav(src, tmp)
                tempo = float(cfg["voice"].get(p, {}).get("tempo", 1.0) or 1.0)
                run_ffmpeg(["-i", str(tmp), "-af",
                            (f"atempo={tempo:.3f}," if abs(tempo - 1.0) > 0.001 else "") +
                            "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,"
                            "areverse,silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.08,areverse",
                            "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(wav)], desc="trim silence")
                tmp.unlink(missing_ok=True)
            results.append((wav, media_duration(wav)))
        return results

    res: list[tuple[Path, float]] | None = None
    for k, p in enumerate(chain):
        try:
            res = run(p)
            provider = p
            break
        except Exception as e:  # noqa: BLE001
            if k == len(chain) - 1:
                raise
            log.error("Voice %s failed (%s). Voicing the whole video with %s instead.", p, e, chain[k + 1])
            for f in adir.glob("scene_*"):
                f.unlink()
    assert res is not None
    total = sum(d for _, d in res)
    log.info("Voice-over (%s): %d scenes, %.1fs of speech", provider, len(res), total)
    return res
