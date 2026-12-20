"""Delivery: Telegram bot (see telegram.py) and WhatsApp Cloud API (Meta Graph API).

Business-initiated messages must use an approved template. We send a template whose
header is the video and whose body carries the title, caption and HD link.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

import requests

from .config import IST, ROOT, ConfigError, env, now_ist, slot_deliver_time
from .media import retry
from . import state
from .telegram import Telegram

log = logging.getLogger(__name__)


class WhatsApp:
    def __init__(self, cfg: dict):
        w = cfg["whatsapp"]
        self.cfg = w
        self.token = env("WHATSAPP_TOKEN")
        self.phone_id = env("WHATSAPP_PHONE_NUMBER_ID")
        self.to = re.sub(r"\D", "", env("WHATSAPP_TO") or "")
        self.base = f"https://graph.facebook.com/{w.get('graph_version', 'v23.0')}"

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    def upload_video(self, path: Path) -> str:
        def _up() -> str:
            with open(path, "rb") as f:
                r = requests.post(f"{self.base}/{self.phone_id}/media", headers=self._headers(),
                                  data={"messaging_product": "whatsapp", "type": "video/mp4"},
                                  files={"file": (path.name, f, "video/mp4")}, timeout=300)
            if r.status_code >= 400:
                raise RuntimeError(f"WhatsApp media upload {r.status_code}: {r.text[:500]}")
            return r.json()["id"]

        media_id = retry(_up, attempts=3, delay=10, what="whatsapp upload")
        log.info("Uploaded video to WhatsApp, media id %s (valid 30 days)", media_id)
        return media_id

    def _send(self, payload: dict) -> dict:
        def _post() -> dict:
            r = requests.post(f"{self.base}/{self.phone_id}/messages", headers=self._headers(),
                              json=payload, timeout=60)
            if r.status_code >= 400:
                raise RuntimeError(f"WhatsApp send {r.status_code}: {r.text[:800]}")
            return r.json()

        return retry(_post, attempts=3, delay=15, what="whatsapp send")

    def send_template(self, media_id: str, params: list[str]) -> dict:
        components = [{"type": "header", "parameters": [{"type": "video", "video": {"id": media_id}}]}]
        if params:
            components.append({"type": "body", "parameters": [{"type": "text", "text": p} for p in params]})
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": self.to,
            "type": "template",
            "template": {"name": self.cfg["template_name"],
                         "language": {"code": self.cfg.get("template_language", "hi")},
                         "components": components},
        }
        res = self._send(payload)
        log.info("WhatsApp message accepted: %s", res.get("messages", [{}])[0].get("id"))
        return res

    def send_hello_world(self) -> dict:
        return self._send({"messaging_product": "whatsapp", "to": self.to, "type": "template",
                           "template": {"name": "hello_world", "language": {"code": "en_US"}}})


def _one_line(text: str, limit: int) -> str:
    """Template variables cannot contain newlines, tabs or 4+ consecutive spaces."""
    text = re.sub(r"[\r\n\t]+", " | ", text or "")
    text = re.sub(r" {2,}", " ", text).strip(" |")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def body_params(cfg: dict, info: dict) -> list[str]:
    tags = " ".join("#" + t.lstrip("#").replace(" ", "") for t in info.get("hashtags", []))
    values = {
        "title": info.get("title", ""),
        "youtube_title": info.get("youtube_title", ""),
        "caption": f"{info.get('caption', '')} {tags}".strip(),
        "hashtags": tags,
        "source": info.get("source", ""),
        "hd_url": info.get("hd_url") or "(HD लिंक उपलब्ध नहीं)",
        "date": info.get("date", ""),
    }
    keys = cfg["whatsapp"].get("body_params", [])
    budget = max(60, 900 // max(1, len(keys)))
    return [_one_line(values.get(k, ""), 600 if k == "caption" else budget) for k in keys]


def write_post_details(script: dict, path: Path) -> Path:
    """Everything needed to post the video by hand: titles, description, caption with hashtags, source."""
    tags = " ".join("#" + str(h).lstrip("#") for h in script.get("hashtags", []))
    text = "\n".join([
        f"शीर्षक: {script.get('title_hi', '')}",
        "",
        "── YouTube Shorts ──",
        f"Title: {script.get('youtube_title', '')}",
        "Description:",
        script.get("youtube_description", ""),
        "",
        "── Instagram Reels ──",
        script.get("instagram_caption", ""),
        "",
        tags,
        "",
        f"स्रोत: {script.get('source_citation', '')}",
        "",
    ])
    path.write_text(text, encoding="utf-8")
    return path


def _rel(path: Path) -> str:
    """Path stored in pending.json: relative to the project, so the delivery job on another machine finds it."""
    try:
        return Path(path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def _abs(value: str | None) -> Path | None:
    if not value:
        return None
    p = Path(value)
    return p if p.is_absolute() else ROOT / p


def prepare(cfg: dict, day_iso: str, script: dict, whatsapp_file: Path, master: Path, fal=None,
            slot: int = 1) -> dict:
    """Stage today's video for delivery: the Telegram file and post text, the WhatsApp media upload (+ optional HD
    link), all recorded in state/pending_<slot>.json for the delivery step."""
    info = {
        "date": day_iso,
        "slot": slot,
        "topic_id": script.get("topic_id"),
        "title": script.get("title_hi", ""),
        "youtube_title": script.get("youtube_title", ""),
        "caption": script.get("instagram_caption", ""),
        "hashtags": script.get("hashtags", []),
        "source": script.get("source_citation", ""),
        "local_file": _rel(whatsapp_file),
        "master": _rel(master),
        "hd_url": None,
        "media_id": None,
        "sent": False,
    }
    post = write_post_details(script, master.parent / "post.txt")
    info["post_text"] = post.read_text(encoding="utf-8")
    waiting = state.load_pending(slot=slot)
    if waiting and not waiting.get("sent") and waiting.get("date", "") > day_iso:
        # an older date finished late must not take the place of a newer video waiting for its slot time
        log.warning("Not queuing %s slot %d for delivery: the video for %s slot %d is newer and waiting. %s is saved in %s",
                    day_iso, slot, waiting["date"], waiting.get("slot", 1), day_iso, master.parent)
        return info
    tg = Telegram.from_env(cfg)
    if tg is not None:
        from .assemble import telegram_copy
        from .media import media_duration

        info["telegram_file"] = _rel(telegram_copy(cfg, master, master.parent))
        v = cfg.get("video", {})
        info["video"] = {"width": v.get("width", 1080), "height": v.get("height", 1920)}
        try:
            info["video"]["duration"] = media_duration(master)
        except Exception:  # noqa: BLE001  (only used to label the clip when telegram.send_as is video)
            pass
    try:
        wa: WhatsApp | None = WhatsApp(cfg)
    except ConfigError:  # WhatsApp not set up: fine when Telegram is, else the video stays in the output folder
        wa = None
        if tg is None:
            log.warning("Neither Telegram nor WhatsApp is set up (see README). Video saved in the output folder: "
                        "%s (HD) and %s (small copy); titles and caption: %s", master, whatsapp_file, post)
    error: Exception | None = None
    if wa is not None:
        if cfg["whatsapp"].get("hd_link", True) and fal is not None:
            try:
                info["hd_url"] = fal.upload(master, expires="7d")
                log.info("HD master link (7 days): %s", info["hd_url"])
            except Exception as e:  # noqa: BLE001
                log.warning("Could not upload HD master: %s", e)
        try:
            info["media_id"] = wa.upload_video(whatsapp_file)
            info["uploaded_at"] = now_ist().isoformat()
        except Exception as e:  # noqa: BLE001
            error = e
    state.save_pending(info, slot=slot)
    if error is not None:
        # Fail loudly: in GitHub Actions the delivery job runs on another machine and needs the media id.
        raise RuntimeError(f"WhatsApp upload failed: {error}") from error
    return info


def wait_until(hhmm: str, max_wait_hours: float = 4.0) -> None:
    h, m = (int(x) for x in hhmm.split(":"))
    now = now_ist()
    target = now.replace(hour=h, minute=m, second=0, microsecond=0)
    delay = (target - now).total_seconds()
    if 0 < delay <= max_wait_hours * 3600:
        log.info("Waiting %.0f min until %s IST", delay / 60, hhmm)
        while (left := (target - now_ist()).total_seconds()) > 0:
            time.sleep(min(left, 30))


def _telegram_file(cfg: dict, info: dict) -> Path:
    p = _abs(info.get("telegram_file"))
    if p is not None and p.exists():
        return p
    master = _abs(info.get("master"))
    if master is None and info.get("local_file"):
        master = _abs(info["local_file"]).with_name("final_master.mp4")
    if master is not None and master.exists():  # staged before Telegram was set up: make the file now
        from .assemble import telegram_copy

        return telegram_copy(cfg, master, master.parent)
    why = ("it was made before Telegram was set up" if p is None
           else "the hand-off from the generate job is missing")
    raise RuntimeError(f"No video file for {info['date']} on this machine to send to Telegram ({why}). Download it "
                       "from the generate run's artifact on GitHub; the next video will arrive by itself.")


def deliver(cfg: dict, wait: bool = True, force: bool = False, slot: int = 1) -> dict:
    """Sends the staged video to every app that is set up (Telegram, WhatsApp) at the slot's time
    (config.yaml → schedule.slots)."""
    info = state.load_pending(slot=slot)
    if not info:
        raise RuntimeError(f"Nothing to send: state/pending_{slot}.json is missing (did today's generate step for slot {slot} fail?)")
    if info.get("sent") and not force:
        log.info("Video for %s slot %d was already sent at %s", info["date"], slot, info.get("sent_at"))
        return info
    age = (now_ist().date() - datetime.fromisoformat(info["date"]).date()).days
    if age > 2 and not force:
        raise RuntimeError(f"Pending video is from {info['date']} ({age} days old); refusing to send stale content")
    if age > 0:
        log.warning("Sending a video generated for %s slot %d (today's generation may have failed)", info["date"], slot)
    tg = Telegram.from_env(cfg)
    try:
        wa: WhatsApp | None = WhatsApp(cfg)
    except ConfigError:
        wa = None
    channels = [name for name, c in (("telegram", tg), ("whatsapp", wa)) if c is not None]
    if not channels:
        log.warning("Not sending: neither Telegram nor WhatsApp is set up (see README). The video for %s slot %d is in "
                    "%s (on GitHub: the run's downloadable artifact).", info["date"], slot,
                    _rel(_abs(info.get("local_file") or "output/x").parent))
        return info
    done = set() if force else set(info.get("sent_to") or [])
    todo = [name for name in channels if name not in done]

    tg_file = _telegram_file(cfg, info) if "telegram" in todo else None
    if tg_file is not None and not info.get("post_text") and (tg_file.parent / "post.txt").exists():
        info["post_text"] = (tg_file.parent / "post.txt").read_text(encoding="utf-8")
    if "whatsapp" in todo:
        uploaded = info.get("uploaded_at")
        stale_media = uploaded and now_ist() - datetime.fromisoformat(uploaded) > timedelta(days=25)
        if not info.get("media_id") or stale_media:
            path = _abs(info.get("local_file"))
            if path is None or not path.exists():
                raise RuntimeError("No WhatsApp media id and no local video file to upload")
            info["media_id"] = wa.upload_video(path)
            info["uploaded_at"] = now_ist().isoformat()
            state.save_pending(info, slot=slot)
    if wait:
        wait_until(slot_deliver_time(slot, cfg))

    errors = []
    for name in todo:  # one app failing doesn't stop the other; a re-run only retries what failed
        try:
            if name == "telegram":
                tg.send_delivery(info, tg_file)
            else:
                wa.send_template(info["media_id"], body_params(cfg, info))
            done.add(name)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {e}")
            log.error("Sending to %s failed: %s", name, e)
    info["sent_to"] = sorted(done)
    if all(name in done for name in channels):
        info["sent"] = True
        info["sent_at"] = datetime.now(IST).isoformat()
    state.save_pending(info, slot=slot)
    if errors:
        raise RuntimeError("Delivery failed for " + "; ".join(errors))
    return info
