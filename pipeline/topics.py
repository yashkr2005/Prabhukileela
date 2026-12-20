"""Choose today's story from the curated bank."""
from __future__ import annotations

import logging
import random
from datetime import date

import yaml

from .config import CONTENT, WEEKDAYS, ConfigError

log = logging.getLogger(__name__)

DEITIES = {"hanuman", "krishna", "gita", "shiva", "vishnu", "rama", "karna", "arjuna", "parvati", "devi", "ganesha"}


TRADITIONS = {"scripture", "purana", "bhakti", "folk"}


def bank_files() -> list:
    """content/story_bank.yaml plus every content/stories/*.yaml (one file per deity)."""
    return [CONTENT / "story_bank.yaml"] + sorted((CONTENT / "stories").glob("*.yaml"))


def load_bank() -> list[dict]:
    bank: list[dict] = []
    for path in bank_files():
        with open(path, encoding="utf-8") as f:
            bank += yaml.safe_load(f) or []
    seen: set[str] = set()
    for t in bank:
        for key in ("id", "deity", "title_hi", "source"):
            if not t.get(key):
                raise ConfigError(f"story_bank entry missing '{key}': {t}")
        if t["id"] in seen:
            raise ConfigError(f"Duplicate story_bank id: {t['id']}")
        if t["deity"] not in DEITIES:
            raise ConfigError(f"Unknown deity '{t['deity']}' in {t['id']} (allowed: {sorted(DEITIES)})")
        t.setdefault("tradition", "scripture")
        if t["tradition"] not in TRADITIONS:
            raise ConfigError(f"Unknown tradition '{t['tradition']}' in {t['id']} (allowed: {sorted(TRADITIONS)})")
        if t["deity"] == "gita" and not (t.get("verse_ref") and t.get("verse")):
            raise ConfigError(f"Gita story {t['id']} needs verse_ref and the exact verse")
        seen.add(t["id"])
    return bank


def load_overrides() -> dict:
    path = CONTENT / "overrides.yaml"
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return {str(k): v for k, v in data.items()}


def pick_topic(cfg: dict, day: date, history: list[dict], topic_id: str | None = None,
               exclude: set[str] | None = None) -> dict:
    bank = load_bank()
    by_id = {t["id"]: t for t in bank}
    exclude = exclude or set()

    if topic_id:
        if topic_id not in by_id:
            raise ConfigError(f"Unknown topic id '{topic_id}'. Run `python -m pipeline topics` to list them.")
        return dict(by_id[topic_id])

    override = load_overrides().get(day.isoformat())
    told_today = {h.get("topic_id") for h in history if h.get("date") == day.isoformat()}
    if override and (override if isinstance(override, str) else override.get("id", f"override-{day.isoformat()}")) in told_today:
        override = None  # already told today (an earlier slot): pick another story
    if override and not exclude:
        if isinstance(override, str):
            if override not in by_id:
                raise ConfigError(f"overrides.yaml: unknown topic id '{override}' for {day}")
            log.info("Using festival/date override for %s: %s", day, override)
            return dict(by_id[override])
        topic = dict(override)
        topic.setdefault("id", f"override-{day.isoformat()}")
        topic.setdefault("tradition", "scripture")
        return topic

    weekday = WEEKDAYS[day.weekday()]
    themes = cfg.get("themes", {}).get(weekday) or sorted(DEITIES)
    last_used: dict[str, str] = {}
    for h in history:
        if h.get("topic_id"):
            last_used[h["topic_id"]] = max(last_used.get(h["topic_id"], ""), h.get("date", ""))

    rng = random.Random(day.isoformat())
    candidates = [t for t in bank if t["deity"] in themes and t["id"] not in exclude]
    if not candidates:
        candidates = [t for t in bank if t["id"] not in exclude]

    # Avoid repeating yesterday's deity when there is a choice.
    recent_deities = [h.get("deity") for h in history[-1:]]
    fresh = [t for t in candidates if t["id"] not in last_used]
    if not fresh:
        # Today's deities have no untold story left: tell a new story of another deity rather than repeat.
        fresh = [t for t in bank if t["id"] not in last_used and t["id"] not in exclude]
        if fresh:
            log.info("All %s stories told already; choosing an untold story of another deity", "/".join(themes))
    if fresh:
        varied = [t for t in fresh if t["deity"] not in recent_deities] or fresh
        choice = rng.choice(varied)
    else:  # every story in the bank told: least recently used first
        oldest = min(last_used.get(t["id"], "") for t in candidates)
        choice = rng.choice([t for t in candidates if last_used.get(t["id"], "") == oldest])
    log.info("Topic for %s (%s, themes %s): %s", day, weekday, themes, choice["id"])
    return dict(choice)
