"""Scene timing: the voice-over decides how long each scene lasts."""
from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass
class SceneTiming:
    start: float            # when the scene's fade-in begins on the final timeline
    duration: float         # time the scene "owns" (next scene starts fading in after this)
    clip_length: float      # length of the scene's video, including overlap for the crossfade
    speech_start: float     # absolute time narration begins
    speech_duration: float

    def to_dict(self) -> dict:
        return asdict(self)


def plan(cfg: dict, speech: list[float]) -> list[SceneTiming]:
    T = float(cfg["video"].get("transition_seconds", 0.25))
    gap = float(cfg["voice"].get("scene_gap_seconds", 0.08))
    lead_first, lead = 0.1, round(T * 0.5, 3)
    tail = 0.8  # hold the last frame a moment after the final line
    out: list[SceneTiming] = []
    t = 0.0
    n = len(speech)
    for i, s in enumerate(speech):
        ld = lead_first if i == 0 else lead
        last = i == n - 1
        d = ld + s + gap + (tail if last else 0.0)
        out.append(SceneTiming(start=round(t, 3), duration=round(d, 3),
                               clip_length=round(d + (0.0 if last else T), 3),
                               speech_start=round(t + ld, 3), speech_duration=round(s, 3)))
        t += d
    return out


def total(timings: list[SceneTiming]) -> float:
    return round(sum(t.duration for t in timings), 3)
