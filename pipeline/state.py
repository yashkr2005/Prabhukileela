"""Small JSON state files kept in the repo (committed by the GitHub workflow)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import STATE

HISTORY = STATE / "history.json"
PENDING = STATE / "pending.json"
PENDING_PREFIX = STATE / "pending_"
SCRIPTS = STATE / "scripts"


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    tmp.replace(path)


def load_history() -> list[dict]:
    return load_json(HISTORY, [])


def record_history(entry: dict) -> None:
    # one entry per story and date: re-running a story replaces it, a second story on the same day is kept
    history = [h for h in load_history()
               if (h.get("date"), h.get("topic_id")) != (entry.get("date"), entry.get("topic_id"))]
    history.append(entry)
    history.sort(key=lambda h: h.get("date", ""))
    save_json(HISTORY, history)


def load_pending(slot: int = 1) -> dict | None:
    if slot == 1:
        return load_json(PENDING, None)
    return load_json(STATE / f"pending_{slot}.json", None)


def save_pending(data: dict, slot: int = 1) -> None:
    if slot == 1:
        save_json(PENDING, data)
    else:
        save_json(STATE / f"pending_{slot}.json", data)


def archive_script(day_iso: str, script: dict) -> None:
    save_json(SCRIPTS / f"{day_iso}.json", script)
