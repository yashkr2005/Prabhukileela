"""Burned-in Hindi captions (ASS subtitles rendered by libass with proper Devanagari shaping)."""
from __future__ import annotations

import re
from pathlib import Path

from .timeline import SceneTiming

PUNCT_PAUSE = {",": 3, "।": 6, "॥": 6, "!": 5, "?": 5, ";": 4, ":": 3, "—": 3}


def _ass_color(hex_rgb: str, alpha: str = "00") -> str:
    h = hex_rgb.lstrip("#")
    return f"&H{alpha}{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def _ts(t: float) -> str:
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _clean(text: str) -> str:
    text = text.replace("{", "(").replace("}", ")").replace("\\", "")
    return re.sub(r"\s+", " ", text).strip()


def chunk_words(text: str, max_words: int) -> list[str]:
    """Split narration into short caption chunks, preferring breaks at punctuation."""
    words = _clean(text).split(" ")
    chunks, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        ends_clause = w[-1:] in PUNCT_PAUSE
        nxt = words[i + 1] if i + 1 < len(words) else ""
        # keep a phrase together when the very next word closes it ("बस फिर क्या था!")
        if len(cur) >= max_words and nxt and nxt[-1:] in PUNCT_PAUSE and len(cur) <= max_words:
            continue
        if len(cur) >= max_words or (ends_clause and len(cur) >= 2):
            chunks.append(" ".join(cur))
            cur = []
    if cur:
        if chunks and len(cur) == 1 and len(chunks[-1].split()) < max_words + 1:
            chunks[-1] += " " + cur[0]
        else:
            chunks.append(" ".join(cur))
    return chunks


def _weight(chunk: str) -> float:
    w = len(chunk.replace(" ", ""))
    return w + sum(PUNCT_PAUSE.get(ch, 0) for ch in chunk)


def _display(chunk: str) -> str:
    return chunk.rstrip(",;:—").replace(" ।", "।").strip()


def _shloka_lines(verse: str) -> str:
    parts = [p.strip() for p in re.split(r"(?<=[।॥])", _clean(verse)) if p.strip()]
    return r"\N".join(parts)


def _mostly_same(a: str, b: str) -> bool:
    wa = set(re.sub(r"[।॥,]", " ", a).split())
    wb = set(re.sub(r"[।॥,]", " ", b).split())
    return bool(wa) and len(wa & wb) / len(wa) > 0.6


def build_ass(cfg: dict, script: dict, timings: list[SceneTiming], out: Path) -> Path:
    c = cfg["captions"]
    W, H = cfg["video"]["width"], cfg["video"]["height"]
    font = c.get("font_name", "Mukta ExtraBold")
    white = _ass_color(c.get("color", "FFFFFF"))
    gold = _ass_color(c.get("highlight_color", "FFD54A"))
    black = _ass_color("000000")
    shadow = _ass_color("000000", "80")
    box = _ass_color("000000", "70")
    size = int(c.get("size", 84))
    outline = int(c.get("outline", 6))
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{font},{size},{white},{white},{black},{shadow},0,0,0,0,100,100,0,0,1,{outline},3,2,70,70,{int(c.get('margin_bottom', 560))},1
Style: Title,{font},{int(size * 1.12)},{gold},{gold},{black},{shadow},0,0,0,0,100,100,0,0,1,{outline + 1},4,8,60,60,250,1
Style: Shloka,{font},{int(size * 0.66)},{gold},{gold},{box},{box},0,0,0,0,100,100,0,0,3,18,0,8,70,70,430,1
Style: Handle,{font},40,{_ass_color('FFFFFF', '40')},{white},{black},{shadow},0,0,0,0,100,100,0,0,1,2,1,2,40,40,150,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: list[str] = []
    pop = r"{\fscx88\fscy88\t(0,110,\fscx100\fscy100)}"
    max_words = int(c.get("max_words", 4))
    for scene, tm in zip(script["scenes"], timings):
        shloka = (scene.get("shloka") or "").strip()
        if shloka:
            events.append(f"Dialogue: 1,{_ts(tm.start + 0.1)},{_ts(tm.start + tm.duration)},Shloka,,0,0,0,,"
                          + r"{\fad(250,250)}" + _shloka_lines(shloka))
            if _mostly_same(shloka, scene["narration_hi"]):
                continue  # the verse box already shows these words
        chunks = chunk_words(scene["narration_hi"], max_words)
        weights = [_weight(ch) for ch in chunks]
        total_w = sum(weights) or 1.0
        t = tm.speech_start
        for ch, wgt in zip(chunks, weights):
            dur = tm.speech_duration * wgt / total_w
            end = t + dur
            events.append(f"Dialogue: 0,{_ts(t)},{_ts(end)},Caption,,0,0,0,,{pop}{_display(ch)}")
            t = end
    if c.get("hook_title", True) and script.get("title_hi") and timings:
        end = min(3.4, timings[0].start + timings[0].duration + 0.5)
        events.append(f"Dialogue: 2,{_ts(0.05)},{_ts(end)},Title,,0,0,0,," + r"{\fad(200,300)}" + _clean(script["title_hi"]))
    handle = (cfg.get("channel", {}) or {}).get("handle")
    if handle and timings:
        total = timings[-1].start + timings[-1].duration
        events.append(f"Dialogue: 0,{_ts(0)},{_ts(total)},Handle,,0,0,0,,{_clean(handle)}")
    out.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return out
