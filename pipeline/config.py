"""Configuration, paths, environment and time helpers."""
from __future__ import annotations

import logging
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONTENT = ROOT / "content"
ASSETS = ROOT / "assets"
STATE = ROOT / "state"
OUTPUT = ROOT / "output"

IST = timezone(timedelta(hours=5, minutes=30), name="IST")
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

# Delivery slots: 3 videos per day at 08:00, 14:00, 20:00 IST
SLOT_TIMES = {1: "08:00", 2: "14:00", 3: "20:00"}

log = logging.getLogger("pipeline")


class ConfigError(RuntimeError):
    pass


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal .env loader (KEY=value lines). Existing environment variables win."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if value:  # an empty placeholder (KEY=) must not hide a real value further down
            os.environ.setdefault(key.strip(), value)


def set_env_value(key: str, value: str, path: Path = ROOT / ".env") -> None:
    """Sets KEY=value in .env (replacing an existing or empty line), keeps the file private (600)."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    out, done = [], False
    for raw in lines:
        if raw.split("=", 1)[0].strip() == key and not raw.lstrip().startswith("#"):
            if not done:
                out.append(f"{key}={value}")
                done = True
            continue
        out.append(raw)
    if not done:
        out.append(f"{key}={value}")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    path.chmod(0o600)
    os.environ[key] = value


def load_config(path: str | os.PathLike | None = None) -> dict:
    load_dotenv()
    cfg_path = Path(path) if path else ROOT / "config.yaml"
    with open(cfg_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    return cfg


def env(name: str, required: bool = True, default: str | None = None) -> str | None:
    value = os.environ.get(name) or default
    if required and not value:
        raise ConfigError(
            f"Missing environment variable {name}. Set it in .env (local) "
            f"or as a GitHub Actions repository secret."
        )
    return value


def gemini_key_for_slot(slot: int) -> str:
    """Gemini API key for a given video slot (1, 2 or 3)."""
    if slot == 1:
        return env("GEMINI_API_KEY")
    return env(f"GEMINI_API_KEY_{slot}")


def cloudflare_for_slot(slot: int) -> tuple[str | None, str | None]:
    """Cloudflare (account_id, api_token) for a given video slot (1, 2 or 3)."""
    if slot == 1:
        return os.environ.get("CLOUDFLARE_ACCOUNT_ID"), os.environ.get("CLOUDFLARE_API_TOKEN")
    return os.environ.get(f"CLOUDFLARE_ACCOUNT_ID_{slot}"), os.environ.get(f"CLOUDFLARE_API_TOKEN_{slot}")


def slot_deliver_time(slot: int, cfg: dict | None = None) -> str:
    """HH:MM IST delivery time for a video slot, from config.yaml schedule.slots if present."""
    if cfg is not None:
        slots = cfg.get("schedule", {}).get("slots", {})
        if str(slot) in slots:
            return slots[str(slot)]
        if slot in slots:
            return slots[slot]
    return SLOT_TIMES.get(slot, "08:00")


def now_ist() -> datetime:
    return datetime.now(IST)


def today_ist() -> date:
    return now_ist().date()


def parse_day(value: str | None) -> date:
    if not value or value == "today":
        return today_ist()
    if value == "tomorrow":
        return today_ist() + timedelta(days=1)
    return date.fromisoformat(value)


def run_dir_for(day: date) -> Path:
    d = OUTPUT / day.isoformat()
    d.mkdir(parents=True, exist_ok=True)
    return d


def run_dir_for_slot(day: date, slot: int) -> Path:
    d = OUTPUT / day.isoformat() / f"slot{slot}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def setup_logging(log_file: Path | None = None, verbose: bool = False) -> None:
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S")
    if not any(isinstance(h, logging.StreamHandler) and getattr(h, "_pipeline", False) for h in root.handlers):
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        sh._pipeline = True  # type: ignore[attr-defined]
        root.addHandler(sh)
    if log_file is not None:
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    for noisy in ("httpx", "httpcore", "urllib3", "anthropic", "fal_client", "google_genai", "google.genai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
