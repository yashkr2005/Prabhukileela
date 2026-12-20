"""Script writing with a scholar/editor review loop."""
from __future__ import annotations

import json
import logging
import re
from datetime import date
from pathlib import Path

import yaml

from . import prompts
from .config import CONTENT, WEEKDAYS
from .llm import LLM, LLMError
from .topics import pick_topic

log = logging.getLogger(__name__)


class ScriptRejected(RuntimeError):
    pass


def load_guidelines() -> str:
    return (CONTENT / "dharma_guidelines.md").read_text(encoding="utf-8")


def load_iconography() -> dict:
    with open(CONTENT / "iconography.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _norm(s: str) -> str:
    return re.sub(r"[\s।॥,.\-—'\"]+", "", s or "")


def validate_script(script: dict, topic: dict, cfg: dict, iconography: dict) -> list[str]:
    """Deterministic checks; returned problems go back to the writer like review issues."""
    problems: list[str] = []
    v = cfg["video"]
    scenes = script.get("scenes", [])
    if not (v["min_scenes"] <= len(scenes) <= v["max_scenes"]):
        problems.append(f"Use {v['min_scenes']}-{v['max_scenes']} scenes (draft has {len(scenes)}).")
    ids = {c["id"] for c in script.get("characters", [])}
    total_words = 0
    for i, s in enumerate(scenes, 1):
        words = len(s["narration_hi"].split())
        total_words += words
        last = i == len(scenes)
        cap = 40 if s.get("shloka") else (24 if last else 19)  # reciting a full shloka needs more room
        if words < 5 or words > cap:
            problems.append(f"Scene {i}: narration has {words} words; keep it to 8-15 (one quick beat).")
        if re.search(r"[A-Za-z]", s["narration_hi"]):
            problems.append(f"Scene {i}: narration contains Latin letters; write everything in Devanagari.")
        if re.search(r"[\"“”'‘’()\[\]{}#*]", s["narration_hi"]):
            problems.append(f"Scene {i}: remove quotes, brackets or symbols from narration (it is read by TTS).")
        missing = [c for c in s.get("characters", []) if c not in ids]
        if missing:
            problems.append(f"Scene {i}: characters {missing} are not defined in the characters list.")
        # an attire change only applies to a character in that frame; anything else is dropped
        s["attire_changes"] = [a for a in s.get("attire_changes") or []
                               if a.get("id") in s.get("characters", []) and a.get("attire", "").strip()]
    target = v["target_seconds"] * float(v.get("words_per_second", 2.7))
    if total_words and not (0.7 * target <= total_words <= 1.35 * target):
        problems.append(f"Total narration is {total_words} words; aim for about {int(target)}.")
    for c in script.get("characters", []):
        if c["id"] in iconography and _norm(c["description"])[:60] != _norm(iconography[c["id"]]["description"])[:60]:
            c["description"] = iconography[c["id"]]["description"]  # silently enforce the canonical look
    verse = topic.get("verse")
    if verse:
        shown = [s["shloka"] for s in scenes if s.get("shloka")]
        if not shown:
            problems.append("Show the topic's verse exactly in one scene's `shloka` field.")
        elif any(_norm(x) != _norm(verse) for x in shown):
            problems.append("The `shloka` text must match the topic verse exactly, character for character: " + verse)
    elif any(s.get("shloka") for s in scenes):
        log.info("Script quotes a verse that was not supplied; the reviewer will verify it.")
    return problems


def _issue_lines(review: dict) -> list[str]:
    return [f"[{i['severity']}] {i['where']}: {i['problem']} → {i['fix']}" for i in review.get("issues", [])
            if i["severity"] in ("critical", "major")]


def write_and_review(llm: LLM, cfg: dict, topic: dict, day: date, history: list[dict], run_dir: Path) -> dict:
    guidelines = load_guidelines()
    icon = load_iconography()
    system_w = prompts.writer_system(cfg, guidelines, icon)
    system_r = prompts.reviewer_system(guidelines)
    recent = [h.get("title", "") for h in history[-14:] if h.get("title")]
    day_label = f"{day.isoformat()}, {WEEKDAYS[day.weekday()].title()}"

    script: dict | None = None
    feedback: list[str] = []
    rounds = int(cfg["llm"].get("max_rewrites", 2)) + 1
    for rnd in range(1, rounds + 1):
        log.info("Writing script (round %d/%d) for %s", rnd, rounds, topic["id"])
        script = llm.json_call(
            system=system_w,
            content=prompts.writer_user(topic, day_label, recent, cfg, script, feedback),
            schema=prompts.SCRIPT_SCHEMA, effort=cfg["llm"]["writer_effort"], what="writer")
        problems = validate_script(script, topic, cfg, icon)
        review = llm.json_call(
            system=system_r, content=prompts.reviewer_user(topic, script),
            schema=prompts.REVIEW_SCHEMA, effort=cfg["llm"]["reviewer_effort"], max_tokens=16000, what="reviewer")
        (run_dir / f"review_round{rnd}.json").write_text(
            json.dumps({"review": review, "checks": problems}, ensure_ascii=False, indent=2), encoding="utf-8")
        blocking = _issue_lines(review)
        log.info("Review round %d: approved=%s accuracy=%s dignity=%s language=%s, %d blocking issues, %d format issues",
                 rnd, review["approved"], review["scripture_accuracy"], review["dignity"],
                 review["language_quality"], len(blocking), len(problems))
        if review["approved"] and not blocking and not problems:
            script["review"] = {k: review[k] for k in ("scripture_accuracy", "dignity", "language_quality", "summary")}
            return script
        feedback = blocking + problems
    raise ScriptRejected(f"Script for {topic['id']} not approved after {rounds} rounds: {feedback[:5]}")


def create_script(llm: LLM, cfg: dict, day: date, history: list[dict], run_dir: Path,
                  topic_id: str | None = None) -> tuple[dict, dict]:
    """Pick a topic and produce an approved script. Tries a second topic if the first fails review."""
    tried: set[str] = set()
    last_err: Exception | None = None
    for _ in range(2 if not topic_id else 1):
        topic = pick_topic(cfg, day, history, topic_id=topic_id, exclude=tried)
        tried.add(topic["id"])
        try:
            script = write_and_review(llm, cfg, topic, day, history, run_dir)
            script["topic_id"] = topic["id"]
            script["deity"] = topic.get("deity")
            return topic, script
        except (ScriptRejected, LLMError) as e:
            log.error("Topic %s failed: %s", topic["id"], e)
            last_err = e
    raise ScriptRejected(f"No approved script today: {last_err}")
